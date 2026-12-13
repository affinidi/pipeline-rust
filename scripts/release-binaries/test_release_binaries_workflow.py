"""Tests for the build provenance step of release-binaries.yaml.

    uv run --no-project --python 3.12 --with pyyaml==6.0.4 \
        python -m unittest discover -s scripts/release-binaries -p 'test_*.py'

A called workflow whose jobs ask for a permission the calling job does not
grant fails before any job runs. The attestation therefore asks for nothing:
its job inherits what the caller grants and attests only when that includes
id-token: write. These tests keep it that way, so a caller that grants only
contents: write still gets its release.
"""

import pathlib
import re
import unittest

import yaml  # ty: ignore[unresolved-import]  # lint.yaml runs this test with --with pyyaml

WORKFLOW = pathlib.Path(__file__).resolve().parents[2] / ".github" / "workflows" / "release-binaries.yaml"
PROVENANCE_PERMISSIONS = ("id-token", "attestations")
PINNED_ACTION = re.compile(r"^actions/attest@[0-9a-f]{40}$")


def needs(job):
    value = job.get("needs", [])
    return [value] if isinstance(value, str) else list(value)


class BuildProvenance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = yaml.safe_load(WORKFLOW.read_text())
        cls.jobs = cls.workflow["jobs"]

    def attest_job(self):
        self.assertIn("attest", sorted(self.jobs), "release-binaries.yaml has no attest job")
        return self.jobs["attest"]

    def test_no_job_asks_for_the_provenance_permissions(self):
        for name, job in self.jobs.items():
            asked = job.get("permissions") or {}
            for permission in PROVENANCE_PERMISSIONS:
                self.assertNotIn(permission, asked, f"job {name} asks for {permission}")

    def test_attest_job_inherits_the_callers_grant(self):
        # A permissions block at either level would take id-token away from the attest job.
        self.assertNotIn("permissions", self.workflow)
        self.assertNotIn("permissions", self.attest_job())

    def test_attest_job_attests_the_smoke_tested_archives_when_the_token_is_granted(self):
        attest = self.attest_job()
        self.assertIn("smoke-test", needs(attest))
        steps = [step for step in attest["steps"] if str(step.get("uses", "")).startswith("actions/attest@")]
        self.assertEqual(len(steps), 1)
        step = steps[0]
        self.assertRegex(step["uses"], PINNED_ACTION)
        self.assertEqual(step["with"]["subject-path"], "dist/*.tar.gz")
        self.assertIn("steps.grant.outputs.attest == 'true'", step.get("if", ""))

    def test_release_is_published_after_the_attestation(self):
        self.assertIn("attest", needs(self.jobs["release"]))


if __name__ == "__main__":
    unittest.main()
