"""Select a fully checked, unchanged squash candidate; otherwise run full CI."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import urllib.parse
import urllib.request

CONTAINER_WORKFLOW = "container.yml"
WORKFLOWS = ("ci.yml", "sonarqube.yml", CONTAINER_WORKFLOW)
MAX_AGE_SECONDS = 6 * 60 * 60
CONTROLS = {
    ".github", "deploy", "Dockerfile", ".dockerignore", ".gitattributes", ".gitmodules",
    "gradle", "gradlew", "gradlew.bat", "build.gradle", "settings.gradle",
    "gradle.properties", "gradle.lockfile",
}
SHA = re.compile(r"[a-f0-9]{40}")
ARCHIVE = re.compile(r"release-image-([a-f0-9]{40})-([a-f0-9]{64})")


class Unavailable(RuntimeError):
    """An ineligible candidate requires the ordinary full pipeline."""


def require(condition, reason):
    if not condition:
        raise Unavailable(reason)


def api(repo, resource, **query):
    url = f"https://api.github.com/repos/{repo}" + (f"/{resource}" if resource else "")
    if query:
        url += "?" + urllib.parse.urlencode(query)
    request = urllib.request.Request(url, headers={
        "Authorization": f"Bearer {os.environ['GH_TOKEN']}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    })
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.load(response)


def context(repo, branch):
    require(re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo), "Invalid repository")
    require(re.fullmatch(r"[A-Za-z0-9_./-]+", branch), "Invalid branch")
    require(all(part not in ("", ".", "..") for part in branch.split("/")), "Invalid branch path")


def inputs(repo, branch, sha):
    context(repo, branch)
    require(isinstance(sha, str) and SHA.fullmatch(sha), "Invalid source SHA")


def commit(repo, sha, fetch):
    require(isinstance(sha, str) and SHA.fullmatch(sha), "Invalid commit SHA")
    record = fetch(repo, f"commits/{sha}")
    require(record["sha"] == sha, "Commit identity mismatch")
    require(SHA.fullmatch(record["commit"]["tree"]["sha"]), "Invalid source tree")
    return record


def controls(repo, tree, fetch):
    record = fetch(repo, f"git/trees/{tree}")
    require(not record.get("truncated", False), "Incomplete policy tree")
    return {item["path"]: (item["mode"], item["type"], item["sha"])
            for item in record["tree"] if item["path"] in CONTROLS}


def latest_run(repo, repository_id, workflow, head, head_branch, fetch, now):
    record = fetch(repo, f"actions/workflows/{workflow}/runs",
                   head_sha=head, event="pull_request", per_page=100)
    rows = [run for run in record["workflow_runs"]
            if run["head_sha"] == head and run["head_branch"] == head_branch
            and run["event"] == "pull_request"
            and run["path"] == f".github/workflows/{workflow}"
            and (run.get("head_repository") or {}).get("full_name") == repo
            and (run.get("repository") or {}).get("full_name") == repo
            and run["repository"]["id"] == run["head_repository"]["id"] == repository_id]
    require(rows, "Missing candidate workflow")
    run = max(rows, key=lambda item: item["id"])
    require(run["status"] == "completed" and run["conclusion"] == "success",
            "Latest candidate workflow did not pass")
    require(run["run_attempt"] == 1, "Candidate workflow was rerun")
    created = datetime.fromisoformat(run["created_at"].replace("Z", "+00:00"))
    require(0 <= (now - created).total_seconds() <= MAX_AGE_SECONDS, "Candidate is stale")
    return run


def artifacts(repo, run, prefix, fetch):
    record = fetch(repo, f"actions/runs/{run['id']}/artifacts", per_page=100)
    require(record["total_count"] <= 100, "Incomplete artifact list")
    rows = [item for item in record["artifacts"] if item["name"].startswith(prefix)]
    require(len(rows) == 1, "Missing or ambiguous candidate artifact")
    artifact = rows[0]
    context = artifact["workflow_run"]
    require(not artifact["expired"] and artifact["id"] > 0, "Candidate artifact expired")
    require(context["id"] == run["id"] and context["head_sha"] == run["head_sha"]
            and context["repository_id"] == run["repository"]["id"]
            and context["head_repository_id"] == run["head_repository"]["id"],
            "Artifact belongs to another source")
    return artifact


def proof_for_pr(repo, number, branch, fetch=api, now=None):
    context(repo, branch)
    require(isinstance(number, int) and number > 0, "Invalid pull request")
    repository_id = fetch(repo, "")["id"]
    pr = fetch(repo, f"pulls/{number}")
    require(pr["base"]["ref"] == branch and pr["base"]["repo"]["full_name"] == repo
            and (pr["head"].get("repo") or {}).get("full_name") == repo,
            "Candidate is from another repository or base branch")
    head = pr["head"]["sha"]
    inputs(repo, branch, head)
    now = now or datetime.now(timezone.utc)
    runs = {name: latest_run(repo, repository_id, name, head, pr["head"]["ref"], fetch, now)
            for name in WORKFLOWS}
    archive = artifacts(repo, runs[CONTAINER_WORKFLOW], "release-image-", fetch)
    identity = ARCHIVE.fullmatch(archive["name"])
    require(identity, "Archive identity is missing")
    source, digest = identity.groups()
    source_commit = commit(repo, source, fetch)
    parents = source_commit["parents"]
    require(len(parents) == 2 and parents[1]["sha"] == head, "Wrong tested merge commit")
    for workflow, prefix in (("ci.yml", "checked-ci-"), ("sonarqube.yml", "checked-sonar-")):
        marker = artifacts(repo, runs[workflow], prefix, fetch)
        require(marker["name"] == prefix + source, "Workflows checked different commits")
    return {
        "pr": number, "head_sha": head, "source_sha": source,
        "base_sha": parents[0]["sha"], "source_tree": source_commit["commit"]["tree"]["sha"],
        "image_digest": "sha256:" + digest, "artifact_id": archive["id"],
        "run_id": runs[CONTAINER_WORKFLOW]["id"],
    }


def select(repo, sha, branch="master", fetch=api, now=None):
    inputs(repo, branch, sha)
    current = fetch(repo, "branches/" + urllib.parse.quote(branch, safe=""))
    require(current["commit"]["sha"] == sha, "Branch advanced")
    target = commit(repo, sha, fetch)
    require(len(target["parents"]) == 1, "Only squash candidates can be reused")
    base = commit(repo, target["parents"][0]["sha"], fetch)
    tree = target["commit"]["tree"]["sha"]
    require(controls(repo, tree, fetch) == controls(repo, base["commit"]["tree"]["sha"], fetch),
            "Build, CI or deployment policy changed")
    associated = fetch(repo, f"commits/{sha}/pulls", per_page=100)
    matching = [pr for pr in associated if pr["merge_commit_sha"] == sha]
    require(len(matching) == 1, "Missing or ambiguous squash pull request")
    number = matching[0]["number"]
    pr = fetch(repo, f"pulls/{number}")
    require(pr["merged"] and pr["merge_commit_sha"] == sha, "Pull request was not merged here")
    proof = proof_for_pr(repo, number, branch, fetch, now)
    require(proof["base_sha"] == base["sha"], "Candidate checked an older base")
    require(proof["source_tree"] == tree, "Squash changed the tested code")
    return {"reused": "true", **proof}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--branch", default="master")
    parser.add_argument("--sha", default=os.environ.get("GITHUB_SHA", ""))
    parser.add_argument("--inspect-pr", type=int)
    parser.add_argument("--require-run", type=int)
    parser.add_argument("--require-artifact", type=int)
    parser.add_argument("--require-source")
    parser.add_argument("--require-digest")
    args = parser.parse_args()
    if args.inspect_pr is not None:
        proof = proof_for_pr(args.repo, args.inspect_pr, args.branch)
        base = commit(args.repo, proof["base_sha"], api)
        policy_same = controls(args.repo, proof["source_tree"], api) == controls(
            args.repo, base["commit"]["tree"]["sha"], api)
        current = api(args.repo, "branches/" + urllib.parse.quote(args.branch, safe=""))
        print(json.dumps({"candidate_complete": True, "policy_unchanged": policy_same,
                          "current_base": current["commit"]["sha"] == proof["base_sha"], **proof}))
        return
    try:
        result = select(args.repo, args.sha, args.branch)
    except (Unavailable, KeyError, TypeError, ValueError, OSError) as error:
        print("Using full CI: " + (str(error) if isinstance(error, Unavailable) else "candidate metadata unavailable"))
        result = {"reused": "false"}
    expected = (args.require_run, args.require_artifact, args.require_source, args.require_digest)
    if any(value is not None for value in expected):
        require(result.get("reused") == "true" and expected == (
            result.get("run_id"), result.get("artifact_id"), result.get("source_sha"),
            result.get("image_digest")), "Candidate changed before publication")
    if os.environ.get("GITHUB_OUTPUT"):
        with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
            for key, value in result.items():
                output.write(f"{key}={value}\n")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
