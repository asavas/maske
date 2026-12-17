#!/usr/bin/env python3
"""Generate GitHub release notes from the project changelog."""

import argparse
import re
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CHANGELOG_FILE = ROOT / "CHANGELOG.md"
VERSION_FILE = ROOT / "maske" / "__init__.py"

PEP440_VERSION = re.compile(
    r"(?i)^(?:[0-9]+!)?[0-9]+(?:\.[0-9]+)*"
    r"(?P<pre>[-_.]?(?:alpha|a|beta|b|preview|pre|c|rc)[-_.]?[0-9]*)?"
    r"(?:(?:-(?:[0-9]+))|(?:[-_.]?(?:post|rev|r)[-_.]?[0-9]*))?"
    r"(?:[-_.]?dev[-_.]?[0-9]*)?"
    r"(?:\+[a-z0-9]+(?:[-_.][a-z0-9]+)*)?$"
)
VERSION_ASSIGNMENT = re.compile(
    r"""(?m)^\s*__version__\s*=\s*(['"])([^'"]+)\1\s*$"""
)


class ReleaseNotesError(Exception):
    def __init__(self, message, exit_code=1):
        super().__init__(message)
        self.exit_code = exit_code


def validate_tag(tag):
    if not tag.startswith("v") or not PEP440_VERSION.fullmatch(tag[1:]):
        raise ReleaseNotesError(
            f"Invalid release tag {tag!r}: expected v followed by a PEP 440 version.",
            2,
        )
    return tag[1:]


def read_version(version_file):
    source = version_file.read_text(encoding="utf-8")
    match = VERSION_ASSIGNMENT.search(source)
    if match is None:
        raise ReleaseNotesError(f"Could not find __version__ assignment in {version_file}.")
    return match.group(2)


def changelog_section(changelog_file, version):
    lines = changelog_file.read_text(encoding="utf-8").splitlines()
    heading = re.compile(rf"^## \[{re.escape(version)}\](?:\s+-.*)?$")
    start = next((i for i, line in enumerate(lines) if heading.fullmatch(line)), None)
    if start is None:
        raise ReleaseNotesError(f"CHANGELOG.md has no section for version {version}.")

    end = next(
        (i for i in range(start + 1, len(lines)) if re.match(r"^## \[", lines[i])),
        len(lines),
    )
    if "YYYY-MM-DD" in lines[start]:
        raise ReleaseNotesError(f"CHANGELOG.md section for version {version} still has a YYYY-MM-DD date.")
    content = "\n".join(lines[start + 1:end]).strip()
    if not content:
        raise ReleaseNotesError(f"CHANGELOG.md section for version {version} is empty.")
    return content


def generate_notes(tag, changelog_file=None, version_file=None):
    version = validate_tag(tag)
    parsed_version = PEP440_VERSION.fullmatch(version)
    changelog_file = changelog_file or CHANGELOG_FILE
    version_file = version_file or VERSION_FILE
    package_version = read_version(version_file)
    if version != package_version:
        raise ReleaseNotesError(
            f"Release tag {tag} does not match package version {package_version!r}."
        )
    prerelease = bool(parsed_version.group("pre")) or "dev" in version.lower()
    return changelog_section(changelog_file, version), prerelease


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", required=True, help="Release tag, such as v0.1.0")
    parser.add_argument("--out", type=Path, help="Write notes to this file instead of stdout")
    parser.add_argument("--github-output", type=Path, help="Append release metadata to this file")
    args = parser.parse_args(argv)

    try:
        notes, prerelease = generate_notes(args.tag)
        if args.out:
            args.out.write_text(notes + "\n", encoding="utf-8")
        else:
            print(notes)
        if args.github_output:
            with args.github_output.open("a", encoding="utf-8") as output:
                output.write(f"prerelease={'true' if prerelease else 'false'}\n")
    except (OSError, ReleaseNotesError) as error:
        print(f"release_notes.py: error: {error}", file=sys.stderr)
        return error.exit_code if isinstance(error, ReleaseNotesError) else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
