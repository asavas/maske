# Releasing

Releases are published as wheel assets.

## Prepare a release

1. Update `__version__` in `maske/__init__.py` using SemVer. Before 1.0, a minor `0.Y` release may contain incompatible changes.
2. Move the relevant entries from `[Unreleased]` in `CHANGELOG.md` into a new `## [X.Y.Z] - YYYY-MM-DD` section. Replace the date placeholder with the release date before tagging.
3. Commit the version and changelog updates.
4. Create and push an annotated version tag:

   ```bash
   git tag -a vX.Y.Z -m "vX.Y.Z"
   git push origin vX.Y.Z
   ```

## What the workflow does

The release workflow runs the test suite, checks that the tag matches the package version, extracts the matching changelog section, builds the source distribution and wheel, and installs the wheel in a clean virtual environment for smoke tests. It then creates a GitHub Release with the built files and changelog notes. Pre-release and development versions (a, b, rc, dev) are published as prereleases.

If a release run fails, correct the cause and delete the failed tag from the remote and local repository before retrying with the same version tag. Do not retry until the release workflow's cause is resolved.
