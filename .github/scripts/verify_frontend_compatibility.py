"""Require browser evidence for the candidate API and the currently deployed frontend."""
import argparse
import json
import os
import re
import time
import urllib.parse
import urllib.request

from verify_release import check_inputs

WORKFLOW = "api-pair.yml"
WORKFLOWS = ("container.yml", WORKFLOW)
HARNESS_SHA = "fb99b8fc9cd929a79f105c1a129b6d8476c2874b"
BACKEND = "ghcr.io/vitaliilatysh/quizproject"
FRONTEND = BACKEND + "-web"


class GitHub:
    def __init__(self, repo):
        self.repo = repo

    def request(self, path, data=None):
        request = urllib.request.Request(
            f"https://api.github.com/repos/{self.repo}/{path}",
            data=None if data is None else json.dumps(data).encode(),
            headers={"Authorization": f"Bearer {os.environ['GH_TOKEN']}",
                     "Accept": "application/vnd.github+json", "Content-Type": "application/json",
                     "X-GitHub-Api-Version": "2022-11-28"})
        with urllib.request.urlopen(request, timeout=30) as response:
            return None if response.status == 204 else json.load(response)

    def runs(self, sha):
        runs = {}
        for workflow in WORKFLOWS:
            for event in ("push", "workflow_dispatch"):
                query = urllib.parse.urlencode({"head_sha": sha, "branch": "main", "event": event,
                                                "per_page": 100})
                for run in self.request(f"actions/workflows/{workflow}/runs?{query}")["workflow_runs"]:
                    runs[run["id"]] = run
        return list(runs.values())

    def artifacts(self, run):
        return self.request(f"actions/runs/{run['id']}/artifacts?per_page=100")["artifacts"]

    def dispatch(self, workflow_sha, backend_image, frontend_image):
        # A moving main must not dispatch unreviewed workflow code for an older rollout.
        if self.request("commits/main")["sha"] != workflow_sha:
            raise RuntimeError("main moved; use the deployment of its new head.")
        self.request(f"actions/workflows/{WORKFLOW}/dispatches", {
            "ref": "main", "inputs": {"backend_image": backend_image, "frontend_image": frontend_image}})


def record_name(backend_image, frontend_image, attempt):
    return (f"image-pair-{backend_image.rsplit(':', 1)[1]}-"
            f"{frontend_image.rsplit(':', 1)[1]}-{HARNESS_SHA}-{attempt}")


def trusted(run, repo, sha):
    return (run.get("head_sha") == sha
            and run.get("path") in {".github/workflows/" + name for name in WORKFLOWS}
            and run.get("head_branch") == "main"
            and run.get("event") in ("push", "workflow_dispatch")
            and (run.get("head_repository") or {}).get("full_name") == repo)


def status(api, repo, workflow_sha, backend_image, frontend_image):
    runs = sorted((run for run in api.runs(workflow_sha) if trusted(run, repo, workflow_sha)),
                  key=lambda run: run["id"], reverse=True)[:20]
    matches = []
    pending_ids = []
    for run in runs:
        expected = record_name(backend_image, frontend_image, run["run_attempt"])
        names = [item.get("name", "") for item in api.artifacts(run)
                 if item.get("expired") is False and item.get("size_in_bytes", 0) > 0]
        matched = expected in names
        known_pair = any(re.fullmatch(r"image-pair-[0-9a-f]{64}-[0-9a-f]{64}-[0-9a-f]{40}-"
                                     + str(run["run_attempt"]), name) for name in names)
        if run["status"] != "completed" and (matched or not known_pair):
            pending_ids.append(run["id"])
        if matched:
            matches.append(run)
    latest = max(matches, key=lambda run: run["id"], default=None)
    if latest is not None:
        # A newer run may still be resolving its API digest. Wait rather than
        # approving an old success or rejecting an explicit retry too early.
        if any(run_id > latest["id"] for run_id in pending_ids) or latest["status"] != "completed":
            return "pending"
        return "success" if latest["conclusion"] == "success" else "failure"
    return "pending" if pending_ids else "missing"


def verify(repo, workflow_sha, backend_image, frontend_image, wait_seconds, api=None,
           clock=time.monotonic, sleep=time.sleep):
    check_inputs(repo, [workflow_sha])
    if any(part in (".", "..") for part in repo.split("/")):
        raise ValueError("Invalid repository path.")
    if not re.fullmatch(re.escape(BACKEND) + r"@sha256:[0-9a-f]{64}", backend_image):
        raise ValueError("An immutable quizproject backend image is required.")
    if not re.fullmatch(re.escape(FRONTEND) + r"@sha256:[0-9a-f]{64}", frontend_image):
        raise ValueError("An immutable quizproject frontend image is required.")
    if not 0 <= wait_seconds <= 1500:
        raise ValueError("Compatibility wait must be between 0 and 1500 seconds.")
    api = api or GitHub(repo)
    deadline = clock() + wait_seconds
    dispatched = False
    while True:
        state = status(api, repo, workflow_sha, backend_image, frontend_image)
        if state == "success":
            print(f"Verified {backend_image} against deployed {frontend_image}.")
            return
        if state == "failure":
            raise RuntimeError("Production blocked: the latest browser check for this image pair failed.")
        if clock() >= deadline:
            raise RuntimeError("Production blocked: no successful browser check for this image pair.")
        if state == "missing" and not dispatched:
            api.dispatch(workflow_sha, backend_image, frontend_image)
            dispatched = True
            print("Dispatched browser checks against the running frontend image.", flush=True)
        print("Waiting for image-pair compatibility checks.", flush=True)
        sleep(min(10, max(0, deadline - clock())))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--workflow-sha", required=True)
    parser.add_argument("--backend-image", required=True)
    parser.add_argument("--frontend-image", required=True)
    parser.add_argument("--wait-seconds", type=int, default=900)
    args = parser.parse_args()
    verify(args.repo, args.workflow_sha, args.backend_image, args.frontend_image, args.wait_seconds)


if __name__ == "__main__":
    main()
