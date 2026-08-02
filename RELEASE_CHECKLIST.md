# DiscFoundry 0.1.0 Release Checklist

This checklist is intentionally release-facing. Complete every required item
before tagging `v0.1.0` or publishing a package/container image.

## Required gates

- [ ] Review all outstanding worktree changes and commit only intended changes.
- [ ] Confirm `pyproject.toml` version is `0.1.0`.
- [ ] Confirm the release changelog and GitHub release notes are complete.
- [ ] Confirm `LICENSE.md` and `THIRD_PARTY_NOTICES.md` are included in the
      source archive, wheel metadata, and Docker image.
- [ ] Generate a complete license report for the locked Python dependency graph.
- [ ] Verify the exact FFmpeg, HandBrake, Ubuntu, and codec licenses in the
      release image.
- [ ] Obtain and record a legal determination for redistributing MakeMKV in the
      Docker image, or remove MakeMKV from the published image and document the
      user-supplied installation path.
- [ ] Build the Docker image with the locked dependency set and inspect its
      installed versions.
- [ ] Run `uv run ruff check .`.
- [ ] Run `uv run basedpyright` and resolve errors.
- [ ] Run `uv run pytest` with coverage passing.
- [ ] Build both sdist and wheel with `uv build`.
- [ ] Install the wheel in a clean Python 3.14 environment and run
      `discfoundry --help`.
- [ ] Start a clean Docker container and verify the health endpoint.
- [ ] Verify SQLite startup and, if PostgreSQL is supported in the release,
      verify PostgreSQL startup and migration.
- [ ] Test a representative disc workflow with real MakeMKV, ffprobe, and
      HandBrake binaries.
- [ ] Test manual metadata correction, episode review, transcode retry, and
      publishing.
- [ ] Test restart recovery for at least one file-based pipeline stage.
- [ ] Verify the About page and TMDB attribution are visible in the release
      image.
- [ ] Create and push the annotated Git tag `v0.1.0`.
- [ ] Publish the GitHub release with the sdist, wheel, changelog, and source
      link.
- [ ] Publish the Docker image using an immutable version tag as well as the
      moving channel tag.

## Recommended smoke test

```bash
uv run ruff check .
uv run basedpyright
uv run pytest
uv build
docker build --pull -t discfoundry:0.1.0 .
docker run --rm discfoundry:0.1.0 discfoundry --help
```

Do not use `latest` as the only release identifier. Keep the exact image digest
and package artifacts associated with the Git tag.
