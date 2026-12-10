# Launch checklist

The steps to take once the repository is public. The repository settings only work on a public
repository on the free plan.

## Repository settings

- **Branch protection on `main`:**
  - a pull request before merging;
  - the status checks `python`, `image`, `accessibility` and `pr-title` must pass;
  - every conversation resolved;
  - no force push and no deletion.
- **Private vulnerability reporting** on (Settings, Code security), as [SECURITY.md](../SECURITY.md)
  promises.
- **The community profile complete** (Insights, Community standards): description, README, code
  of conduct, contributing guide, licence, security policy, issue templates and pull request
  template.

## The maintainer's tasks

- Done: mail to any address @gov-bot.org reaches the maintainer, so `conduct@gov-bot.org`, as
  [CODE_OF_CONDUCT.md](../CODE_OF_CONDUCT.md) names it, works.
- The package `ghcr.io/felixfaassen/govbot` public (Package settings, Change visibility), so
  anyone can pull the image.
- The Sliplane steps in [docs/deploy.md](deploy.md): Setup by hand and After the first deploy.
- At launch, update the README, [docs/running.md](running.md) and the rest of the docs to say
  gov-bot.org is live, and list the public MCP endpoints `/mcp/laws` and `/mcp/parliament` as
  available.
