# Maintaining Govbot

How the repository `felixfaassen/govbot` is set up, for a future maintainer. This page names
every setting, secret and variable; their values live only in the GitHub settings and at Scaleway.

## Who

The owner, [@felixfaassen](https://github.com/felixfaassen), and
[@bartkummel](https://github.com/bartkummel), who has write access, are the code owners of every
file ([`.github/CODEOWNERS`](../.github/CODEOWNERS)): GitHub asks both for a review. The owner
pushes release tags and approves every deploy.

## Branch rules

A ruleset on `main`:

- requires a pull request before merging, with 0 approvals, so a code owner review is asked but
  not required;
- requires the status checks `python`, `image`, `accessibility` (from
  [`ci.yml`](../.github/workflows/ci.yml)) and `pr-title` (from
  [`pr-title.yml`](../.github/workflows/pr-title.yml)) to pass;
- blocks force pushes and deletion.

## Tags

A ruleset on tags `v*` lets only the repository admin create, update or delete them. A tag `v*`
releases and deploys (see "Releases and deploys"), so this ruleset decides who can deploy by tag.

## The `production` environment

The deploy job in [`deploy.yml`](../.github/workflows/deploy.yml) runs in the environment
`production`, which holds the deploy secrets.

- **Deployment branches and tags:** `main` and `v*` only, so a workflow on any other branch or tag
  gets no deploy secrets.
- **Required reviewers:** the owner, with "Prevent self-review" off, so the owner approves their
  own deploys. Anyone with write access can merge to `main`, also a change to the workflow's
  first step that stops runs someone else triggered; the required review keeps the deploy secrets
  behind the owner all the same.

Its secrets:

| Secret | What it is |
| --- | --- |
| `SCW_ACCESS_KEY` | access key of the deploy key, the IAM application `govbot-deploy` (rights on project Gov-bot only); also opens the tofu state bucket |
| `SCW_SECRET_KEY` | secret key of the deploy key |
| `GOVBOT_STORE_ACCESS_KEY` | access key of the store key, the IAM application `govbot-store`; the container and the jobs read and write the store bucket with it |
| `GOVBOT_STORE_SECRET_KEY` | secret key of the store key |
| `GOVBOT_LLM_API_KEY` | the Scaleway Generative APIs key the container calls the language model with |

The repository variables (Settings, Secrets and variables, Actions, Variables):

| Variable | What it is for |
| --- | --- |
| `GOVBOT_DEPLOY_APPLICATION_ID` | ID of the IAM application `govbot-deploy`; tofu writes it into the store bucket's policy, so the deploy key keeps managing that bucket |
| `GOVBOT_STORE_APPLICATION_ID` | ID of the IAM application `govbot-store`; tofu writes it into the store bucket's policy, and the deploy fails when the state bucket's policy names it |
| `GOVBOT_DOMAIN` | the public domain, `gov-bot.org`; tofu attaches it to the container and sets `GOVBOT_PUBLIC_URL` |

[deploy.md](deploy.md), "Bootstrap", makes the keys and applications.

## Security

- **Private vulnerability reporting** is on (Settings, Code security), so reports follow
  [SECURITY.md](../SECURITY.md).
- **Secret scanning** is on, with **push protection**: a push that contains a known kind of
  secret is blocked.
- **Dependabot alerts** and **Dependabot security updates** are on.
- **Dependabot version updates** come from [`.github/dependabot.yml`](../.github/dependabot.yml):
  weekly, one grouped pull request each for GitHub Actions (`ci(deps): …`), uv (`build(deps): …`)
  and Docker (`build(deps): …`). Those titles pass the `pr-title` check.
- **The `GITHUB_TOKEN`** is read-only by default (Settings, Actions, General, Workflow
  permissions); each workflow and job asks for the permissions it needs.
- **Workflows from forks** get no secrets, and a first-time contributor's workflows wait until the
  maintainer approves them (Settings, Actions, General, "Approval for running fork pull request
  workflows").

## Rotating keys

Rotate a key when it may have leaked. Each command pipes the new key from
`scw` straight into `gh`, so it never shows on screen and never lands in a file or the shell
history. The commands need `scw` with a key of your own (for IAM), `gh` logged in as the owner,
`jq`, and bash or zsh.

1. **Find the application and the old key.** The application IDs are the repository variables
   above.

   ```sh
   scw iam api-key list application-id=<application id>
   ```

2. **Make the new key and store it.** For the deploy key:

   ```sh
   scw iam api-key create application-id=<deploy application id> \
     default-project-id=b05dbfee-17f5-42b2-8b7f-f2980fae04ab description=github-actions -o json |
     tee >(jq -r .access_key | gh secret set SCW_ACCESS_KEY --env production) |
     jq -r .secret_key | gh secret set SCW_SECRET_KEY --env production
   ```

   For the store key, the same with the store application ID, `description=GOVBOT_STORE_URL`, and
   the secrets `GOVBOT_STORE_ACCESS_KEY` and `GOVBOT_STORE_SECRET_KEY`.

   The Generative APIs key belongs to the owner's own user, with no IAM application; it was made
   by hand in the Scaleway console. Make the new one there (IAM, API keys), with Gov-bot as its
   default project, copy its secret key, and paste it at the hidden prompt of:

   ```sh
   gh secret set GOVBOT_LLM_API_KEY --env production
   ```

3. **Deploy** with the Deploy button (Actions, Deploy, Run workflow, `ref` `main`), so the
   container and the jobs get the new store and LLM keys, and check that it is green and that
   gov-bot.org answers.
4. **Delete the old key:**

   ```sh
   scw iam api-key delete <old access key>
   ```

   The old Generative APIs key you delete in the console (IAM, API keys).

## Releases and deploys

1. Merge the pull request that bumps `version` in `pyproject.toml` (see
   [releasing.md](releasing.md)).
2. Tag the merge commit `vX.Y.Z` and push the tag.
3. [`release.yml`](../.github/workflows/release.yml) builds and pushes the version images and
   creates the GitHub release; [`deploy.yml`](../.github/workflows/deploy.yml) deploys the tag's
   commit to gov-bot.org, once CI has published its image.

**Rollback:** the Deploy button with an older commit on main as `ref`; see
[deploy.md, "Roll back"](deploy.md#roll-back).
