"""Keep Sonar proof gating separate from asynchronous dashboard reporting."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[2]


class SonarReuseTest(unittest.TestCase):
    def setUp(self):
        self.workflow = (ROOT / ".github/workflows/sonarqube.yml").read_text()
        gate = self.workflow.split("\n  analysis:\n", 1)[1]
        self.script = textwrap.dedent(gate.split("        run: |\n", 1)[1])

    def execute(self, **changes):
        env = {**os.environ, "REUSED": "false", "CANDIDATE_RESULT": "skipped",
               "ANALYSIS_RESULT": "success", **changes}
        return subprocess.run(["bash", "-euo", "pipefail", "-c", self.script],
                              env=env, capture_output=True, timeout=5).returncode

    def test_scanner_resolution_is_separate_from_unit_and_package_builds(self):
        build = (ROOT / "build.gradle").read_text()
        init = (ROOT / ".github/sonar.init.gradle").read_text()
        self.assertNotIn("org.sonarqube", build)
        self.assertNotIn("sonar {", build)
        self.assertIn("sonarqube-gradle-plugin:7.6.0.18749", init)
        self.assertIn("apply plugin: org.sonarqube.gradle.SonarQubePlugin", init)
        self.assertIn("'sonar.qualitygate.wait', 'true'", init)
        self.assertIn("'sonar.gradle.scanAll', 'true'", init)
        self.assertIn("'sonar.python.coverage.reportPaths', 'build/python-coverage.xml'", init)
        self.assertIn("dependsOn tasks.named('jacocoTestReport')", init)
        self.assertIn("--init-script .github/sonar.init.gradle jacocoTestCoverageVerification sonar", self.workflow)

    def test_full_or_proven_analysis_is_required(self):
        self.assertEqual(0, self.execute())
        for result in ("failure", "cancelled", "skipped", ""):
            self.assertNotEqual(0, self.execute(ANALYSIS_RESULT=result))
            self.assertNotEqual(0, self.execute(REUSED="true", CANDIDATE_RESULT=result,
                                              ANALYSIS_RESULT="skipped"))
        self.assertEqual(0, self.execute(REUSED="true", CANDIDATE_RESULT="success",
                                        ANALYSIS_RESULT="skipped"))

    def test_sonar_cache_is_independent_and_requires_compatible_build_inputs(self):
        setup = self.workflow.split("      - name: Set up Java and Gradle\n", 1)[1].split("      - name:", 1)[0]
        self.assertIn("cache-disabled: 'true'", setup)
        action = (ROOT / ".github/actions/setup-java-gradle/action.yml").read_text()
        self.assertIn("default: 'false'", action)
        self.assertIn("cache-disabled: 'true'", action)
        self.assertIn("if: inputs.cache-disabled != 'true'", action)
        restore = self.workflow.split("      - name: Restore Sonar dependencies and analyzers\n", 1)[1].split("      - name:", 1)[0]
        key = restore.split("          key: ", 1)[1].splitlines()[0]
        prefixes = [line.strip() for line in restore.split("          restore-keys: |\n", 1)[1].splitlines()
                    if line.startswith("            ")]
        self.assertEqual([key.removesuffix("${{ github.sha }}")], prefixes)
        for dependency in ("build.gradle", "settings.gradle", "gradle.properties", "gradle.lockfile",
                           "gradle/wrapper/gradle-wrapper.properties", ".github/sonar.init.gradle",
                           ".github/actions/setup-java-gradle/action.yml"):
            self.assertIn("'" + dependency + "'", key)
        self.assertTrue(key.startswith("sonar-v1-${{ runner.os }}-${{ runner.arch }}-"))

    def test_only_successful_main_analysis_refreshes_the_sonar_cache(self):
        restore = self.workflow.split("      - name: Restore Sonar dependencies and analyzers\n", 1)[1].split("      - name:", 1)[0]
        save = self.workflow.split("      - name: Save Sonar dependencies and analyzers\n", 1)[1].split("      - name:", 1)[0]
        self.assertIn("success() && steps.access.outputs.available == 'true'", save)
        self.assertIn("github.ref == 'refs/heads/main'", save)
        self.assertIn("steps.sonar-cache.outputs.cache-hit != 'true'", save)
        self.assertIn("key: ${{ steps.sonar-cache.outputs.cache-primary-key }}", save)
        for step in (restore, save):
            paths = step.split("          path: |\n", 1)[1].split("          key:", 1)[0]
            self.assertEqual(["~/.gradle/caches", "~/.gradle/wrapper", "~/.sonar/cache"],
                             [line.strip() for line in paths.splitlines()])
            self.assertIn("continue-on-error: true", step)
        analysis = self.workflow.split("      - name: Verify coverage and analyze\n", 1)[1].split("      - name:", 1)[0]
        self.assertNotIn("continue-on-error", analysis)
        self.assertLess(self.workflow.index("      - name: Verify coverage and analyze"),
                        self.workflow.index("      - name: Save Sonar dependencies and analyzers"))

    def test_reporting_cannot_cancel_or_approve_the_release_gate(self):
        self.assertIn("github.event_name == 'workflow_run' && 'report' || 'gate'", self.workflow)
        self.assertIn('workflows: ["Deploy to DigitalOcean"]', self.workflow)
        self.assertIn("github.event.workflow_run.head_repository.id == github.repository_id", self.workflow)
        self.assertNotIn("github.actor", self.workflow)
        self.assertIn("name: checked-sonar-${{ github.sha }}", self.workflow)
        release = (ROOT / ".github/scripts/verify_release.py").read_text()
        self.assertIn('RELEASE_EVENTS = ("push", "workflow_dispatch")', release)

    def test_only_a_same_repository_dependabot_pr_can_skip_a_missing_token(self):
        access = self.workflow.split("      - name: Detect Sonar access\n", 1)[1].split("      - name:", 1)[0]
        script = textwrap.dedent(access.split("        run: |\n", 1)[1])
        cases = [
            ("present-token", "push", 7, 10, 0, "available=true"),
            ("", "pull_request", 49699333, 10, 0, "available=false"),
            ("", "pull_request", 7, 10, 1, ""),
            ("", "pull_request", 49699333, 99, 1, ""),
            ("", "push", 49699333, 10, 1, ""),
            ("", "workflow_run", 49699333, 10, 1, ""),
        ]
        for token, event, author, repo, code, expected in cases:
            with self.subTest(event=event, author=author, repo=repo), tempfile.TemporaryDirectory() as directory:
                payload = Path(directory) / "event.json"
                output = Path(directory) / "output"
                payload.write_text(json.dumps({"repository": {"id": 10}, "pull_request": {
                    "user": {"id": author}, "head": {"repo": {"id": repo}}}}))
                result = subprocess.run(["bash", "-euo", "pipefail", "-c", script],
                                        env={**os.environ, "SONAR_TOKEN": token, "GITHUB_EVENT_NAME": event,
                                             "GITHUB_EVENT_PATH": str(payload), "GITHUB_OUTPUT": str(output)},
                                        capture_output=True, text=True, timeout=5)
                self.assertEqual(code, result.returncode, result.stderr)
                self.assertEqual(expected, output.read_text().strip() if output.exists() else "")
                self.assertNotIn("present-token", result.stdout + result.stderr)

    def test_every_analysis_step_requires_access_before_a_checked_marker_is_issued(self):
        analysis = self.workflow.split("\n  full-analysis:\n", 1)[1].split("\n  analysis:\n", 1)[0]
        steps = analysis.split("      - name: ")[2:]
        self.assertTrue(steps)
        for step in steps:
            self.assertIn("steps.access.outputs.available == 'true'", step, step.splitlines()[0])


if __name__ == "__main__":
    unittest.main()
