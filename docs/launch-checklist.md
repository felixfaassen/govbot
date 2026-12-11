# Launch checklist

The steps to take once the repository is public. The repository settings only work on a public
repository on the free plan.

## Repository settings

- **Branch protection on `main`:**
  - a pull request before merging;
  - the status checks `python`, `image`, `accessibility` and `pr-title` must pass;
  - every conversation resolved;
  - no force push and no deletion.
- **An environment `production`** with the owner as required reviewer, and the `deploy` job in
  `.github/workflows/deploy.yml` pointed at it (`environment: production`), and the deploy secrets
  (`SCW_ACCESS_KEY`, `SCW_SECRET_KEY`, `GOVBOT_STORE_ACCESS_KEY`, `GOVBOT_STORE_SECRET_KEY`,
  `GOVBOT_LLM_API_KEY`) moved from repository secrets into that environment. Until then the
  workflow's first step lets only the repository owner deploy, as GitHub Free has no environment
  protection rules for a private repository.
- **Private vulnerability reporting** on (Settings, Code security), as [SECURITY.md](../SECURITY.md)
  promises.
- **The community profile complete** (Insights, Community standards): description, README, code
  of conduct, contributing guide, licence, security policy, issue templates and pull request
  template.

## The maintainer's tasks

- Done: mail to any address @gov-bot.org reaches the maintainer, so `conduct@gov-bot.org`, as
  [CODE_OF_CONDUCT.md](../CODE_OF_CONDUCT.md) names it, works.
- The package `ghcr.io/felixfaassen/govbot` public (Package settings, Change visibility), so
  anyone can pull the image; the deployment pulls from its own Scaleway registry.
- The Scaleway steps in [docs/deploy.md](deploy.md): Bootstrap (the deploy key on project Gov-bot
  only, the store key, the state bucket and its policy, the GitHub secrets and variables, and the first deploy), First run, and DNS at TransIP with the repository
  variable `GOVBOT_DOMAIN`.
- After the first deploy: two visitors from different addresses count apart in the rate limit
  (docs/deploy.md, "Client address").
- At launch, update the README, [docs/running.md](running.md) and the rest of the docs to say
  gov-bot.org is live, and list the public MCP endpoints `/mcp/laws` and `/mcp/parliament` as
  available.
