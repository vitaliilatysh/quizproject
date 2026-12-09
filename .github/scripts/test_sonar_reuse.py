"""Keep Sonar proof gating separate from asynchronous dashboard reporting."""
import os
from pathlib import Path
import subprocess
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

    def test_full_or_proven_analysis_is_required(self):
        self.assertEqual(0, self.execute())
        for result in ("failure", "cancelled", "skipped", ""):
            self.assertNotEqual(0, self.execute(ANALYSIS_RESULT=result))
            self.assertNotEqual(0, self.execute(REUSED="true", CANDIDATE_RESULT=result,
                                              ANALYSIS_RESULT="skipped"))
        self.assertEqual(0, self.execute(REUSED="true", CANDIDATE_RESULT="success",
                                        ANALYSIS_RESULT="skipped"))

    def test_reporting_cannot_cancel_or_approve_the_release_gate(self):
        self.assertIn("github.event_name == 'workflow_run' && 'report' || 'gate'", self.workflow)
        self.assertIn('workflows: ["Deploy to DigitalOcean"]', self.workflow)
        self.assertIn("github.event.workflow_run.head_repository.id == github.repository_id", self.workflow)
        self.assertIn("github.actor_id != '49699333'", self.workflow)
        self.assertIn("name: checked-sonar-${{ github.sha }}", self.workflow)
        release = (ROOT / ".github/scripts/verify_release.py").read_text()
        self.assertIn('RELEASE_EVENTS = ("push", "workflow_dispatch")', release)


if __name__ == "__main__":
    unittest.main()
