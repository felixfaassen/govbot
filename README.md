# Govbot

Govbot answers questions about laws and parliamentary decisions, with a link to the official source
for every answer, so anyone can check it. It starts in the Netherlands and is built so anyone can
add their own country.

Govbot has two parts:

- **The website** [gov-bot.org](https://gov-bot.org), in Dutch and English, where citizens,
  journalists and public organisations ask their questions.
- **Two MCP servers**, `laws` and `parliament`, that any AI product can use to search laws,
  documents, debates, decisions and votes. Every result carries its sources.

## Status

Design phase. The plan is in [docs/prd.md](docs/prd.md), the architecture in
[docs/architecture.md](docs/architecture.md), and the work is tracked in the
[milestones](https://github.com/felixfaassen/govbot/milestones).

## Install

Install the servers and the website from a clone of the repository, in a virtual environment
with Python 3.12, or pull the container image:

```sh
git clone https://github.com/felixfaassen/govbot
pip install -e ./govbot
docker pull ghcr.io/felixfaassen/govbot
```

The install reads `countries/`, `schemas/`, `prompts/` and `design/` from the clone, so keep it.
For development, run `uv sync` in the clone instead (see [CONTRIBUTING.md](CONTRIBUTING.md)).

A package on PyPI comes later.

## Development

Install [uv](https://docs.astral.sh/uv/getting-started/installation/), then from the repository
root:

```sh
uv sync
uv run ruff check
uv run ruff format --check
uv run pytest
```

Run the contract tests for one country pack with `uv run pytest tests/contract --country nl`.
They replay recorded responses from `countries/nl/fixtures/`; add `--live` to call the real
sources, or `--record` to call them and rewrite the fixtures.

## Run the laws server

The laws server searches the Dutch laws in force today and returns the text of an article as it
read on any date, each with a link to the law on wetten.overheid.nl.

### With uv

```sh
uv sync
uv run govbot-laws-index --country nl build      # once; about 15 minutes, writes data/nl/laws.sqlite
uv run govbot-laws --country nl                  # over stdio
uv run govbot-laws --country nl --http --port 8001   # over HTTP at http://localhost:8001/mcp
```

Run `uv run govbot-laws-index --country nl refresh` once a day to keep the index current. Without
an index, `search_laws` returns an error and `get_law` and `get_article` still work.

### With Docker Compose

```sh
docker compose build
docker compose run --rm laws-index               # once; builds the index into the laws-index volume
docker compose up laws                           # http://localhost:8001/mcp
```

For the daily refresh, run
`docker compose run --rm laws-index govbot-laws-index --country nl refresh` from cron.

### Connect an MCP client

Over HTTP, point the client at `http://localhost:8001/mcp`. For a client that starts the server
itself over stdio, such as Claude Desktop, use:

```json
{
  "mcpServers": {
    "govbot-laws": {
      "command": "uv",
      "args": ["--directory", "/path/to/govbot", "run", "govbot-laws", "--country", "nl"]
    }
  }
}
```

A call from Python with the official SDK:

```python
import asyncio
from mcp.client import Client


async def main():
    async with Client("http://localhost:8001/mcp") as client:
        result = await client.call_tool(
            "get_article", {"law_id": "BWBR0001840", "article": "1"}
        )
        print(
            result.structured_content["text"],
            result.structured_content["sources"][0]["url"],
        )


asyncio.run(main())
```

## Run the parliament server

The parliament server searches the documents, debates, decisions and votes of the Dutch House of
Representatives (Tweede Kamer), with the vote of every party, each with a link to the paper on
zoek.officielebekendmakingen.nl or to the open-data record of the Tweede Kamer. Every tool
works live, except `count_votes`, which counts how parties voted over many votes from a local
index of every vote since 2008. Build that index once and refresh it every hour:

```sh
uv run govbot-parliament-index --country nl build     # once; about an hour, writes data/nl/votes.sqlite
uv run govbot-parliament-index --country nl refresh   # hourly
```

Without the index, `count_votes` answers with an internal error and the other tools keep working.

### With uv

```sh
uv sync
uv run govbot-parliament --country nl                         # over stdio
uv run govbot-parliament --country nl --http --port 8002      # over HTTP at http://localhost:8002/mcp
```

### With Docker Compose

```sh
docker compose build
docker compose run --rm votes-index             # once; builds the votes index into the votes-index volume
docker compose up parliament votes-refresh       # http://localhost:8002/mcp, the index refreshed hourly
```

### Connect an MCP client

Over HTTP, point the client at `http://localhost:8002/mcp`. Over stdio, use the same form as for
the laws server with `govbot-parliament`. A call from Python with the official SDK:

```python
import asyncio
from mcp.client import Client


async def main():
    async with Client("http://localhost:8002/mcp") as client:
        found = await client.call_tool("search_votes", {"query": "natuurdoelen"})
        vote_id = found.structured_content["results"][0]["vote_id"]
        vote = (
            await client.call_tool("get_vote", {"vote_id": vote_id})
        ).structured_content
        print(vote["outcome"], vote["totals"], vote["sources"][0]["url"])


asyncio.run(main())
```

## Run the website

The website serves the chat and the other pages in Dutch and English at
`http://localhost:8000`. It answers with the agent in `govbot.agent`, which needs a language model
(`GOVBOT_LLM_BASE_URL`, `GOVBOT_LLM_MODEL`, `GOVBOT_LLM_API_KEY`) and the two servers
(`GOVBOT_LAWS_URL`, `GOVBOT_PARLIAMENT_URL`, defaults `http://localhost:8001/mcp` and
`http://localhost:8002/mcp`). The agent also uses the EU servers (`GOVBOT_EU_LAWS_URL`,
`GOVBOT_EU_PARLIAMENT_URL`, defaults ports 8003 and 8004, started with `--country eu`) and
answers from the Dutch ones alone when those cannot be reached; see
[docs/sources-eu.md](docs/sources-eu.md). To work on the website without a model, use the fake
agent, which gives one fixed answer with two footnotes.

### With uv

```sh
GOVBOT_AGENT=govbot.web.fake_agent:answer uv run govbot-web   # http://localhost:8000
```

### With Docker Compose

```sh
docker compose up web laws parliament eu-laws eu-parliament   # http://localhost:8000
```

Compose starts the website with the fake agent. For real answers, put the `GOVBOT_LLM_*` settings
in a file outside the repository and start with
`GOVBOT_ENV_FILE=/path/to/llm.env GOVBOT_AGENT=govbot.agent:answer docker compose up web laws parliament`.

The parliament server reads the PDF or Word file behind a document only when it runs with
`GOVBOT_READ_FILES=1` (default off) and the agent asks for it with `read_file`, which the agent
does only when the visitor asks to read a document or its attachments; reading a file can take
several seconds.

Other settings: `GOVBOT_WEB_LIMIT_HOUR` (questions per visitor per hour, default 20) and
`GOVBOT_TRUSTED_PROXIES` (comma-separated addresses or networks of the reverse proxy whose
`X-Forwarded-For` counts). The About page names the language model and where it runs from
`GOVBOT_LLM_MODEL` (default `gpt-oss-120b`), `GOVBOT_LLM_PROVIDER_NAME` (default `Scaleway`),
`GOVBOT_LLM_PROVIDER_REGION_NL` and `GOVBOT_LLM_PROVIDER_REGION_EN` (defaults `Parijs, Frankrijk`
and `Paris, France`); it quotes Scaleway's privacy policy only
while the provider is Scaleway. Check the pages for accessibility with the website running:

```sh
npx pa11y-ci --config tests/a11y/pa11yci.json
```

## Run the facts agent

The facts agent turns new laws and votes into short facts in Dutch and English, each with its
source, for the home page and the Facts page. It calls the two servers like the website does, and
writes a headline and one or two sentences with the language model (`GOVBOT_FACTS_LLM_*`, falling
back to `GOVBOT_LLM_*`). Facts that quote a member in the debate on a vote are off by default,
because the quotes found were mostly questions rather than positions; `GOVBOT_FACTS_SPEECHES=1`
turns them on. It publishes at most five facts a day into `facts.sqlite`
(`GOVBOT_FACTS_DB`, default `data/facts.sqlite`), which the website reads. Its first run looks
back over the last seven days.

```sh
uv run govbot-facts --country nl --dry-run --days 7   # print candidates and facts, publish nothing
uv run govbot-facts --country nl --every 3600          # run every hour
```

With Docker Compose, the `facts` service runs every hour and shares the `facts` volume with the
website:

```sh
GOVBOT_ENV_FILE=/path/to/llm.env docker compose up web laws parliament facts
```

## Contributing

Contributions are welcome, from code to a country pack for your own country. Read
[CONTRIBUTING.md](CONTRIBUTING.md) to get started.

## Licence

Govbot is licensed under the [EUPL-1.2](LICENSE).
