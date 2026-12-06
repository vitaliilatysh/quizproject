#!/usr/bin/env python3
"""Stream an encrypted snapshot and verify it on a disposable, networkless MySQL."""
import argparse
import contextlib
import datetime
import fcntl
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile
import time


DOCKER = ["docker", "--host=unix:///var/run/docker.sock"]
AGE = ["age"]
MANIFEST = "manifest.json"
MYSQL_IMAGE = re.compile(r"(?:docker\.io/library/)?mysql(?::8\.4)?@sha256:[a-f0-9]{64}")
DUMP_FLAGS = ("--single-transaction --quick --no-tablespaces --set-gtid-purged=OFF "
              "--routines --events --triggers --hex-blob --order-by-primary "
              "--skip-comments --skip-dump-date --skip-add-locks")
CLEAN = {"APP_IMAGE", "DEPLOY_ENV", "PUBLIC_ORIGIN", "MYSQL_IMAGE", "MYSQL_DATABASE", "MYSQL_USER",
         "MYSQL_PASSWORD", "MYSQL_ROOT_PASSWORD", "REDIS_IMAGE", "REDIS_PASSWORD", "DOCKER_HOST",
         "DOCKER_CONTEXT", "DOCKER_TLS", "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH"}
# Settings a managed-database Droplet keeps in its private backend .env.
MANAGED_SETTINGS = ("DB_HOST", "DB_PORT", "MYSQL_ADMIN_USER", "MYSQL_ROOT_PASSWORD", "MYSQL_DATABASE",
                    "MYSQL_IMAGE")
REDUNDANT_CHARSET = re.compile(
    rb"^(?P<prefix>  `\w+` (?:(?:var)?char\([0-9]+\)|(?:tiny|medium|long)?text) )"
    rb"CHARACTER SET (?P<charset>[a-z0-9]+) (?P<collation>COLLATE (?P=charset)_[a-z0-9_]+)(?=[ ,\r\n])")


class DumpChecksum:
    """Hash bounded dump lines, canonicalizing only redundant column charset syntax."""

    def __init__(self):
        self.checksum = hashlib.sha256()
        self.line_start = True
        self.in_table = False
        self.top_level = True

    def normalize(self, chunk):
        if chunk.startswith(b"DELIMITER "):
            self.top_level = chunk.strip() == b"DELIMITER ;"
            self.in_table = False
        if self.top_level:
            if chunk.startswith(b"CREATE TABLE `"):
                self.in_table = True
            elif chunk.startswith(b") "):
                self.in_table = False
        if self.top_level and self.in_table:
            return REDUNDANT_CHARSET.sub(rb"\g<prefix>\g<collation>", chunk, count=1)
        return chunk

    def update(self, chunk):
        normalized = self.normalize(chunk) if self.line_start else chunk
        self.line_start = chunk.endswith(b"\n")
        self.checksum.update(normalized)

    def hexdigest(self):
        return self.checksum.hexdigest()


def canonical_checksum(stream):
    checksum = DumpChecksum()
    while chunk := stream.readline(65536):
        checksum.update(chunk)
    return checksum.hexdigest()


def environment(extra=None):
    return {**{k: v for k, v in os.environ.items() if k not in CLEAN}, **(extra or {})}


def command(args, *, input=None, stdout=subprocess.PIPE, extra=None, timeout=60):
    result = subprocess.run(args, input=input, stdout=stdout, stderr=subprocess.DEVNULL,
                            env=environment(extra), timeout=timeout)
    if result.returncode:
        raise RuntimeError("Backup command failed; private output was suppressed.")
    return result.stdout


def private(path):
    info = path.lstat()
    if not path.is_file() or path.is_symlink() or info.st_mode & 0o077:
        raise ValueError("Expected a private regular file.")
    return path.resolve(strict=True)


def write_private(path, value):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as handle:
        handle.write(value)


def file_checksum(path):
    with path.open("rb") as handle:
        return stream_checksum(handle)


def stream_checksum(stream):
    checksum = hashlib.sha256()
    while chunk := stream.read(65536):
        checksum.update(chunk)
    return checksum.hexdigest()


# Connection options default to the database inside the same container; a
# managed database is reached from a throwaway client container instead.
CONNECTION = ('export MYSQL_PWD="$MYSQL_ROOT_PASSWORD"; exec {program} --user="${{QUIZ_DB_USER:-root}}" '
              '--protocol=TCP --host="${{QUIZ_DB_HOST:-127.0.0.1}}" --port="${{QUIZ_DB_PORT:-3306}}" '
              '${{QUIZ_DB_SSL_MODE:+--ssl-mode="$QUIZ_DB_SSL_MODE"}} ')


class ManagedDatabase:
    """Run the MySQL client tools against a managed server from a pinned image."""

    def __init__(self, settings):
        values = {name: settings.get(name, "") for name in MANAGED_SETTINGS}
        values["DB_PORT"] = values["DB_PORT"] or "25060"
        values["MYSQL_ADMIN_USER"] = values["MYSQL_ADMIN_USER"] or "doadmin"
        values["MYSQL_DATABASE"] = values["MYSQL_DATABASE"] or "quizproject"
        if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}", values["DB_HOST"], re.ASCII)
                or not re.fullmatch(r"[0-9]{1,5}", values["DB_PORT"]) or not 0 < int(values["DB_PORT"]) < 65536
                or not re.fullmatch(r"\w{1,32}", values["MYSQL_ADMIN_USER"], re.ASCII)
                or not re.fullmatch(r"\w{1,64}", values["MYSQL_DATABASE"], re.ASCII)
                or not values["MYSQL_ROOT_PASSWORD"]):
            raise ValueError("Managed MySQL needs DB_HOST, DB_PORT, an admin user and its password.")
        if not MYSQL_IMAGE.fullmatch(values["MYSQL_IMAGE"]):
            raise ValueError("Managed MySQL backups need MYSQL_IMAGE pinned to an official digest.")
        self.image = values["MYSQL_IMAGE"]
        self.environment = {"MYSQL_ROOT_PASSWORD": values["MYSQL_ROOT_PASSWORD"],
                            "MYSQL_DATABASE": values["MYSQL_DATABASE"],
                            "QUIZ_DB_HOST": values["DB_HOST"], "QUIZ_DB_PORT": values["DB_PORT"],
                            "QUIZ_DB_USER": values["MYSQL_ADMIN_USER"], "QUIZ_DB_SSL_MODE": "REQUIRED"}

    def prefix(self, interactive):
        names = [item for name in sorted(self.environment) for item in ("--env", name)]
        return DOCKER + ["run", "--rm", *(["-i"] if interactive else []), *names, self.image]


def target_prefix(target, interactive):
    if isinstance(target, ManagedDatabase):
        return target.prefix(interactive)
    return DOCKER + ["exec", *(["-i"] if interactive else []), target]


def target_environment(target):
    return target.environment if isinstance(target, ManagedDatabase) else None


def mysql_args(target, sql=None, *, source_database=False):
    script = CONNECTION.format(program="mysql") + "--batch --skip-column-names "
    if source_database:
        script += '--database="$MYSQL_DATABASE" '
    if sql is not None:
        script += '--execute="$1"'
    return target_prefix(target, True) + ["sh", "-ec", script, "backup", *([sql] if sql else [])]


def dump_args(target, database=None):
    script = (CONNECTION.format(program="mysqldump") + DUMP_FLAGS
              + ' --databases "${1:-$MYSQL_DATABASE}"')
    return target_prefix(target, False) + ["sh", "-ec", script, "backup", *([database] if database else [])]


def validate_metadata(data):
    if not isinstance(data, dict):
        raise ValueError("Expected backup metadata.")
    if data.get("format") != 1 or not re.fullmatch(r"\w{1,64}", data.get("database", ""), re.ASCII):
        raise ValueError("Invalid database backup metadata.")
    if not MYSQL_IMAGE.fullmatch(data.get("mysql_image", "")):
        raise ValueError("Restore requires an immutable official MySQL image.")
    if not re.fullmatch(r"8\.4\.\d+(?:[-.][A-Za-z0-9.-]+)?", data.get("mysql_version", "")):
        raise ValueError("Expected MySQL 8.4.")
    if not re.fullmatch(r"(?:ghcr\.io/vitaliilatysh/quizproject@)?sha256:[a-f0-9]{64}",
                        data.get("api_image", "")):
        raise ValueError("Expected an immutable API image identity.")
    if not re.fullmatch(r"\d+(?:\.\d+)*", data.get("flyway_version", "")):
        raise ValueError("Expected a successful Flyway version.")


def container_image(container):
    image_id = command(DOCKER + ["inspect", "--format", "{{.Image}}", container]).decode().strip()
    digests = json.loads(command(DOCKER + ["image", "inspect", "--format", "{{json .RepoDigests}}", image_id]))
    return next((item for item in digests or [] if MYSQL_IMAGE.fullmatch(item)), "")


def dump_container(target, api_image):
    extra = target_environment(target)
    sql = ("SELECT DATABASE(); SELECT COUNT(*) FROM information_schema.tables "
           "WHERE table_schema=DATABASE() AND table_type='BASE TABLE' AND engine<>'InnoDB'; "
           "SELECT version FROM flyway_schema_history WHERE success=1 ORDER BY installed_rank DESC LIMIT 1; "
           "SELECT VERSION();")
    rows = command(mysql_args(target, sql, source_database=True), extra=extra).decode().splitlines()
    if len(rows) != 4 or rows[1] != "0":
        raise ValueError("All backed-up tables must be transactional.")
    image = target.image if isinstance(target, ManagedDatabase) else container_image(target)
    metadata = {"format": 1, "database": rows[0], "mysql_image": image, "api_image": api_image,
                "flyway_version": rows[2], "mysql_version": rows[3]}
    validate_metadata(metadata)
    sys.stdout.buffer.write(json.dumps(metadata).encode() + b"\n")
    sys.stdout.buffer.flush()
    command(dump_args(target), stdout=sys.stdout.buffer, extra=extra, timeout=600)


@contextlib.contextmanager
def deployment_lock(base):
    path = base / ".deploy.lock"
    if path.is_symlink():
        raise ValueError("Deployment lock cannot be a symlink.")
    with path.open("a") as lock:
        deadline = time.monotonic() + 60
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise RuntimeError("Another deployment is still running.") from None
                time.sleep(0.2)
        yield


def dotenv_value(value):
    """Decode the quoting that adopt-existing.py and Compose dotenv files use."""
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        if value[0] == "'":
            return value[1:-1].replace("\\'", "'")
        return re.sub(r'\\(["\\])', r"\1", value[1:-1])
    return value


def read_settings(path):
    """Parse NAME=value lines written by prepare-env.py, adopt-existing.py or operators."""
    settings = {}
    for line in private(path).read_text().splitlines():
        if line.strip() and not line.lstrip().startswith("#") and "=" in line:
            name, value = line.split("=", 1)
            settings[name.strip()] = dotenv_value(value)
    return settings


def dump_production(root):
    base = root.resolve(strict=True) / "production"
    backend = base / "backend"
    with deployment_lock(base):
        current = backend / "current"
        release = current.resolve(strict=True)
        if not current.is_symlink() or release.parent != (backend / "releases").resolve(strict=True):
            raise ValueError("Current backend release is outside its release directory.")
        settings = read_settings(backend / ".env")
        private(release / "image.env")
        managed = settings.get("DATABASE_MODE") == "managed"
        database = ManagedDatabase(settings) if managed else None
        project = "quizproject-production-backend"
        marker = backend / ".compose-project"
        if marker.exists() or marker.is_symlink():
            if private(marker).read_text().strip() != "quizproject":
                raise ValueError("Unexpected adopted Compose project.")
            project = "quizproject"
        compose = DOCKER + ["compose", "--project-name", project,
                            "--env-file", str(backend / ".env"), "--env-file", str(release / "image.env"),
                            "--file", str(release / "compose.yaml"), "ps", "--quiet"]
        profiles = {"COMPOSE_PROFILES": "" if managed else "local-database"}
        services = ("api",) if managed else ("mysql", "api")
        containers = [command(compose + [name], extra=profiles).decode().strip() for name in services]
        if any(not re.fullmatch(r"[a-f0-9]{12,64}", value) for value in containers):
            raise ValueError("Expected one running MySQL and API container.")
        api_image = command(DOCKER + ["inspect", "--format", "{{.Config.Image}}", containers[-1]]).decode().strip()
        if managed:
            command(DOCKER + ["pull", "--quiet", database.image], timeout=300)
        dump_container(database or containers[0], api_image)


def stop(process):
    if process is not None:
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            if process.poll() is None:
                process.kill()
                process.wait(timeout=10)
        for stream in (process.stdin, process.stdout):
            if stream is not None and not stream.closed:
                with contextlib.suppress(OSError):
                    stream.close()


def capture_directory(path):
    roots = [Path(tempfile.gettempdir()).resolve(strict=True)]
    if os.environ.get("RUNNER_TEMP"):
        roots.append(Path(os.environ["RUNNER_TEMP"]).resolve(strict=True))
    output = path.resolve()
    if not any(root != Path("/") and output != root and output.is_relative_to(root) for root in roots):
        raise ValueError("Capture must stay inside a trusted temporary directory.")
    output.mkdir(mode=0o700)
    return output


def capture(output, recipient, source):
    if not source or not re.fullmatch(r"age1[a-z0-9]+", recipient):
        raise ValueError("A source command and an age recipient are required.")
    output = capture_directory(output)
    archive = output / "database.sql.gz.age"
    producer = encryptor = None
    try:
        with contextlib.ExitStack() as files:
            # Forward stdin directly; the trusted workflow supplies the reviewed
            # script via shell redirection. No CLI-selected source file is read.
            producer = subprocess.Popen(source, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, env=environment())
            header = producer.stdout.readline(8193)
            if len(header) > 8192 or not header.endswith(b"\n"):
                raise ValueError("Invalid backup stream header.")
            metadata = json.loads(header)
            validate_metadata(metadata)
            destination = files.enter_context(os.fdopen(os.open(
                archive, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb"))
            encryptor = subprocess.Popen(AGE + ["-r", recipient], stdin=subprocess.PIPE,
                                         stdout=destination, stderr=subprocess.DEVNULL, env=environment())
            checksum, size = hashlib.sha256(), 0
            with gzip.GzipFile(fileobj=encryptor.stdin, mode="wb", mtime=0) as compressed:
                while chunk := producer.stdout.read(65536):
                    checksum.update(chunk)
                    size += len(chunk)
                    compressed.write(chunk)
            if producer.wait(timeout=30) != 0 or size == 0:
                raise RuntimeError("The source dump did not complete.")
            encryptor.stdin.close()
            if encryptor.wait(timeout=30) != 0:
                raise RuntimeError("Encryption did not complete.")
        metadata.update({"created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                         "dump_sha256": checksum.hexdigest(), "dump_bytes": size,
                         "archive_sha256": file_checksum(archive)})
        write_private(output / MANIFEST, json.dumps(metadata, indent=2).encode() + b"\n")
        return metadata
    except Exception:
        archive.unlink(missing_ok=True)
        (output / MANIFEST).unlink(missing_ok=True)
        raise
    finally:
        stop(producer)
        stop(encryptor)


def wait_ready(name):
    for attempt in range(60):
        try:
            command(mysql_args(name, "SELECT 1"), timeout=5)
            return
        except (RuntimeError, subprocess.TimeoutExpired):
            if attempt == 59:
                raise RuntimeError("Isolated restore database did not become ready.") from None
            time.sleep(2)


def verify(output, identity, application=False):
    identity = private(identity)
    metadata = json.loads((output / MANIFEST).read_text())
    validate_metadata(metadata)
    archive = (output / "database.sql.gz.age").resolve(strict=True)
    if file_checksum(archive) != metadata.get("archive_sha256"):
        raise ValueError("Encrypted backup checksum differs.")
    if not re.fullmatch(r"[a-f0-9]{64}", metadata.get("dump_sha256", "")):
        raise ValueError("Invalid dump checksum.")
    if type(metadata.get("dump_bytes")) is not int or metadata["dump_bytes"] <= 0:
        raise ValueError("Invalid dump size.")
    name = "quiz-backup-verify-" + secrets.token_hex(8)
    created = False
    decryptor = importer = None
    started = time.monotonic()
    password = secrets.token_hex(32)
    try:
        command(DOCKER + ["run", "--detach", "--name", name, "--network", "none",
                          "--memory", "1g", "--pids-limit", "256", "--env", "MYSQL_ROOT_PASSWORD",
                          metadata["mysql_image"]], extra={"MYSQL_ROOT_PASSWORD": password}, timeout=180)
        created = True
        wait_ready(name)
        decryptor = subprocess.Popen(AGE + ["-d", "-i", str(identity), "--", str(archive)],
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=environment())
        importer = subprocess.Popen(mysql_args(name), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, env=environment())
        checksum, canonical, size = hashlib.sha256(), DumpChecksum(), 0
        with gzip.GzipFile(fileobj=decryptor.stdout) as data:
            while chunk := data.readline(65536):
                checksum.update(chunk)
                canonical.update(chunk)
                size += len(chunk)
                if size > metadata["dump_bytes"]:
                    raise ValueError("Decrypted dump is larger than its manifest.")
                importer.stdin.write(chunk)
        importer.stdin.close()
        if decryptor.wait(timeout=30) or importer.wait(timeout=300):
            raise RuntimeError("The isolated restore failed.")
        if size != metadata["dump_bytes"] or checksum.hexdigest() != metadata["dump_sha256"]:
            raise ValueError("Decrypted dump differs from its source.")
        restored = subprocess.Popen(dump_args(name, metadata["database"]), stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, env=environment())
        try:
            result = canonical_checksum(restored.stdout)
            if restored.wait(timeout=300) or result != canonical.hexdigest():
                raise RuntimeError("Restored schema/data differ from the source snapshot.")
        finally:
            stop(restored)
        application_report = {}
        if application:
            # The SSH dump sends only this file; the runner loads the optional probe.
            from recovery_probe import verify_application
            application_report["application"] = verify_application(command, DOCKER, name, metadata, password)
        return {"verified": True, "dump_bytes": size, "dump_sha256": checksum.hexdigest(),
                "canonical_sha256": result,
                **application_report,
                "seconds": round(time.monotonic() - started, 2)}
    finally:
        stop(decryptor)
        stop(importer)
        if created:
            command(DOCKER + ["rm", "--force", "--volumes", name])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="mode", required=True)
    dump = commands.add_parser("dump")
    dump.add_argument("--root", type=Path, default=Path("/opt/quizproject"))
    capture_parser = commands.add_parser("capture")
    capture_parser.add_argument("--output", type=Path, required=True,
                                help="New archive directory inside RUNNER_TEMP or system temp.")
    capture_parser.add_argument("--recipient", required=True)
    capture_parser.add_argument("source", nargs=argparse.REMAINDER)
    check = commands.add_parser("verify")
    check.add_argument("--output", type=Path, required=True)
    check.add_argument("--identity", type=Path, required=True)
    check.add_argument("--application", action="store_true", help="Exercise the matching API in the isolated database network.")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        if args.mode == "dump":
            dump_production(args.root)
        elif args.mode == "capture":
            source = args.source[1:] if args.source[:1] == ["--"] else args.source
            print(json.dumps(capture(args.output, args.recipient, source)))
        else:
            print(json.dumps(verify(args.output, args.identity, args.application)))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError, subprocess.SubprocessError):
        print("Database backup operation failed; SQL and credentials were suppressed.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
