"""Run the real promotion script with a local image-tool double."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".github/scripts/promote-image.sh"
SHA = "a" * 40
IMAGE = "ghcr.io/vitaliilatysh/quizproject"
FAKE_SKOPEO = '''#!/usr/bin/env python3
import json, os, pathlib, sys
args = sys.argv[1:]
log = pathlib.Path(os.environ["IMAGE_TOOL_LOG"])
with log.open("a") as output:
    output.write(json.dumps(args) + "\\n")
if args[0] == "inspect":
    if "--raw" in args:
        sys.stdout.write(pathlib.Path(os.environ["IMAGE_INDEX"]).read_text())
    else:
        arch = args[args.index("--override-arch") + 1]
        sha = "b" * 40 if arch == os.environ.get("BAD_REVISION_ARCH") else os.environ["SOURCE_SHA"]
        print(json.dumps({"config": {"Labels": {"org.opencontainers.image.revision": sha}}}))
elif args[0] == "copy":
    assert "--all" in args and "--preserve-digests" in args
    count = sum(json.loads(line)[0] == "copy" for line in log.read_text().splitlines())
    if str(count) == os.environ.get("FAIL_COPY"):
        sys.exit(42)
    digest = "sha256:" + "f" * 64 if os.environ.get("WRONG_COPY_DIGEST") else os.environ["IMAGE_DIGEST"]
    pathlib.Path(args[args.index("--digestfile") + 1]).write_text(digest + "\\n")
else:
    sys.exit(3)
'''


class ImagePromotionTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        executable = self.root / "skopeo"
        executable.write_text(FAKE_SKOPEO)
        executable.chmod(0o755)
        self.log = self.root / "calls.jsonl"
        self.env = {
            **os.environ, "PATH": str(self.root) + os.pathsep + os.environ["PATH"],
            "RUNNER_TEMP": str(self.root), "IMAGE_TOOL_LOG": str(self.log),
            "IMAGE_INDEX": str(self.root / "index.json"), "SOURCE_SHA": SHA,
            "IMAGE_NAME": IMAGE, "GITHUB_REPOSITORY": "vitaliilatysh/quizproject",
            "GITHUB_REF": "refs/heads/main", "GITHUB_EVENT_NAME": "push",
            "DOCKER_CONFIG": str(self.root / "docker"),
        }
        self.index = {
            "schemaVersion": 2, "mediaType": "application/vnd.oci.image.index.v1+json",
            "manifests": [
                {"platform": {"os": "linux", "architecture": arch}} for arch in ("amd64", "arm64")
            ] + [
                {"annotations": {"vnd.docker.reference.type": "attestation-manifest"}}
                for _ in range(2)
            ],
        }
        self.write_index()

    def write_index(self):
        content = json.dumps(self.index).encode()
        Path(self.env["IMAGE_INDEX"]).write_bytes(content)
        self.env["IMAGE_DIGEST"] = "sha256:" + hashlib.sha256(content).hexdigest()

    def execute(self, mode, **changes):
        self.log.unlink(missing_ok=True)
        result = subprocess.run(["bash", str(SCRIPT), mode], env={**self.env, **changes},
                                capture_output=True, text=True, timeout=10)
        self.calls = [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []
        self.copies = [call for call in self.calls if call[0] == "copy"]
        return result.returncode

    def test_validation_copies_every_platform_and_attestation_only_to_local_oci(self):
        self.assertEqual(0, self.execute("validate"))
        self.assertEqual(1, len(self.copies))
        self.assertTrue(self.copies[0][-2].startswith("oci-archive:"))
        self.assertTrue(self.copies[0][-1].startswith("oci:"))
        self.assertFalse(any("docker://" in arg for call in self.calls for arg in call))

    def test_publication_uses_commit_tag_then_promotes_the_immutable_digest(self):
        for event in ("push", "workflow_dispatch"):
            with self.subTest(event=event):
                self.assertEqual(0, self.execute("publish", GITHUB_EVENT_NAME=event))
                self.assertEqual(2, len(self.copies))
                self.assertEqual(f"docker://{IMAGE}:sha-{SHA}", self.copies[0][-1])
                self.assertEqual(f"docker://{IMAGE}@{self.env['IMAGE_DIGEST']}", self.copies[1][-2])
                self.assertEqual(f"docker://{IMAGE}:main", self.copies[1][-1])
                self.assertIn(str(self.root / "docker/config.json"), self.copies[0])

    def test_equivalent_release_uses_final_tag_and_keeps_the_checked_source_label(self):
        final = "b" * 40
        self.assertEqual(0, self.execute("publish", RELEASE_SHA=final))
        self.assertEqual(f"docker://{IMAGE}:sha-{final}", self.copies[0][-1])

    def test_untrusted_context_or_invalid_identity_cannot_touch_the_registry(self):
        for changes in (
            {"GITHUB_REF": "refs/heads/feature"}, {"GITHUB_EVENT_NAME": "pull_request"},
            {"GITHUB_EVENT_NAME": "pull_request_target"}, {"GITHUB_EVENT_NAME": "schedule"},
            {"IMAGE_NAME": "ghcr.io/other/repo"}, {"SOURCE_SHA": "main"},
            {"IMAGE_DIGEST": "sha256:invalid"},
            {"RELEASE_SHA": "main"},
        ):
            with self.subTest(changes=changes):
                self.assertNotEqual(0, self.execute("publish", **changes))
                self.assertEqual([], self.calls)

    def test_tampered_archive_is_rejected_before_any_copy(self):
        self.assertNotEqual(0, self.execute("publish", IMAGE_DIGEST="sha256:" + "0" * 64))
        self.assertEqual([], self.copies)

    def test_source_revision_must_match_on_both_platforms(self):
        for arch in ("amd64", "arm64"):
            with self.subTest(architecture=arch):
                self.assertNotEqual(0, self.execute("publish", BAD_REVISION_ARCH=arch))
                self.assertEqual([], self.copies)

    def test_missing_platform_or_attestation_is_rejected(self):
        original = self.index["manifests"][:]
        for removed in (0, 1, 2):
            with self.subTest(removed=removed):
                self.index["manifests"] = [entry for i, entry in enumerate(original) if i != removed]
                self.write_index()
                self.assertNotEqual(0, self.execute("publish"))
                self.assertEqual([], self.copies)

    def test_failed_or_changed_copy_cannot_report_a_successful_publication(self):
        for changes in ({"FAIL_COPY": "1"}, {"FAIL_COPY": "2"}, {"WRONG_COPY_DIGEST": "1"}):
            with self.subTest(changes=changes):
                self.assertNotEqual(0, self.execute("publish", **changes))
                self.assertEqual(2 if changes.get("FAIL_COPY") == "2" else 1, len(self.copies))


class ContainerGateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        workflow = (ROOT / ".github/workflows/container.yml").read_text()
        cls.gate = workflow.split("\n  verify:\n", 1)[1].split("\n  publish:", 1)[0]
        cls.script = textwrap.dedent(cls.gate.split("        run: |\n", 1)[1])
        cls.workflow = workflow

    def execute(self, **changes):
        env = {**os.environ, "CHECKS_RESULT": "success", "PREPARE_RESULT": "success",
               "VALIDATION_RESULT": "success", "PAIR_RESULT": "success", "GITHUB_REF": "refs/pull/1/merge",
               "GITHUB_EVENT_NAME": "pull_request", **changes}
        env = {"REUSED": "false", "CANDIDATE_RESULT": "skipped", **env}
        return subprocess.run(["bash", "-euo", "pipefail", "-c", self.script], env=env,
                              capture_output=True, timeout=5).returncode

    def test_required_check_covers_preparation_and_pr_promotion(self):
        self.assertIn("if: always()", self.gate)
        self.assertIn("needs: [candidate, checks, prepare, validate-archive, compatibility]", self.gate)
        self.assertIn("name: Container, security and manifests", self.gate)
        publish = self.workflow.split("\n  publish:\n", 1)[1]
        self.assertIn("needs: [verify, prepare, candidate]", publish)
        self.assertIn("always()", publish)
        self.assertIn("!cancelled()", publish)
        self.assertIn("needs.verify.result == 'success'", publish)
        self.assertIn("needs.prepare.result == 'success'", publish)
        self.assertIn("github.ref == 'refs/heads/main'", publish)

    def test_failure_cancellation_and_skip_cannot_approve_pr_or_feature_dispatch(self):
        self.assertEqual(0, self.execute())
        for key in ("CHECKS_RESULT", "PREPARE_RESULT", "VALIDATION_RESULT", "PAIR_RESULT"):
            for result in ("failure", "cancelled", "skipped", ""):
                with self.subTest(job=key, result=result):
                    self.assertNotEqual(0, self.execute(**{key: result}))
        self.assertNotEqual(0, self.execute(GITHUB_REF="refs/heads/feature",
                                           GITHUB_EVENT_NAME="workflow_dispatch", VALIDATION_RESULT="skipped"))

    def test_main_requires_successful_checks_and_a_skipped_local_promotion(self):
        for event in ("push", "workflow_dispatch"):
            with self.subTest(event=event):
                main = {"GITHUB_REF": "refs/heads/main", "GITHUB_EVENT_NAME": event,
                          "VALIDATION_RESULT": "skipped"}
                self.assertEqual(0, self.execute(**main))
                self.assertNotEqual(0, self.execute(**main, PREPARE_RESULT="failure"))

    def test_reuse_requires_proof_success_and_intentionally_skipped_build_jobs(self):
        reused = {"REUSED": "true", "CANDIDATE_RESULT": "success", "CHECKS_RESULT": "skipped",
                  "PREPARE_RESULT": "skipped", "VALIDATION_RESULT": "skipped",
                  "GITHUB_REF": "refs/heads/main", "GITHUB_EVENT_NAME": "push"}
        self.assertEqual(0, self.execute(**reused))
        for key in ("CANDIDATE_RESULT", "CHECKS_RESULT", "PREPARE_RESULT", "PAIR_RESULT"):
            with self.subTest(key=key):
                changed = {**reused, key: "failure"}
                self.assertNotEqual(0, self.execute(**changed))


if __name__ == "__main__":
    unittest.main()
