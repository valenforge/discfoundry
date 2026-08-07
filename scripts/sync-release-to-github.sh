#!/usr/bin/env bash

set -euo pipefail

readonly RELEASE_TAG="${1:-v0.2.0}"
readonly SOURCE_REPO="${SOURCE_REPO:-gitea@192.168.50.86:sean_kennedy/discfoundry.git}"
readonly GITHUB_REPO="${GITHUB_REPO:-git@github.com:valenforge/discfoundry.git}"
readonly GITHUB_BRANCH="${GITHUB_BRANCH:-main}"
readonly GITHUB_USERNAME="${GITHUB_USERNAME:-valenforge}"
readonly IMAGE_REPO="${IMAGE_REPO:-ghcr.io/valenforge/discfoundry}"
readonly IMAGE_TAG="${RELEASE_TAG#v}"
readonly WORKTREE="$(mktemp -d "${TMPDIR:-/tmp}/discfoundry-github-sync.XXXXXX")"

cleanup() {
  rm -rf "$WORKTREE"
}
trap cleanup EXIT

if [[ -z "${GITHUB_TOKEN:-}" ]]; then
  printf 'error: set GITHUB_TOKEN to a GitHub token with package write access\n' >&2
  exit 1
fi

echo "Cloning $RELEASE_TAG from $SOURCE_REPO"
git clone --branch "$RELEASE_TAG" --single-branch "$SOURCE_REPO" "$WORKTREE"

if [[ "$(git -C "$WORKTREE" rev-parse HEAD)" != "$(git -C "$WORKTREE" rev-parse "$RELEASE_TAG^{commit}")" ]]; then
  printf 'error: checkout is not at %s\n' "$RELEASE_TAG" >&2
  exit 1
fi

echo "Setting origin to $GITHUB_REPO"
git -C "$WORKTREE" remote set-url origin "$GITHUB_REPO"

source_tree="$(git -C "$WORKTREE" rev-parse "$RELEASE_TAG^{tree}")"
snapshot_commit="$(printf 'Release %s snapshot\n' "$RELEASE_TAG" | git -C "$WORKTREE" commit-tree "$source_tree")"
git -C "$WORKTREE" tag -a -f "$RELEASE_TAG" -m "Release $RELEASE_TAG" "$snapshot_commit"

echo "Force-pushing history-free $RELEASE_TAG to $GITHUB_REPO"
git -C "$WORKTREE" push --force origin \
  "$snapshot_commit:refs/heads/$GITHUB_BRANCH" \
  "refs/tags/$RELEASE_TAG"

echo "Published history-free $RELEASE_TAG to $GITHUB_REPO"

echo "Logging in to ghcr.io as $GITHUB_USERNAME"
printf '%s\n' "$GITHUB_TOKEN" | docker login ghcr.io \
  --username "$GITHUB_USERNAME" \
  --password-stdin

echo "Building $IMAGE_REPO:$IMAGE_TAG"
docker build --pull \
  -t "$IMAGE_REPO:$IMAGE_TAG" \
  -t "$IMAGE_REPO:latest" \
  "$WORKTREE"

echo "Pushing $IMAGE_REPO:$IMAGE_TAG"
docker push "$IMAGE_REPO:$IMAGE_TAG"

echo "Pushing $IMAGE_REPO:latest"
docker push "$IMAGE_REPO:latest"
