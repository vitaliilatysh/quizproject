#!/usr/bin/env python3
"""Check public HTTPS and the latest verified, off-host database backup."""
import argparse
import datetime
import ipaddress
import json
import os
import re
import subprocess
import sys
import urllib.request


class CheckFailed(RuntimeError):
    """Fixed operational messages that contain no response bodies or credentials."""


def public_host(value):
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        if not re.fullmatch(r"(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}", value):
            raise ValueError("Invalid public hostname.") from None
        return value
    if address.version != 4 or not address.is_global or str(address) != value:
        raise ValueError("Expected a canonical public IPv4 address.")
    return value


def fetch(url, token=None):
    headers = {"Accept": "application/vnd.github+json"} if token else {}
    if token:
        headers["Authorization"] = "Bearer " + token
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=10) as response:
        if response.status != 200 or response.geturl() != url:
            raise CheckFailed("Unexpected HTTP status or redirect.")
        data = response.read(1048577)
    if len(data) > 1048576:
        raise ValueError("Unexpected response size.")
    return data


def certificate(origin):
    # curl retains the runner's proxy and CA configuration. Its verified TLS
    # exchange supplies the leaf certificate; openssl only checks remaining life.
    result = subprocess.run(["curl", "--fail", "--silent", "--show-error", "--max-time", "10",
                             "--output", os.devnull, "--write-out", "%{certs}", origin + "/healthz"],
                            capture_output=True, timeout=15)
    match = re.search(b"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", result.stdout, re.S)
    if result.returncode or not match:
        raise CheckFailed("Trusted HTTPS certificate inspection failed.")
    check = subprocess.run(["openssl", "x509", "-noout", "-checkend", "86400"],
                           input=match[0], capture_output=True, timeout=10)
    if check.returncode:
        raise CheckFailed("HTTPS certificate expires within 24 hours.")


def check_backup(repo, token, now):
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo) or not token:
        raise ValueError("GitHub repository and token are required.")
    base = "https://api.github.com/repos/" + repo
    runs = json.loads(fetch(base + "/actions/workflows/database-backup.yml/runs"
                           "?branch=master&status=completed&per_page=10", token))["workflow_runs"]
    matches = [r for r in runs if r["head_branch"] == "master"
               and r["event"] in ("push", "schedule", "workflow_dispatch")
               and (r.get("head_repository") or {}).get("full_name") == repo]
    if not matches:
        raise CheckFailed("No completed production backup exists.")
    latest = max(matches, key=lambda run: run["id"])
    started = datetime.datetime.fromisoformat(latest["run_started_at"].replace("Z", "+00:00"))
    if latest["conclusion"] != "success" or not 0 <= (now - started).total_seconds() <= 36 * 3600:
        raise CheckFailed("Latest backup failed or is older than 36 hours.")
    artifacts = json.loads(fetch(base + f'/actions/runs/{latest["id"]}/artifacts?per_page=100', token))["artifacts"]
    expected = f'production-db-{latest["id"]}-{latest["run_attempt"]}'
    if not any(a["name"] == expected and not a["expired"] and a["size_in_bytes"] > 0 for a in artifacts):
        raise CheckFailed("Latest verified off-host backup artifact is missing.")
    return latest["id"]


def inspect(host, repo, token, now=None):
    origin = "https://" + public_host(host)
    if fetch(origin + "/healthz").strip() != b"ok":
        raise CheckFailed("Frontend health check failed.")
    quizzes = json.loads(fetch(origin + "/api/v1/quizzes?page=0&size=1"))
    summary = json.loads(fetch(origin + "/api/v1/quizzes/summary"))
    if not isinstance(quizzes, list) or not isinstance(summary, dict):
        raise CheckFailed("Public API response is invalid.")
    if any(type(summary.get(key)) is not int or summary[key] < 0
           for key in ("totalQuizzes", "totalSubjects")):
        raise CheckFailed("Catalogue totals are invalid.")
    certificate(origin)
    backup = check_backup(repo, token, now or datetime.datetime.now(datetime.timezone.utc))
    return {"https": "healthy", "api": "healthy", "verified_backup_run": backup}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True)
    parser.add_argument("--repo", required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(inspect(args.host, args.repo, os.environ.get("GH_TOKEN", ""))))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError,
            subprocess.SubprocessError) as error:
        # Report our operational messages, never HTTP bodies, headers or tokens.
        message = str(error) if type(error) is CheckFailed else "Production monitoring failed."
        print(message, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
