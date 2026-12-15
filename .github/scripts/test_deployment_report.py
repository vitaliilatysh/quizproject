"""Deployment metrics must preserve attempts, image identity and failed/skipped outcomes."""
import copy
import json
import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest import mock

import deployment_report as report

ROOT = Path(__file__).resolve().parents[2]
REPO = "owner/repo"
SHA, SOURCE, OLD = (letter * 40 for letter in "abc")
IMAGE = "ghcr.io/owner/repo@sha256:" + "d" * 64
START = "2026-12-13T00:05:00Z"
ROLLOUT = "2026-12-13T00:06:40Z"


def step(phase, **changes):
    return {"name": report.PHASES[phase], "conclusion": "success", "started_at": START,
            "completed_at": ROLLOUT, **changes}


class Fixture:
    def __init__(self):
        self.run = {"id": 123, "run_attempt": 1, "path": ".github/workflows/deploy-digitalocean.yml",
                    "event": "workflow_run", "head_repository": {"full_name": REPO},
                    "created_at": "2026-12-13T00:04:00Z", "run_started_at": START}
        self.job = {"name": "Deploy to DigitalOcean", "conclusion": "success",
                    "steps": [step("rollout"), step("health", started_at=ROLLOUT,
                                                   completed_at="2026-12-13T00:06:42Z")]}
        self.pull = {"number": 7, "merge_commit_sha": SHA, "merged_at": "2026-12-13T00:00:00Z",
                     "base": {"ref": "main", "repo": {"full_name": REPO}}}
        self.context = {"run_id": 123, "run_attempt": 1, "environment": "production",
                        "image": IMAGE, "image_source_sha": SOURCE, "image_release_sha": SHA,
                        "baseline": "healthy", "public_health": "healthy"}
        self.calls = []

    def fetch(self, repo, resource, **query):
        self.calls.append((repo, resource, query))
        if resource.endswith("/jobs"):
            return {"total_count": 1, "jobs": [copy.deepcopy(self.job)]}
        if resource.endswith("/pulls"):
            return [copy.deepcopy(self.pull)]
        return copy.deepcopy(self.run)

    def build(self):
        return report.build_report(REPO, SHA, 123, self.run["run_attempt"], self.context, self.fetch)


def signature(released=SHA):
    return {"critical": {"image": {"docker-manifest-digest": IMAGE.split("@")[1]}},
            "optional": {"release_sha": released, "source_sha": SOURCE, "unused": "private-data"}}


class DeploymentReportTest(unittest.TestCase):
    def test_signed_candidate_source_is_not_mistaken_for_the_merge_revision(self):
        f = Fixture()
        data = f.build()
        self.assertEqual(data["merge_to_prod_seconds"], 400)
        self.assertEqual(data["merge_to_attempt_seconds"], 300)
        self.assertEqual(data["attempt_to_rollout_seconds"], 100)
        self.assertEqual(data["image_source_sha"], SOURCE)
        self.assertEqual(data["image_release_sha"], SHA)
        self.assertTrue(data["image_matches_requested_revision"])
        self.assertEqual(data["phases"]["rollout"]["seconds"], 100)
        self.assertEqual(data["phases"]["rollback"]["conclusion"], "not_run")
        self.assertEqual(data["deployed_at"], ROLLOUT)
        self.assertEqual(data["outcome"], "deployed")

    def test_retries_keep_the_long_merge_wait_separate_from_the_current_attempt(self):
        f = Fixture()
        f.run.update(run_attempt=2, run_started_at="2026-12-14T00:05:00Z")
        f.context["run_attempt"] = 2
        f.job["steps"] = [step("rollout", started_at="2026-12-14T00:05:00Z",
                               completed_at="2026-12-14T00:06:00Z")]
        data = f.build()
        self.assertEqual(data["merge_to_prod_seconds"], 86760)
        self.assertEqual(data["merge_to_attempt_seconds"], 86700)
        self.assertEqual(data["attempt_to_rollout_seconds"], 60)
        self.assertTrue(all("/attempts/2" in path for _, path, _ in f.calls if path.startswith("actions/")))

    def test_report_only_rerun_cannot_reuse_context_from_a_previous_attempt(self):
        f = Fixture()
        f.run["run_attempt"] = 2
        data = f.build()
        self.assertIsNone(data["environment"])
        self.assertIsNone(data["image_release_sha"])
        self.assertIsNone(data["merge_to_prod_seconds"])
        self.assertFalse(any(path.endswith("/pulls") for _, path, _ in f.calls))

    def test_manual_old_image_is_timed_against_its_own_merge(self):
        f = Fixture()
        f.run["event"] = "workflow_dispatch"
        f.context["image_release_sha"] = OLD
        f.pull.update(merge_commit_sha=OLD, merged_at="2026-12-12T00:00:00Z")
        data = f.build()
        self.assertEqual(data["image_release_sha"], OLD)
        self.assertEqual(data["requested_sha"], SHA)
        self.assertFalse(data["image_matches_requested_revision"])
        self.assertEqual(data["merge_to_prod_seconds"], 86800)

    def test_missing_verified_image_or_matching_pr_never_invents_a_lead_time(self):
        for changes in ({"image_release_sha": None}, {"image_release_sha": "main"}):
            f = Fixture()
            f.context.update(changes)
            self.assertIsNone(f.build()["merge_to_prod_seconds"])
        for changes in ({"merge_commit_sha": OLD}, {"merged_at": None},
                        {"base": {"ref": "feature", "repo": {"full_name": REPO}}},
                        {"base": {"ref": "main", "repo": {"full_name": "fork/repo"}}}):
            f = Fixture()
            f.pull.update(changes)
            self.assertIsNone(f.build()["merge_to_prod_seconds"])

    def test_outcomes_do_not_turn_a_skip_failure_or_rollback_into_a_fast_deployment(self):
        for context, conclusion, rollout, rollback, expected in (
                ({"superseded_by": OLD}, "success", "skipped", "skipped", "skipped"),
                ({}, "skipped", "skipped", "skipped", "skipped"),
                ({}, "success", "skipped", "skipped", "skipped"),
                ({}, "success", "not_run", "skipped", "skipped"),
                ({}, "failure", "failure", "skipped", "failed"),
                ({}, "failure", "success", "skipped", "failed_after_rollout"),
                ({}, "failure", "success", "failure", "rollback_failed"),
                ({"rolled_back_to": IMAGE, "rollback_health": "healthy"}, "failure", "success", "failure", "rolled_back"),
                ({"rolled_back_to": IMAGE, "rollback_health": "unhealthy"}, "failure", "success", "failure", "rollback_unhealthy")):
            with self.subTest(expected=expected):
                f = Fixture()
                f.context.update(context)
                f.job.update(conclusion=conclusion, steps=[step("rollout", conclusion=rollout),
                                                         step("rollback", conclusion=rollback)])
                data = f.build()
                self.assertEqual(data["outcome"], expected)
                self.assertIsNone(data["merge_to_prod_seconds"])

    def test_unknown_public_health_stays_unknown(self):
        f = Fixture()
        f.context.pop("public_health")
        data = f.build()
        self.assertIsNone(data["public_health"])
        self.assertEqual(data["outcome"], "deployed")

    def test_untrusted_workflow_metadata_is_rejected(self):
        for changes in ({"id": 124}, {"run_attempt": 2}, {"path": ".github/workflows/other.yml"},
                        {"event": "pull_request"}, {"head_repository": None},
                        {"head_repository": {"full_name": "fork/repo"}}):
            f = Fixture()
            f.run.update(changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                report.build_report(REPO, SHA, 123, 1, f.context, f.fetch)
            self.assertEqual(len(f.calls), 1)

    def test_invalid_identity_is_rejected_before_api_access(self):
        for repo, run, attempt in (("../repo", 123, 1), (REPO, 0, 1), (REPO, 123, 0)):
            fetch = mock.Mock()
            with self.subTest(repo=repo, run=run, attempt=attempt), self.assertRaises(ValueError):
                report.build_report(repo, SHA, run, attempt, {}, fetch)
            fetch.assert_not_called()

    def test_job_and_pr_pagination_and_incomplete_responses(self):
        f = Fixture()
        fetch = mock.Mock(side_effect=[{"total_count": 101, "jobs": [{"name": "other"}] * 100},
                                      {"total_count": 101, "jobs": [f.job]}])
        self.assertEqual(len(report.jobs_for_attempt(REPO, 123, 2, fetch)), 101)
        self.assertEqual(fetch.call_args.kwargs["page"], 2)
        for payload in ({"total_count": 1, "jobs": []}, {"total_count": 11, "jobs": [{}]}):
            with self.assertRaises(ValueError):
                report.jobs_for_attempt(REPO, 123, 1, mock.Mock(return_value=payload))
        fetch = mock.Mock(side_effect=[[{}] * 100, [f.pull]])
        self.assertEqual(report.merged_pull(REPO, SHA, fetch)["number"], 7)
        self.assertEqual(fetch.call_args.kwargs["page"], 2)
        with self.assertRaises(ValueError):
            report.merged_pull(REPO, SHA, mock.Mock(return_value=[{}] * 100))
        self.assertIsNone(report.merged_pull(REPO, SHA, mock.Mock(return_value=[f.pull, f.pull])))

    def test_missing_job_and_ambiguous_steps_and_jobs(self):
        f = Fixture()
        fetch = mock.Mock(side_effect=[f.run, {"total_count": 0, "jobs": []}, [f.pull]])
        data = report.build_report(REPO, SHA, 123, 1, f.context, fetch)
        self.assertEqual(data["outcome"], "skipped")
        self.assertIsNone(data["deployed_at"])
        duplicate_steps = {"steps": [step("rollout"), step("rollout")]}
        with self.assertRaises(ValueError):
            report.phases_of(duplicate_steps)
        fetch = mock.Mock(side_effect=[f.run, {"total_count": 2, "jobs": [f.job, f.job]}])
        with self.assertRaises(ValueError):
            report.build_report(REPO, SHA, 123, 1, f.context, fetch)

    def test_timestamps_keep_offsets_and_never_hide_negative_durations(self):
        self.assertEqual(report.elapsed("2026-12-13T02:05:00+02:00", ROLLOUT), 100)
        self.assertIsNone(report.elapsed(None, ROLLOUT))
        self.assertIsNone(report.elapsed(START, None))
        with self.assertRaises(ValueError):
            report.elapsed(ROLLOUT, START)
        with self.assertRaises(ValueError):
            report.instant("2026-12-13T00:05:00")
        self.assertEqual(report.duration(121011), "33h 36m 51s")
        self.assertEqual(report.duration(170.635), "2m 51s")
        self.assertEqual(report.duration(None), "unavailable")

    def test_image_claims_are_bound_to_the_verified_digest(self):
        self.assertEqual(report.image_revision([signature()], IMAGE, SOURCE), SHA)
        legacy = signature()
        legacy["optional"] = {}
        self.assertEqual(report.image_revision([legacy], IMAGE, SOURCE), SOURCE)
        self.assertIsNone(report.image_revision([], IMAGE, SOURCE))
        self.assertIsNone(report.image_revision([signature(), signature(OLD)], IMAGE, SOURCE))
        self.assertIsNone(report.image_revision([signature("main")], IMAGE, SOURCE))
        foreign = signature()
        foreign["critical"]["image"]["docker-manifest-digest"] = "sha256:" + "e" * 64
        self.assertIsNone(report.image_revision([foreign], IMAGE, SOURCE))

    def test_context_is_an_allowlist_and_does_not_export_secrets(self):
        with tempfile.TemporaryDirectory() as directory:
            env = {"DEPLOY_ENV": "production", "GITHUB_REPOSITORY": REPO, "GITHUB_RUN_ID": "123",
                   "GITHUB_RUN_ATTEMPT": "1", "GITHUB_OUTPUT": directory + "/output",
                   "RUNNER_TEMP": directory, "DIGEST_REF": IMAGE, "DEPLOY_IMAGE_SHA": SOURCE,
                   "DO_SSH_KEY": "private-data", "GH_TOKEN": "private-data", "DO_HOST": "private-data",
                   "SUPERSEDED_BY": "", "BASELINE": "healthy", "ROLLOUT_HEALTH": "healthy"}
            Path(directory, "verified-signatures.json").write_text(json.dumps([signature()]))
            with mock.patch.dict(os.environ, env):
                report.capture_context()
            raw = Path(directory, "output").read_text()
            data = json.loads(raw.removeprefix("context="))
            self.assertEqual(data["image_release_sha"], SHA)
            self.assertEqual(data["image_source_sha"], SOURCE)
            self.assertNotIn("private-data", raw)
            Path(directory, "verified-signatures.json").unlink()
            with mock.patch.dict(os.environ, env), mock.patch("sys.argv", ["deployment_report.py", "context"]):
                report.main()
            with mock.patch.dict(os.environ, {**env, "DIGEST_REF": "untrusted:latest"}):
                report.capture_context()
            data = json.loads(Path(directory, "output").read_text().splitlines()[-1].removeprefix("context="))
            self.assertIsNone(data["image"])
            self.assertIsNone(data["image_release_sha"])
            with mock.patch.dict(os.environ, {**env, "DEPLOY_ENV": "unexpected"}), self.assertRaises(ValueError):
                report.capture_context()

    def test_cli_writes_json_and_a_human_summary(self):
        f = Fixture()
        with tempfile.TemporaryDirectory() as directory:
            old_cwd = os.getcwd()
            os.chdir(directory)
            self.addCleanup(os.chdir, old_cwd)
            env = {"GITHUB_REPOSITORY": REPO, "DEPLOY_SHA": SHA, "GITHUB_RUN_ID": "123",
                   "GITHUB_RUN_ATTEMPT": "1", "DEPLOY_CONTEXT": json.dumps(f.context),
                   "GITHUB_STEP_SUMMARY": directory + "/summary"}
            with mock.patch.dict(os.environ, env), mock.patch("release_candidate.api", side_effect=f.fetch), \
                    mock.patch("sys.argv", ["deployment_report.py", "report"]):
                runpy.run_path(str(Path(report.__file__)), run_name="__main__")
            self.assertEqual(json.loads(Path("deployment-metrics.json").read_text())["outcome"], "deployed")
            summary = Path(directory, "summary").read_text()
            self.assertIn("Merge → production | 6m 40s", summary)
            self.assertIn("second precision", summary)
            self.assertNotIn("private-data", summary)
            with mock.patch.dict(os.environ, {"DEPLOY_ENV": "invalid"}), \
                    mock.patch("sys.argv", ["deployment_report.py", "context"]), self.assertRaises(ValueError):
                runpy.run_path(str(Path(report.__file__)), run_name="__main__")

    def test_reporting_is_outside_production_credentials_and_cannot_weaken_gates(self):
        workflow = (ROOT / ".github/workflows/deploy-digitalocean.yml").read_text()
        timing = workflow.split("\n  timing:\n", 1)[1]
        self.assertIn("needs: [eligibility, deploy]", timing)
        self.assertIn("always() && needs.eligibility.result == 'success'", timing)
        self.assertIn("github.event_name == 'workflow_dispatch'", timing)
        self.assertIn("github.event.workflow_run.head_repository.fork == false", timing)
        self.assertIn("github.event.workflow_run.head_repository.full_name == github.repository", timing)
        self.assertIn("github.event.workflow_run.head_branch == 'main'", timing)
        self.assertIn("github.event.workflow_run.event == 'push'", timing)
        self.assertIn("github.event.workflow_run.event == 'workflow_dispatch'", timing)
        self.assertIn("continue-on-error: true", timing)
        self.assertIn("actions: read", timing)
        self.assertNotIn("secrets.", timing)
        self.assertNotIn("actions: write", timing)
        self.assertNotIn("environment:", timing)
        self.assertIn("repository: vitaliilatysh/quizproject", timing)
        self.assertIn("ref: main", timing)
        self.assertIn("deployment-metrics-${{ github.run_id }}-${{ github.run_attempt }}", timing)
        self.assertIn("retention-days: 90", timing)
        deploy = workflow.split("\n  deploy:\n", 1)[1].split("\n  timing:\n", 1)[0]
        before_context = deploy.split("      - name: Export deployment report context", 1)[0]
        self.assertNotIn("continue-on-error:", before_context)
        self.assertIn("Verify compatibility with the running frontend", before_context)
        self.assertIn("Roll back to the previous image when the rollout broke production", before_context)
        for name in report.PHASES.values():
            self.assertIn("- name: " + name, before_context)


if __name__ == "__main__":
    unittest.main()
