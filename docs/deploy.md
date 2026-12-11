# Deployment on Scaleway

The public Govbot at https://gov-bot.org runs on Scaleway Serverless in fr-par, project Gov-bot.
Every resource is declared in [`deploy/scaleway/`](../deploy/scaleway/) (OpenTofu, Scaleway
provider), and CI applies it on every merge to main. The language model runs at Scaleway
Generative APIs in the same region. The decisions are on issues #8 and #75.

## Layout

All containers and jobs run one image, `govbot:<commit sha>`, from the project's Container
Registry. The SQLite files sync through one private Object Storage bucket (`GOVBOT_STORE_URL`, see
"Object storage" in [architecture.md](architecture.md)), so nothing keeps a volume.

| Name | Kind | Command | Size |
| --- | --- | --- | --- |
| web | container, public, gov-bot.org | `govbot-web --host 0.0.0.0 --port 8000` | 512 MB, 0.28 vCPU |
| backend | container, private | `govbot-backend --host 0.0.0.0 --port 8080 --facts-every 3600` | 2 GB, 1.12 vCPU, 3 GB disk |
| votes-refresh | job, cron `5 * * * *` | `govbot-parliament-index --country nl refresh` | 1 GB, 0.5 vCPU |
| laws-refresh | job, cron `15 3 * * *` | `govbot-laws-index --country nl refresh` | 1 GB, 0.5 vCPU |
| eu-laws-refresh | job, cron `45 3 * * *` | `govbot-laws-index --country eu refresh` | 1 GB, 0.5 vCPU |
| laws-index, votes-index, eu-laws-index | job, no cron | `govbot-…-index --country … build` | 1 GB, 0.5 vCPU |

backend holds the four MCP servers (nl and eu laws and parliament) on one port, at
`/nl/laws/mcp`, `/nl/parliament/mcp`, `/eu/laws/mcp` and `/eu/parliament/mcp`, with `/healthz` for
Scaleway's probes, and runs the facts agent every hour in the same container. One container
instead of five keeps the always-on cost down (issue #75). Local compose keeps one service each.

Both containers run with `min_scale` and `max_scale` 1: always warm. web keeps its rate limits in
memory, and backend is the only writer of `facts.sqlite`, so each may run only once. The cron times
are Europe/Amsterdam.

**Private network.** Both containers join one Private Network. backend has no public endpoint,
only a private one (`http://<container id>.<private network id>.internal`), so the one way in from
outside is web's rate-limited `/mcp/laws` and `/mcp/parliament` proxy. web finds the servers
through `GOVBOT_LAWS_URL`, `GOVBOT_PARLIAMENT_URL`, `GOVBOT_EU_LAWS_URL` and
`GOVBOT_EU_PARLIAMENT_URL`, which tofu sets to backend's paths.

**Sizes.** Memory and vCPU come in pairs (512 MB with 0.28 vCPU, 2 GB with 1.12 vCPU), and the
ephemeral disk (at least 1 GB, at most 24 GB) is free, with a maximum that grows with memory.
Locally each server uses 65 to 150 MB of memory, so 2 GB leaves room to spare. backend's disk
holds the three indexes (laws 650 MB, votes 125 MB, EU 40 MB) and `facts.sqlite`, plus a new copy
of the laws index beside the old one while it downloads: about 1.5 GB, so it gets 3 GB. Scaleway
does not publish the disk maximum per memory size; if an apply refuses 3 GB, lower it to 2 GB,
which still holds the swap. Jobs get 2 GB disk (their maximum is 10 GB).

**The store key.** An IAM application of its own (`govbot-store`), whose API key the containers
and jobs get as `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`. IAM lets it list buckets only; the
bucket policy of the store bucket gives it its objects, so it cannot read the state bucket. The
policy also names the key tofu runs with, so tofu keeps managing the bucket. Containers get the
secret as a secret environment variable, jobs from Secret Manager.

## Bootstrap

Once, by the maintainer, with the `scw` CLI and OpenTofu installed:

1. **The deploy key.** In the Scaleway console, an IAM application `govbot-deploy` with a policy of
   two rules: `AllProductsFullAccess` on the Gov-bot project, and `IAMManager` on the organization
   (tofu makes the store application, its policy and its key). Then an API key for it, with
   Gov-bot as its default project.
2. **The state bucket**, with versioning, so a broken state can be restored:

   ```sh
   scw object bucket create name=govbot-tofu-state-b05dbfee region=fr-par \
     project-id=b05dbfee-17f5-42b2-8b7f-f2980fae04ab enable-versioning=true
   ```

3. **GitHub secrets** (Settings, Secrets and variables, Actions): `SCW_ACCESS_KEY` and
   `SCW_SECRET_KEY` (the deploy key), and `GOVBOT_LLM_API_KEY` (a Generative APIs key). Leave the
   variable `GOVBOT_DOMAIN` unset for now.
4. **The first deploy**: merge to main, or re-run the CI workflow of the latest main commit. CI
   makes the registry, pushes the image, and applies everything else. Until the secrets are set,
   the deploy job skips with a notice and stays green.

`tofu apply` by hand does the same; it needs the deploy key in `SCW_ACCESS_KEY` and
`SCW_SECRET_KEY`, the same key in `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` for the state
bucket, and:

```sh
tofu -chdir=deploy/scaleway init
tofu -chdir=deploy/scaleway apply -var image_tag=<sha> \
  -var llm_api_key=... -var deploy_access_key="$SCW_ACCESS_KEY"
```

Add `-var domain=gov-bot.org` exactly when the repository variable `GOVBOT_DOMAIN` is set, so a
manual apply keeps the domain that CI attached (see "DNS at TransIP").

The image `<sha>` must be in the registry: CI pushes every commit on main.

## First run

After the first deploy, build the three indexes once, with the same environment as above:

```sh
deploy/scaleway/first-run.sh
```

It starts the laws, votes and EU laws builds side by side and waits for them: EU laws about three
minutes, laws about 15, votes about an hour. The servers pick each file up from the bucket within
`GOVBOT_STORE_EVERY` minutes (10). Until then `search_laws` answers `internal` and vote counts are
empty. After that the refresh jobs keep the indexes current; facts writes its first facts within the
hour.

## DNS at TransIP

`tofu output dns_record` prints the record, such as
`gov-bot.org. ALIAS <web container host>.`. At TransIP, set it on the apex (`@`, type ALIAS) and,
if wanted, `www` as a CNAME to the same host. Once it resolves, set the repository variable
`GOVBOT_DOMAIN` to `gov-bot.org` and re-run the deploy: tofu attaches the domain to web (Scaleway
issues the certificate) and sets `GOVBOT_PUBLIC_URL` to `https://gov-bot.org`. Before that, web
answers at the address `tofu output web_url` prints, and the developers page shows that origin.

## Settings

tofu sets every setting; the table names the ones that differ from the defaults.

| Setting | Containers | Value |
| --- | --- | --- |
| `GOVBOT_STORE_URL` | both, and the jobs | `s3://govbot-store-b05dbfee` |
| `GOVBOT_STORE_ENDPOINT` | both, and the jobs | `https://s3.fr-par.scw.cloud` |
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | both, and the jobs | the store key (secret) |
| `GOVBOT_AGENT` | web | `govbot.agent:answer` |
| `GOVBOT_LAWS_URL`, `GOVBOT_PARLIAMENT_URL` | web | backend's `/nl/laws/mcp` and `/nl/parliament/mcp` |
| `GOVBOT_LAWS_URL`, `GOVBOT_PARLIAMENT_URL` | backend | the same paths on `http://localhost:8080`, for the facts agent |
| `GOVBOT_EU_LAWS_URL`, `GOVBOT_EU_PARLIAMENT_URL` | web | backend's `/eu/laws/mcp` and `/eu/parliament/mcp` |
| `GOVBOT_FACTS_DB` | both | `/facts/facts.sqlite` |
| `GOVBOT_PUBLIC_URL` | web | `https://gov-bot.org` once `GOVBOT_DOMAIN` is set |
| `GOVBOT_TRUSTED_PROXIES` | web | `0.0.0.0/0,::/0` (see below) |
| `GOVBOT_LLM_BASE_URL` | both | `https://api.scaleway.ai/v1` |
| `GOVBOT_LLM_MODEL` | both | `mistral-medium-3.5-128b` |
| `GOVBOT_LLM_API_KEY` | both | the GitHub secret `GOVBOT_LLM_API_KEY` (secret) |

**Client address.** Every request reaches web through Scaleway's edge, which adds the client's
address as the last `X-Forwarded-For` entry (and sets `X-Real-IP`). Scaleway documents no address
range for its edge, and web has no other way in (no private endpoint), so web trusts every peer
as the proxy and takes the last `X-Forwarded-For` entry, which the edge wrote. Check after the first
deploy that two visitors from different addresses count apart; if the edge adds a hop of its own,
the last entry is that hop, and `trusted_proxies` needs its range instead.

## What a merge does

On a push to main, after the tests, the image build and the accessibility check pass, CI:

1. `publish`: builds the image and pushes `ghcr.io/felixfaassen/govbot:<sha>` and `:latest`.
2. `deploy`:
   - skips with a notice, green, when `SCW_ACCESS_KEY`, `SCW_SECRET_KEY` or
     `GOVBOT_LLM_API_KEY` is not set, and when main has moved past this commit, so an older commit
     never deploys over a newer one (deploys also queue one at a time);
   - applies the registry, copies the image there as `govbot:<sha>`, and runs
     `tofu apply -auto-approve` with `image_tag=<sha>`.

A changed image tag redeploys a container on apply (the provider's `deploy` setting is deprecated
and does nothing). Scaleway starts the new instance and stops the old one once the new one passes
its health check, so a failed start keeps the old version running. The jobs run the new image from
their next run.

For a moment old and new instances run side by side. For the servers in backend that is harmless,
as they only read. web's rate limits start from zero in the new instance. The facts agent in
backend is the one writer that can overlap itself: the new instance downloads `facts.sqlite` when
it starts, so if the old one is in the middle of a run and uploads after that, the next upload from
the new one overwrites it. That
loses at most one hourly facts run; the candidates come back in the next run, as it looks two days
back.

## Roll back

Apply an older commit's image, which is still in the registry:

```sh
tofu -chdir=deploy/scaleway apply -var image_tag=<older sha> ...
```

with the variables of "Bootstrap". The next merge deploys its own commit again; to stay on the
old version, revert on main instead, which deploys like any merge.

## Cost

An estimate from Scaleway's public prices for fr-par (December 2026), excluding VAT. Containers
and jobs pay €0.00001 per vCPU-second and €0.000002 per GB-second, with 200,000 vCPU-s and
400,000 GB-s free a month; an instance kept warm by `min_scale` pays for its whole allocation.
A month is 730 hours (2,628,000 seconds).

| Item | Basis | € a month |
| --- | --- | --- |
| Containers, vCPU | 1.4 vCPU always on (backend 1.12, web 0.28): 3,679,200 vCPU-s, minus 200,000 free | 34.79 |
| Containers, memory | 2.5 GB always on (backend 2 GB, web 512 MB): 6,570,000 GB-s, minus 400,000 free | 12.34 |
| Jobs | votes hourly (about 2 minutes), laws and EU daily: about 55,000 vCPU-s and 110,000 GB-s, inside the free tier | 0.00 |
| Object Storage | about 1 GB (the indexes, facts, the state) at €0.016 per GB | 0.02 |
| Container Registry | private, €0.027 per GB; a few GB of images, as layers are shared between tags | 0.10 |
| Secret Manager | one secret version | 0.05 |
| VPC and Private Network | free | 0.00 |
| Ephemeral disk, traffic | free | 0.00 |
| **Total** | | **about 47** |

The model calls are billed per use on top. vCPU is most of the cost, as the memory and vCPU pairs
are fixed; six containers, one per server, came to about €77.
