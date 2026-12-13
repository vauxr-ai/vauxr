# Contributing to Vauxr Local

Thanks for your interest in contributing! Here's what you need to know.

## Contributor License Agreement

Before your pull request can be merged, you'll need to sign the [Contributor License Agreement](CLA.md). This is handled automatically by [CLA Assistant](https://cla-assistant.io) — you'll be prompted when you open your first PR. It's a one-time step.

The CLA uses a **license grant** model: you keep your copyright, but grant the maintainer the right to use your contributions under any license (including commercial). This is what makes the open-core model sustainable.

## Getting Started

- Fork the repo and branch off `develop`
- `main` = stable releases, `develop` = integration branch
- Open PRs targeting `develop`

## Release publishing

Pushing to `main` drafts a CalVer release after CI, using the date in Portland
(`America/Los_Angeles`). Publishing that GitHub release runs the release checks
and publishes to PyPI and Docker Hub.

To publish a **missing** distribution for an already published release, open
**Actions → CI → Run workflow**, select the branch **main**, and choose:

- **target**: `pypi` or `dockerhub`. Docker Hub gets only the version tag, not
  `latest`; this workflow does not publish to GHCR.
- **release_tag**: the exact GitHub release tag, `YYYY.M.D` or `YYYY.M.D-N`
  (no leading zeroes). PyPI uses `YYYY.M.D.postN` for suffixed tags.
- **source**: leave **release-tag** selected to build from the commit behind the
  release tag. If the tag's source cannot produce the required assets (as with
  the original `2026.12.12` PyPI sdist), use **fixed-main** only after checking
  that the commit on `main` contains the fix and is suitable for that version.
  Enter `fixed-main <target> <release_tag>` in **confirmation** (for example,
  `fixed-main pypi 2026.12.12`). This builds the exact `main` commit captured at
  dispatch, not whatever is on `main` when the runner starts.

The run summary records the release tag, tag commit and actual build commit.
Manual runs do not draft releases or run the full CI suite. They still use the
`pypi` or `Production` environment, verify their build, and refuse to publish
if the registry already has that version or cannot confirm it is absent.
Docker Hub's tag check is not atomic with the push: do not publish the same tag
from another workflow or client during a run.

## Code Style

- Follow the conventions you see in the existing code
- Keep commits focused and atomic
- Write a clear commit message

## Reporting Issues

Open a GitHub Issue. Include steps to reproduce, expected vs actual behavior, and your environment.

## Questions

Open an issue or start a discussion. We're friendly.
