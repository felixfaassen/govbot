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

## Contributing

Contributions are welcome, from code to a country pack for your own country. Code, documentation
and issues are in English. Start with an [issue](https://github.com/felixfaassen/govbot/issues).

## Licence

Govbot is licensed under the [EUPL-1.2](LICENSE).
