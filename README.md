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
zoek.officielebekendmakingen.nl or to the open-data record of the Tweede Kamer. It needs no
index.

### With uv

```sh
uv sync
uv run govbot-parliament --country nl                         # over stdio
uv run govbot-parliament --country nl --http --port 8002      # over HTTP at http://localhost:8002/mcp
```

### With Docker Compose

```sh
docker compose build
docker compose up parliament                     # http://localhost:8002/mcp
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

## Contributing

Contributions are welcome, from code to a country pack for your own country. Code, documentation
and issues are in English. Start with an [issue](https://github.com/felixfaassen/govbot/issues).

## Licence

Govbot is licensed under the [EUPL-1.2](LICENSE).
