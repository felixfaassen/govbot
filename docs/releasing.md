# Releasing

A release is a tag `v0.x.y` on `main`. The [release workflow](../.github/workflows/release.yml)
then builds the container image, pushes `ghcr.io/felixfaassen/govbot:0.x.y` and
`ghcr.io/felixfaassen/govbot:0.x`, and creates a GitHub release with generated notes. There is no
PyPI package yet.

1. Bump `version` in `pyproject.toml` in a pull request, run `uv lock`, and merge it.
2. Tag the merge commit on `main` and push the tag:

   ```sh
   git switch main
   git pull
   git tag v0.2.0
   git push origin v0.2.0
   ```

The workflow stops when the tag does not match the version in `pyproject.toml`.
