# Deployment on Sliplane

The public Govbot at https://gov-bot.org runs on [Sliplane](https://sliplane.io): one server, one
project, nine services from one image, deployed by CI on every merge to main. The language model
runs at Scaleway Generative APIs. The decisions are on issues #8 and #75.

## Layout

One server, so that the services reach each other on Sliplane's private network
(`<service>.internal`, same server only) and share volumes (server-bound). Server: Medium (3 vCPU,
4 GB RAM, 20 GB disk) in Germany, billed monthly.

Every service runs `ghcr.io/felixfaassen/govbot:<commit sha>` with the command below.

| Service | Exposure | Command | Volumes |
| --- | --- | --- | --- |
| web | public HTTP, gov-bot.org, health check `/` | `govbot-web --host 0.0.0.0 --port 8000` | facts:/facts |
| laws | private | `govbot-laws --country nl --http --host 0.0.0.0 --port 8001` | laws-index:/data |
| parliament | private | `govbot-parliament --country nl --http --host 0.0.0.0 --port 8002` | votes-index:/data |
| eu-laws | private | `govbot-laws --country eu --http --host 0.0.0.0 --port 8003` | eu-index:/data |
| eu-parliament | private | `govbot-parliament --country eu --http --host 0.0.0.0 --port 8004` | |
| facts | private | `govbot-facts --country nl --every 3600` | laws-index:/data, facts:/facts |
| laws-refresh | private | `sh -c "while true; do govbot-laws-index --country nl refresh && sleep 86400 || sleep 600; done"` | laws-index:/data |
| votes-refresh | private | `sh -c "while true; do govbot-parliament-index --country nl refresh && sleep 3600 || sleep 600; done"` | votes-index:/data |
| eu-laws-refresh | private | `sh -c "while true; do govbot-laws-index --country eu refresh && sleep 86400 || sleep 600; done"` | eu-index:/data |

The four volumes are laws-index, votes-index, eu-index and facts. A refresh on an empty index
builds it and resumes an interrupted build, so the refreshers do the first builds (laws about 15
minutes, votes about an hour, EU about three minutes); until then `search_laws` answers `internal`
and vote counts are empty. Sliplane has no one-off jobs; `sliplane ssh` opens a shell in a service
for a manual run.

The public MCP endpoints `/mcp/laws` and `/mcp/parliament` come from the web service, which applies
the rate limit and passes each request to the laws or parliament service (see "Public endpoints and
self-hosting" in [architecture.md](architecture.md)). Sliplane gives one domain per service, so the
website is the only public service.

## Settings

web:

| Setting | Value |
| --- | --- |
| `PORT` | `8000` |
| `GOVBOT_AGENT` | `govbot.agent:answer` |
| `GOVBOT_LAWS_URL` | `http://laws.internal:8001/mcp` |
| `GOVBOT_PARLIAMENT_URL` | `http://parliament.internal:8002/mcp` |
| `GOVBOT_EU_LAWS_URL` | `http://eu-laws.internal:8003/mcp` |
| `GOVBOT_EU_PARLIAMENT_URL` | `http://eu-parliament.internal:8004/mcp` |
| `GOVBOT_FACTS_DB` | `/facts/facts.sqlite` |
| `GOVBOT_TRUSTED_PROXIES` | Sliplane's proxy addresses (see "After the first deploy") |
| `GOVBOT_PUBLIC_URL` | `https://gov-bot.org` (no trailing slash; the address the developers page shows) |
| `GOVBOT_LLM_BASE_URL` | `https://api.scaleway.ai/v1` |
| `GOVBOT_LLM_MODEL` | `mistral-medium-3.5-128b` |
| `GOVBOT_LLM_API_KEY` | secret: the Scaleway key |

facts: `GOVBOT_LAWS_URL`, `GOVBOT_PARLIAMENT_URL` and `GOVBOT_FACTS_DB` as for web, and the three
`GOVBOT_LLM_*` settings. The other services need no settings.

The Scaleway key is a dedicated API key with only Generative APIs rights. It is set by hand in the
Sliplane dashboard as a secret variable and appears nowhere else.

## Deploys

On a push to main, after the tests, the image build and the accessibility check pass, CI:

1. `publish`: builds the image and pushes `ghcr.io/felixfaassen/govbot:<sha>` and `:latest` with
   the workflow's own `GITHUB_TOKEN`.
2. `deploy`: calls each service's deploy hook with the new tag
   (`curl --get --data-urlencode tag=<sha> <hook>`). The hooks are in the repository secret
   `SLIPLANE_DEPLOY_HOOKS`, one URL per line, nine lines. The job prints only a hook's number, and
   skips when the secret is empty.

A failed deploy keeps the previous version running. Services with a volume stop briefly during a
deploy while the volume moves to the new container.

A deploy hook URL deploys its service to anyone who has it: keep it in the secret only, and rotate
it in the service settings when it leaks.

## Setup by hand

1. Sliplane: payment method on the team.
2. Project `govbot`, server `govbot-ger`, the four volumes and the nine services from the table
   (Claude can create these with the Sliplane MCP, after a go).
3. Scaleway: a Generative APIs key, set as `GOVBOT_LLM_API_KEY` on web and facts.
4. GitHub: after the first `publish`, set the package `govbot` to public (Package settings, Change
   visibility), so Sliplane pulls it without a registry credential.
5. GitHub: the nine deploy hook URLs, one per line, in the repository secret
   `SLIPLANE_DEPLOY_HOOKS`.
6. DNS for gov-bot.org: add the domain to the web service, then at the registrar the apex `@` as
   ALIAS/ANAME to the web service's `*.sliplane.app` host, or A and AAAA records with the
   addresses Sliplane shows in the domain settings. `www`, if wanted, as a CNAME.

## After the first deploy

- **Client address.** Check that requests reach web with `X-Forwarded-For` from Sliplane's proxy
  and from which addresses, then set `GOVBOT_TRUSTED_PROXIES` to them. Until then every visitor
  counts as the proxy's address and shares one limit.
- **Volumes.** The image runs as uid 10001: check that `/data` and `/facts` are writable on the new
  volumes (the refresher logs show it).
- **Private services.** The refreshers and facts serve no HTTP: check that Sliplane keeps them
  running.
- **Streaming.** Call `/mcp/laws` through gov-bot.org with `tools/list` and one `tools/call`, and
  ask a question in the chat: both stream through Sliplane's proxy.
- **Internal names.** Check the internal hostnames in each service's settings against the URLs
  above.

## Cost

EUR 28.80 a month excluding VAT for the server; volumes, their daily backups and traffic come with
it. Scaleway bills the model calls per use.
