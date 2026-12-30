"""Offline regression checks for the release workflow's secret boundary."""

import re
import unittest
from pathlib import Path


WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"


class TestReleasePolicy(unittest.TestCase):
    def test_explicit_hosted_only_signing_secrets(self):
        workflow = (WORKFLOWS / "release.yml").read_text()
        caller = workflow.split("  build-electron-macos:\n")[1].split(
            "  create-release:\n"
        )[0]
        self.assertIn("uses: ./.github/workflows/electron-macos.yml", caller)
        self.assertNotIn("secrets: inherit", caller)
        self.assertIn("runner_json: ${{ vars.MACOS_RUNS_ON }}", caller)
        build = (WORKFLOWS / "electron-macos.yml").read_text()
        self.assertNotIn("environment:", build)
        self.assertIn("fromJSON(inputs.runner_json ||", build)
        keys = set(re.findall(r"secrets\.(APPLE_\w+)", build))
        self.assertTrue(keys)
        self.assertEqual(len(keys), caller.count("secrets."))
        for key in keys:
            self.assertIn(
                key + ": ${{ !vars.MACOS_RUNS_ON && secrets." + key + " || '' }}",
                caller,
            )
        self.assertIn("GITHUB_STEP_SUMMARY", build)
        self.assertIn("unsigned", build)
