# Releasing

A release is a tag `v0.x.y` on `main`. The [release workflow](../.github/workflows/release.yml)
then builds the container image, pushes `ghcr.io/felixfaassen/govbot:0.x.y` and
`ghcr.io/felixfaassen/govbot:0.x`, and creates a GitHub release with generated notes. There is no
PyPI package yet.

The tag also deploys: the [deploy workflow](../.github/workflows/deploy.yml) checks that the
tagged commit is on `main` and deploys it to gov-bot.org (see [deploy.md](deploy.md#how-to-deploy)).
The two workflows run side by side and touch different images. The deploy uses
`ghcr.io/felixfaassen/govbot:<sha>`, which CI's `publish` job pushed for that commit when it was
merged; it waits for that image when the tag comes right after the merge. The release builds the
same commit again as `:0.x.y` and `:0.x`, for people who pull a version.

1. Bump `version` in `pyproject.toml` in a pull request, run `uv lock`, and merge it.
2. Tag the merge commit on `main` and push the tag:

   ```sh
   git switch main
   git pull
   git tag v0.2.0
   git push origin v0.2.0
   ```

The workflow stops when the tag does not match the version in `pyproject.toml`. The deploy waits
for the owner's approval in the `production` environment: open the Deploy run under Actions and
choose Review deployments, Approve and deploy.
