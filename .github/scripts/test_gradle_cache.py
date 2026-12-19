"""Keep dependency cache writes restricted to successful trusted main jobs."""
import os
from pathlib import Path
import re
import subprocess
import tempfile
import textwrap
import unittest

ACTION = Path(__file__).resolve().parents[1] / "actions/setup-java-gradle/action.yml"


class GradleCacheTest(unittest.TestCase):
    def setUp(self):
        self.action = ACTION.read_text()
        policy = self.action.split("    - name: Select dependency cache policy\n", 1)[1]
        self.policy = policy.split("\n    - name:", 1)[0]
        self.script = textwrap.dedent(self.policy.split("      run: |\n", 1)[1])

    def execute(self, **changes):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "output"
            env = {**os.environ, "CACHE_REF": "refs/heads/main", "CACHE_EVENT": "push",
                   "CACHE_PLATFORM": "Linux-X64", "CACHE_JOB": "unit", "CACHE_HASH": "a" * 64,
                   "GITHUB_OUTPUT": str(output), **changes}
            result = subprocess.run(["bash", "-euo", "pipefail", "-c", self.script], env=env,
                                    capture_output=True, text=True, timeout=5)
            self.assertEqual(0, result.returncode, result.stderr)
            return dict(line.split("=", 1) for line in output.read_text().splitlines())

    def test_only_main_push_and_manual_jobs_may_write(self):
        for ref, event, mode in [
            ("refs/heads/main", "push", "write"),
            ("refs/heads/main", "workflow_dispatch", "write"),
            ("refs/pull/42/merge", "pull_request", "read-only"),
            ("refs/heads/feature", "workflow_dispatch", "read-only"),
            ("refs/heads/main", "pull_request_target", "read-only"),
            ("refs/heads/main", "workflow_run", "read-only"),
            ("refs/heads/main", "schedule", "read-only"),
        ]:
            with self.subTest(ref=ref, event=event):
                self.assertEqual(mode, self.execute(CACHE_REF=ref, CACHE_EVENT=event)["mode"])

    def test_jobs_platforms_and_dependency_changes_cannot_share_cache_entries(self):
        baseline = self.execute()["prefix"]
        self.assertTrue(baseline.startswith("gradle-v2-Linux-X64-unit-"))
        for changes in ({"CACHE_JOB": "integration"}, {"CACHE_PLATFORM": "Linux-ARM64"},
                        {"CACHE_HASH": "b" * 64}):
            with self.subTest(changes=changes):
                self.assertNotEqual(baseline, self.execute(**changes)["prefix"])
        for filename in ("build.gradle", "settings.gradle", "gradle.properties", "gradle.lockfile",
                         "gradle/wrapper/gradle-wrapper.properties", "gradle/verification-metadata.xml",
                         ".github/actions/setup-java-gradle/action.yml"):
            self.assertIn("'" + filename + "'", self.policy)

    def test_success_only_post_writer_and_read_only_restore_use_the_same_compatible_keys(self):
        gradle = self.action.split("    - name: Set up Gradle\n", 1)[1].split("\n    - name:", 1)[0]
        self.assertIn("cache-disabled: 'true'", gradle)
        self.assertIn("if: inputs.cache-disabled != 'true'", self.policy)
        writer = self.action.split("    - name: Cache dependencies after a successful main job\n", 1)[1].split("\n    - name:", 1)[0]
        reader = self.action.split("    - name: Restore dependencies without writing a cache\n", 1)[1]
        self.assertIn("if: steps.cache.outputs.mode == 'write'", writer)
        self.assertIn("if: steps.cache.outputs.mode == 'read-only'", reader)
        # actions/cache's pinned post-if: success() prevents the failed-build
        # seeding seen with setup-gradle's basic cache. PRs use restore alone.
        pin = re.search(r"uses: actions/cache@([a-f0-9]{40})", writer).group(1)
        self.assertIn("uses: actions/cache/restore@" + pin, reader)
        self.assertNotIn("save-always:", writer)
        self.assertNotIn("actions/cache/save@", self.action)
        for block in (writer, reader):
            self.assertIn("key: ${{ steps.cache.outputs.prefix }}-${{ github.sha }}", block)
            self.assertEqual("${{ steps.cache.outputs.prefix }}-", block.split("restore-keys: |\n", 1)[1].strip())


if __name__ == "__main__":
    unittest.main()
