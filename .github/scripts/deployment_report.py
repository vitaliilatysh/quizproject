"""Report deployment timing without taking part in production eligibility or rollout."""
import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re

from release_candidate import api, inputs
from verify_release import verified_signatures

PHASES = {
    "image": "Resolve the published image to a digest",
    "signature": "Verify the image signature before deploying it",
    "checks": "Require successful checks before production",
    "compatibility": "Verify compatibility with the running frontend",
    "baseline": "Record the release to fall back to",
    "rollout": "Deploy the verified image over SSH",
    "health": "Check production through the public origin",
    "rollback": "Roll back to the previous image when the rollout broke production",
}


def revision(value):
    return value if re.fullmatch(r"[a-f0-9]{40}", value or "") else None


def instant(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("A UTC offset is required for deployment timestamps")
    return parsed


def elapsed(start, end):
    if not start or not end:
        return None
    result = (instant(end) - instant(start)).total_seconds()
    if result < 0:
        raise ValueError("Deployment timestamps are out of order")
    return round(result, 3)


def image_revision(signatures, image, source):
    matching = [item.get("optional") or {} for item in signatures
                if item.get("critical", {}).get("image", {}).get("docker-manifest-digest")
                == image.split("@", 1)[1]]
    claims = {item.get("release_sha") for item in matching if "release_sha" in item}
    if claims:
        return revision(next(iter(claims))) if len(claims) == 1 else None
    return source if matching else None


def capture_context():
    """Export only allowlisted rollout metadata, never connection credentials."""
    environment = os.environ["DEPLOY_ENV"]
    if environment not in ("production", "staging"):
        raise ValueError("Unknown deployment environment")
    image = os.environ.get("DIGEST_REF", "")
    expected = re.escape("ghcr.io/" + os.environ["GITHUB_REPOSITORY"])
    image = image if re.fullmatch(expected + r"@sha256:[a-f0-9]{64}", image) else None
    source = revision(os.environ.get("DEPLOY_IMAGE_SHA"))
    released = None
    if image and (Path(os.environ["RUNNER_TEMP"]) / "verified-signatures.json").exists():
        released = image_revision(verified_signatures(), image, source)
    record = {"environment": environment, "image": image, "image_source_sha": source,
              "image_release_sha": released, "run_id": int(os.environ["GITHUB_RUN_ID"]),
              "run_attempt": int(os.environ["GITHUB_RUN_ATTEMPT"]),
              "superseded_by": revision(os.environ.get("SUPERSEDED_BY")),
              "rolled_back_to": os.environ.get("ROLLED_BACK_TO") or None,
              "baseline": os.environ.get("BASELINE") or None,
              "public_health": os.environ.get("ROLLOUT_HEALTH") or None,
              "rollback_health": os.environ.get("ROLLBACK_HEALTH") or None}
    with open(os.environ["GITHUB_OUTPUT"], "a") as target:
        target.write("context=" + json.dumps(record, separators=(",", ":")) + "\n")


def jobs_for_attempt(repo, run_id, attempt, fetch):
    resource = f"actions/runs/{run_id}/attempts/{attempt}/jobs"
    jobs = []
    for page in range(1, 11):
        response = fetch(repo, resource, per_page=100, page=page)
        jobs.extend(response["jobs"])
        if len(jobs) >= response["total_count"]:
            return jobs
        if not response["jobs"]:
            break
    raise ValueError("Incomplete deployment job list")


def merged_pull(repo, sha, fetch):
    if sha is None:
        return None
    matches = []
    for page in range(1, 11):
        rows = fetch(repo, f"commits/{sha}/pulls", per_page=100, page=page)
        matches.extend(row for row in rows if row.get("merge_commit_sha") == sha and row.get("merged_at")
                       and row.get("base", {}).get("ref") == "main"
                       and row.get("base", {}).get("repo", {}).get("full_name") == repo)
        if len(rows) < 100:
            return {"number": matches[0]["number"], "merged_at": matches[0]["merged_at"]} if len(matches) == 1 else None
    raise ValueError("Incomplete merged PR list")


def phases_of(job):
    result = {}
    for phase, name in PHASES.items():
        rows = [step for step in job.get("steps", []) if step["name"] == name]
        if len(rows) > 1:
            raise ValueError("Ambiguous deployment phase")
        step = rows[0] if rows else {}
        result[phase] = {"conclusion": step.get("conclusion", "not_run"),
                         "started_at": step.get("started_at"), "completed_at": step.get("completed_at"),
                         "seconds": elapsed(step.get("started_at"), step.get("completed_at"))}
    return result


def outcome(context, conclusion, phases):
    if context.get("rolled_back_to"):
        return "rolled_back" if context.get("rollback_health") == "healthy" else "rollback_unhealthy"
    if phases["rollback"]["conclusion"] == "failure":
        return "rollback_failed"
    if (context.get("superseded_by") or conclusion == "skipped"
            or (conclusion == "success" and phases["rollout"]["conclusion"] in ("skipped", "not_run"))):
        return "skipped"
    if phases["rollout"]["conclusion"] == "success":
        return "deployed" if conclusion == "success" else "failed_after_rollout"
    return "failed"


def build_report(repo, requested, run_id, attempt, context, fetch=api):
    inputs(repo, "main", requested)
    if any(part in (".", "..") for part in repo.split("/")) or run_id < 1 or attempt < 1:
        raise ValueError("Invalid deployment report identity")
    run = fetch(repo, f"actions/runs/{run_id}/attempts/{attempt}")
    if not (run["id"] == run_id and run["run_attempt"] == attempt
            and run.get("path") == ".github/workflows/deploy-digitalocean.yml"
            and run.get("event") in ("workflow_run", "workflow_dispatch")
            and (run.get("head_repository") or {}).get("full_name") == repo):
        raise ValueError("Untrusted deployment workflow")
    # Rerunning only the report must not copy deployment metadata from an older attempt.
    if (context.get("run_id"), context.get("run_attempt")) != (run_id, attempt):
        context = {}
    candidates = [job for job in jobs_for_attempt(repo, run_id, attempt, fetch)
                  if job["name"] == "Deploy to DigitalOcean"]
    if len(candidates) > 1:
        raise ValueError("Ambiguous deployment job")
    job = candidates[0] if candidates else {"conclusion": "skipped"}
    phases = phases_of(job)
    state = outcome(context, job["conclusion"], phases)
    released = revision(context.get("image_release_sha"))
    pull = merged_pull(repo, released, fetch)
    merged_at = pull["merged_at"] if pull else None
    deployed_at = phases["rollout"]["completed_at"] if phases["rollout"]["conclusion"] == "success" else None
    return {"schema_version": 1, "repository": repo, "run_id": run_id, "run_attempt": attempt,
            "workflow_url": f"https://github.com/{repo}/actions/runs/{run_id}/attempts/{attempt}",
            "trigger_event": run["event"],
            "environment": context.get("environment"), "outcome": state,
            "requested_sha": requested, "image_release_sha": released, "pull_request": pull,
            "image_matches_requested_revision": released == requested if released else None,
            "image": context.get("image"), "image_source_sha": context.get("image_source_sha"),
            "run_created_at": run["created_at"], "attempt_started_at": run["run_started_at"],
            "deployed_at": deployed_at, "job_conclusion": job["conclusion"],
            "merge_to_prod_seconds": elapsed(merged_at, deployed_at) if state == "deployed" else None,
            "merge_to_attempt_seconds": elapsed(merged_at, run["run_started_at"]),
            "attempt_to_rollout_seconds": elapsed(run["run_started_at"], deployed_at),
            "baseline": context.get("baseline"), "public_health": context.get("public_health"),
            "rolled_back_to": context.get("rolled_back_to"), "rollback_health": context.get("rollback_health"),
            "phases": phases}


def duration(seconds):
    if seconds is None:
        return "unavailable"
    value = int(seconds + 0.5)
    hours, rest = divmod(value, 3600)
    minutes, seconds = divmod(rest, 60)
    return f"{hours}h {minutes:02}m {seconds:02}s" if hours else f"{minutes}m {seconds:02}s"


def markdown(report):
    rows = ["### Deployment timing", f"Outcome: **{report['outcome']}**",
            f"Environment: {report['environment'] or 'unavailable'}; attempt: {report['run_attempt']}", "",
            "| Measurement | Duration |", "|---|---:|",
            f"| Merge → production | {duration(report['merge_to_prod_seconds'])} |",
            f"| Merge → this attempt | {duration(report['merge_to_attempt_seconds'])} |",
            f"| This attempt → rollout | {duration(report['attempt_to_rollout_seconds'])} |"]
    rows.extend(f"| {name} | {duration(phase['seconds'])} ({phase['conclusion']}) |"
                for name, phase in report["phases"].items())
    rows.extend(["", "Timestamps come from GitHub Actions steps (second precision).",
                 "A missing merged PR or verified image revision leaves merge timing unavailable.", ""])
    return "\n".join(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("context", "report"))
    args = parser.parse_args()
    if args.mode == "context":
        capture_context()
        return
    report = build_report(os.environ["GITHUB_REPOSITORY"], os.environ["DEPLOY_SHA"],
                          int(os.environ["GITHUB_RUN_ID"]), int(os.environ["GITHUB_RUN_ATTEMPT"]),
                          json.loads(os.environ.get("DEPLOY_CONTEXT") or "{}"))
    Path("deployment-metrics.json").write_text(json.dumps(report, indent=2) + "\n")
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as target:
        target.write(markdown(report))


if __name__ == "__main__":
    main()
