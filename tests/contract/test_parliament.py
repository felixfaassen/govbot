"""Contract tests for the parliament server, rules 1 to 7 of "Contract tests" in
docs/architecture.md."""

import asyncio
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from conftest import MADE_UP_ID, Unavailable, examples
from mcp.client import Client
from test_laws import NO_HITS, call, check_error, check_sources, dig

from govbot.core import config as country_config

DOC = "docs/architecture.md"
SCHEMAS = Path(__file__).resolve().parents[2] / "schemas"
SERVER = "parliament"


def where(rule: int, section: str, tool: str, args: dict) -> str:
    return (
        f"Rule {rule} ({DOC}, {section}), server {SERVER}, tool {tool}, "
        f"args {json.dumps(args)}"
    )


def tools(pack: Path) -> set[str]:
    """The tools of schemas/ less those the pack lists under parliament.skip_tools."""
    skip = country_config.load(pack.name).skip_tools(SERVER)
    return {p.name.split(".")[1] for p in SCHEMAS.glob(f"{SERVER}.*.input.json")} - set(
        skip
    )


def check_totals(data: dict, label: str) -> None:
    if data["totals"]["for"] is None:  # seats unknown: no count anywhere, and a reason
        assert set(data["totals"].values()) == {None}, f"{label}: totals partly null"
        assert all(p["seats"] is None for p in data["parties"]), (
            f"{label}: totals are null but parties carry seats"
        )
        assert data.get("seats_note"), f"{label}: totals are null without a seats_note"
        return
    # a position without its total (abstain where totals has no abstain) shows as a difference
    counted = dict.fromkeys(data["totals"], 0)
    if data["method"] == "by_member":
        for m in data["members"]:
            counted[m["position"]] = counted.get(m["position"], 0) + 1
    else:
        for p in data["parties"]:
            counted[p["position"]] = counted.get(p["position"], 0) + p["seats"]
    assert data["totals"] == counted, (
        f"{label}: totals {data['totals']} differ from {counted} counted from the positions"
    )


def check_figures(data: dict, label: str) -> None:
    for row in data["parties"]:
        took_part = row["for"] + row["against"] + row["split"]
        assert row["took_part"] == took_part, (
            f"{label}: {row} took_part is not for+against+split"
        )
        assert took_part + row["not_participating"] <= data["counted"], (
            f"{label}: {row} holds more votes than the {data['counted']} counted"
        )
        share = (200 * row["for"] + took_part) // (2 * took_part) if took_part else None
        assert row["for_pct"] == share, f"{label}: {row} for_pct is not {share}"
        share = (
            (200 * row["against"] + took_part) // (2 * took_part) if took_part else None
        )
        assert row["against_pct"] == share, f"{label}: {row} against_pct is not {share}"
    if data["counted"] < 500:
        assert data["counted"] == len(data["votes"]), (
            f"{label}: counted {data['counted']} but {len(data['votes'])} votes listed"
        )


def test_rule1_tools(pack, parliament_server):
    server, _ = parliament_server(pack)

    async def listing():
        async with Client(server.server) as client:
            return (await client.list_tools()).tools

    listed = {t.name: t for t in asyncio.run(listing())}
    assert set(listed) == tools(pack), (
        f"Rule 1 ({DOC}, Contract tests), server {SERVER}: tools {sorted(listed)}, "
        f"expected {sorted(tools(pack))} from schemas/"
    )
    for name, tool in listed.items():
        for direction, advertised in (
            ("input", tool.input_schema),
            ("output", tool.output_schema),
        ):
            path = SCHEMAS / f"{SERVER}.{name}.{direction}.json"
            assert advertised == json.loads(path.read_text()), (
                f"Rule 1 ({DOC}, Server conventions), server {SERVER}, tool {name}: "
                f"advertised {direction} schema differs from schemas/{path.name}"
            )


def test_rule2_3_4_7_examples(
    pack, parliament_example, parliament_server, frozen_today
):
    server, fixtures = parliament_server(pack)
    example = parliament_example
    tool, args = example["tool"], example.get("args", {})
    result = call(server, tool, args)
    label = where(2, "Contract tests", tool, args)
    assert not fixtures.misses, (
        f"{label}: no fixtures for {fixtures.misses}; run with --record"
    )
    if "expect_error" in example:  # a tool the pack has no source for
        check_error(result, tool, example["expect_error"], label)
        return
    assert not result.is_error, f"{label}: {result.content[0].text}"
    data = result.structured_content
    for key, value in example.get("expect", {}).items():
        assert dig(data, key) == value, (
            f"{label}: {key} is {dig(data, key)!r}, expected {value!r}"
        )
    for key, value in example.get("expect_in_results", {}).items():
        found = [dig(r, key) for r in data["results"]]
        assert value in found, f"{label}: no result with {key} {value!r}; got {found}"
    check_sources(data, where(3, "Sources", tool, args))
    if tool == "get_vote":
        check_totals(data, where(7, "Contract tests", tool, args))
    if tool == "count_votes":
        check_figures(data, where(8, "Contract tests", tool, args))
    if tool == "list_parties":
        seats = {p["seats"] is None for p in data["parties"]}
        label = where(7, "Contract tests", tool, args)
        assert len(seats) <= 1, f"{label}: some parties have seats, others not"
        assert seats != {True} or data.get("seats_note"), (
            f"{label}: null seats, no note"
        )
    if frozen_today == "offline":
        return
    if tool == "count_votes":  # the index and the live tool agree
        for counted in data["votes"][:3]:
            live_server, _ = parliament_server(pack)  # one per event loop
            live = call(live_server, "get_vote", {"vote_id": counted["vote_id"]})
            totals = live.structured_content["totals"]
            assert (counted["for"], counted["against"]) == (
                totals["for"],
                totals["against"],
            ), f"{label}: {counted['vote_id']} differs from get_vote {totals}"
    patterns = country_config.load(pack.name).pattern_only
    for source in data["sources"]:
        url, host = source["url"], urlsplit(source["url"]).hostname
        label = where(4, "Contract tests", tool, args) + f", url {url}"
        if host in patterns:
            assert re.match(patterns[host], url), (
                f"{label}: does not match {patterns[host]}"
            )
        else:
            response = httpx.get(url, follow_redirects=True, timeout=30)
            assert response.status_code == 200, (
                f"{label}: answered {response.status_code}"
            )


def _get_examples(pack, with_errors=True):
    """The first example of each get_ tool; with_errors=False leaves out those that expect an
    error, as a tool without a source never reaches one."""
    seen = {}
    for e in examples(pack, SERVER):
        if not with_errors and "expect_error" in e:
            continue
        if e["tool"].startswith("get_") and e["tool"] not in seen:
            seen[e["tool"]] = e.get("args", {})
    return seen


def test_rule5_not_found(pack, parliament_server):
    server, _ = parliament_server(pack)
    for tool, args in _get_examples(pack).items():
        args = {k: MADE_UP_ID if k.endswith("_id") else v for k, v in args.items()}
        check_error(
            call(server, tool, args), tool, "not_found", where(5, "Errors", tool, args)
        )


def test_rule5_invalid_input(pack, parliament_server):
    server, _ = parliament_server(pack)
    for tool in tools(pack):
        args = {"govbot_unknown_argument": 1}
        check_error(
            call(server, tool, args),
            tool,
            "invalid_input",
            where(5, "Errors", tool, args),
        )
    args = {"chamber": "govbot-unknown-chamber"}
    check_error(
        call(server, "list_parties", args),
        "list_parties",
        "invalid_input",
        where(5, "Errors", "list_parties", args),
    )


def test_rule5_source_unavailable(pack, parliament_server):
    server, _ = parliament_server(pack, transport=Unavailable())
    for tool, args in _get_examples(pack, with_errors=False).items():
        check_error(
            call(server, tool, args),
            tool,
            "source_unavailable",
            where(5, "Errors", tool, args),
        )


def test_rule6_empty_search(pack, parliament_server):
    for tool in sorted(t for t in tools(pack) if t.startswith("search_")):
        server, fixtures = parliament_server(pack)  # one per event loop
        args = {"query": NO_HITS}
        label = where(6, "Contract tests", tool, args)
        result = call(server, tool, args)
        assert not fixtures.misses, f"{label}: no fixtures for {fixtures.misses}"
        assert not result.is_error, f"{label}: {result.content[0].text}"
        assert result.structured_content["results"] == [], (
            f"{label}: expected no results"
        )
        check_sources(result.structured_content, label)


def test_examples_cover_every_tool(pack):
    found = examples(pack, SERVER)
    assert len(found) >= 10 and tools(pack) <= {e["tool"] for e in found}, (
        f"Rule 2 ({DOC}, Contract tests): countries/{pack.name}/examples.yaml needs ten or "
        f"more {SERVER} examples with at least one per tool {sorted(tools(pack))}"
    )
