"""Tests for the build provenance step of release-binaries.yaml.

    uv run --no-project --python 3.12 --with pyyaml==6.0.4 \
        python -m unittest discover -s scripts/release-binaries -p 'test_*.py'

A called workflow whose jobs ask for a permission the calling job does not
grant fails before any job runs. The attestation therefore asks for nothing:
its job inherits what the caller grants and attests only when that includes
id-token: write. These tests keep it that way, so a caller that grants only
contents: write still gets its release.
"""

import json
import os
import pathlib
import re
import subprocess
import tempfile
import unittest

import yaml  # lint.yaml runs this test with uv run --with pyyaml

WORKFLOW = pathlib.Path(__file__).resolve().parents[2] / ".github" / "workflows" / "release-binaries.yaml"
PROVENANCE_PERMISSIONS = ("id-token", "attestations")
PINNED_ACTION = re.compile(r"^actions/attest@[0-9a-f]{40}$")


GRANTED = "${{ steps.grant.outputs.attest == 'true' }}"


def needs(job):
    value = job.get("needs", [])
    return [value] if isinstance(value, str) else list(value)


def run_step(step, env, cwd=None):
    """Runs a step's `run` script under bash, as the workflow's default shell does, with only
    `env`, PATH and a GITHUB_OUTPUT file. Returns the result and the outputs it wrote."""
    with tempfile.NamedTemporaryFile("r", suffix=".out") as output:
        result = subprocess.run(
            ["bash", "-e", "-o", "pipefail", "-c", step["run"]],
            env={"PATH": os.environ["PATH"], "GITHUB_OUTPUT": output.name, **env},
            cwd=cwd,
            capture_output=True,
            text=True,
            check=False,
        )
        return result, output.read()


class BuildProvenance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = yaml.safe_load(WORKFLOW.read_text())
        cls.jobs = cls.workflow["jobs"]

    def attest_job(self):
        self.assertIn("attest", sorted(self.jobs), "release-binaries.yaml has no attest job")
        return self.jobs["attest"]

    def attest_step(self, name):
        steps = [step for step in self.attest_job()["steps"] if step.get("name") == name or step.get("id") == name]
        self.assertEqual(len(steps), 1, f"the attest job has no single step {name}")
        return steps[0]

    def test_no_job_asks_for_the_provenance_permissions(self):
        for name, job in self.jobs.items():
            asked = job.get("permissions") or {}
            if isinstance(asked, str):
                # write-all asks for id-token and attestations too.
                self.assertEqual(asked, "read-all", f"job {name} asks for {asked}")
                continue
            for permission in PROVENANCE_PERMISSIONS:
                self.assertNotIn(permission, asked, f"job {name} asks for {permission}")

    def test_every_job_but_attest_keeps_the_token_from_caller_code(self):
        # Without its own block a job inherits the caller's grant, so build scripts, proc macros
        # and smoke tests would hold the OIDC token. Build and smoke test write nothing.
        for name, job in self.jobs.items():
            if name == "attest":
                continue
            self.assertIsInstance(job.get("permissions"), dict, f"job {name} has no permissions block")
        for name in ("build", "smoke-test"):
            granted = {permission: access for permission, access in self.jobs[name]["permissions"].items()}
            self.assertNotIn("write", granted.values(), f"job {name} asks for write access: {granted}")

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
        self.assertEqual(step.get("if"), GRANTED)
        downloads = [s for s in attest["steps"] if str(s.get("uses", "")).startswith("actions/download-artifact@")]
        self.assertEqual([s.get("if") for s in downloads], [GRANTED])

    def test_release_is_published_after_the_attestation(self):
        self.assertIn("attest", needs(self.jobs["release"]))

    def test_a_failed_attestation_stops_the_release(self):
        # A job-level if on release (such as always()) or on attest, or continue-on-error on the
        # attest job or a step, would ship unattested archives or skip the release.
        self.assertNotIn("if", self.jobs["release"])
        attest = self.attest_job()
        self.assertNotIn("if", attest)
        self.assertNotIn("continue-on-error", attest)
        for step in attest["steps"]:
            self.assertNotIn("continue-on-error", step, step.get("name") or step.get("uses"))

    def test_the_input_is_a_boolean_on_by_default(self):
        # PyYAML reads the `on` key as True.
        attest_provenance = self.workflow[True]["workflow_call"]["inputs"]["attest-provenance"]
        self.assertEqual((attest_provenance["type"], attest_provenance["default"]), ("boolean", True))

    def test_the_grant_step_attests_only_when_asked_and_the_token_is_granted(self):
        grant = self.attest_step("grant")
        cases = [
            (
                {"ATTEST_PROVENANCE": "false", "ACTIONS_ID_TOKEN_REQUEST_URL": "https://token"},
                "attest=false",
                "::notice",
            ),
            ({"ATTEST_PROVENANCE": "true"}, "attest=false", "::warning"),
            ({"ATTEST_PROVENANCE": "true", "ACTIONS_ID_TOKEN_REQUEST_URL": "https://token"}, "attest=true", None),
        ]
        for env, output, annotation in cases:
            with self.subTest(env=env):
                result, written = run_step(grant, env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(written.split(), [output])
                if annotation:
                    self.assertTrue(result.stdout.startswith(annotation), result.stdout)
                else:
                    self.assertEqual(result.stdout, "")

    def test_only_the_archives_this_run_built_are_attested(self):
        check = self.attest_step("Check that the archives are the ones this run built")
        self.assertEqual(check.get("if"), GRANTED)
        names = [step.get("name") or step.get("uses") for step in self.attest_job()["steps"]]
        attest_at = next(i for i, step in enumerate(self.attest_job()["steps"]) if step.get("id") == "attest")
        self.assertLess(names.index(check["name"]), attest_at, "the check runs before the attestation")
        targets = ["x86_64-unknown-linux-gnu", "aarch64-unknown-linux-gnu"]
        built = [f"my-cli-1.4.0-{target}.tar.gz" for target in targets]
        env = {"BINARY": "my-cli", "TARGETS": json.dumps(targets), "TAG": "v1.4.0"}
        cases = [
            (built, 0),
            (built + ["my-cli-agent-1.4.0-x86_64-unknown-linux-gnu.tar.gz"], 1),
            (built[:1], 1),
            ([], 1),
            ([name.replace("1.4.0", "1.3.9") for name in built], 1),
        ]
        for files, status in cases:
            with self.subTest(files=files), tempfile.TemporaryDirectory() as workspace:
                (pathlib.Path(workspace) / "dist").mkdir()
                for name in files:
                    (pathlib.Path(workspace) / "dist" / name).write_bytes(b"archive")
                result, _ = run_step(check, env, cwd=workspace)
                self.assertEqual(result.returncode, status, result.stdout + result.stderr)
                if status:
                    self.assertIn("::error title=Unexpected archives::", result.stdout)

    def test_a_failed_attestation_says_which_permissions_it_needs(self):
        explain = self.attest_step("Explain a failed attestation")
        self.assertEqual(explain.get("if"), "${{ failure() && steps.attest.outcome == 'failure' }}")
        result, _ = run_step(explain, {})
        self.assertEqual(result.returncode, 0, result.stderr)
        for named in ("id-token: write", "attestations: write", "attest-provenance: false"):
            self.assertIn(named, result.stdout)


if __name__ == "__main__":
    unittest.main()
