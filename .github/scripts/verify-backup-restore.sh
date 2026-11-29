#!/usr/bin/env bash
# CI only: both the source and restore databases are disposable.
set -euo pipefail
umask 077
directory=$(mktemp -d)
trap 'rm -rf -- "$directory"' EXIT

docker exec -i quiz-mysql sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -uroot tests_db' <<'SQL'
CREATE TABLE backup_restore_probe (
  id INT PRIMARY KEY,
  text_value VARCHAR(100) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci,
  binary_value BLOB
);
INSERT INTO backup_restore_probe VALUES (1, 'Відновлення тестів', X'000102FF');
SQL

age-keygen -o "$directory/identity" 2>/dev/null
recipient=$(age-keygen -y "$directory/identity")
python3 -B deploy/digitalocean/database-backup.py capture \
  --output "$directory/archive" --recipient "$recipient" -- python3 -c '
import importlib.util
spec = importlib.util.spec_from_file_location("backup", "deploy/digitalocean/database-backup.py")
backup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backup)
image = backup.command(backup.DOCKER + ["inspect", "--format", "{{.Image}}", "quiz-api-test"]).decode().strip()
backup.dump_container("quiz-mysql", image)
'
python3 -B deploy/digitalocean/database-backup.py verify \
  --output "$directory/archive" --identity "$directory/identity" --application > "$directory/verified.json"
python3 -B - "$directory/verified.json" <<'PY'
import json
from pathlib import Path
import sys
report = json.loads(Path(sys.argv[1]).read_text())
if report.get("application", {}).get("attempt_results") != "verified":
    raise SystemExit("The seeded recovery quiz scenario did not complete.")
print(json.dumps(report))
PY
echo 'Encrypted restore and recovered API verified, including Unicode, binary data and the student flow.'
