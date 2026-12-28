# Deployment on Scaleway

The public Govbot at https://gov-bot.org runs on Scaleway Serverless in fr-par, project Gov-bot.
Every resource is declared in [`deploy/scaleway/`](../deploy/scaleway/) (OpenTofu, Scaleway
provider). A merge to main publishes the image; a release tag `v*` deploys it, and the Deploy
button stays for emergencies and rollbacks. The language model runs at Scaleway Generative APIs in
the same region. The decisions are on issues #8 and #75. [maintaining.md](maintaining.md) has the
repository settings, the `production` environment and how to rotate the keys.

## Layout

The container and the jobs run one image, `govbot:<commit sha>`, from the project's Container
Registry. The SQLite files sync through one private Object Storage bucket (`GOVBOT_STORE_URL`, see
"Object storage" in [architecture.md](architecture.md)), so nothing keeps a volume.

| Name | Kind | Command | Size |
| --- | --- | --- | --- |
| govbot | container, public, gov-bot.org | `govbot-backend --web --host 0.0.0.0 --port 8080 --facts-every 3600` | 1 GB, 0.56 vCPU, 4 GB disk |
| votes-refresh | job, cron `5 * * * *` | `govbot-parliament-index --country nl refresh` | 1 GB, 0.5 vCPU |
| laws-refresh | job, cron `15 3 * * *` | `govbot-laws-index --country nl refresh` | 1 GB, 0.5 vCPU |
| eu-laws-refresh | job, cron `45 3 * * *` | `govbot-laws-index --country eu refresh` | 1 GB, 0.5 vCPU |
| council-refresh | job, cron `30 5 * * *` | `govbot-council-index --country nl refresh` | 1 GB, 0.5 vCPU |
| laws-index, votes-index, eu-laws-index, council-index | job, no cron | `govbot-…-index --country … build` | 1 GB, 0.5 vCPU |

The one container runs the website, the four MCP servers (nl and eu laws and parliament) and the
facts agent every hour, in one process, with `/healthz` for Scaleway's probes. The servers listen
on 127.0.0.1:8081 inside the container only, so the one way in from outside is the website's
rate-limited `/mcp/laws` and `/mcp/parliament` proxy on port 8080. `govbot-backend` sets
`GOVBOT_LAWS_URL`, `GOVBOT_PARLIAMENT_URL`, `GOVBOT_EU_LAWS_URL` and `GOVBOT_EU_PARLIAMENT_URL`
itself, for the website and the facts agent, so tofu leaves them out. One container keeps the
always-on cost down (issue #75); local compose keeps one service each.

The container runs with `min_scale` and `max_scale` 1: always warm, and the website keeps its rate
limits in memory and the facts agent is the only writer of `facts.sqlite`, so it may run only once.
The cron times are Europe/Amsterdam.

**Sizes.** Memory and vCPU come in fixed pairs (1 GB with 0.56 vCPU, 2 GB with 1.12 vCPU, 4 GB
with 2.24 vCPU), set by the tofu variables `memory_mb` and `cpu`, so the container scales up with
one change. Locally each server uses 65 to 150 MB of memory. The disk holds the four indexes
(laws 650 MB, votes 125 MB, EU 40 MB, council votes 118 MB) and `facts.sqlite`, plus a new copy
of the laws index beside the old one while it downloads: about 1.6 GB. Ephemeral disk is free, at
least 1 GB and at most 24,000 MiB, with a maximum tied to the allocated memory. The provider does
not check it, but the API does: at 1 GB memory (1073 MB in Scaleway's count) the disk may be at
most 4292 MB. So `disk_gb` is 4, counted in decimal GB (4000 MB); 4 GiB would be just over. More
disk needs `memory_mb` 2048 with `cpu` 1120, about €20 a month more (see Cost). Jobs get 2 GB disk
(their maximum is 10 GB).

**The council votes index.** `council-refresh` runs daily at 05:30, after Open Raadsinformatie's
nightly import: per source one page of `/api/export/changes` or a few, one request every 2 s,
about 320 requests and 20 MB, so 10 to 15 minutes. `council-index`, the one-off build, reads the
export snapshot of every source, about 1.3 GB of NDJSON, and runs only with the maintainer's go
(issue #129). The first production build, on 2026-12-12, took 18 minutes for 332 sources with
none failed: 161,224 motions and 1,077,972 member votes, in a `nl/council-votes.sqlite` of 118 MB.

**The store key.** An IAM application of its own (`govbot-store`), made by hand in the bootstrap,
whose API key the container and the jobs get as `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`.
Object Storage checks two layers, and a request needs both. IAM gives the key the permission
sets `ObjectStorageBucketsRead`, `ObjectStorageObjectsRead` and `ObjectStorageObjectsWrite` on
project Gov-bot; without the object sets every store request gets 403 AccessDenied and the
container crash-loops. Those sets cover every bucket in the project, so each bucket's policy
decides who gets in: the store bucket's policy names the store key and the deploy application (so
tofu keeps managing it), and the state bucket's policy leaves the store key out. The container gets the secret as a secret environment variable, the
jobs from Secret Manager.

## Bootstrap

Once, by the maintainer, with the `scw` CLI and OpenTofu installed. The deploy key has rights on
project Gov-bot only, so a leaked CI key cannot touch IAM or the organization's other projects;
that is why the store key is made here by hand, and tofu only uses it.

1. **The deploy key.** An IAM application `govbot-deploy` with one policy rule,
   `AllProductsFullAccess` on the Gov-bot project, and an API key for it with Gov-bot as its
   default project (the containers, jobs, registry, Object Storage, Secret Manager and the domain
   all fall under it):

   ```sh
   scw iam application create name=govbot-deploy
   scw iam policy create name=govbot-deploy application-id=<deploy application id> \
     rules.0.permission-set-names.0=AllProductsFullAccess \
     rules.0.project-ids.0=b05dbfee-17f5-42b2-8b7f-f2980fae04ab
   scw iam api-key create application-id=<deploy application id> \
     default-project-id=b05dbfee-17f5-42b2-8b7f-f2980fae04ab description=github-actions
   ```

2. **The store key.** An IAM application `govbot-store` that may read buckets and read and write
   objects in Gov-bot, and an API key for it. The bucket policy that tofu sets narrows it to the
   store bucket.

   ```sh
   scw iam application create name=govbot-store
   scw iam policy create name=govbot-store application-id=<store application id> \
     rules.0.permission-set-names.0=ObjectStorageBucketsRead \
     rules.0.permission-set-names.1=ObjectStorageObjectsRead \
     rules.0.permission-set-names.2=ObjectStorageObjectsWrite \
     rules.0.project-ids.0=b05dbfee-17f5-42b2-8b7f-f2980fae04ab
   scw iam api-key create application-id=<store application id> \
     default-project-id=b05dbfee-17f5-42b2-8b7f-f2980fae04ab description=GOVBOT_STORE_URL
   ```

3. **The state bucket**, with versioning, so a broken state can be restored:

   ```sh
   scw object bucket create name=govbot-tofu-state-b05dbfee region=fr-par \
     project-id=b05dbfee-17f5-42b2-8b7f-f2980fae04ab enable-versioning=true
   ```

   Then lock it with a bucket policy. The state holds the LLM key and the store key, and the
   store key's IAM rights cover every bucket in the project, so the policy admits only the deploy
   application and your own user. Your user ID is on an API key of your own:

   ```sh
   scw iam api-key get <your access key> -o json | jq -r .APIKey.user_id
   ```

   Put this in `state-policy.json`:

   ```json
   {
     "Version": "2023-04-17",
     "Id": "govbot-tofu-state",
     "Statement": [
       {
         "Sid": "the deploy key and the maintainer",
         "Effect": "Allow",
         "Principal": {
           "SCW": ["application_id:<deploy application id>", "user_id:<your user id>"]
         },
         "Action": ["*"],
         "Resource": ["govbot-tofu-state-b05dbfee", "govbot-tofu-state-b05dbfee/*"]
       }
     ]
   }
   ```

   and set it with the deploy key in `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`:

   ```sh
   aws s3api put-bucket-policy --bucket govbot-tofu-state-b05dbfee \
     --policy file://state-policy.json --endpoint-url https://s3.fr-par.scw.cloud
   ```

   Your user is in the policy, so you can remove it with a key of your own
   (`aws s3api delete-bucket-policy`). A key's default project decides which project Object
   Storage uses: a key whose default project is another project gets 403 on Gov-bot's buckets, so
   use one whose default project is Gov-bot.

4. **GitHub secrets and variables.** The secrets go into the environment `production`
   (`gh secret set NAME --env production`, or Settings, Environments, production); the variables
   stay at repository level (Settings, Secrets and variables, Actions, Variables):
   - secrets `SCW_ACCESS_KEY` and `SCW_SECRET_KEY` (the deploy key);
   - secrets `GOVBOT_STORE_ACCESS_KEY` and `GOVBOT_STORE_SECRET_KEY` (the store key);
   - secret `GOVBOT_LLM_API_KEY` (a Generative APIs key);
   - variables `GOVBOT_DEPLOY_APPLICATION_ID` and `GOVBOT_STORE_APPLICATION_ID` (the two
     application IDs, for the store bucket's policy). A wrong ID writes a policy that locks the
     deploy key out of the store bucket, and CI cannot repair that: the project owner then
     removes the bucket policy with their own key, whose default project must be Gov-bot
     (`aws s3api delete-bucket-policy --bucket govbot-store-b05dbfee --endpoint-url
     https://s3.fr-par.scw.cloud`), fixes the variable, and re-runs the deploy;
   - variable `GOVBOT_DOMAIN`, set only once DNS resolves (see "DNS at TransIP").
5. **The first deploy**: run the Deploy workflow with the button (see "How to deploy"). It makes the registry,
   copies the image there, and applies everything else. Until the secrets and variables are set,
   it fails with an error that names them, and deploys nothing.

`tofu apply` by hand does the same; it needs the deploy key in `SCW_ACCESS_KEY` and
`SCW_SECRET_KEY`, the same key in `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` for the state
bucket, and:

```sh
tofu -chdir=deploy/scaleway init
tofu -chdir=deploy/scaleway apply -var image_tag=<sha> -var llm_api_key=... \
  -var deploy_application_id=... -var store_application_id=... \
  -var store_access_key=... -var store_secret_key=...
```

Add `-var domain=gov-bot.org` exactly when the repository variable `GOVBOT_DOMAIN` is set, so a
manual apply keeps the domain that the Deploy workflow attached (see "DNS at TransIP").

The image `<sha>` must be in the registry: the Deploy workflow copies it there from ghcr.io, where CI
publishes every commit on main.

## First run

After the first deploy, build the three indexes once, with the same environment as above:

```sh
deploy/scaleway/first-run.sh
```

It starts the laws, votes, EU laws and council builds side by side and waits for them: EU laws
about three minutes, laws about 15, council 10 to 20, votes about an hour. On a deploy that already
has the other indexes, start only the council build:
`scw jobs definition start <id of council-index> region=fr-par --wait`, with the id from
`tofu output index_jobs`. The servers pick each file up from the bucket within
`GOVBOT_STORE_EVERY` minutes (10). Until then `search_laws` answers `internal` and vote counts are
empty. After that the refresh jobs keep the indexes current; facts writes its first facts within the
hour.

## DNS at TransIP

`tofu output dns_record` prints the record, such as
`gov-bot.org. ALIAS <container host>.`. At TransIP, set it on the apex (`@`, type ALIAS) and,
if wanted, `www` as a CNAME to the same host. Once it resolves, set the repository variable
`GOVBOT_DOMAIN` to `gov-bot.org` and re-run the deploy: tofu attaches the domain to the container (Scaleway
issues the certificate) and sets `GOVBOT_PUBLIC_URL` to `https://gov-bot.org`. Before that, the website
answers at the address `tofu output web_url` prints, and the developers page shows that origin.

## Settings

tofu sets every setting; the table names the ones that differ from the defaults.

| Setting | Where | Value |
| --- | --- | --- |
| `GOVBOT_STORE_URL` | the container and the jobs | `s3://govbot-store-b05dbfee` |
| `GOVBOT_STORE_ENDPOINT` | the container and the jobs | `https://s3.fr-par.scw.cloud` |
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | the container and the jobs | the store key (secret) |
| `GOVBOT_AGENT` | the container | `govbot.agent:answer` |
| `GOVBOT_FACTS_DB` | the container | `/facts/facts.sqlite` |
| `GOVBOT_PUBLIC_URL` | the container | `https://gov-bot.org` once `GOVBOT_DOMAIN` is set |
| `GOVBOT_TRUSTED_PROXIES` | the container | `100.64.0.0/10,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,fc00::/7,127.0.0.0/8,::1/128` (see below) |
| `GOVBOT_PLAUSIBLE_SCRIPT` | the container | `https://plausible.io/js/pa-H1dgZinD1xnp4O4OlUxKL.js` (tofu variable `plausible_script`) |
| `GOVBOT_PLAUSIBLE_DASHBOARD` | the container | `https://plausible.io/gov-bot.org` (tofu variable `plausible_dashboard`) |
| `GOVBOT_READ_FILES` | the container | `1`: `get_document` reads a document's PDF or Word file when the visitor asks, and the Senate's letter on a bill it decided on (see the architecture document) |
| `GOVBOT_COUNCIL` | the container | `1` (tofu variable `council`, default `true` since the release with municipalities, provinces and water boards): visitors and `/mcp/council` reach the council tools, and the site names the councils and links to `/nl/councils`. Set it to `false` to take all of it off the site again |
| `GOVBOT_LLM_BASE_URL` | the container | `https://api.scaleway.ai/v1` |
| `GOVBOT_LLM_MODEL` | the container | `mistral-medium-3.5-128b` (tofu variable `llm_model`): the facts agent |
| `GOVBOT_AGENT_LLM_MODEL` | the container | `qwen3.5-397b-a17b` (tofu variable `agent_llm_model`): the chat |
| `GOVBOT_LLM_API_KEY` | the container | the GitHub secret `GOVBOT_LLM_API_KEY` (secret) |

**Client address.** Every request reaches the website through Scaleway's edge. Measured with an
echo container behind the same edge, the edge appends the client's address to `X-Forwarded-For`,
followed by two hops inside Scaleway that change per request:

```
x-forwarded-for: 185.31.231.137, 100.96.28.194, 100.96.49.229
x-real-ip: 185.31.231.137
```

A value the client sends itself stays at the left (`203.0.113.7,185.31.231.137, 100.96.…`), and
`X-Real-IP` holds the same address as the client entry. The internal hops lie in `100.64.0.0/10`,
the shared address space Scaleway uses inside its network. The container's peer is `127.0.0.1`, a
local proxy inside the container sandbox, as the `untrusted_proxy` warning showed after the first
deploy; it passes the edge's headers on unchanged. So `trusted_proxies` trusts loopback and every
private and shared range: `100.64.0.0/10,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,fc00::/7,127.0.0.0/8,::1/128`. That is safe: only a process inside the container can
connect from loopback, the other addresses can only be Scaleway's own hops, a client cannot put an
entry to the right of its real address because the edge appends after it, and no client reaches
the container from a private address. The website walks `X-Forwarded-For` from the
right, skips every entry inside a trusted network and takes the first one outside: the client. A
peer outside `trusted_proxies` that sends `X-Forwarded-For` logs one `untrusted_proxy` warning per
process, with the peer's address; after a deploy, no such line in the logs means the peer is trusted.
Check after the deploy that two visitors from different addresses count apart.

## How to deploy

A merge to main only publishes the image: after the tests, the image build and the accessibility
check pass, CI's `publish` job pushes `ghcr.io/felixfaassen/govbot:<sha>` and `:latest`.

A release tag `v*` on main deploys the tag's commit (see [releasing.md](releasing.md)). The
Deploy button stays for emergencies and rollbacks: open Actions, Deploy, Run workflow, and
optionally give a `ref`: a commit or branch, `main` by default. Both run in the environment
`production` ([maintaining.md](maintaining.md#the-production-environment)), which waits until
the owner approves the run (Actions, the run, Review deployments, Approve and deploy). The workflow
(`.github/workflows/deploy.yml`):

1. fails unless the person who pushed the tag or pressed the button is the repository owner;
2. fails, and deploys nothing, when one of the secrets or variables of "Bootstrap", step 4, except
   `GOVBOT_DOMAIN`, is not set;
3. resolves `ref` (or the tag) to a commit, fails when that commit is not on main, and fails when
   `ghcr.io/felixfaassen/govbot:<sha>` does not exist; for a tag it first waits up to 30 minutes
   for CI's `publish` job to push that image;
4. fails when the state bucket has no bucket policy, or its policy names the store application
   (Bootstrap, step 3), so the store key can never write the state;
5. applies the registry, copies the image there as `govbot:<sha>`, and runs
   `tofu apply -auto-approve` with `image_tag=<sha>`.

Deploys queue one at a time.

A changed image tag redeploys a container on apply (the provider's `deploy` setting is deprecated
and does nothing). Scaleway starts the new instance and stops the old one once the new one passes
its health check, so a failed start keeps the old version running. The jobs run the new image from
their next run.

For a moment old and new instances run side by side (Scaleway runs one extra instance during an
update, even with `max_scale` 1). For the servers that is harmless, as they only read. The
website's rate limits start from zero in the new instance. The facts agent is the one writer that can overlap itself: the new instance downloads `facts.sqlite` when
it starts, so if the old one is in the middle of a run and uploads after that, the next upload from
the new one overwrites it. That
loses at most one hourly facts run; the candidates come back in the next run, as it looks two days
back.

## Roll back

Run Deploy with an older commit on main as `ref`: its image is still on ghcr.io. It stays until
the next deploy. The workflow checks out that commit too, so the image and the tofu files match.
That also undoes every change in `deploy/scaleway` made after that commit, and deletes the
resources added since. Check `git log <sha>..main -- deploy/scaleway` first. If it shows changes,
apply the old image with today's files by hand instead (`tofu apply -var image_tag=<sha>`, see
"Bootstrap").

After a crash loop Scaleway sets the container to status `error`. Once the cause is fixed,
restart it with `scw container container redeploy <id> region=fr-par`.

The container's logs are in Cockpit: the data source "Scaleway Logs", with the label
`resource_type="serverless_container"`. The `agent_usage` line of each question and the
`facts_usage` line of each facts run carry `prompt_tokens` and `completion_tokens`; sum them over
a day in Cockpit to compare with the daily token limit of Generative APIs. `cached_tokens` is the
part of `prompt_tokens` that Generative APIs served from its prompt-prefix cache, billed at a
discount (0 when the provider does not report it); `cached_tokens / prompt_tokens` is the hit rate.

## Cost

An estimate from Scaleway's public prices for fr-par (December 2026), excluding VAT. Containers
and jobs pay €0.00001 per vCPU-second and €0.000002 per GB-second, with 200,000 vCPU-s and
400,000 GB-s free a month; an instance kept warm by `min_scale` pays for its whole allocation.
A month is 730 hours (2,628,000 seconds).

| Item | Basis | € a month |
| --- | --- | --- |
| Container, vCPU | 0.56 vCPU always on: 1,471,680 vCPU-s, minus 200,000 free | 12.72 |
| Container, memory | 1 GB always on: 2,628,000 GB-s, minus 400,000 free | 4.46 |
| Jobs | votes hourly (about 2 minutes), laws, EU and council daily: about 70,000 vCPU-s and 140,000 GB-s, inside the free tier | 0.00 |
| Object Storage | about 1 GB (the indexes, facts, the state) at €0.016 per GB | 0.02 |
| Container Registry | private, €0.027 per GB; a few GB of images, as layers are shared between tags | 0.10 |
| Secret Manager | one secret version | 0.05 |
| Ephemeral disk, traffic | free | 0.00 |
| **Total** | | **about 17** |

The model calls are billed per use on top. The next size, 2 GB with 1.12 vCPU, comes to about
€37 a month for the container. Six containers, one per server, came to about €77.
