"""Tests for the crates.io version helpers in release.yaml.

release.yaml defines ``published_version`` and ``version_gt`` in three jobs:
verify, the workspace plan and the per-crate release. A reusable workflow
cannot share shell functions across jobs without another checkout or an
unpinned action, so the copies stay, and this test fails when they drift.
It also runs the jq ranking and the comparison on version lists with
pre-releases, build metadata and yanked versions, and runs the index lookup
against a fake curl: only "never published" may read as a new crate.
"""

import json
import os
import re
import subprocess
import textwrap
import unittest
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "release.yaml"


def copies(name: str) -> list[str]:
    """Every definition of the shell function ``name``, dedented."""
    lines = WORKFLOW.read_text().splitlines()
    found: list[str] = []
    for index, line in enumerate(lines):
        start = re.match(rf"^(\s*){re.escape(name)}\(\) \{{", line)
        if not start:
            continue
        indent = start.group(1)
        body = [line]
        if not line.rstrip().endswith("}"):
            for following in lines[index + 1 :]:
                body.append(following)
                if following == f"{indent}}}":
                    break
        found.append(textwrap.dedent("\n".join(body)))
    return found


def ranking_program() -> str:
    match = re.search(r"jq -rs '([^']*)'", copies("published_version")[0])
    assert match, "published_version has no jq ranking"
    return match.group(1)


def latest(*versions: str, yanked: tuple[str, ...] = ()) -> str:
    """The version published_version reports for this sparse-index entry."""
    entry = "\n".join(json.dumps({"vers": v, "yanked": v in yanked}) for v in versions)
    result = subprocess.run(["jq", "-rs", ranking_program()], input=entry, capture_output=True, text=True, check=True)
    return result.stdout.strip()


def gt(a: str, b: str) -> bool:
    script = copies("version_gt")[0] + f'\nversion_gt "{a}" "{b}"'
    return subprocess.run(["bash", "-c", script], check=False).returncode == 0


class CopiesTest(unittest.TestCase):
    def test_each_helper_is_defined_three_times_and_identically(self) -> None:
        for name in ("published_version", "version_gt"):
            found = copies(name)
            self.assertEqual(len(found), 3, name)
            self.assertEqual(len(set(found)), 1, f"{name} copies differ")


class RankingTest(unittest.TestCase):
    def test_release_ranks_above_its_pre_release(self) -> None:
        self.assertEqual(latest("1.0.0-rc.1", "1.0.0"), "1.0.0")
        self.assertEqual(latest("1.0.0", "1.0.0-rc.1"), "1.0.0")

    def test_newer_pre_release_ranks_above_older_release(self) -> None:
        self.assertEqual(latest("0.9.0", "1.0.0-rc.1"), "1.0.0-rc.1")
        self.assertEqual(latest("1.0.0", "1.0.1-alpha"), "1.0.1-alpha")

    def test_numeric_parts_compare_as_numbers(self) -> None:
        self.assertEqual(latest("1.10.0", "1.9.0"), "1.10.0")
        self.assertEqual(latest("1.0.0-rc.10", "1.0.0-rc.9"), "1.0.0-rc.10")

    def test_pre_releases_follow_semver_order(self) -> None:
        self.assertEqual(latest("1.0.0-beta", "1.0.0-alpha.1", "1.0.0-alpha"), "1.0.0-beta")

    def test_build_metadata_does_not_make_a_pre_release(self) -> None:
        self.assertEqual(latest("1.0.0-rc.1", "1.0.0+build-7"), "1.0.0+build-7")

    def test_yanked_versions_are_ignored(self) -> None:
        self.assertEqual(latest("1.0.0", "2.0.0", yanked=("2.0.0",)), "1.0.0")


class VersionGtTest(unittest.TestCase):
    def test_release_is_greater_than_its_pre_release(self) -> None:
        self.assertTrue(gt("1.0.0", "1.0.0-rc.1"))
        self.assertFalse(gt("1.0.0-rc.1", "1.0.0"))

    def test_equal_versions_are_not_greater(self) -> None:
        self.assertFalse(gt("1.0.0", "1.0.0"))
        self.assertFalse(gt("1.0.0+build.2", "1.0.0+build.1"))

    def test_numeric_parts_compare_as_numbers(self) -> None:
        self.assertTrue(gt("1.10.0", "1.9.0"))
        self.assertTrue(gt("1.0.0-rc.10", "1.0.0-rc.9"))
        self.assertFalse(gt("0.9.9", "1.0.0-rc.1"))


# A stand-in for curl that writes FAKE_BODY to the -o file and prints FAKE_STATUS
# as the HTTP code, the way published_version calls it.
FAKE_CURL = textwrap.dedent(
    """
    curl() {
      local out=""
      while [ "$#" -gt 0 ]; do
        case "$1" in -o) out="$2"; shift 2 ;; *) shift ;; esac
      done
      printf '%s' "$FAKE_BODY" > "$out"
      printf '%s' "$FAKE_STATUS"
    }
    """
)


def lookup(status: str, body: str = "") -> subprocess.CompletedProcess:
    """published_version for one crate, against an index that answers status and body."""
    script = FAKE_CURL + copies("published_version")[0] + '\npublished_version "some-crate"'
    env = {**os.environ, "FAKE_STATUS": status, "FAKE_BODY": body}
    return subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, check=False)


def bash_major() -> int:
    result = subprocess.run(["bash", "-c", "echo ${BASH_VERSINFO[0]}"], capture_output=True, text=True, check=False)
    return int(result.stdout.strip() or 0)


@unittest.skipUnless(bash_major() >= 4, "published_version needs bash 4 or later, as on the release runners")
class LookupTest(unittest.TestCase):
    def test_an_entry_that_cannot_be_read_fails_instead_of_reading_as_new(self) -> None:
        result = lookup("200", "<html>not an index entry</html>")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")

    def test_a_crate_never_published_reads_as_new(self) -> None:
        result = lookup("404")
        self.assertEqual((result.returncode, result.stdout), (0, ""))

    def test_any_other_answer_fails(self) -> None:
        for status in ("000", "403", "503"):
            self.assertNotEqual(lookup(status).returncode, 0, status)


if __name__ == "__main__":
    unittest.main()
