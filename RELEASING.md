# Releasing

Releases are published as wheel assets on GitHub Releases and as a container image, `ghcr.io/asavas/maske:X.Y.Z`.

## Prepare a release

1. Update `__version__` in `maske/__init__.py` using SemVer, and the same version in the Helm chart (`version` and `appVersion` in `Chart.yaml`, `image.tag` in `values.yaml`). Before 1.0, a minor `0.Y` release may contain incompatible changes.
2. Move the relevant entries from `[Unreleased]` in `CHANGELOG.md` into a new `## [X.Y.Z] - YYYY-MM-DD` section. Replace the date placeholder with the release date before tagging.
3. Commit the version and changelog updates.
4. Create and push an annotated version tag:

   ```bash
   git tag -a vX.Y.Z -m "vX.Y.Z"
   git push origin vX.Y.Z
   ```

## What the workflow does

The release workflow runs the test suite, checks that the tag matches the package version, extracts the matching changelog section, builds the source distribution and wheel, and installs the wheel in a clean virtual environment for smoke tests. Before the GitHub Release, a separate job builds the container image with the `postgres` and `otel` extras, starts it with the Helm chart's restrictions (`scripts/smoke_image.sh`), pushes it to `ghcr.io/asavas/maske` for linux/amd64 and checks that it can be pulled without signing in. There is no `latest` tag. The workflow then creates a GitHub Release with the built files and changelog notes. Pre-release and development versions (a, b, rc, dev) are published as prereleases.

If only the public pull check fails, make the package public in its GitHub settings (this cannot be undone) and re-run the failed jobs; the tag stays.

If a release run fails for another reason, correct the cause and delete the failed tag from the remote and local repository before retrying with the same version tag. Do not retry until the release workflow's cause is resolved. If the image was already pushed, the retry replaces it.

The image also contains Debian and Python packages. When one of them needs a security fix, publish a patch release even if the code has not changed.
