"""Bind checked PR code and its immutable artifact to an unchanged squash."""
import contextlib
import copy
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest import mock
from urllib.parse import parse_qs, urlsplit

import release_candidate as candidate

REPO = "owner/repo"
FINAL, BASE, HEAD, SOURCE, TREE, BASE_TREE = (letter * 40 for letter in "fbcade")
NOW = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)


def commit(sha, tree, parents):
    return {"sha": sha, "commit": {"tree": {"sha": tree}},
            "parents": [{"sha": parent} for parent in parents]}


class GithubFixture:
    def __init__(self):
        self.calls = []
        controls = [{"path": name, "mode": "040000", "type": "tree", "sha": "1" * 40}
                    for name in (".github", "deploy", "gradle")]
        self.data = {
            "": {"id": 10},
            "branches/master": {"commit": {"sha": FINAL}},
            f"commits/{FINAL}": commit(FINAL, TREE, [BASE]),
            f"commits/{BASE}": commit(BASE, BASE_TREE, ["0" * 40]),
            f"commits/{SOURCE}": commit(SOURCE, TREE, [BASE, HEAD]),
            f"git/trees/{TREE}": {"tree": copy.deepcopy(controls)},
            f"git/trees/{BASE_TREE}": {"tree": copy.deepcopy(controls)},
            f"commits/{FINAL}/pulls": [{"number": 7, "merge_commit_sha": FINAL}],
            "pulls/7": {"number": 7, "merged": True, "merge_commit_sha": FINAL,
                        "base": {"ref": "master", "repo": {"full_name": REPO}},
                        "head": {"sha": HEAD, "ref": "feature/quiz", "repo": {"full_name": REPO}}},
        }
        for identifier, workflow, name in (
            (11, "ci.yml", "checked-ci-" + SOURCE),
            (12, "sonarqube.yml", "checked-sonar-" + SOURCE),
            (13, "container.yml", "release-image-" + SOURCE + "-" + "1" * 64),
        ):
            run = {"id": identifier, "head_sha": HEAD, "head_branch": "feature/quiz",
                   "event": "pull_request", "path": ".github/workflows/" + workflow,
                   "repository": {"id": 10, "full_name": REPO},
                   "head_repository": {"id": 10, "full_name": REPO},
                   "status": "completed", "conclusion": "success", "run_attempt": 1,
                   "created_at": (NOW - timedelta(minutes=10)).isoformat(), "pull_requests": []}
            self.data[f"actions/workflows/{workflow}/runs"] = {"workflow_runs": [run]}
            artifact = {"id": identifier + 10, "name": name, "expired": False,
                        "workflow_run": {"id": identifier, "head_sha": HEAD,
                                         "repository_id": 10, "head_repository_id": 10}}
            self.data[f"actions/runs/{identifier}/artifacts"] = {"total_count": 1, "artifacts": [artifact]}

    def fetch(self, repo, resource, **query):
        self.calls.append((repo, resource, query))
        return copy.deepcopy(self.data[resource])

    def run(self, workflow):
        return self.data[f"actions/workflows/{workflow}/runs"]["workflow_runs"][0]

    def artifact(self, identifier=13):
        return self.data[f"actions/runs/{identifier}/artifacts"]["artifacts"][0]


class CandidateTest(unittest.TestCase):
    def setUp(self):
        self.fixture = GithubFixture()

    def select(self):
        return candidate.select(REPO, FINAL, fetch=self.fixture.fetch, now=NOW)

    def test_complete_equivalent_squash_reuses_the_exact_checked_archive(self):
        proof = self.select()
        self.assertEqual("true", proof["reused"])
        self.assertEqual((SOURCE, TREE, 23, 13, "sha256:" + "1" * 64),
                         (proof["source_sha"], proof["source_tree"], proof["artifact_id"],
                          proof["run_id"], proof["image_digest"]))
        for _, path, query in self.fixture.calls:
            if path.endswith("/runs"):
                self.assertEqual({"head_sha": HEAD, "event": "pull_request", "per_page": 100}, query)

    def test_the_real_clock_can_validate_a_fresh_candidate(self):
        for workflow in candidate.WORKFLOWS:
            self.fixture.run(workflow)["created_at"] = datetime.now(timezone.utc).isoformat()
        self.assertEqual(SOURCE, candidate.proof_for_pr(REPO, 7, "master", self.fixture.fetch)["source_sha"])

    def test_untrusted_or_different_run_context_cannot_supply_a_candidate(self):
        for changes in ({"head_sha": BASE}, {"head_branch": "other"}, {"event": "push"},
                        {"path": ".github/workflows/other.yml"}, {"head_repository": None},
                        {"repository": None}, {"head_repository": {"full_name": "fork/repo"}},
                        {"head_repository": {"id": 99, "full_name": REPO}},
                        {"repository": {"id": 99, "full_name": REPO}}):
            with self.subTest(changes=changes):
                fixture = GithubFixture()
                fixture.run("ci.yml").update(changes)
                with self.assertRaises(candidate.Unavailable):
                    candidate.select(REPO, FINAL, fetch=fixture.fetch, now=NOW)

    def test_newer_failure_pending_or_skipped_run_overrides_old_success(self):
        for status, conclusion in (("in_progress", None), ("completed", "failure"),
                                   ("completed", "cancelled"), ("completed", "skipped")):
            for workflow in candidate.WORKFLOWS:
                with self.subTest(workflow=workflow, conclusion=conclusion):
                    fixture = GithubFixture()
                    rows = fixture.data[f"actions/workflows/{workflow}/runs"]["workflow_runs"]
                    rows.insert(0, {**rows[0], "id": 100, "status": status, "conclusion": conclusion})
                    with self.assertRaises(candidate.Unavailable):
                        candidate.select(REPO, FINAL, fetch=fixture.fetch, now=NOW)

    def test_stale_future_and_rerun_candidates_require_full_checks(self):
        for changes in ({"run_attempt": 2}, {"created_at": (NOW + timedelta(seconds=1)).isoformat()},
                        {"created_at": (NOW - timedelta(hours=7)).isoformat()}):
            with self.subTest(changes=changes):
                self.fixture.run("container.yml").update(changes)
                with self.assertRaises(candidate.Unavailable):
                    self.select()

    def test_expired_foreign_ambiguous_or_unbound_artifacts_are_rejected(self):
        cases = [lambda f: f.artifact().update(expired=True),
                 lambda f: f.artifact().update(id=0),
                 lambda f: f.artifact().update(name="release-image-invalid"),
                 lambda f: f.artifact()["workflow_run"].update(id=99),
                 lambda f: f.artifact()["workflow_run"].update(head_sha=BASE),
                 lambda f: f.artifact()["workflow_run"].update(repository_id=99),
                 lambda f: f.artifact()["workflow_run"].update(head_repository_id=99),
                 lambda f: f.data["actions/runs/13/artifacts"].update(total_count=101),
                 lambda f: f.data["actions/runs/13/artifacts"]["artifacts"].append(copy.deepcopy(f.artifact())),
                 lambda f: f.artifact(11).update(name="checked-ci-" + BASE),
                 lambda f: f.artifact(12).update(name="checked-sonar-" + BASE)]
        for modify in cases:
            with self.subTest(case=cases.index(modify)):
                fixture = GithubFixture()
                modify(fixture)
                with self.assertRaises(candidate.Unavailable):
                    candidate.select(REPO, FINAL, fetch=fixture.fetch, now=NOW)

    def test_base_tree_merge_and_pr_identity_must_all_match(self):
        cases = [lambda f: f.data["branches/master"]["commit"].update(sha=BASE),
                 lambda f: f.data[f"commits/{FINAL}"].update(parents=[]),
                 lambda f: f.data[f"commits/{FINAL}/pulls"].clear(),
                 lambda f: f.data[f"commits/{FINAL}/pulls"].append({"number": 8, "merge_commit_sha": FINAL}),
                 lambda f: f.data["pulls/7"].update(merged=False),
                 lambda f: f.data["pulls/7"].update(merge_commit_sha=BASE),
                 lambda f: f.data["pulls/7"]["base"].update(ref="other"),
                 lambda f: f.data["pulls/7"]["base"]["repo"].update(full_name="other/repo"),
                 lambda f: f.data["pulls/7"]["head"].update(repo=None),
                 lambda f: f.data[f"commits/{SOURCE}"].update(parents=[]),
                 lambda f: f.data[f"commits/{SOURCE}"]["parents"][1].update(sha=BASE),
                 lambda f: f.data[f"commits/{SOURCE}"]["parents"][0].update(sha=HEAD),
                 lambda f: f.data[f"commits/{SOURCE}"]["commit"]["tree"].update(sha=BASE_TREE),
                 lambda f: f.data[f"commits/{SOURCE}"].update(sha=BASE),
                 lambda f: f.data[f"commits/{SOURCE}"]["commit"]["tree"].update(sha="invalid")]
        for modify in cases:
            with self.subTest(case=cases.index(modify)):
                fixture = GithubFixture()
                modify(fixture)
                with self.assertRaises(candidate.Unavailable):
                    candidate.select(REPO, FINAL, fetch=fixture.fetch, now=NOW)

    def test_policy_and_incomplete_git_trees_never_take_the_fast_path(self):
        for mutate in (lambda tree: tree.update(truncated=True),
                       lambda tree: tree["tree"][0].update(sha="9" * 40),
                       lambda tree: tree["tree"][0].update(mode="120000")):
            with self.subTest(case=mutate):
                fixture = GithubFixture()
                mutate(fixture.data[f"git/trees/{TREE}"])
                with self.assertRaises(candidate.Unavailable):
                    candidate.select(REPO, FINAL, fetch=fixture.fetch, now=NOW)

    def test_invalid_inputs_never_make_api_requests(self):
        for repo, branch, sha in (("bad", "master", FINAL), (REPO, "bad branch", FINAL),
                                  (REPO, "../master", FINAL), (REPO, "feature//quiz", FINAL),
                                  (REPO, "master", None), (REPO, "master", "main")):
            with self.assertRaises(candidate.Unavailable):
                candidate.select(repo, sha, branch, fetch=self.fixture.fetch, now=NOW)
        with self.assertRaises(candidate.Unavailable):
            candidate.proof_for_pr(REPO, 0, "master", self.fixture.fetch, NOW)
        self.assertEqual([], self.fixture.calls)


class CandidateCliTest(unittest.TestCase):
    def test_publication_recheck_rejects_changed_or_missing_identity(self):
        proof = {"reused": "true", "run_id": 13, "artifact_id": 23,
                 "source_sha": SOURCE, "image_digest": "sha256:" + "1" * 64}
        args = ["release_candidate.py", "--repo", REPO, "--sha", FINAL,
                "--require-run", "13", "--require-artifact", "23", "--require-source", SOURCE,
                "--require-digest", proof["image_digest"]]
        for result in (proof, {**proof, "artifact_id": 24}, {"reused": "false"}):
            with self.subTest(result=result), mock.patch("sys.argv", args), \
                    mock.patch.dict(os.environ, {"GITHUB_OUTPUT": ""}), \
                    mock.patch.object(candidate, "select", return_value=result), \
                    contextlib.redirect_stdout(io.StringIO()):
                if result == proof:
                    candidate.main()
                else:
                    with self.assertRaises(candidate.Unavailable):
                        candidate.main()

    def test_api_uses_authenticated_fixed_host_and_encoded_query(self):
        seen = []
        def response(request, timeout):
            seen.append((request, timeout))
            return io.BytesIO(b'{"ok":true}')
        with mock.patch.dict(os.environ, {"GH_TOKEN": "test-token"}), \
                mock.patch("urllib.request.urlopen", response):
            self.assertEqual({"ok": True}, candidate.api(REPO, "actions/runs", head_sha=HEAD, per_page=100))
        request, timeout = seen[0]
        self.assertEqual("api.github.com", urlsplit(request.full_url).hostname)
        self.assertEqual({"head_sha": [HEAD], "per_page": ["100"]}, parse_qs(urlsplit(request.full_url).query))
        self.assertEqual("Bearer test-token", request.get_header("Authorization"))
        self.assertEqual(20, timeout)

    def test_repository_identity_request_uses_the_canonical_endpoint(self):
        with mock.patch.dict(os.environ, {"GH_TOKEN": "test-token"}), \
                mock.patch("urllib.request.urlopen", return_value=io.BytesIO(b'{"id":10}')) as opened:
            self.assertEqual({"id": 10}, candidate.api(REPO, ""))
        self.assertEqual("https://api.github.com/repos/" + REPO, opened.call_args.args[0].full_url)

    def test_selection_outputs_only_bound_values_and_falls_back_on_unavailable_metadata(self):
        for result in ({"reused": "true", "source_sha": SOURCE, "artifact_id": 23},
                       candidate.Unavailable("stale candidate"), OSError("not printed"), KeyError("missing")):
            with self.subTest(result=result), tempfile.TemporaryDirectory() as directory:
                output = Path(directory) / "output"
                kwargs = {"side_effect": result} if isinstance(result, Exception) else {"return_value": result}
                with mock.patch("sys.argv", ["release_candidate.py", "--repo", REPO, "--sha", FINAL]), \
                        mock.patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}), \
                        mock.patch.object(candidate, "select", **kwargs), contextlib.redirect_stdout(io.StringIO()):
                    candidate.main()
                expected = "reused=false\n" if isinstance(result, Exception) else "reused=true\nsource_sha=" + SOURCE + "\nartifact_id=23\n"
                self.assertEqual(expected, output.read_text())

    def test_read_only_inspection_reports_policy_and_base_without_granting_reuse(self):
        fixture = GithubFixture()
        proof = candidate.proof_for_pr(REPO, 7, "master", fixture.fetch, NOW)
        with mock.patch("sys.argv", ["release_candidate.py", "--repo", REPO, "--inspect-pr", "7"]), \
                mock.patch.object(candidate, "proof_for_pr", return_value=proof), \
                mock.patch.object(candidate, "api", fixture.fetch), contextlib.redirect_stdout(io.StringIO()) as out:
            candidate.main()
        result = json.loads(out.getvalue())
        self.assertTrue(result["candidate_complete"])
        self.assertTrue(result["policy_unchanged"])
        self.assertFalse(result["current_base"])
        self.assertNotIn("reused", result)

    def test_entry_point_fails_back_without_a_workflow_output_file(self):
        with mock.patch("sys.argv", ["release_candidate.py", "--repo", "bad", "--sha", FINAL]), \
                mock.patch.dict(os.environ, {"GITHUB_OUTPUT": ""}), contextlib.redirect_stdout(io.StringIO()) as out:
            runpy.run_path(str(Path(candidate.__file__)), run_name="__main__")
        self.assertIn('"reused": "false"', out.getvalue())


if __name__ == "__main__":
    unittest.main()
