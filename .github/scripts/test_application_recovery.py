"""Validate recovery scenarios, private transport and isolated-container cleanup."""
import base64
import importlib.util
import json
from pathlib import Path
import secrets
import subprocess
import unittest
from unittest.mock import patch


SOURCE = Path(__file__).resolve().parents[2] / "deploy/digitalocean/recovery_probe.py"
SPEC = importlib.util.spec_from_file_location("recovery_probe_test", SOURCE)
PROBE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PROBE)
DATABASE = "quiz-backup-verify-" + "a" * 16
METADATA = {"database": "quizdb", "api_image": "ghcr.io/vitaliilatysh/quizproject@sha256:" + "b" * 64}


def response(body, status=200):
    data = json.dumps(body).encode() if body is not None else b""
    return f"HTTP/1.0 {status} Response\r\nContent-Length: {len(data)}\r\n\r\n".encode() + data


class ApiFixture:
    def __init__(self):
        self.calls, self.requests = [], []
        self.username = ""
        self.completed = False
        self.empty = False
        self.overrides, self.statuses = {}, {}
        self.fail_creation = False
        self.attempt = {"attemptId": 11, "quizId": 7, "completed": False, "questions": [{"id": 1}]}

    def body(self, path, data):
        if path.endswith("/register"):
            self.username = data["username"]
        if path.endswith("/complete"):
            self.completed = True
        result = {"attemptId": 11, "quizId": 7, "score": 0}
        bodies = {
            "/actuator/health/readiness": {"status": "UP"},
            "/api/v1/quizzes?page=0&size=1": [] if self.empty else [{"id": 7, "totalQuestions": 1}],
            "/api/v1/quizzes/summary": {"totalQuizzes": 0 if self.empty else 1, "totalSubjects": 1},
            "/api/v1/auth/register": {"accessToken": "fixture.access.token"},
            "/api/v1/auth/login": {"accessToken": "fixture.access.token"},
            "/api/v1/users/me": {"username": self.username, "role": "student", "status": "active"},
            "/api/v1/results/me": [result] if self.completed else [],
            "/api/v1/quizzes/7/attempts": self.attempt,
            "/api/v1/attempts/11": self.attempt,
            "/api/v1/attempts/11/complete": result,
            "/api/v1/auth/logout": None
        }
        return self.overrides.get(path, bodies[path])

    def execute(self, args, **kwargs):
        self.calls.append((args, kwargs))
        if args[1] == "run":
            if self.fail_creation:
                raise RuntimeError("creation failed")
            return b"created"
        if args[1] == "rm":
            return b""
        headers, payload = kwargs["input"].split(b"\r\n\r\n", 1)
        method, path, _version = headers.split(b"\r\n", 1)[0].decode().split()
        data = json.loads(payload) if payload else None
        self.requests.append((method, path, data))
        status = 201 if path.endswith(("/register", "/quizzes/7/attempts")) else 200
        if path.endswith("/logout"):
            status = 204
        return response(self.body(path, data), self.statuses.get(path, status))


class ApplicationRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.fixture = ApiFixture()
        self.password = secrets.token_hex(24)

    def verify(self):
        return PROBE.verify_application(self.fixture.execute, ["docker"], DATABASE, METADATA, self.password)

    def test_student_scenario_is_private_and_container_cannot_reach_external_services(self):
        report = self.verify()
        self.assertTrue(report["verified"])
        self.assertEqual(report["attempt_results"], "verified")
        args, options = self.fixture.calls[0]
        self.assertEqual(args[args.index("--network") + 1], "container:" + DATABASE)
        for forbidden in ("--publish", "--mount", "--volume", "--privileged"):
            self.assertNotIn(forbidden, args)
        self.assertIn("--read-only", args)
        self.assertEqual(args[args.index("--cap-drop") + 1], "ALL")
        self.assertEqual(args[args.index("--user") + 1], "10001:10001")
        self.assertEqual(args[args.index("--log-driver") + 1], "none")
        self.assertEqual(options["extra"]["DB_PASSWORD"], self.password)
        self.assertEqual(len(base64.b64decode(options["extra"]["JWT_SECRET"])), 32)
        self.assertEqual(options["extra"]["RATE_LIMIT_BACKEND"], "memory")
        self.assertNotIn(self.password, str([call[0] for call in self.fixture.calls]))
        self.assertNotIn("fixture.access.token", str([call[0] for call in self.fixture.calls]))
        self.assertNotIn(self.password, json.dumps(report))
        request = next(call[1]["input"] for call in self.fixture.calls if "input" in call[1]
                       and b"Authorization:" in call[1]["input"])
        self.assertIn(b"Authorization: Bearer fixture.access.token", request)
        self.assertEqual(self.fixture.calls[-1][0], ["docker", "rm", "--force", "--volumes", DATABASE + "-api"])

    def test_empty_catalogue_is_explicit_without_skipping_account_checks(self):
        self.fixture.empty = True
        report = self.verify()
        self.assertEqual(report["attempt_results"], "skipped_empty_catalogue")
        self.assertTrue(any(path.endswith("/login") for _method, path, _data in self.fixture.requests))
        self.assertFalse(any(path.endswith("/attempts") for _method, path, _data in self.fixture.requests))

    def test_invalid_app_responses_fail_and_remove_only_the_created_api(self):
        cases = [
            ("/api/v1/quizzes?page=0&size=1", {}),
            ("/api/v1/quizzes/summary", {"totalQuizzes": True, "totalSubjects": -1}),
            ("/api/v1/quizzes/summary", {"totalQuizzes": 0, "totalSubjects": 0}),
            ("/api/v1/auth/register", {}), ("/api/v1/auth/login", {}),
            ("/api/v1/users/me", {"username": "another", "role": "admin", "status": "active"}),
            ("/api/v1/quizzes/7/attempts", {"attemptId": 0}),
            ("/api/v1/attempts/11", {"attemptId": 99}),
            ("/api/v1/attempts/11/complete", {"attemptId": 11, "quizId": 7, "score": 101}),
            ("/api/v1/results/me", [{"attemptId": 999, "score": 0}])
        ]
        for path, body in cases:
            with self.subTest(path=path):
                self.fixture = ApiFixture()
                self.fixture.overrides[path] = body
                with self.assertRaises(RuntimeError):
                    self.verify()
                self.assertEqual(self.fixture.calls[-1][0][1:4], ["rm", "--force", "--volumes"])

    def test_failed_creation_cannot_remove_an_existing_container(self):
        self.fixture.fail_creation = True
        with self.assertRaises(RuntimeError):
            self.verify()
        self.assertEqual(len(self.fixture.calls), 1)

    def test_readiness_retries_have_a_deadline_and_clean_the_api(self):
        self.fixture.statuses["/actuator/health/readiness"] = 503
        with patch.object(PROBE.time, "sleep") as pause, self.assertRaisesRegex(RuntimeError, "ready"):
            self.verify()
        self.assertEqual(pause.call_count, 59)
        self.assertEqual(self.fixture.calls[-1][0][1], "rm")
        client = PROBE.ApiClient(lambda *_args, **_kwargs: response({"status": "UP"}), ["docker"], "api")
        with patch.object(client, "request", side_effect=[subprocess.TimeoutExpired("docker", 1), {"status": "UP"}]), \
                patch.object(PROBE.time, "sleep") as pause:
            PROBE.wait_ready(client)
        pause.assert_called_once_with(2)

    def test_arbitrary_images_database_names_and_network_names_are_rejected(self):
        for container, metadata in (("production-mysql", METADATA),
                                    (DATABASE, {**METADATA, "api_image": "foreign/image:latest"}),
                                    (DATABASE, {**METADATA, "database": "db?unsafe=true"})):
            with self.subTest(container=container), self.assertRaises(ValueError):
                PROBE.verify_application(self.fixture.execute, ["docker"], container, metadata, self.password)
        self.assertEqual(self.fixture.calls, [])

    def test_http_transport_rejects_injection_redirects_oversized_and_invalid_bodies(self):
        execute = unittest.mock.Mock()
        client = PROBE.ApiClient(execute, ["docker"], "api")
        for method, path, options in (("DELETE", "/path", {}), ("GET", "/path\r\nHeader:value", {}),
                                      ("GET", "/path", {"port": 3306}),
                                      ("GET", "/path", {"token": "token\r\nInjected:value"})):
            with self.subTest(path=path), self.assertRaises(ValueError):
                client.request(method, path, **options)
        execute.assert_not_called()
        for raw in (response({}, 302), b"x" * (PROBE.HTTP_LIMIT + 1), b"not HTTP",
                    b"HTTP/1.0 200 OK\r\nContent-Length: 8\r\n\r\nnot-json"):
            execute.return_value = raw
            with self.subTest(bytes=len(raw)), self.assertRaises(RuntimeError):
                client.request("GET", "/path")


if __name__ == "__main__":
    unittest.main()
