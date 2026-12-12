"""The parliament MCP server (govbot-parliament) and its votes index command
(govbot-parliament-index)."""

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
    "search_documents": (
        "Search parliamentary documents (bills, amendments, motions, letters, written questions "
        "and answers, reports) by words in their title and subject, or by dossier number. Each "
        "result says whether its text is published or its file can be read on request."
    ),
    "get_document": (
        "One parliamentary document with its submitters, the case it belongs to, its "
        "attachments and, when published, its text in pages. With read_file, and when the "
        "server reads files, the text of the document's PDF or Word file instead."
    ),
    "search_debates": (
        "Search debates (plenary and committee meetings) by words in their subject. Senate "
        "debates (chamber eerste-kamer) are plenary only, from the Handelingen, about six weeks "
        "after the meeting; the Senate's uncorrected same-day report is not available."
    ),
    "search_speeches": (
        'Search what was said in debates: speaker turns that hold words or a "phrase", '
        "optionally by party or speaker, in a date range or in one debate's report. Each "
        "result has the speaker, their party, a passage and a link to the report. Senate "
        "speeches (chamber eerste-kamer, or a report_id h-ek-…) come from the Handelingen of "
        "plenary meetings, about six weeks after the meeting, by default from the last year."
    ),
    "get_report": (
        "The report (verbatim record) of a debate, as speaker turns, in pages. A Senate "
        "report (h-ek-…) is the Handelingen, the final text."
    ),
    "search_decisions": (
        "Search decisions the chamber took on a case: adopted, rejected, withdrawn, postponed "
        "and others. type bill with outcome adopted and date_from lists the bills a chamber "
        "adopted in that period, also those passed without a vote. Senate "
        "decisions (chamber eerste-kamer), bills passed without a vote included, come from "
        "the Handelingen, about six weeks after the meeting."
    ),
    "search_votes": (
        "Search votes, optionally only those in which a given party voted a given way. Senate "
        "votes (chamber eerste-kamer) come from the Handelingen, parsed from the chair's words, "
        "about six weeks after the meeting; their seats are those each group's list won at the "
        "last election, and null when a group split off since then."
    ),
    "get_vote": (
        "One vote with the position of every party and, for a roll call, every member, with "
        "totals counted from those positions."
    ),
    "list_parties": "The parties (parliamentary groups) seated on a date, with their seats.",
    "count_votes": (
        "Count how parties voted over many votes: on a subject (words in the motion, "
        "amendment or bill), in a policy area or of a type, in a period (default the last "
        "year). Views: parties (share of votes each party voted for), agreement (how often "
        "each party voted the same as party), over_time (per period the share adopted, or "
        "with party its share for; use over_time for how a party's voting changed across "
        "months or years) and areas (adopted and rejected per policy area). The "
        "figures are counted by the server, with the counted votes listed. A count of one "
        "or a few votes holds no shares: name those votes and use get_vote."
    ),
}


def make_adapter(
    code: str,
    transport: httpx.AsyncBaseTransport | None = None,
    index_path: str | None = None,
):
    config = country_config.load(code)
    if index_path:  # the contract tests point each adapter at their own index
        config.data["parliament"]["index"] = {"path": str(index_path)}
    http = SourceClient(config.cache_ttl("parliament"), transport=transport)
    return config.adapter_class("parliament")(config, http)


def make_server(adapter) -> ToolServer:
    chambers = [c["code"] for c in adapter.config.section("parliament")["chambers"]]
    skip = adapter.config.skip_tools("parliament")
    for tool in skip:
        if tool not in DESCRIPTIONS:
            raise country_config.ConfigError(
                f"parliament.skip_tools names unknown tool {tool!r}; "
                f"use one of {', '.join(DESCRIPTIONS)}"
            )

    def checked(handler):
        async def call(args: dict[str, Any]) -> dict[str, Any]:
            if "chamber" in args and args["chamber"] not in chambers:
                raise InvalidInput(
                    f"Unknown chamber {args['chamber']!r}; use one of {', '.join(chambers)}."
                )
            return await handler(args)

        return call

    return ToolServer(
        "parliament",
        {
            tool: (text, checked(getattr(adapter, tool)))
            for tool, text in DESCRIPTIONS.items()
            if tool not in skip
        },
    )


def main() -> None:
    parser = argparse.ArgumentParser(prog="govbot-parliament", description=__doc__)
    parser.add_argument("--country", required=True, help="country pack, such as nl")
    parser.add_argument(
        "--http", action="store_true", help="serve streamable HTTP at /mcp"
    )
    parser.add_argument("--port", type=int, default=8002)
    parser.add_argument(
        "--host", default="127.0.0.1", help="address to bind with --http"
    )
    args = parser.parse_args()
    store.follow(store.index_files(country_config.load(args.country), "parliament"))
    server = make_server(make_adapter(args.country))
    if args.http:
        server.run_http(args.host, args.port)
    else:
        server.run_stdio()


def index_main() -> None:
    parser = argparse.ArgumentParser(
        prog="govbot-parliament-index",
        description="Build or refresh the votes index that count_votes counts over.",
    )
    parser.add_argument("--country", required=True, help="country pack, such as nl")
    parser.add_argument("command", choices=["build", "refresh"])
    args = parser.parse_args()
    adapter = make_adapter(args.country)
    build = args.command == "build"
    with store.synced(store.index_files(adapter.config, "parliament"), build=build):
        report = asyncio.run(adapter.refresh_index(full=build))
    print(json.dumps(report))
