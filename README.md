# Govbot

**Democracy is public. Govbot makes it readable.**

Govbot answers questions about laws, parliamentary decisions, votes and debates, with a link to
the official source for every answer, so anyone can check it. It covers the Netherlands, with its
municipalities, provinces and water boards, and the European Union, and is built so anyone can add
their own country.

Govbot runs at [gov-bot.org](https://gov-bot.org), in Dutch and English. The quick start below
runs it on your own machine.

## What is in it

**MCP servers** that any AI product can use. Every result carries its sources. Each server runs
for one country pack: `nl` for the Netherlands, `eu` for the European Union.

| Server | Tools |
| --- | --- |
| `laws` | `search_laws`, `get_law`, `get_article`; for `eu` also `search_transpositions` |
| `parliament` | `search_documents`, `get_document`, `search_debates`, `get_report`, `search_speeches`, `search_decisions`, `search_votes`, `get_vote`, `list_parties`, `count_votes` |
| `council` | `search_council_documents`, `search_council_announcements`, `get_council_document`, `get_council_meeting`, `search_council_motions`, `get_council_motion`, `search_council_speeches`, `count_council_votes`, `council_coverage`; `nl` only |

The `nl` parliament server covers the Tweede Kamer and the Eerste Kamer; the `eu` one the
plenary votes and decisions of the European Parliament. The `council` server covers the Dutch
municipalities, provinces and water boards, from Open Besluitvorming and the official gazettes. The public endpoints
`https://gov-bot.org/mcp/laws`, `https://gov-bot.org/mcp/parliament` and
`https://gov-bot.org/mcp/council` serve the Dutch servers for individual use.

**The website** has a chat whose agent answers from the servers, shows the steps it takes, cites
every fact in a footnote and draws a chart of the votes and counts it cites.

**The facts agent** turns new laws and votes into short facts in Dutch and English, each with its
source, for the home page and the Facts page. "Ask more" under a fact asks the chat about it.

## Quick start

With Docker Compose, the website and the five servers with the fake agent, which answers without a language model:

```sh
docker compose build
docker compose up web laws parliament eu-laws eu-parliament council   # http://localhost:8000
```

With [uv](https://docs.astral.sh/uv/getting-started/installation/), the website with the fake
agent and one server:

```sh
uv sync
GOVBOT_AGENT=govbot.web.fake_agent:answer uv run govbot-web   # http://localhost:8000
uv run govbot-laws --country nl --http --port 8001            # http://localhost:8001/mcp
```

`search_laws`, `count_votes`, `count_council_votes` and `search_council_motions` with `outcome` or
`party` need an index built first; the real agent needs a language model.
[docs/running.md](docs/running.md) has every server, index, setting and the facts agent.

## Connect an MCP client

Point an MCP client over HTTP at your own servers, such as `http://localhost:8001/mcp`, or at
`https://gov-bot.org/mcp/laws`, `https://gov-bot.org/mcp/parliament` and
`https://gov-bot.org/mcp/council`. For a client that starts the server
over stdio, such as Claude Desktop:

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

More, with a call from Python, in [docs/running.md](docs/running.md#connect-an-mcp-client).

## Documentation

- [docs/running.md](docs/running.md): install and run the servers, the website and the facts agent.
- [docs/architecture.md](docs/architecture.md): how Govbot is built, the tool contract and the
  settings.
- [docs/sources-nl.md](docs/sources-nl.md) and [docs/sources-eu.md](docs/sources-eu.md): the
  official sources of each country pack.
- [docs/design-local.md](docs/design-local.md): the design for municipalities, provinces and water
  boards, with Open Raadsinformatie as the first source.
- [docs/deploy.md](docs/deploy.md): the public deployment. [docs/releasing.md](docs/releasing.md):
  how a release is made.
- [docs/prd.md](docs/prd.md): the product requirements.

## Contributing

Contributions are welcome, from code to a country pack for your own country. Read
[CONTRIBUTING.md](CONTRIBUTING.md) to get started; a coding agent starts at
[countries/AGENTS.md](countries/AGENTS.md) for a pack.

## Licence

Govbot is licensed under the [EUPL-1.2](LICENSE).
