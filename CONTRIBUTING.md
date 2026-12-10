# Contributing to Govbot

Contributions are welcome, from a typo fix to a country pack for your own country. Start with an
[issue](https://github.com/felixfaassen/govbot/issues), so we can agree on the change before you
build it. Everyone who takes part follows the [code of conduct](CODE_OF_CONDUCT.md). Report a
security problem as [SECURITY.md](SECURITY.md) describes, never in a public issue.

## Set up

Install [uv](https://docs.astral.sh/uv/getting-started/installation/), then from the repository
root:

```sh
uv sync
```

## Run the checks

CI runs these on every pull request; run them before you push:

```sh
uv run ruff check
uv run ruff format --check
uv run pytest
```

The accessibility check runs [pa11y-ci](https://github.com/pa11y/pa11y-ci) against the design
pages and against the real pages served by the website with the fake agent, as CI does:

```sh
npx --yes pa11y-ci@5.0.0 --config design/.pa11yci.json
uv run python tests/a11y/facts_db.py data/facts.sqlite
GOVBOT_AGENT=govbot.web.fake_agent:answer uv run govbot-web --port 8000 &
npx --yes pa11y-ci@5.0.0 --config tests/a11y/pa11yci.json
```

## Run the site locally

The fake agent gives one fixed answer with two footnotes, so you need no language model:

```sh
GOVBOT_AGENT=govbot.web.fake_agent:answer uv run govbot-web   # http://localhost:8000
```

The [README](README.md#run-the-website) has the settings for real answers and for Docker Compose.

## Branches and pull requests

1. Make a branch from `main`.
2. Open a pull request against `main` and fill in the template.
3. CI must be green: the checks `python`, `image` and `accessibility`.
4. A maintainer reviews it. Resolve every conversation before it is merged.

## Add a country pack

A country pack is a folder under `countries/` that connects the `laws` and `parliament` servers to
one country's official sources. Read [countries/AGENTS.md](countries/AGENTS.md), copy
[countries/\_template](countries/_template) and follow the Country pack section of
[docs/architecture.md](docs/architecture.md). Open a "New country pack" issue first.

## Rules

- **What's new.** A change that visitors notice adds one entry at the top of
  [src/govbot/web/news.yaml](src/govbot/web/news.yaml), in Dutch and in English, in plain language.
- **English** in the repository: code, comments, documentation, issues and pull requests.
- **Images or PDFs only** for screenshots and drafts, added to the pull request or the repository.
  No links to drafts hosted elsewhere.
- **Accessibility.** Every page meets WCAG 2.2 AA. pa11y checks it in CI; also check a visible
  change with the keyboard, at 320 px wide and at 200% zoom, and add screenshots of desktop and
  320 px to the pull request.

## AI-assisted contributions

Govbot itself is built with AI tools, and contributions made with them are welcome. We ask the same
of them as of any contribution:

- **You own it.** You are responsible for what you submit. You can explain what the change does and
  why, you have checked that it works (tests, and the running site for visible changes), and you
  have read the diff.
- **Tested.** The [checks](#run-the-checks) pass locally. New behaviour has a test that fails
  without the change. A visible change is checked in the [running site](#run-the-site-locally),
  with screenshots at desktop width and at 320 px.
- **Following this guide.** One focused change per pull request, and the [rules](#rules) above:
  English, accessibility and a "What's new" entry when visitors notice the change. A country pack
  follows [countries/AGENTS.md](countries/AGENTS.md).
- **Readable for people.** A maintainer can follow the code without asking the tool. Keep it to
  what the change needs, without generated filler or abstractions for later. Write or edit the
  pull request description yourself: short, saying what changes for whom and how you checked it.
  The same goes for issues and review replies.
- **Say so.** One line in the pull request names the tool and how it helped, such as "written with
  Claude Code, reviewed and tested by me". It helps reviewers know where to look.

A pull request that falls short of this may be closed without a full review, with a short note
why.

Coding agents find these instructions through [AGENTS.md](AGENTS.md). For the idea, see
[Ghostty's AI usage policy](https://github.com/ghostty-org/ghostty/blob/main/AI_POLICY.md) and
[Omarchy's AGENTS.md](https://github.com/omacom/omarchy/blob/quattro/AGENTS.md).

## Licence

Govbot is licensed under the [EUPL-1.2](LICENSE). Your contribution is licensed under the same
licence (inbound = outbound). There is no contributor licence agreement and no sign-off.
