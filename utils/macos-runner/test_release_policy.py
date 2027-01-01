"""Offline regression checks for the release workflow's secret boundary.

No YAML parser: the hash-locked requirements don't ship one. Instead the
job block is cut out by indentation (independent of job order) and
expressions are compared with whitespace collapsed."""

import re
import unittest
from pathlib import Path


WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"


def job_block(workflow, job):
    match = re.search(
        rf"^  {re.escape(job)}:\n(.*?)(?=^  \S|\Z)", workflow, re.M | re.S
    )
    assert match, f"job {job} not found"
    return match.group(1)


def mapping(block, key):
    """`key:` sub-mapping of a job block as {name: value}, whitespace collapsed."""
    match = re.search(rf"^    {key}:\n((?:      .*\n)+)", block, re.M)
    assert match, f"{key} not found"
    entries = re.findall(r"^      (\w+):\s*(.*)$", match.group(1), re.M)
    return {name: re.sub(r"\s+", "", value) for name, value in entries}


class TestReleasePolicy(unittest.TestCase):
    def test_explicit_hosted_only_signing_secrets(self):
        caller = job_block(
            (WORKFLOWS / "release.yml").read_text(), "build-electron-macos"
        )
        self.assertRegex(caller, r"uses:\s*\./\.github/workflows/electron-macos\.yml")
        self.assertNotIn("inherit", caller)
        self.assertEqual(
            mapping(caller, "with"), {"runner_json": "${{vars.MACOS_RUNS_ON}}"}
        )
        build = (WORKFLOWS / "electron-macos.yml").read_text()
        self.assertNotIn("environment:", build)
        self.assertIn("fromJSON(inputs.runner_json||", re.sub(r"\s+", "", build))
        keys = set(re.findall(r"secrets\.(APPLE_\w+)", build))
        self.assertTrue(keys)
        self.assertEqual(
            mapping(caller, "secrets"),
            {k: f"${{{{!vars.MACOS_RUNS_ON&&secrets.{k}||''}}}}" for k in keys},
        )
        self.assertIn("GITHUB_STEP_SUMMARY", build)
        self.assertIn("unsigned", build)


if __name__ == "__main__":
    unittest.main()
