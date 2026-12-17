import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import release_notes


class ReleaseNotesTest(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.root = Path(self.tempdir.name)
        self.changelog = self.root / "CHANGELOG.md"
        self.version_file = self.root / "__init__.py"
        self.version_file.write_text('__version__ = "0.1.0"\n', encoding="utf-8")

    def write_changelog(self, content):
        self.changelog.write_text(content, encoding="utf-8")

    def run_cli(self, *args):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            patch.object(release_notes, "CHANGELOG_FILE", self.changelog),
            patch.object(release_notes, "VERSION_FILE", self.version_file),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            status = release_notes.main(list(args))
        return status, stdout.getvalue(), stderr.getvalue()

    def test_matching_tag_extracts_release_section(self):
        self.write_changelog(
            "## [Unreleased]\n\n## [0.1.0] - 2026-01-02\n\n### Added\n\n- A feature.\n"
            "\n## [0.0.9] - 2025-01-01\n\n- Older change.\n"
        )
        status, stdout, stderr = self.run_cli("--tag", "v0.1.0")
        self.assertEqual(status, 0)
        self.assertEqual(stdout, "### Added\n\n- A feature.\n")
        self.assertEqual(stderr, "")

    def test_mismatched_tag_fails(self):
        self.write_changelog("## [0.2.0] - 2026-01-02\n\n- A feature.\n")
        status, _, stderr = self.run_cli("--tag", "v0.2.0")
        self.assertEqual(status, 1)
        self.assertIn("does not match package version", stderr)

    def test_invalid_tag_exits_two(self):
        self.write_changelog("")
        status, _, stderr = self.run_cli("--tag", "0.1.0")
        self.assertEqual(status, 2)
        self.assertIn("Invalid release tag", stderr)

    def test_missing_section_fails(self):
        self.write_changelog("## [Unreleased]\n\n- Nothing yet.\n")
        status, _, stderr = self.run_cli("--tag", "v0.1.0")
        self.assertEqual(status, 1)
        self.assertIn("no section for version 0.1.0", stderr)

    def test_empty_section_fails(self):
        self.write_changelog("## [0.1.0] - 2026-01-02\n\n## [0.0.9] - 2025-01-01\n")
        status, _, stderr = self.run_cli("--tag", "v0.1.0")
        self.assertEqual(status, 1)
        self.assertIn("section for version 0.1.0 is empty", stderr)

    def test_date_placeholder_fails(self):
        self.write_changelog("## [0.1.0] - YYYY-MM-DD\n\n- A feature.\n")
        status, _, stderr = self.run_cli("--tag", "v0.1.0")
        self.assertEqual(status, 1)
        self.assertIn("still has a YYYY-MM-DD date", stderr)

    def test_prerelease_writes_github_output(self):
        self.version_file.write_text('__version__ = "1.0.0rc1"\n', encoding="utf-8")
        self.write_changelog("## [1.0.0rc1] - 2026-01-02\n\n- A pre-release.\n")
        output = self.root / "github-output"
        with (
            patch.object(release_notes, "CHANGELOG_FILE", self.changelog),
            patch.object(release_notes, "VERSION_FILE", self.version_file),
        ):
            status = release_notes.main(
                ["--tag", "v1.0.0rc1", "--out", str(self.root / "notes.md"),
                 "--github-output", str(output)]
            )
        self.assertEqual(status, 0)
        self.assertEqual(output.read_text(encoding="utf-8"), "prerelease=true\n")

    def test_final_release_writes_false_github_output(self):
        self.write_changelog("## [0.1.0] - 2026-01-02\n\n- A release.\n")
        output = self.root / "github-output"
        status, _, _ = self.run_cli(
            "--tag", "v0.1.0", "--github-output", str(output)
        )
        self.assertEqual(status, 0)
        self.assertEqual(output.read_text(encoding="utf-8"), "prerelease=false\n")

    def test_last_section_runs_to_end_of_file(self):
        self.write_changelog("## [0.1.0] - 2026-01-02\n\n- Final change.\n\nMore details.\n")
        status, stdout, _ = self.run_cli("--tag", "v0.1.0")
        self.assertEqual(status, 0)
        self.assertEqual(stdout, "- Final change.\n\nMore details.\n")


if __name__ == "__main__":
    unittest.main()
