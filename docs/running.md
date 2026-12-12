# Running Govbot

How to run each part of Govbot on your own machine: the servers and their indexes, the website and
the facts agent. Every setting is listed under "Settings" in [architecture.md](architecture.md#settings);
the public deployment is in [deploy.md](deploy.md).

## Install

From a clone of the repository, with [uv](https://docs.astral.sh/uv/getting-started/installation/):

```sh
git clone https://github.com/felixfaassen/govbot
cd govbot
uv sync
```

Or with pip, in a virtual environment with Python 3.12: `pip install -e ./govbot`. The install
reads `countries/`, `schemas/`, `prompts/` and `design/` from the clone, so keep it. There is no
package on PyPI yet.

The container image holds everything, and every service in `compose.yaml` runs it:

```sh
docker pull ghcr.io/felixfaassen/govbot
```

## The laws server

The laws server searches the laws in force today and returns the text of an article as it read on
any date, each with a link to the official publication. `--country nl` serves Dutch law from
wetten.overheid.nl, `--country eu` EU law from CELLAR with links to EUR-Lex, and
`search_transpositions` as well.

```sh
uv run govbot-laws-index --country nl build           # once; about 15 minutes, writes data/nl/laws.sqlite
uv run govbot-laws --country nl                       # over stdio
uv run govbot-laws --country nl --http --port 8001    # over HTTP at http://localhost:8001/mcp
```

Run `uv run govbot-laws-index --country nl refresh` once a day to keep the index current; a
refresh on an empty index builds it. Without an index, `search_laws` returns an error and
`get_law` and `get_article` still work. The `eu` index (`--country eu build`, about three
minutes) holds the titles of the EU acts in force and the Dutch transposition measures.

With Docker Compose:

```sh
docker compose build
docker compose run --rm laws-index        # once; builds the index into the laws-index volume
docker compose up laws laws-refresh       # http://localhost:8001/mcp, the index refreshed daily
```

## The parliament server

The parliament server searches the documents, debates, speeches, decisions and votes of the Dutch
House of Representatives (Tweede Kamer) and Senate (Eerste Kamer), with the vote of every party,
each with a link to the paper or the record. `--country eu` serves the plenary votes and decisions
of the European Parliament. Every tool works live, except `count_votes`, which counts how parties
voted over many votes from a local index of every House vote since 2008:

```sh
uv run govbot-parliament-index --country nl build     # once; about an hour, writes data/nl/votes.sqlite
uv run govbot-parliament-index --country nl refresh   # hourly
uv run govbot-parliament --country nl                       # over stdio
uv run govbot-parliament --country nl --http --port 8002    # over HTTP at http://localhost:8002/mcp
```

Without the index, `count_votes` answers with an error and the other tools keep working. With
`GOVBOT_READ_FILES=1` (default off), `get_document` reads the PDF or Word file behind a document
when the call asks for it with `read_file`; reading a file can take several seconds.

With Docker Compose:

```sh
docker compose run --rm votes-index             # once; builds the votes index into its volume
docker compose up parliament votes-refresh      # http://localhost:8002/mcp, the index refreshed hourly
```

## The council server

The council server searches the meetings, documents, motions and votes of the Dutch
municipalities, provinces and water boards, from Open Besluitvorming (Open Raadsinformatie), each
with a link to the source. Only a pack with a `council` section has one: `nl`. Every tool works
live, except `count_council_votes`, which counts over a local votes index, and
`search_council_motions`, which takes outcomes and submitters from it:

```sh
uv run govbot-council-index --country nl build     # once; about 18 minutes, writes data/nl/council-votes.sqlite
uv run govbot-council-index --country nl refresh   # daily; 10 to 15 minutes
uv run govbot-council --country nl                       # over stdio
uv run govbot-council --country nl --http --port 8005    # over HTTP at http://localhost:8005/mcp
```

The build reads the export snapshot of every source, about 1.3 GB, into an index of about 118 MB.
A refresh reads only the changes since the last one, about 20 MB; on an empty index it builds it.
Without the index, `count_council_votes` and `search_council_motions` with `outcome` or `party`
answer with an error; the other tools keep working, and the motion search gives no outcome or
submitters.

Open Besluitvorming allows 60 requests a minute per client, and every visitor of one deployment
shares them. The server caches answers for an hour (`cache_ttl` in `countries/nl/country.yaml`),
and the index commands make one request every 2 seconds. Run one build or refresh at a time.

With Docker Compose:

```sh
docker compose run --rm council-index        # once; builds the council votes index into its volume
docker compose up council council-refresh    # http://localhost:8005/mcp, the index refreshed daily
```

The website and the agent use the council server when `GOVBOT_COUNCIL_URL` points at it, such as
`http://localhost:8005/mcp`. `govbot-backend --web` sets it to its own council server only with
`GOVBOT_COUNCIL=1`. The links to the website's councils page use `GOVBOT_PUBLIC_URL` (default
`https://gov-bot.org`).

## Connect an MCP client

Over HTTP, point the client at the server's `/mcp` address, such as `http://localhost:8001/mcp`,
or at the public endpoints `https://gov-bot.org/mcp/laws`, `https://gov-bot.org/mcp/parliament`
and `https://gov-bot.org/mcp/council`.
For a client that starts the server itself over stdio, such as Claude Desktop:

```json
{
  "mcpServers": {
    "govbot-laws": {
      "command": "uv",
      "args": ["--directory", "/path/to/govbot", "run", "govbot-laws", "--country", "nl"]
    },
    "govbot-parliament": {
      "command": "uv",
      "args": ["--directory", "/path/to/govbot", "run", "govbot-parliament", "--country", "nl"]
    },
    "govbot-council": {
      "command": "uv",
      "args": ["--directory", "/path/to/govbot", "run", "govbot-council", "--country", "nl"]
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
    async with Client("http://localhost:8002/mcp") as client:
        found = await client.call_tool("search_votes", {"query": "natuurdoelen"})
        vote_id = found.structured_content["results"][0]["vote_id"]
        vote = (
            await client.call_tool("get_vote", {"vote_id": vote_id})
        ).structured_content
        print(vote["outcome"], vote["totals"], vote["sources"][0]["url"])


asyncio.run(main())
```

## The website

The website serves the chat and the other pages in Dutch and English at `http://localhost:8000`.
It answers with the agent in `govbot.agent`, which needs a language model (`GOVBOT_LLM_BASE_URL`,
`GOVBOT_LLM_MODEL`, `GOVBOT_LLM_API_KEY`) and the servers: the Dutch ones on ports 8001 and 8002
and the EU ones, started with `--country eu`, on 8003 and 8004, and the council server on 8005
with `GOVBOT_COUNCIL_URL`. Without the EU servers it answers from the Dutch ones alone; without
`GOVBOT_COUNCIL_URL`, without the councils. To work on the website without a model, use the fake agent, which
gives fixed answers with footnotes, steps and charts:

```sh
GOVBOT_AGENT=govbot.web.fake_agent:answer uv run govbot-web   # http://localhost:8000
```

With Docker Compose, the website runs the fake agent unless you choose the real one:

```sh
docker compose up web laws parliament eu-laws eu-parliament council   # http://localhost:8000
```

Compose sets `GOVBOT_COUNCIL_URL` for the website; to leave council out, start with
`GOVBOT_COUNCIL_URL=` (empty). For real answers, put the `GOVBOT_LLM_*` settings in a file outside the repository and start with
`GOVBOT_ENV_FILE=/path/to/llm.env GOVBOT_AGENT=govbot.agent:answer docker compose up web laws parliament eu-laws eu-parliament council`.

Check the pages for accessibility with the website running:

```sh
npx pa11y-ci --config tests/a11y/pa11yci.json
```

## The facts agent

The facts agent turns new laws and votes into short facts in Dutch and English, each with its
source, for the home page and the Facts page. It calls the Dutch servers like the website does,
and writes with the language model (`GOVBOT_FACTS_LLM_*`, falling back to `GOVBOT_LLM_*`). It
publishes at most five facts a day into `data/facts.sqlite` (`GOVBOT_FACTS_DB`), which the website
reads. Its first run looks back over the last seven days.

```sh
uv run govbot-facts --country nl --dry-run --days 7   # print candidates and facts, publish nothing
uv run govbot-facts --country nl --every 3600         # run every hour
```

With Docker Compose, the `facts` service runs every hour and shares the `facts` volume with the
website:

```sh
GOVBOT_ENV_FILE=/path/to/llm.env docker compose up web laws parliament facts
```

## Tests

```sh
uv run ruff check
uv run ruff format --check
uv run pytest
```

Run the contract tests for one country pack with `uv run pytest tests/contract --country nl`.
They replay recorded responses from `countries/nl/fixtures/`; add `--live` to call the real
sources, or `--record` to call them and rewrite the fixtures. `uv run govbot-eval` scores the
agent on the fixed question set with the configured language model, which costs money, so it runs
by hand.
