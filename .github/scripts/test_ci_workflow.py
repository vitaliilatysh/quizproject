"""Exercise the required CI check when parallel jobs fail or are skipped."""
import os
from pathlib import Path
import subprocess
import textwrap
import unittest

WORKFLOW = Path(__file__).resolve().parents[1] / "workflows/ci.yml"
RESULTS = ("UNIT_RESULT", "INTEGRATION_RESULT", "DEPLOYMENT_RESULT")


class ParallelCiGateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        cls.gate = workflow.split("\n  build:\n", 1)[1].split("\n  retire-legacy-deploy:", 1)[0]
        cls.script = textwrap.dedent(cls.gate.split("        run: |\n", 1)[1])

    def execute(self, results):
        return subprocess.run(
            ["bash", "-euo", "pipefail", "-c", self.script],
            env={**os.environ, **results}, capture_output=True, text=True, timeout=5,
        ).returncode

    def test_required_check_waits_for_every_parallel_job_even_after_failure(self):
        self.assertIn("name: Java 25, MySQL, Redis and manifests\n", self.gate)
        self.assertIn("if: always()\n", self.gate)
        self.assertIn("needs: [unit, integration, deployment]\n", self.gate)
        for key, job in zip(RESULTS, ("unit", "integration", "deployment")):
            self.assertIn(key + ": ${{ needs." + job + ".result }}", self.gate)

    def test_only_three_successful_jobs_can_pass(self):
        successful = dict.fromkeys(RESULTS, "success")
        self.assertEqual(0, self.execute(successful))
        for key in RESULTS:
            for result in ("failure", "cancelled", "skipped", ""):
                with self.subTest(job=key, result=result):
                    self.assertNotEqual(0, self.execute({**successful, key: result}))


if __name__ == "__main__":
    unittest.main()
