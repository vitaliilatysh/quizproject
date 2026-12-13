"""Production must prove the precise image pair with trusted current evidence."""
import io
import json
import os
import runpy
from urllib.parse import parse_qs, urlsplit
from pathlib import Path
import unittest
from unittest import mock

import verify_frontend_compatibility as gate

ROOT = Path(__file__).resolve().parents[2]
REPO = "owner/repo"
SHA = "a" * 40
B = gate.BACKEND + "@sha256:" + "b" * 64
F = gate.FRONTEND + "@sha256:" + "c" * 64


def run(**changes):
    return {"id": 1, "head_sha": SHA, "head_branch": "main", "event": "push",
            "path": ".github/workflows/container.yml", "run_attempt": 1,
            "head_repository": {"full_name": REPO}, "status": "completed",
            "conclusion": "success", **changes}


def record(**changes):
    return {"name": gate.record_name(B, F, 1), "expired": False, "size_in_bytes": 100, **changes}


class FrontendCompatibilityTest(unittest.TestCase):
    def api(self, runs=None, artifacts=None):
        api = mock.Mock()
        api.runs.return_value = [run()] if runs is None else runs
        api.artifacts.return_value = [record()] if artifacts is None else artifacts
        return api

    def verify(self, api, **changes):
        args = dict(repo=REPO, workflow_sha=SHA, backend_image=B, frontend_image=F,
                    wait_seconds=0, api=api)
        args.update(changes)
        with mock.patch("sys.stdout", new=io.StringIO()):
            gate.verify(**args)

    def test_exact_image_pair_reuses_main_container_result(self):
        api = self.api()
        self.verify(api)
        api.runs.assert_called_once_with(SHA)
        api.dispatch.assert_not_called()

    def test_own_manual_workflow_can_approve_exact_pair(self):
        self.verify(self.api([run(path=".github/workflows/api-pair.yml", event="workflow_dispatch")]))

    def test_other_digests_harness_and_attempt_never_approve(self):
        for name in (gate.record_name(B.replace("b" * 64, "d" * 64), F, 1),
                     gate.record_name(B, F.replace("c" * 64, "d" * 64), 1),
                     gate.record_name(B, F, 2), record()["name"].replace(gate.HARNESS_SHA, "d" * 40)):
            with self.subTest(name=name), self.assertRaises(RuntimeError):
                self.verify(self.api(artifacts=[record(name=name)]))

    def test_expired_empty_and_incomplete_proofs_never_approve(self):
        for artifacts in ([], [record(expired=True)], [record(size_in_bytes=0)], [{"name": record()["name"]}]):
            with self.subTest(artifacts=artifacts), self.assertRaises(RuntimeError):
                self.verify(self.api(artifacts=artifacts))

    def test_forks_prs_wrong_workflows_heads_and_branches_never_approve(self):
        for changes in ({"head_repository": None}, {"head_repository": {"full_name": "fork/repo"}},
                        {"event": "pull_request"}, {"event": "schedule"}, {"head_sha": "d" * 40},
                        {"head_branch": "feature"}, {"path": ".github/workflows/other.yml"}):
            api = self.api([run(**changes)])
            with self.subTest(changes=changes), self.assertRaises(RuntimeError):
                self.verify(api)
            api.artifacts.assert_not_called()

    def test_latest_failure_overrides_previous_success(self):
        for conclusion in ("failure", "cancelled", "timed_out", "skipped"):
            api = self.api([run(), run(id=2, conclusion=conclusion)])
            with self.subTest(conclusion=conclusion), self.assertRaisesRegex(RuntimeError, "latest browser"):
                self.verify(api)
            api.dispatch.assert_not_called()

    def test_rerun_requires_proof_from_current_attempt(self):
        api = self.api([run(run_attempt=2)])
        with self.assertRaises(RuntimeError):
            self.verify(api)
        api.artifacts.return_value = [record(name=gate.record_name(B, F, 2))]
        self.verify(api)

    def test_newer_unknown_pending_run_prevents_old_success(self):
        api = self.api([run(), run(id=2, status="in_progress", conclusion=None)])
        api.artifacts.side_effect = lambda row: [record()] if row["id"] == 1 else []
        with self.assertRaises(RuntimeError):
            self.verify(api)

    def test_existing_parallel_run_is_awaited_without_duplicate_dispatch(self):
        api = self.api()
        api.runs.side_effect = [[run(status="queued", conclusion=None)], [run()]]
        self.verify(api, wait_seconds=30, clock=lambda: 0, sleep=mock.Mock())
        api.dispatch.assert_not_called()

    def test_missing_pair_dispatches_own_workflow_once(self):
        api = self.api()
        api.runs.side_effect = [[], [], [run()]]
        self.verify(api, wait_seconds=30, clock=lambda: 0, sleep=mock.Mock())
        api.dispatch.assert_called_once_with(SHA, B, F)

    def test_pending_other_known_pair_does_not_stall_requested_pair(self):
        api = self.api()
        api.runs.side_effect = [[run(status="in_progress", conclusion=None)], [run(id=2)]]
        other = record(name=gate.record_name(B, F.replace("c" * 64, "d" * 64), 1))
        api.artifacts.side_effect = lambda row: [other] if row["id"] == 1 else [record()]
        self.verify(api, wait_seconds=30, clock=lambda: 0, sleep=mock.Mock())
        api.dispatch.assert_called_once_with(SHA, B, F)

    def test_missing_pair_times_out_without_repeated_dispatch(self):
        api = self.api([])
        with self.assertRaises(RuntimeError):
            self.verify(api, wait_seconds=20, clock=mock.Mock(side_effect=[0, 0, 0, 20]), sleep=mock.Mock())
        api.dispatch.assert_called_once()

    def test_invalid_inputs_never_contact_github(self):
        for changes in ({"repo": "../repo"}, {"workflow_sha": "main"}, {"backend_image": B + ";false"},
                        {"frontend_image": gate.FRONTEND + ":main"}, {"frontend_image": B},
                        {"wait_seconds": -1}, {"wait_seconds": 1501}):
            api = self.api()
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.verify(api, **changes)
            api.runs.assert_not_called()

    def test_dispatch_is_own_repository_exact_digests_and_current_main(self):
        api = gate.GitHub(REPO)
        with mock.patch.object(api, "request", side_effect=[{"sha": SHA}, None]) as request:
            api.dispatch(SHA, B, F)
        self.assertEqual(request.call_args.args, ("actions/workflows/api-pair.yml/dispatches", {
            "ref": "main", "inputs": {"backend_image": B, "frontend_image": F}}))
        with mock.patch.object(api, "request", return_value={"sha": "d" * 40}) as request, self.assertRaises(RuntimeError):
            api.dispatch(SHA, B, F)
        request.assert_called_once_with("commits/main")

    def test_producer_consumer_harness_pins_and_required_aggregate_agree(self):
        container = (ROOT / ".github/workflows/container.yml").read_text()
        manual = (ROOT / ".github/workflows/api-pair.yml").read_text()
        for workflow in (container, manual):
            self.assertIn("verify-image-pair@" + gate.HARNESS_SHA, workflow)
            self.assertIn("harness-sha: " + gate.HARNESS_SHA, workflow)
        self.assertIn("needs: [candidate, checks, prepare, validate-archive, compatibility]", container)
        self.assertIn('test "$PAIR_RESULT" = success', container)
        self.assertIn("cache-run-id: ${{ needs.candidate.outputs.run_id }}", container)
        deploy = (ROOT / ".github/workflows/deploy-digitalocean.yml").read_text()
        gate_step = deploy.split("      - name: Verify compatibility with the running frontend\n")[1].split("      # The fallback")[0]
        self.assertIn("env.DEPLOY_ENV == 'production' && env.SUPERSEDED_BY == ''", gate_step)
        self.assertIn('ship.sh --current-image frontend "$DEPLOY_ENV"', gate_step)
        self.assertIn('--backend-image "$DIGEST_REF" --frontend-image "$FRONTEND_REF"', gate_step)
        self.assertIn('"${EXPECTED_FRONTEND_IMAGE:-}"', deploy)


class GitHubClientTest(unittest.TestCase):
    def test_run_queries_are_scoped_and_deduplicated(self):
        api = gate.GitHub(REPO)
        with mock.patch.object(api, "request", return_value={"workflow_runs": [run()]}) as request:
            self.assertEqual(api.runs(SHA), [run()])
        self.assertEqual(request.call_count, 4)
        for call in request.call_args_list:
            path = urlsplit(call.args[0])
            self.assertIn(path.path, ["actions/workflows/" + name + "/runs" for name in gate.WORKFLOWS])
            query = parse_qs(path.query)
            self.assertEqual(query["head_sha"], [SHA])
            self.assertEqual(query["branch"], ["main"])
            self.assertIn(query["event"][0], ("push", "workflow_dispatch"))

    def test_artifact_listing_and_scoped_dispatch(self):
        api = gate.GitHub(REPO)
        with mock.patch.object(api, "request", side_effect=[{"artifacts": [record()]}]) as request:
            self.assertEqual(api.artifacts(run()), [record()])
        request.assert_called_once_with("actions/runs/1/artifacts?per_page=100")

    def test_http_uses_json_auth_and_a_bounded_timeout(self):
        response = io.BytesIO(b'{"ok": true}')
        response.status = 200
        with mock.patch.dict(os.environ, {"GH_TOKEN": "test-token"}), \
                mock.patch.object(gate.urllib.request, "urlopen", return_value=response) as open_url:
            self.assertEqual(gate.GitHub(REPO).request("test"), {"ok": True})
        request = open_url.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.github.com/repos/owner/repo/test")
        self.assertEqual(request.get_header("Authorization"), "Bearer test-token")
        self.assertIsNone(request.data)
        self.assertEqual(open_url.call_args.kwargs, {"timeout": 30})
        response = io.BytesIO()
        response.status = 204
        with mock.patch.dict(os.environ, {"GH_TOKEN": "test-token"}), \
                mock.patch.object(gate.urllib.request, "urlopen", return_value=response) as open_url:
            self.assertIsNone(gate.GitHub(REPO).request("dispatch", {"ref": "main"}))
        self.assertEqual(json.loads(open_url.call_args.args[0].data), {"ref": "main"})

    def test_cli_wires_validated_arguments_to_the_gate(self):
        args = ["verify_frontend_compatibility.py", "--repo", REPO,
                "--workflow-sha", SHA, "--backend-image", B, "--frontend-image", F, "--wait-seconds", "0"]
        def response(request, timeout):
            payload = {"workflow_runs": [run()]} if "/runs?" in request.full_url else {"artifacts": [record()]}
            stream = io.BytesIO(json.dumps(payload).encode())
            stream.status = 200
            return stream

        with mock.patch("sys.argv", args), mock.patch.dict(os.environ, {"GH_TOKEN": "test-token"}), \
                mock.patch.object(gate.urllib.request, "urlopen", side_effect=response), \
                mock.patch("sys.stdout", new=io.StringIO()):
            runpy.run_path(str(Path(gate.__file__)), run_name="__main__")


if __name__ == "__main__":
    unittest.main()
