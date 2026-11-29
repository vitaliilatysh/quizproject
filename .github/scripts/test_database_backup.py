"""Protect stream integrity, deployment locking, isolation and credential privacy."""
import contextlib
import fcntl
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "deploy/digitalocean/database-backup.py"
SPEC = importlib.util.spec_from_file_location("database_backup", SOURCE)
BACKUP = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(BACKUP)
TOOLS = Path(__file__).with_name("test_backup_tools.py")


class BackupTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.sensitive = secrets.token_hex(24)
        self.sql = b"CREATE TABLE example (data TEXT);\n" + self.sensitive.encode()
        self.metadata = {"format": 1, "database": "tests_db", "mysql_version": "8.4.8",
                         "mysql_image": "mysql@sha256:" + "a" * 64,
                         "api_image": "ghcr.io/vitaliilatysh/quizproject@sha256:" + "b" * 64,
                         "flyway_version": "7"}
        (self.root / "sql").write_bytes(self.sql)
        (self.root / "metadata").write_text(json.dumps(self.metadata))
        self.identity = self.root / "identity"
        BACKUP.write_private(self.identity, b"test identity")
        self.output = self.root / "archive"
        self.source = [sys.executable, str(TOOLS), "source"]
        self.addCleanup(patch.stopall)
        patch.object(BACKUP, "AGE", [sys.executable, str(TOOLS), "age"]).start()
        patch.object(BACKUP, "DOCKER", [sys.executable, str(TOOLS), "docker"]).start()
        patch.dict(os.environ, {"FAKE_COMMAND_LOG": str(self.root / "commands"),
                               "FAKE_SQL": str(self.root / "sql"),
                               "FAKE_METADATA": str(self.root / "metadata"),
                               "FAKE_RESTORED": str(self.root / "restored"),
                               "FAKE_SENSITIVE": self.sensitive}).start()

    def capture(self):
        return BACKUP.capture(self.output, "age1testrecipient", self.source)

    def calls(self):
        path = self.root / "commands"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def test_stream_round_trip_preserves_data_and_runs_only_an_isolated_restore(self):
        report = self.capture()
        self.assertEqual(report["dump_bytes"], len(self.sql))
        self.assertNotIn(self.sensitive, (self.output / "database.sql.gz.age").read_bytes().decode(errors="replace"))
        self.assertEqual((self.output / "database.sql.gz.age").stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.output / "manifest.json").stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.output.stat().st_mode & 0o777, 0o700)
        self.assertTrue(BACKUP.verify(self.output, self.identity)["verified"])
        self.assertEqual((self.root / "restored").read_bytes(), self.sql)
        run = next(c for c in self.calls() if c[:2] == ["docker", "run"])
        self.assertEqual(run[run.index("--network") + 1], "none")
        self.assertNotIn("--publish", run)
        self.assertNotIn("--volume", run)
        self.assertNotIn(self.sensitive, str(run))
        removed = next(c for c in self.calls() if c[:2] == ["docker", "rm"])
        self.assertEqual(removed[2:4], ["--force", "--volumes"])
        self.assertTrue(removed[-1].startswith("quiz-backup-verify-"))

    def test_interrupted_source_and_encryption_failure_leave_no_partial_backup(self):
        for failure in ("source", "age"):
            with self.subTest(failure=failure), patch.dict(os.environ, {"FAKE_FAILURE": failure}):
                with self.assertRaises((RuntimeError, OSError)):
                    self.capture()
                self.assertEqual(list(self.output.iterdir()), [])
                self.output.rmdir()

    def test_metadata_validation_prevents_arbitrary_restore_images_and_paths(self):
        for field, value in (("database", "db; command"), ("mysql_image", "untrusted/image:latest"),
                             ("mysql_version", "5.7.1"), ("api_image", "mutable:latest"),
                             ("flyway_version", ""), ("format", 2)):
            with self.subTest(field=field), self.assertRaises(ValueError):
                BACKUP.validate_metadata({**self.metadata, field: value})
        with self.assertRaises(ValueError):
            BACKUP.validate_metadata([])
        with self.assertRaises(ValueError):
            BACKUP.capture(self.output, "ssh-key-is-not-an-age-recipient", self.source)
        with self.assertRaises(ValueError):
            BACKUP.capture(self.output, "age1test", [])

    def test_corrupt_archives_and_unsafe_keys_are_rejected_before_starting_mysql(self):
        self.capture()
        self.identity.chmod(0o644)
        with self.assertRaises(ValueError):
            BACKUP.verify(self.output, self.identity)
        self.identity.chmod(0o600)
        with (self.output / "database.sql.gz.age").open("ab") as handle:
            handle.write(b"corruption")
        with self.assertRaises(ValueError):
            BACKUP.verify(self.output, self.identity)
        self.assertFalse(any(c[:2] == ["docker", "run"] for c in self.calls()))

    def test_wrong_size_hash_and_changed_restored_rows_fail_and_remove_the_restore(self):
        self.capture()
        path = self.output / "manifest.json"
        original = json.loads(path.read_text())
        for field, value in (("dump_bytes", 1), ("dump_bytes", len(self.sql) + 1),
                             ("dump_sha256", "c" * 64), ("dump_bytes", 0), ("dump_sha256", "invalid")):
            with self.subTest(field=field, value=value):
                path.write_text(json.dumps({**original, field: value}))
                with self.assertRaises((ValueError, RuntimeError)):
                    BACKUP.verify(self.output, self.identity)
        path.write_text(json.dumps(original))
        with patch.dict(os.environ, {"FAKE_FAILURE": "redump"}), self.assertRaises(RuntimeError):
            BACKUP.verify(self.output, self.identity)
        runs = [c for c in self.calls() if c[:2] == ["docker", "run"]]
        removed = [c for c in self.calls() if c[:2] == ["docker", "rm"]]
        self.assertEqual(len(runs), len(removed))

    def test_failed_import_is_cleaned_but_failed_creation_cannot_remove_an_existing_container(self):
        self.capture()
        for failure in ("import", "age", "run"):
            before = len([c for c in self.calls() if c[:2] == ["docker", "rm"]])
            with self.subTest(failure=failure), patch.dict(os.environ, {"FAKE_FAILURE": failure}):
                with self.assertRaises((RuntimeError, OSError)):
                    BACKUP.verify(self.output, self.identity)
                after = len([c for c in self.calls() if c[:2] == ["docker", "rm"]])
                self.assertEqual(after - before, 0 if failure == "run" else 1)

    def test_invalid_headers_and_existing_output_are_handled(self):
        self.capture()
        with self.assertRaises(FileExistsError):
            self.capture()
        other = self.root / "bad"
        (self.root / "metadata").write_bytes(b"x" * 8193)
        with self.assertRaises(ValueError):
            BACKUP.capture(other, "age1test", self.source)
        self.assertEqual(list(other.iterdir()), [])

    def test_capture_rejects_traversal_prefix_collisions_and_symlink_escapes(self):
        trusted = self.root / "trusted"
        trusted.mkdir()
        outside = self.root / "outside"
        outside.mkdir()
        (trusted / "link").symlink_to(outside, target_is_directory=True)
        rejected = [trusted, trusted / ".." / "escaped", self.root / "trusted-other" / "archive",
                    trusted / "link" / "archive"]
        with patch.object(BACKUP.tempfile, "gettempdir", return_value=str(trusted)), \
                patch.dict(os.environ, {"RUNNER_TEMP": str(trusted)}), \
                patch.object(BACKUP.subprocess, "Popen") as producer:
            for destination in rejected:
                with self.subTest(destination=destination), self.assertRaises(ValueError):
                    BACKUP.capture(destination, "age1test", self.source)
            producer.assert_not_called()
        self.assertFalse((self.root / "escaped").exists())
        self.assertFalse((self.root / "trusted-other").exists())
        self.assertEqual(list(outside.iterdir()), [])

    def test_capture_accepts_both_system_and_runner_temporary_directories(self):
        system = self.root / "system"
        runner = self.root / "runner"
        system.mkdir()
        runner.mkdir()
        with patch.object(BACKUP.tempfile, "gettempdir", return_value=str(system)), \
                patch.dict(os.environ, {"RUNNER_TEMP": str(runner)}):
            for root in (system, runner):
                destination = root / "archive"
                BACKUP.capture(destination, "age1test", self.source)
                self.assertTrue((destination / "manifest.json").is_file())
                self.assertEqual(destination.stat().st_mode & 0o777, 0o700)
        with patch.object(BACKUP.tempfile, "gettempdir", return_value="/"), \
                patch.dict(os.environ, {"RUNNER_TEMP": "/"}), self.assertRaises(ValueError):
            BACKUP.capture(self.output, "age1test", self.source)

    def test_reviewed_source_crosses_stdin_while_dump_uses_stdout(self):
        script = SOURCE.read_bytes()
        code = f'''
import importlib.util
import sys
spec = importlib.util.spec_from_file_location("backup", {str(SOURCE)!r})
backup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backup)
backup.AGE[:] = [sys.executable, {str(TOOLS)!r}, "age"]
sys.exit(backup.main())
'''
        result = subprocess.run([sys.executable, "-B", "-c", code, "capture", "--output", str(self.output),
                                 "--recipient", "age1test", "--", *self.source], input=script,
                                env={**os.environ, "FAKE_SOURCE_SHA256": hashlib.sha256(script).hexdigest()},
                                capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual(json.loads(result.stdout)["dump_bytes"], len(self.sql))
        self.assertTrue(BACKUP.verify(self.output, self.identity)["verified"])

    def test_command_rejects_foreign_daemons_and_redacts_failures(self):
        with patch.dict(os.environ, {"DOCKER_HOST": "tcp://foreign:2375", "APP_IMAGE": "wrong"}), \
                patch.object(BACKUP.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, b"ok")) as run:
            self.assertEqual(BACKUP.command(["docker", "ps"]), b"ok")
            self.assertNotIn("DOCKER_HOST", run.call_args.kwargs["env"])
            self.assertNotIn("APP_IMAGE", run.call_args.kwargs["env"])
        with patch.object(BACKUP.subprocess, "run", return_value=subprocess.CompletedProcess([], 1)), \
                self.assertRaisesRegex(RuntimeError, "private output was suppressed"):
            BACKUP.command(["docker", "ps"])

    def test_production_dump_holds_the_deployment_lock_and_preserves_private_state(self):
        base = self.root / "production"
        backend = base / "backend"
        release = backend / "releases/1-1"
        release.mkdir(parents=True)
        (backend / "current").symlink_to(release)
        BACKUP.write_private(backend / ".env", self.sensitive.encode())
        BACKUP.write_private(release / "image.env", b"APP_IMAGE=pinned")
        def inspect(args, **_kwargs):
            if args[-1] == "mysql": return b"1" * 64
            if args[-1] == "api": return b"2" * 64
            return self.metadata["api_image"].encode()
        for adopted in (False, True):
            if adopted: BACKUP.write_private(backend / ".compose-project", b"quizproject\n")
            with patch.object(BACKUP, "command", side_effect=inspect) as commands, \
                    patch.object(BACKUP, "dump_container") as dump:
                BACKUP.dump_production(self.root)
                dump.assert_called_once_with("1" * 64, self.metadata["api_image"])
                self.assertIn("quizproject" if adopted else "quizproject-production-backend", commands.call_args_list[0].args[0])
                self.assertEqual(commands.call_args_list[0].kwargs["extra"], {"COMPOSE_PROFILES": "local-database"})
        self.assertEqual((backend / ".env").read_text(), self.sensitive)
        (backend / ".env").chmod(0o644)
        with self.assertRaises(ValueError): BACKUP.dump_production(self.root)
        (backend / ".env").chmod(0o600)
        (backend / "current").unlink()
        (backend / "current").symlink_to(self.root)
        with self.assertRaises(ValueError): BACKUP.dump_production(self.root)

    def managed_settings(self, **overrides):
        settings = {"DATABASE_MODE": "managed", "DB_HOST": "quiz-db.example.com", "DB_PORT": "25060",
                    "MYSQL_ADMIN_USER": "doadmin", "MYSQL_ROOT_PASSWORD": self.sensitive,
                    "MYSQL_DATABASE": "quizproject", "MYSQL_IMAGE": self.metadata["mysql_image"]}
        settings.update(overrides)
        return settings

    def test_managed_database_runs_pinned_client_tools_without_credentials_in_arguments(self):
        database = BACKUP.ManagedDatabase(self.managed_settings())
        query = BACKUP.mysql_args(database, "SELECT 1")
        dump = BACKUP.dump_args(database)
        self.assertEqual(query[query.index("run"):query.index("run") + 3], ["run", "--rm", "-i"])
        self.assertNotIn("-i", dump)
        for args in (query, dump):
            self.assertIn(self.metadata["mysql_image"], args)
            self.assertNotIn(self.sensitive, json.dumps(args))
            self.assertIn('--ssl-mode="$QUIZ_DB_SSL_MODE"', " ".join(args))
        self.assertEqual(database.environment["QUIZ_DB_SSL_MODE"], "REQUIRED")
        self.assertEqual(database.environment["MYSQL_ROOT_PASSWORD"], self.sensitive)
        defaults = BACKUP.ManagedDatabase({"DB_HOST": "db.internal", "MYSQL_ROOT_PASSWORD": "x",
                                           "MYSQL_IMAGE": self.metadata["mysql_image"]})
        self.assertEqual((defaults.environment["QUIZ_DB_PORT"], defaults.environment["QUIZ_DB_USER"],
                          defaults.environment["MYSQL_DATABASE"]), ("25060", "doadmin", "quizproject"))
        for name, value in (("DB_HOST", ""), ("DB_HOST", "db;rm -rf"), ("DB_PORT", "70000"),
                            ("DB_PORT", "0"), ("DB_PORT", "x"), ("MYSQL_ADMIN_USER", "a b"),
                            ("MYSQL_DATABASE", "db;x"), ("MYSQL_ROOT_PASSWORD", ""),
                            ("MYSQL_IMAGE", "mysql:8.4")):
            with self.subTest(name=name, value=value), self.assertRaises(ValueError):
                BACKUP.ManagedDatabase(self.managed_settings(**{name: value}))

    def test_managed_dump_passes_credentials_only_through_the_environment(self):
        database = BACKUP.ManagedDatabase(self.managed_settings())
        output, extras = io.BytesIO(), []
        def source(args, **kwargs):
            extras.append(kwargs.get("extra"))
            self.assertNotIn(self.sensitive, json.dumps(args))
            if "stdout" in kwargs: kwargs["stdout"].write(self.sql); return None
            return b"quizproject\n0\n7\n8.4.11\n"
        with patch.object(BACKUP, "command", side_effect=source), \
                patch.object(BACKUP.sys, "stdout", types.SimpleNamespace(buffer=output)):
            BACKUP.dump_container(database, self.metadata["api_image"])
        header = json.loads(output.getvalue().split(b"\n", 1)[0])
        self.assertEqual(header["mysql_image"], self.metadata["mysql_image"])
        self.assertEqual(header["mysql_version"], "8.4.11")
        self.assertEqual(extras, [database.environment, database.environment])

    def test_managed_production_dump_reads_private_settings_and_skips_the_local_database(self):
        backend = self.root / "production/backend"
        release = backend / "releases/1-1"
        release.mkdir(parents=True)
        (backend / "current").symlink_to(release)
        text = "".join(f"{key}={value}\n" for key, value in self.managed_settings().items())
        BACKUP.write_private(backend / ".env", ("# comment\n\n" + text).encode())
        BACKUP.write_private(release / "image.env", b"APP_IMAGE=pinned")
        calls = []
        def inspect(args, **kwargs):
            calls.append((args, kwargs))
            if args[-1] == "api": return b"2" * 64
            return self.metadata["api_image"].encode()
        with patch.object(BACKUP, "command", side_effect=inspect), \
                patch.object(BACKUP, "dump_container") as dump:
            BACKUP.dump_production(self.root)
        target = dump.call_args.args[0]
        self.assertIsInstance(target, BACKUP.ManagedDatabase)
        self.assertEqual(target.environment["QUIZ_DB_HOST"], "quiz-db.example.com")
        services = [args[-1] for args, _ in calls if "ps" in args]
        self.assertEqual(services, ["api"])
        self.assertEqual(calls[0][1]["extra"], {"COMPOSE_PROFILES": ""})
        self.assertTrue(any(args[-3:-1] == ["pull", "--quiet"] for args, _ in calls))
        self.assertEqual(BACKUP.read_settings(backend / ".env")["DB_PORT"], "25060")

    def test_settings_decode_the_quoting_written_by_environment_adoption(self):
        spec = importlib.util.spec_from_file_location("adopt", ROOT / "deploy/digitalocean/adopt-existing.py")
        adopt = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(adopt)
        password = "it's $ecret\\x" + self.sensitive
        settings = {**self.managed_settings(MYSQL_ROOT_PASSWORD=password)}
        path = self.root / "adopted.env"
        BACKUP.write_private(path, adopt.dotenv(settings).encode())
        parsed = BACKUP.read_settings(path)
        self.assertEqual(parsed, settings)
        database = BACKUP.ManagedDatabase(parsed)
        self.assertEqual(database.environment["MYSQL_ROOT_PASSWORD"], password)
        self.assertEqual(database.environment["MYSQL_DATABASE"], "quizproject")
        for raw, value in (('"a \\"b\\" \\\\c"', 'a "b" \\c'), ("plain ", "plain"), ("'", "'"), ("''", "")):
            with self.subTest(raw=raw):
                self.assertEqual(BACKUP.dotenv_value(raw), value)

    def test_lock_timeout_and_symlinks_are_rejected(self):
        path = self.root / ".deploy.lock"
        with path.open("a") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with patch.object(BACKUP.time, "monotonic", side_effect=[0, 61]), \
                    self.assertRaises(RuntimeError), BACKUP.deployment_lock(self.root):
                self.fail("A held deployment lock must prevent a concurrent backup.")
        path.unlink()
        path.symlink_to(self.identity)
        with self.assertRaises(ValueError), BACKUP.deployment_lock(self.root):
            self.fail("A symlink must not be used as a deployment lock.")

    def test_readiness_retries_have_a_deadline_and_remove_failed_restore_containers(self):
        with patch.object(BACKUP, "command", side_effect=[RuntimeError(),
                          subprocess.TimeoutExpired("mysql", 5), b"1"]), \
                patch.object(BACKUP.time, "sleep") as pause:
            BACKUP.wait_ready("isolated")
            self.assertEqual(pause.call_count, 2)
        with patch.object(BACKUP, "command", side_effect=RuntimeError()), \
                patch.object(BACKUP.time, "sleep") as pause, self.assertRaisesRegex(RuntimeError, "ready"):
            BACKUP.wait_ready("isolated")
        self.assertEqual(pause.call_count, 59)
        self.capture()
        with patch.object(BACKUP, "wait_ready", side_effect=RuntimeError()), self.assertRaises(RuntimeError):
            BACKUP.verify(self.output, self.identity)
        self.assertEqual(len([c for c in self.calls() if c[:2] == ["docker", "run"]]), 1)
        self.assertEqual(len([c for c in self.calls() if c[:2] == ["docker", "rm"]]), 1)

    def test_dump_requires_innodb_and_keeps_raw_sql_inside_the_protocol_stream(self):
        output = io.BytesIO()
        def source(args, **kwargs):
            if "stdout" in kwargs: kwargs["stdout"].write(self.sql); return None
            if "image" in args: return json.dumps([self.metadata["mysql_image"]]).encode()
            if "inspect" in args: return b"sha256:" + b"a" * 64
            return b"tests_db\n0\n7\n8.4.8\n"
        with patch.object(BACKUP, "command", side_effect=source), \
                patch.object(BACKUP.sys, "stdout", types.SimpleNamespace(buffer=output)):
            BACKUP.dump_container("mysql", self.metadata["api_image"])
        header, sql = output.getvalue().split(b"\n", 1)
        self.assertEqual(json.loads(header), self.metadata)
        self.assertEqual(sql, self.sql)
        with patch.object(BACKUP, "command", return_value=b"tests_db\n1\n7\n8.4.8\n"), \
                self.assertRaises(ValueError):
            BACKUP.dump_container("mysql", self.metadata["api_image"])

    def test_cli_errors_never_print_sensitive_output_or_tracebacks(self):
        with patch.object(sys, "argv", ["backup", "dump"]), \
                patch.object(BACKUP, "dump_production", side_effect=RuntimeError(self.sensitive)):
            output, errors = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
                self.assertEqual(BACKUP.main(), 1)
            self.assertNotIn(self.sensitive, output.getvalue() + errors.getvalue())
            self.assertNotIn("Traceback", errors.getvalue())
        for args, operation in ((["capture", "--output", "out", "--recipient", "age1test", "--", "producer"], "capture"),
                                (["verify", "--output", "out", "--identity", str(self.identity)], "verify"),
                                (["verify", "--output", "out", "--identity", str(self.identity), "--application"], "verify")):
            with patch.object(sys, "argv", ["backup", *args]), \
                    patch.object(BACKUP, operation, return_value={"ok": True}), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(BACKUP.main(), 0)

    def test_application_probe_follows_checksum_comparison_and_keeps_database_cleanup(self):
        self.capture()
        probe = unittest.mock.Mock(return_value={"verified": True})
        module = types.SimpleNamespace(verify_application=probe)
        with patch.dict(sys.modules, {"recovery_probe": module}):
            report = BACKUP.verify(self.output, self.identity, application=True)
            self.assertTrue(report["application"]["verified"])
            self.assertEqual(probe.call_args.args[3]["api_image"], self.metadata["api_image"])
            self.assertEqual(len(probe.call_args.args[4]), 64)
            probe.reset_mock()
            with patch.dict(os.environ, {"FAKE_FAILURE": "redump"}), self.assertRaises(RuntimeError):
                BACKUP.verify(self.output, self.identity, application=True)
            probe.assert_not_called()
            probe.side_effect = RuntimeError(self.sensitive)
            with self.assertRaises(RuntimeError):
                BACKUP.verify(self.output, self.identity, application=True)
        runs = [c for c in self.calls() if c[:2] == ["docker", "run"]]
        removed = [c for c in self.calls() if c[:2] == ["docker", "rm"]]
        self.assertEqual(len(runs), len(removed))


class CanonicalDumpTest(unittest.TestCase):
    def digest(self, data):
        return BACKUP.canonical_checksum(io.BytesIO(data))

    def test_equivalent_column_charset_syntax_preserves_every_other_schema_and_data_byte(self):
        source = (b"CREATE TABLE `example` (\n"
                  b"  `name` varchar(255) COLLATE utf8mb4_unicode_ci DEFAULT NULL "
                  b"COMMENT 'CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci',\n"
                  b"  `details` text COLLATE utf8mb4_unicode_ci\n"
                  b") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;\n"
                  b"INSERT INTO `example` VALUES ('first','CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci');\n")
        restored = source.replace(b"varchar(255) COLLATE", b"varchar(255) CHARACTER SET utf8mb4 COLLATE")
        restored = restored.replace(b"text COLLATE", b"text CHARACTER SET utf8mb4 COLLATE")
        self.assertEqual(self.digest(source), hashlib.sha256(source).hexdigest())
        self.assertEqual(self.digest(source), self.digest(restored))
        variants = [restored.replace(b"varchar(255)", b"varchar(254)"),
                    restored.replace(b"utf8mb4_unicode_ci", b"utf8mb4_bin", 1),
                    restored.replace(b"CHARACTER SET utf8mb4", b"CHARACTER SET latin1", 1),
                    restored.replace(b"'first'", b"'changed'"),
                    restored.replace(b"COMMENT 'CHARACTER", b"COMMENT 'character"),
                    restored.replace(b"ENGINE=InnoDB", b"ENGINE=MyISAM")]
        for changed in variants:
            with self.subTest(checksum=self.digest(changed)):
                self.assertNotEqual(self.digest(source), self.digest(changed))

    def test_routine_literals_are_never_normalized_as_table_definitions(self):
        routine = (b"DELIMITER ;;\nCREATE PROCEDURE `example`()\nBEGIN\nSELECT 'literal\n"
                   b"CREATE TABLE `fake` (\n"
                   b"  `v` varchar(2) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci\n"
                   b") ENGINE=InnoDB;';\nEND;;\nDELIMITER ;\n")
        self.assertEqual(self.digest(routine), hashlib.sha256(routine).hexdigest())
        table = (b"CREATE TABLE `real` (\n"
                 b"  `v` varchar(2) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci\n"
                 b") ENGINE=InnoDB;\n")
        canonical = table.replace(b" CHARACTER SET utf8mb4", b"")
        self.assertEqual(self.digest(routine + table), hashlib.sha256(routine + canonical).hexdigest())

    def test_long_lines_do_not_restart_column_parsing_at_a_buffer_boundary(self):
        prefix = b"  `v` varchar(2) COLLATE utf8mb4_unicode_ci COMMENT '"
        comment = prefix + b"x" * (65536 - len(prefix))
        comment += b"  `fake` varchar(2) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci';\n"
        data = b"CREATE TABLE `example` (\n" + comment + b") ENGINE=InnoDB;\n"
        self.assertEqual(self.digest(data), hashlib.sha256(data).hexdigest())


if __name__ == "__main__":
    unittest.main()
