"""The laws MCP server (govbot-laws) and its index command (govbot-laws-index)."""

import argparse
import asyncio
import json
from typing import Any

import httpx

from govbot.core import config as country_config
from govbot.core import store
from govbot.core.errors import InvalidInput
from govbot.core.http import SourceClient
from govbot.core.server import ToolServer

DESCRIPTIONS = {
    "search_laws": (
        "Full-text search over the laws in force today. A hit is an article, or the law itself "
        "when the query matches only its title. Words are combined with AND; a phrase goes in "
        "double quotes. Use the source language of the laws. A result's version_date is the "
        "day its current consolidated text took effect, after its latest change, never the "
        "day the law was adopted: for recently adopted laws, search parliament's decisions."
    ),
    "get_law": (
        "A law's metadata and table of contents, for the version in force on a date; its "
        "version_date is when that version took effect."
    ),
    "get_article": "The text of one article of a law, for the version in force on a date.",
}
# Tools a pack serves only when its country.yaml lists them under laws.extra_tools.
EXTRA_DESCRIPTIONS = {
    "search_transpositions": (
        "The national measures that implement an EU act in a member state, or the EU acts a "
        "member state's law implements: give the act, or the law_id as that country's laws "
        "server gives it."
    ),
}


def make_adapter(
    code: str,
    transport: httpx.AsyncBaseTransport | None = None,
    index_path: str | None = None,
):
    config = country_config.load(code)
    if index_path:  # the contract tests point each adapter at their own index
        config.data["laws"]["index"]["path"] = str(index_path)
    http = SourceClient(config.cache_ttl("laws"), transport=transport)
    return config.adapter_class("laws")(config, http)


def make_server(adapter) -> ToolServer:
    config = adapter.config
    languages = config.data["languages"]
    descriptions = dict(DESCRIPTIONS)
    for tool in config.extra_tools("laws"):
        if tool not in EXTRA_DESCRIPTIONS:
            raise country_config.ConfigError(
                f"laws.extra_tools names unknown tool {tool!r}; "
                f"use one of {', '.join(EXTRA_DESCRIPTIONS)}"
            )
        descriptions[tool] = EXTRA_DESCRIPTIONS[tool]
    # a pack may word a tool for its own sources, such as an index with one language
    for tool, text in getattr(adapter, "descriptions", {}).items():
        if tool in descriptions:
            descriptions[tool] = text

    def checked(handler):
        async def call(args: dict[str, Any]) -> dict[str, Any]:
            if "language" in args and args["language"] not in languages:
                raise InvalidInput(
                    f"Unknown language {args['language']!r}; use one of {', '.join(languages)}."
                )
            return await handler(args)

        return call

    return ToolServer(
        "laws",
        {
            tool: (text, checked(getattr(adapter, tool)))
            for tool, text in descriptions.items()
        },
    )


def main() -> None:
    parser = argparse.ArgumentParser(prog="govbot-laws", description=__doc__)
    parser.add_argument("--country", required=True, help="country pack, such as nl")
    parser.add_argument(
        "--http", action="store_true", help="serve streamable HTTP at /mcp"
    )
    parser.add_argument("--port", type=int, default=8001)
    parser.add_argument(
        "--host", default="127.0.0.1", help="address to bind with --http"
    )
    args = parser.parse_args()
    store.follow(store.index_files(country_config.load(args.country), "laws"))
    server = make_server(make_adapter(args.country))
    if args.http:
        server.run_http(args.host, args.port)
    else:
        server.run_stdio()


def index_main() -> None:
    parser = argparse.ArgumentParser(
        prog="govbot-laws-index",
        description="Build or refresh the laws full-text index.",
    )
    parser.add_argument("--country", required=True, help="country pack, such as nl")
    parser.add_argument("command", choices=["build", "refresh"])
    args = parser.parse_args()
    adapter = make_adapter(args.country)
    build = args.command == "build"
    with store.synced(store.index_files(adapter.config, "laws"), build=build):
        report = asyncio.run(adapter.refresh_index(full=build))
    summary = {
        key: len(value) if isinstance(value, list) else value
        for key, value in report.as_json().items()
    }
    if hasattr(adapter, "index"):  # the nl pack reports its totals too
        summary["laws"], summary["articles"] = adapter.index.counts()
    print(json.dumps(summary))
