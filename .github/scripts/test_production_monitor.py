"""Verify TLS, backup age/retention and incident deduplication without production writes."""
import contextlib
import datetime
import importlib.util
import io
import json
import os
from pathlib import Path
import secrets
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("monitor", ROOT / "deploy/digitalocean/monitor.py")
MONITOR = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MONITOR)
NOW = datetime.datetime(2026, 11, 28, 12, tzinfo=datetime.timezone.utc)
REPO = "example/quizproject"
HOST = "quiz.example.test"
TOKEN = secrets.token_hex(24)


class Response:
    def __init__(self, url, data=b"ok", status=200):
        self.url, self.data, self.status = url, data, status

    def __enter__(self): return self
    def __exit__(self, *_args): return False
    def geturl(self): return self.url
    def read(self, limit): return self.data[:limit]


class MonitorTest(unittest.TestCase):
    def setUp(self):
        self.run = {"id": 42, "head_branch": "master", "event": "schedule", "conclusion": "success",
                    "run_started_at": (NOW - datetime.timedelta(hours=1)).isoformat(), "run_attempt": 2,
                    "head_repository": {"full_name": REPO}}
        self.artifact = {"name": "production-db-42-2", "expired": False, "size_in_bytes": 200}

    def fetch(self, url, token=None):
        if url.endswith("/healthz"): return b"ok\n"
        if "/quizzes?" in url: return b"[]"
        if url.endswith("/summary"): return b'{"totalQuizzes":0,"totalSubjects":0}'
        self.assertEqual(token, TOKEN)
        if "/artifacts?" in url: return json.dumps({"artifacts": [self.artifact]}).encode()
        return json.dumps({"workflow_runs": [self.run]}).encode()

    def test_healthy_empty_catalogue_and_verified_backup_are_accepted(self):
        with patch.object(MONITOR, "fetch", side_effect=self.fetch), patch.object(MONITOR, "certificate"):
            report = MONITOR.inspect(HOST, REPO, TOKEN, NOW)
        self.assertEqual(report, {"https": "healthy", "api": "healthy", "verified_backup_run": 42})
        self.assertNotIn(TOKEN, str(report))

    def test_failed_stale_foreign_or_future_backups_do_not_report_healthy(self):
        original = self.run.copy()
        changes = ({"conclusion": "failure"}, {"run_started_at": (NOW - datetime.timedelta(hours=37)).isoformat()},
                   {"run_started_at": (NOW + datetime.timedelta(hours=1)).isoformat()},
                   {"head_branch": "feature"}, {"head_repository": {"full_name": "other/repo"}},
                   {"event": "pull_request"})
        for change in changes:
            self.run = {**original, **change}
            with self.subTest(change=change), patch.object(MONITOR, "fetch", side_effect=self.fetch), \
                    self.assertRaises(MONITOR.CheckFailed):
                MONITOR.check_backup(REPO, TOKEN, NOW)
        for repo, token in (("invalid/path/injection", TOKEN), (REPO, "")):
            with self.assertRaises(ValueError): MONITOR.check_backup(repo, token, NOW)

    def test_retention_and_the_current_run_attempt_must_have_an_artifact(self):
        for change in ({"expired": True}, {"size_in_bytes": 0}, {"name": "production-db-42-1"}):
            self.artifact.update(change)
            with self.subTest(change=change), patch.object(MONITOR, "fetch", side_effect=self.fetch), \
                    self.assertRaises(MONITOR.CheckFailed):
                MONITOR.check_backup(REPO, TOKEN, NOW)
            self.artifact = {"name": "production-db-42-2", "expired": False, "size_in_bytes": 200}

    def test_public_health_and_api_shape_fail_closed(self):
        for responses in ((b"bad",), (b"ok", b"{}", b"{}"),
                          (b"ok", b"[]", b'{"totalQuizzes":true,"totalSubjects":0}'),
                          (b"ok", b"[]", b'{"totalQuizzes":-1,"totalSubjects":0}')):
            with self.subTest(responses=responses), patch.object(MONITOR, "fetch", side_effect=responses), \
                    self.assertRaises(MONITOR.CheckFailed):
                MONITOR.inspect(HOST, REPO, TOKEN, NOW)

    def test_http_client_keeps_tls_and_proxy_defaults_and_rejects_redirects(self):
        url = "https://quiz.example.test/healthz"
        with patch.object(MONITOR.urllib.request, "urlopen", return_value=Response(url)) as request:
            self.assertEqual(MONITOR.fetch(url, TOKEN), b"ok")
            self.assertEqual(request.call_args.args[0].get_header("Authorization"), "Bearer " + TOKEN)
            self.assertEqual(request.call_args.kwargs, {"timeout": 10})
        for response in (Response(url, status=503), Response("http://other.example.test"),
                         Response(url, b"x" * 1048577)):
            with patch.object(MONITOR.urllib.request, "urlopen", return_value=response), \
                    self.assertRaises((ValueError, MONITOR.CheckFailed)):
                MONITOR.fetch(url)

    def test_certificate_lifetime_check_never_disables_trust_verification(self):
        pem = b"-----BEGIN CERTIFICATE-----\npublic leaf\n-----END CERTIFICATE-----"
        with patch.object(MONITOR.subprocess, "run", side_effect=[
                subprocess.CompletedProcess([], 0, pem), subprocess.CompletedProcess([], 0)]) as run:
            MONITOR.certificate("https://quiz.example.test")
            self.assertNotIn("--insecure", run.call_args_list[0].args[0])
            self.assertEqual(run.call_args_list[1].args[0], ["openssl", "x509", "-noout", "-checkend", "86400"])
        for first, second in ((subprocess.CompletedProcess([], 1, pem), None),
                              (subprocess.CompletedProcess([], 0, b"missing certificate"), None),
                              (subprocess.CompletedProcess([], 0, pem), subprocess.CompletedProcess([], 1))):
            with patch.object(MONITOR.subprocess, "run", side_effect=[first, second]), \
                    self.assertRaises(MONITOR.CheckFailed):
                MONITOR.certificate("https://quiz.example.test")

    def test_host_validation_and_cli_redaction(self):
        self.assertEqual(MONITOR.public_host(HOST), HOST)
        for host in ("localhost", "https://quiz.example.test", "127.0.0.1", "quiz.example.test;command"):
            with self.subTest(host=host), self.assertRaises(ValueError): MONITOR.public_host(host)
        class Address:
            version, is_global = 4, True
            def __str__(self): return "198.51.100.9"
        with patch.object(MONITOR.ipaddress, "ip_address", return_value=Address()):
            self.assertEqual(MONITOR.public_host("198.51.100.9"), "198.51.100.9")
        with patch.object(sys, "argv", ["monitor", "--host", HOST, "--repo", REPO]):
            for error in (OSError(TOKEN), RuntimeError(TOKEN), ValueError(TOKEN),
                          MONITOR.CheckFailed("No completed production backup exists.")):
                errors = io.StringIO()
                with patch.object(MONITOR, "inspect", side_effect=error), contextlib.redirect_stderr(errors):
                    self.assertEqual(MONITOR.main(), 1)
                self.assertNotIn(TOKEN, errors.getvalue())
            with patch.object(MONITOR, "inspect", return_value={"healthy": True}), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(MONITOR.main(), 0)


class IncidentTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        wrapper = self.root / "gh"
        fixture = Path(__file__).with_name("test_backup_tools.py")
        wrapper.write_text("#!/bin/sh\nexec " + shlex.quote(sys.executable) + " " + shlex.quote(str(fixture)) + ' gh "$@"\n')
        wrapper.chmod(0o700)
        curl = self.root / "curl"
        curl.write_text('#!/bin/sh\nprintf "%s\\n" "$@" >> "$FAKE_CURL_ARGS"\ncat >> "$FAKE_CURL_BODY"\n'
                        '[ -z "$FAKE_CURL_FAIL" ] || { echo "curl: (22) $*" >&2; exit 22; }\n')
        curl.chmod(0o700)
        self.env = {**os.environ, "PATH": str(self.root) + os.pathsep + os.environ["PATH"],
                    "GITHUB_REPOSITORY": REPO, "GITHUB_REPOSITORY_OWNER": "example", "GITHUB_RUN_ID": "42",
                    "RUNNER_TEMP": str(self.root), "FAKE_COMMAND_LOG": str(self.root / "calls"),
                    "FAKE_ISSUE_BODY": str(self.root / "body"), "FAKE_CURL_ARGS": str(self.root / "curl-args"),
                    "FAKE_CURL_BODY": str(self.root / "curl-body"), "FAKE_CURL_FAIL": "", "ALERT_NTFY_URL": ""}

    def report(self, state, **changes):
        return subprocess.run(["bash", str(ROOT / ".github/scripts/report-incident.sh"), state],
                              env={**self.env, **changes}, capture_output=True, text=True, timeout=10)

    def calls(self):
        return [json.loads(line) for line in (self.root / "calls").read_text().splitlines()]

    def test_incident_is_assigned_once_without_repeated_comments(self):
        self.assertEqual(self.report("failure").returncode, 0)
        created = next(c for c in self.calls() if c[1:3] == ["issue", "create"])
        self.assertIn("--body-file", created)
        self.assertEqual(created[created.index("--assignee") + 1], "example")
        self.assertIn("actions/runs/42", (self.root / "body").read_text())
        (self.root / "calls").unlink()
        self.assertEqual(self.report("failure", FAKE_OPEN_INCIDENTS="17\n").returncode, 0)
        self.assertEqual(len(self.calls()), 1)

    def test_healthy_checks_close_only_the_selected_open_incidents(self):
        self.assertEqual(self.report("healthy", FAKE_OPEN_INCIDENTS="17\n18\n").returncode, 0)
        closed = [c for c in self.calls() if c[1:3] == ["issue", "close"]]
        self.assertEqual([c[3] for c in closed], ["17", "18"])
        self.assertNotEqual(self.report("healthy", FAKE_OPEN_INCIDENTS="invalid\n").returncode, 0)

    def test_lookup_failure_cannot_create_duplicate_incidents_and_bad_inputs_cannot_write(self):
        self.assertNotEqual(self.report("failure", FAKE_FAILURE="list").returncode, 0)
        self.assertEqual(len(self.calls()), 1)
        self.assertNotEqual(self.report("unknown").returncode, 0)
        self.assertNotEqual(self.report("failure", GITHUB_REPOSITORY="bad/path/injection").returncode, 0)

    def pushes(self):
        path = self.root / "curl-args"
        return path.read_text().splitlines() if path.exists() else []

    def test_push_alerts_fire_only_on_state_changes(self):
        topic = "https://ntfy.sh/quiz-" + secrets.token_hex(8)
        self.assertEqual(self.report("failure", ALERT_NTFY_URL=topic).returncode, 0)
        args = self.pushes()
        self.assertIn(topic, args)
        self.assertIn("Priority: urgent", args)
        self.assertIn("Click: https://github.com/example/quizproject/actions/runs/42", args)
        self.assertIn("check failed", (self.root / "curl-body").read_text())
        (self.root / "curl-args").unlink()
        # Repeated failures and quiet healthy runs do not push again.
        self.assertEqual(self.report("failure", ALERT_NTFY_URL=topic, FAKE_OPEN_INCIDENTS="17\n").returncode, 0)
        self.assertEqual(self.report("healthy", ALERT_NTFY_URL=topic).returncode, 0)
        self.assertEqual(self.pushes(), [])
        self.assertEqual(self.report("healthy", ALERT_NTFY_URL=topic, FAKE_OPEN_INCIDENTS="17\n").returncode, 0)
        self.assertIn("Title: Quiz production recovered", self.pushes())

    def test_push_alert_is_optional_validated_and_never_leaks_the_topic(self):
        result = self.report("failure")
        self.assertEqual(result.returncode, 0)
        self.assertIn("push alert skipped", result.stdout)
        self.assertEqual(self.pushes(), [])
        secret = "quiz-" + secrets.token_hex(8)
        for bad in ("https:/ntfy.sh/" + secret, "ntfy.sh/" + secret, "https://ntfy.sh/a b", "https://ntfy.sh/" + secret + "?x=1"):
            result = self.report("test", ALERT_NTFY_URL=bad)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn(secret, result.stdout + result.stderr)
        self.assertEqual(self.pushes(), [])
        topic = "https://ntfy.sh/" + secret
        result = self.report("failure", ALERT_NTFY_URL=topic, FAKE_CURL_FAIL="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn(secret, result.stdout + result.stderr)
        self.assertTrue(any(c[1:3] == ["issue", "create"] for c in self.calls()))

    def test_test_alert_pushes_without_touching_issues(self):
        topic = "https://ntfy.sh/quiz-" + secrets.token_hex(8)
        self.assertEqual(self.report("test", ALERT_NTFY_URL=topic).returncode, 0)
        self.assertIn("Title: Quiz production alert test", self.pushes())
        self.assertFalse((self.root / "calls").exists())
        health = (ROOT / ".github/workflows/production-health.yml").read_text()
        self.assertIn("if: ${{ !inputs.test_alert }}", health)
        self.assertIn("if: ${{ always() && !inputs.test_alert }}", health)
        for name in ("production-health.yml", "database-backup.yml"):
            self.assertIn("ALERT_NTFY_URL: ${{ secrets.ALERT_NTFY_URL }}",
                          (ROOT / ".github/workflows" / name).read_text())

    def test_privileged_workflows_are_main_only_and_do_not_upload_credentials(self):
        backup = (ROOT / ".github/workflows/database-backup.yml").read_text()
        health = (ROOT / ".github/workflows/production-health.yml").read_text()
        for source in (backup, health):
            self.assertIn("if: github.ref == 'refs/heads/master'", source)
            self.assertIn("environment: production", source)
            self.assertIn("group: production-maintenance", source)
            self.assertNotIn("pull_request:", source)
        self.assertIn("path: ${{ env.QUIZ_BACKUP_WORKDIR }}/archive", backup)
        self.assertIn("retention-days: 14", backup)
        self.assertIn("StrictHostKeyChecking=yes", backup)
        self.assertIn("--network", (ROOT / "deploy/digitalocean/database-backup.py").read_text())


if __name__ == "__main__":
    unittest.main()
