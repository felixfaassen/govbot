"""The council MCP server (govbot-council): the meetings, documents, motions and votes of a
country's municipalities, provinces and water boards; and its votes index command
(govbot-council-index)."""

import argparse
import asyncio
import json

import httpx

from govbot.core import config as country_config
from govbot.core import store
from govbot.core.http import SourceClient
from govbot.core.server import ToolServer

DESCRIPTIONS = {
    "search_council_documents": (
        "Search the documents and meetings of one council (a municipality, province or water "
        "board) by words in their text. Each result has a snippet and the PDF page that matched."
    ),
    "search_council_announcements": (
        "Search the official announcements (officiële bekendmakingen) of one municipality, "
        "province or water board, newest first: permits applied for, granted or refused, "
        "events, traffic decisions, bylaws. For a municipality it also gives what the province, "
        "the water boards and the state (such as Rijkswaterstaat, for motorways, railways and "
        "large waters) announced there: `kind` and `body` say who published each. Every word of "
        "the query must occur in the text: give a street, or one or two Dutch words. Open one "
        "with get_council_document. "
        "For a stadsdeel it searches the whole municipality: say so, and give a street to "
        "narrow it."
    ),
    "get_council_document": (
        "One council document or official announcement with its text in pages, its meeting "
        "and its file."
    ),
    "get_council_meeting": (
        "One council meeting with its agenda and the documents per item, the motions with "
        "their outcome, and its recordings."
    ),
    "search_council_motions": (
        "Search the motions and amendments of one council by words and date, optionally "
        "only those with an outcome or submitted by a party. Outcome and submitters come "
        "from the daily index: null for a motion newer than its last refresh, and "
        "submitters null where the council does not publish them. Open a motion with "
        "get_council_motion for its votes."
    ),
    "get_council_motion": (
        "One council motion or amendment with its outcome, its text or file, each member's "
        "vote with their group, and the counts per group, counted from the members. An "
        "absence is not an abstention. votes false: this council publishes no member votes."
    ),
    "search_council_speeches": (
        "Search what was said in one council's meetings: fragments of a machine transcript, "
        "without speakers, each with its meeting. Quote a fragment as said in the "
        'meeting ("in de vergadering werd gezegd"), never attribute it to a person or party.'
    ),
    "count_council_votes": (
        "Count how the groups of one council voted over many motions: on a subject, in a "
        "period (default the last year). Views: parties, agreement (with party) and "
        "over_time. The figures are counted by the server, with the counted motions listed."
    ),
    "council_coverage": (
        "Whether the source holds a council, since when, its newest meeting, and whether it "
        "publishes votes and recordings."
    ),
}


def make_adapter(
    code: str,
    transport: httpx.AsyncBaseTransport | None = None,
    index_path: str | None = None,
):
    config = country_config.load(code)
    if index_path:  # the tests point each adapter at their own index
        config.data["council"]["index"] = {"path": str(index_path)}
    http = SourceClient(config.cache_ttl("council"), transport=transport)
    return config.adapter_class("council")(config, http)


def make_server(adapter) -> ToolServer:
    return ToolServer(
        "council",
        {tool: (text, getattr(adapter, tool)) for tool, text in DESCRIPTIONS.items()},
    )


def main() -> None:
    parser = argparse.ArgumentParser(prog="govbot-council", description=__doc__)
    parser.add_argument("--country", required=True, help="country pack, such as nl")
    parser.add_argument(
        "--http", action="store_true", help="serve streamable HTTP at /mcp"
    )
    parser.add_argument("--port", type=int, default=8005)
    parser.add_argument(
        "--host", default="127.0.0.1", help="address to bind with --http"
    )
    args = parser.parse_args()
    config = country_config.load(args.country)
    if "council" not in config.data:
        raise SystemExit(f"govbot-council: pack {args.country} has no council section")
    store.follow(store.index_files(config, "council"))
    server = make_server(make_adapter(args.country))
    if args.http:
        server.run_http(args.host, args.port)
    else:
        server.run_stdio()


def index_main() -> None:
    parser = argparse.ArgumentParser(
        prog="govbot-council-index",
        description="Build or refresh the council votes index that count_council_votes "
        "counts over.",
    )
    parser.add_argument("--country", required=True, help="country pack, such as nl")
    parser.add_argument("command", choices=["build", "refresh"])
    args = parser.parse_args()
    adapter = make_adapter(args.country)
    build = args.command == "build"
    with store.synced(store.index_files(adapter.config, "council"), build=build):
        report = asyncio.run(adapter.refresh_index())
    print(json.dumps(report))
