# Launch checklist

The steps around making the repository public and launching gov-bot.org. The repository went
public on 2026-12-11 and gov-bot.org runs on Scaleway (a soft launch).
[maintaining.md](maintaining.md) describes the settings as they are now.

## Repository settings

- [x] The repository public.
- [x] **A ruleset on `main`:** a pull request before merging, the status checks `python`,
  `image`, `accessibility` and `pr-title`, no force push and no deletion.
- [x] **A ruleset on tags `v*`:** only the repository admin creates, updates or deletes them.
- [x] **An environment `production`** for `main` and `v*` only, with the deploy secrets
  (`SCW_ACCESS_KEY`, `SCW_SECRET_KEY`, `GOVBOT_STORE_ACCESS_KEY`, `GOVBOT_STORE_SECRET_KEY`,
  `GOVBOT_LLM_API_KEY`), and the `deploy` job in `.github/workflows/deploy.yml` pointed at it.
- [x] **Private vulnerability reporting** on (Settings, Code security), as
  [SECURITY.md](../SECURITY.md) promises.
- [x] **Secret scanning** with push protection.
- [ ] **The community profile complete** (Insights, Community standards): description, README,
  code of conduct, contributing guide, licence, security policy, issue templates and pull request
  template.

## The maintainer's tasks

- [x] Mail to any address @gov-bot.org reaches the maintainer, so `conduct@gov-bot.org`, as
  [CODE_OF_CONDUCT.md](../CODE_OF_CONDUCT.md) names it, works.
- [ ] The package `ghcr.io/felixfaassen/govbot` public (Package settings, Change visibility), so
  anyone can pull the image; the deployment pulls from its own Scaleway registry.
- [x] The Scaleway Bootstrap in [docs/deploy.md](deploy.md): the deploy key on project Gov-bot
  only, the store key, the state bucket and its policy, the GitHub secrets and variables, and the
  first deploy.
- [x] DNS at TransIP and the repository variable `GOVBOT_DOMAIN`: gov-bot.org answers.
- [ ] First run in [docs/deploy.md](deploy.md): the three indexes built once.
- [ ] After the first deploy: two visitors from different addresses count apart in the rate limit
  (docs/deploy.md, "Client address"). Measured: the edge puts the client third from the right in
  `X-Forwarded-For`, after two hops in `100.64.0.0/10`; v0.1.1 skips those. After that deploy the
  `untrusted_proxy` warning showed the peer: a local proxy on loopback (`127.0.0.1`). v0.1.2 trusts
  loopback too. Still to check live.
- [x] At launch, update the README, [docs/running.md](running.md) and the rest of the docs to say
  gov-bot.org is live, and list the public MCP endpoints `/mcp/laws`, `/mcp/parliament` and
  `/mcp/council` as available.
