"""Exercise a recovered API through loopback inside the isolated database network."""
import base64
import http.client
import io
import json
import re
import secrets
import subprocess
import time


HTTP_LIMIT = 1048576
HTTP_SCRIPT = 'exec 3<>/dev/tcp/127.0.0.1/"$1"; cat >&3; head -c 1048577 <&3'
API_ROOT = "/api/v1"


class ResponseSocket:
    def __init__(self, data):
        self.data = data

    def makefile(self, *_args):
        return io.BytesIO(self.data)


class ApiClient:
    def __init__(self, execute, docker, container):
        self.execute, self.docker, self.container = execute, docker, container

    def request(self, method, path, *, body=None, token=None, status=200, port=8081):
        if method not in ("GET", "POST") or port not in (8081, 9081):
            raise ValueError("Invalid recovery HTTP operation.")
        if not re.fullmatch(r"/[\w/?=&.-]*", path, re.ASCII):
            raise ValueError("Invalid recovery HTTP path.")
        if token is not None and not re.fullmatch(r"[\w.-]{1,8192}", token, re.ASCII):
            raise ValueError("Invalid recovery access token.")
        payload = json.dumps(body).encode() if body is not None else b""
        headers = [f"{method} {path} HTTP/1.0", "Host: localhost", "Connection: close",
                   "Accept: application/json", "Content-Type: application/json",
                   f"Content-Length: {len(payload)}"]
        if token:
            headers.append("Authorization: Bearer " + token)
        request = ("\r\n".join(headers) + "\r\n\r\n").encode() + payload
        raw = self.execute(self.docker + ["exec", "-i", self.container, "bash", "-ec",
                                          HTTP_SCRIPT, "recovery", str(port)], input=request, timeout=10)
        if len(raw) > HTTP_LIMIT:
            raise RuntimeError("Recovery HTTP response exceeded its size limit.")
        try:
            with http.client.HTTPResponse(ResponseSocket(raw), method=method) as response:
                response.begin()
                if response.status != status:
                    raise RuntimeError("Recovery API returned an unexpected HTTP status.")
                data = response.read(HTTP_LIMIT)
            return json.loads(data) if data else None
        except (http.client.HTTPException, ValueError):
            raise RuntimeError("Recovery API returned an invalid response.") from None


def require(condition):
    if not condition:
        raise RuntimeError("Recovery application scenario failed.")


def wait_ready(client):
    for attempt in range(60):
        try:
            require(client.request("GET", "/actuator/health/readiness", port=9081) == {"status": "UP"})
            return
        except (RuntimeError, subprocess.TimeoutExpired):
            if attempt == 59:
                raise RuntimeError("Recovered API did not become ready.") from None
            time.sleep(2)


def complete_attempt(client, token, quiz):
    require(isinstance(quiz, dict) and type(quiz.get("id")) is int and quiz["id"] > 0)
    quiz_id = quiz["id"]
    attempt = client.request("POST", f"{API_ROOT}/quizzes/{quiz_id}/attempts", token=token, status=201)
    require(isinstance(attempt, dict) and type(attempt.get("attemptId")) is int and attempt["attemptId"] > 0)
    attempt_id = attempt["attemptId"]
    questions = attempt.get("questions")
    require(attempt.get("quizId") == quiz_id and attempt.get("completed") is False
            and isinstance(questions, list) and len(questions) > 0
            and len(questions) == quiz.get("totalQuestions"))
    saved = client.request("GET", f"{API_ROOT}/attempts/{attempt_id}", token=token)
    # MySQL timestamps can round to microseconds; compare the owned snapshot.
    require(isinstance(saved, dict) and all(saved.get(key) == attempt.get(key)
            for key in ("attemptId", "quizId", "completed", "questions")))
    completed = client.request("POST", f"{API_ROOT}/attempts/{attempt_id}/complete",
                               body={"answerIds": []}, token=token)
    require(isinstance(completed, dict) and completed.get("attemptId") == attempt_id
            and completed.get("quizId") == quiz_id)
    score = completed.get("score")
    require(type(score) is int and 0 <= score <= 100)
    results = client.request("GET", f"{API_ROOT}/results/me", token=token)
    require(isinstance(results, list) and len(results) == 1 and isinstance(results[0], dict)
            and results[0].get("attemptId") == attempt_id and results[0].get("score") == score
            and results[0].get("quizId") == quiz_id)


def exercise(client):
    quizzes = client.request("GET", f"{API_ROOT}/quizzes?page=0&size=1")
    summary = client.request("GET", f"{API_ROOT}/quizzes/summary")
    require(isinstance(quizzes, list) and isinstance(summary, dict))
    require(all(type(summary.get(key)) is int and summary[key] >= 0
                for key in ("totalQuizzes", "totalSubjects")))
    require(bool(quizzes) == (summary["totalQuizzes"] > 0))
    credentials = {"username": "rec" + secrets.token_hex(6), "password": secrets.token_urlsafe(24)}
    registration = client.request("POST", f"{API_ROOT}/auth/register", status=201,
                                  body={**credentials, "firstName": "Recovery", "lastName": "Probe"})
    require(isinstance(registration, dict) and isinstance(registration.get("accessToken"), str))
    login = client.request("POST", f"{API_ROOT}/auth/login", body=credentials)
    require(isinstance(login, dict) and isinstance(login.get("accessToken"), str))
    token = login["accessToken"]
    profile = client.request("GET", f"{API_ROOT}/users/me", token=token)
    require(isinstance(profile, dict) and profile.get("username") == credentials["username"]
            and profile.get("role") == "student" and profile.get("status") == "active")
    require(client.request("GET", f"{API_ROOT}/results/me", token=token) == [])
    if quizzes:
        complete_attempt(client, token, quizzes[0])
    client.request("POST", f"{API_ROOT}/auth/logout", token=token, status=204)
    return {"verified": True, "catalogue": "verified", "registration_login_profile": "verified",
            "attempt_results": "verified" if quizzes else "skipped_empty_catalogue",
            "redis": "not_exercised"}


def verify_application(execute, docker, database_container, metadata, password):
    if not re.fullmatch(r"quiz-backup-verify-[a-f0-9]{16}", database_container):
        raise ValueError("Expected an isolated recovery database container.")
    if not re.fullmatch(r"(?:ghcr\.io/vitaliilatysh/quizproject@)?sha256:[a-f0-9]{64}", metadata.get("api_image", "")):
        raise ValueError("Expected an immutable Quiz Project API image.")
    if not re.fullmatch(r"\w{1,64}", metadata.get("database", ""), re.ASCII):
        raise ValueError("Invalid recovery database name.")
    name = database_container + "-api"
    api_env = {
        "DB_URL": f'jdbc:mysql://127.0.0.1:3306/{metadata["database"]}'
                  '?characterEncoding=UTF-8&serverTimezone=UTC&allowPublicKeyRetrieval=true&useSSL=false',
        "DB_USERNAME": "root", "DB_PASSWORD": password,
        "JWT_SECRET": base64.b64encode(secrets.token_bytes(32)).decode(),
        "CORS_ALLOWED_ORIGINS": "http://127.0.0.1", "RATE_LIMIT_BACKEND": "memory",
        "REDIS_HEALTH_ENABLED": "false", "READINESS_HEALTH_INDICATORS": "readinessState,db",
        "SWAGGER_UI_ENABLED": "false", "API_DOCS_ENABLED": "false",
        "JAVA_TOOL_OPTIONS": "-XX:MaxRAMPercentage=75.0 -XX:+ExitOnOutOfMemoryError"
    }
    created = False
    started = time.monotonic()
    try:
        args = docker + ["run", "--detach", "--name", name, "--network", "container:" + database_container,
                         "--read-only", "--tmpfs", "/tmp:rw,noexec,nosuid,size=64m", "--user", "10001:10001",
                         "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true",
                         "--memory", "768m", "--pids-limit", "256", "--log-driver", "none"]
        for key in api_env:
            args += ["--env", key]
        execute(args + [metadata["api_image"]], extra=api_env, timeout=180)
        created = True
        client = ApiClient(execute, docker, name)
        wait_ready(client)
        report = exercise(client)
        return {**report, "seconds": round(time.monotonic() - started, 2)}
    finally:
        if created:
            execute(docker + ["rm", "--force", "--volumes", name])
