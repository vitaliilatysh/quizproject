"""Process-boundary fakes; container CI exercises real age and MySQL."""
import json
import os
from pathlib import Path
import sys


def main():
    kind, *args = sys.argv[1:]
    log = Path(os.environ["FAKE_COMMAND_LOG"])
    with log.open("a") as handle:
        handle.write(json.dumps([kind, *args]) + "\n")
    fail = os.environ.get("FAKE_FAILURE", "")
    sql = Path(os.environ["FAKE_SQL"]).read_bytes() if kind in ("source", "docker") else b""
    if kind == "source":
        sys.stdout.buffer.write(Path(os.environ["FAKE_METADATA"]).read_bytes() + b"\n" + sql)
        return 1 if fail == "source" else 0
    if kind == "age":
        if fail == "age":
            print(os.environ.get("FAKE_SENSITIVE", "private output"), file=sys.stderr)
            return 1
        if args[0] == "-r":
            sys.stdout.buffer.write(b"TEST-AGE\n" + sys.stdin.buffer.read())
        else:
            data = Path(args[-1]).read_bytes()
            if not data.startswith(b"TEST-AGE\n"):
                return 1
            sys.stdout.buffer.write(data.removeprefix(b"TEST-AGE\n"))
        return 0
    if kind == "docker":
        if args[0] == "run":
            return 1 if fail == "run" else 0
        if args[0] == "rm":
            return 0
        if "mysqldump" in " ".join(args):
            sys.stdout.buffer.write(Path(os.environ["FAKE_RESTORED"]).read_bytes())
            if fail == "redump":
                sys.stdout.buffer.write(b"different row")
        elif args[-1] == "SELECT 1":
            print("1")
        else:
            Path(os.environ["FAKE_RESTORED"]).write_bytes(sys.stdin.buffer.read())
            return 1 if fail == "import" else 0
        return 0
    if kind == "gh":
        if args[0] == "api":
            if fail == "list":
                return 1
            print(os.environ.get("FAKE_OPEN_INCIDENTS", ""), end="")
        elif "--body-file" in args:
            Path(os.environ["FAKE_ISSUE_BODY"]).write_text(Path(args[args.index("--body-file") + 1]).read_text())
        return 0
    raise ValueError("Unexpected fake command")


if __name__ == "__main__":
    sys.exit(main())
