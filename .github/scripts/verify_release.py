"""Fail closed unless every required workflow passed on the release commit."""
import argparse
import itertools
import json
import os
from pathlib import Path
import re
import stat
import time
import urllib.parse
import urllib.request

from release_candidate import api, commit, require

RELEASE_EVENTS = ("push", "workflow_dispatch")
# Historical release checks keep their original branch name after a rename.
# Limit compatibility to commits already released before this migration.
LEGACY_MASTER_BASE = "eac404a5e2f85a0a29764a0334a70a51f6ff288f"


def release_branches(repo, sha, branch, fetch=api):
    if repo != "vitaliilatysh/quizproject" or branch != "main":
        return (branch,)
    comparison = fetch(repo, f"compare/{sha}...{LEGACY_MASTER_BASE}")
    if comparison["status"] in ("ahead", "identical"):
        return (branch, "master")
    return (branch,)


def verdict(runs, sha, branch, repo):
    branches = (branch,) if isinstance(branch, str) else branch
    matching = [run for run in runs if run["head_sha"] == sha
                and run["head_branch"] in branches and run["event"] in RELEASE_EVENTS
                and (run.get("head_repository") or {}).get("full_name") == repo]
    if not matching:
        return "pending"
    latest = max(matching, key=lambda run: run["id"])
    if latest["status"] != "completed":
        return "pending"
    return "success" if latest["conclusion"] == "success" else "failure"

def fetch_runs(repo, workflow, sha, branch):
    runs = []
    # GITHUB_TOKEN merges need explicitly dispatched checks. Query each allowed
    # event separately so unrelated PR/scheduled runs cannot crowd them out.
    for event in RELEASE_EVENTS:
        query = urllib.parse.urlencode({"head_sha": sha, "branch": branch, "event": event, "per_page": 100})
        url = f"https://api.github.com/repos/{repo}/actions/workflows/{workflow}/runs?{query}"
        request = urllib.request.Request(url, headers={
            "Authorization": f"Bearer {os.environ['GH_TOKEN']}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        })
        with urllib.request.urlopen(request, timeout=30) as response:
            runs.extend(json.load(response)["workflow_runs"])
    return runs

def check_inputs(repo, shas):
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        raise ValueError("Invalid repository.")
    if not shas or any(not re.fullmatch(r"[0-9a-f]{40}", sha) for sha in shas):
        raise ValueError("A full image/manifest source commit SHA is required.")

def pending_checks(repo, shas, branch, workflows, fetch, branch_choices=None):
    pending = []
    for sha, workflow in itertools.product(dict.fromkeys(shas), workflows):
        branches = branch_choices[sha] if branch_choices is not None else (branch,)
        rows = list(itertools.chain.from_iterable(fetch(repo, workflow, sha, name) for name in branches))
        state = verdict(rows, sha, branches, repo)
        label = f"{sha[:12]} / {workflow}"
        if state == "failure":
            raise RuntimeError(f"Production blocked: latest release check failed or was skipped: {label}")
        if state == "pending":
            pending.append(label)
    return pending

def verify(repo, shas, branch, workflows, wait_seconds, fetch=fetch_runs, clock=time.monotonic, sleep=time.sleep):
    check_inputs(repo, shas)
    deadline = clock() + wait_seconds
    branches = {sha: release_branches(repo, sha, branch) for sha in dict.fromkeys(shas)}
    while True:
        pending = pending_checks(repo, shas, branch, workflows, fetch, branches)
        if not pending:
            print("All required release workflows passed for the image and deployment manifests.")
            return
        if clock() >= deadline:
            raise RuntimeError("Production blocked: missing or unfinished checks: " + ", ".join(pending))
        print("Waiting for: " + ", ".join(pending), flush=True)
        sleep(min(10, max(0, deadline - clock())))


def image_release(repo, branch, source_sha, digest, signatures, fetch=api):
    """Read only cosign-verified claims; legacy images retain the strict gate."""
    check_inputs(repo, [source_sha])
    require(re.fullmatch(r"sha256:[a-f0-9]{64}", digest), "Invalid image digest")
    require(isinstance(signatures, list) and signatures, "Missing verified signatures")
    matching = [item for item in signatures
                if item.get("critical", {}).get("image", {}).get("docker-manifest-digest") == digest]
    require(matching, "Verified signature belongs to another image")
    annotations = [item.get("optional") or {} for item in matching]
    linked = [item for item in annotations if any(
        key in item for key in ("release_sha", "source_sha", "source_tree"))]
    if not linked:
        return source_sha
    claims = {(item.get("release_sha"), item.get("source_tree")) for item in linked
              if item.get("source_sha") == source_sha}
    require(len(claims) == 1, "Ambiguous or incorrect image release link")
    release_sha, tree = claims.pop()
    source = commit(repo, source_sha, fetch)
    release = source if release_sha == source_sha else commit(repo, release_sha, fetch)
    require(source["commit"]["tree"]["sha"] == tree == release["commit"]["tree"]["sha"],
            "Image and release code differ")
    comparison = fetch(repo, f"compare/{release_sha}..." + urllib.parse.quote(branch, safe=""))
    require(comparison["status"] in ("ahead", "identical"), "Image release is outside the branch")
    return release_sha


def verified_signatures():
    """The deployment writes this fixed file; CLI arguments cannot choose it."""
    directory = Path(os.environ["RUNNER_TEMP"]).resolve(strict=True)
    require(directory.is_dir(), "Invalid runner temporary directory")
    descriptor = os.open(directory / "verified-signatures.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, encoding="utf-8") as source:
        require(stat.S_ISREG(os.fstat(source.fileno()).st_mode), "Verified signatures must be a regular file")
        return json.load(source)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--sha", required=True, action="append")
    parser.add_argument("--branch", required=True)
    parser.add_argument("--workflow", required=True, action="append")
    parser.add_argument("--wait-seconds", type=int, default=300)
    parser.add_argument("--image-sha")
    parser.add_argument("--image-digest")
    args = parser.parse_args()
    if any((args.image_sha, args.image_digest)):
        if not all((args.image_sha, args.image_digest)):
            parser.error("image-sha and image-digest are required together")
        release = image_release(args.repo, args.branch, args.image_sha,
                                args.image_digest, verified_signatures())
        args.sha.append(release)
    verify(args.repo, args.sha, args.branch, args.workflow, args.wait_seconds)

if __name__ == "__main__":
    main()
