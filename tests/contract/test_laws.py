"""Contract tests for the laws server, rules 1 to 7 of "Contract tests" in docs/architecture.md."""

import asyncio
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from conftest import MADE_UP_ID, Unavailable, examples
from mcp.client import Client

from govbot.core import config as country_config
from govbot.servers.laws import DESCRIPTIONS, EXTRA_DESCRIPTIONS

DOC = "docs/architecture.md"
SCHEMAS = Path(__file__).resolve().parents[2] / "schemas"
NO_HITS = "zzqxjvwk"


def where(rule: int, section: str, tool: str, args: dict) -> str:
    return f"Rule {rule} ({DOC}, {section}), server laws, tool {tool}, args {json.dumps(args)}"


async def _call(server, tool: str, args: dict):
    async with Client(server.server) as client:
        return await client.call_tool(tool, args)


def call(server, tool, args):
    return asyncio.run(_call(server, tool, args))


def dig(data, dotted: str):
    for key in dotted.split("."):
        data = data[int(key)] if isinstance(data, list) else data[key]
    return data


def pack_tools(pack: Path) -> set[str]:
    """The tools of this document and the pack's extra_tools."""
    return set(DESCRIPTIONS) | set(country_config.load(pack.name).extra_tools("laws"))


def check_sources(result: dict, label: str) -> None:
    sources = result.get("sources")
    assert isinstance(sources, list) and sources, f"{label}: no sources"
    for s in sources:
        missing = {
            "title",
            "publisher",
            "url",
            "identifier",
            "date",
            "retrieved_at",
            "licence",
        } - set(s)
        assert not missing, f"{label}: source lacks {missing}"
        assert s["url"].startswith("https://"), (
            f"{label}: source url {s['url']} is not https"
        )
        assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", s["retrieved_at"]), (
            f"{label}: retrieved_at {s['retrieved_at']} is not UTC"
        )
        assert s["licence"].strip(), f"{label}: empty licence"
    for ref in [result.get("source")] + [
        r.get("source") for r in result.get("results", [])
    ]:
        if ref is not None:
            assert 0 <= ref < len(sources), (
                f"{label}: source index {ref} outside sources"
            )


def check_error(result, tool: str, code: str, label: str) -> None:
    assert result.is_error, f"{label}: expected isError with {code}, got a success"
    error = result.structured_content["error"]
    assert error["code"] == code, f"{label}: expected {code}, got {error['code']}"
    assert error["retryable"] == (code == "source_unavailable"), (
        f"{label}: wrong retryable"
    )
    text = result.content[0].text
    assert text.startswith(f"Error in {tool}: "), (
        f"{label}: instruction text is {text!r}"
    )
    if code in ("source_unavailable", "source_error", "internal"):
        assert text.endswith(f"Reference: {error['request_id']}."), f"{label}: {text!r}"


def test_rule1_tools(pack, laws_server):
    server, _ = laws_server(pack)

    async def listing():
        async with Client(server.server) as client:
            return (await client.list_tools()).tools

    tools = {t.name: t for t in asyncio.run(listing())}
    schemas = {p.name.split(".")[1] for p in SCHEMAS.glob("laws.*.input.json")}
    assert schemas == set(DESCRIPTIONS) | set(EXTRA_DESCRIPTIONS), (
        f"Rule 1 ({DOC}, Contract tests): schemas/ has laws tools {sorted(schemas)}, "
        "the server describes another set"
    )
    expected = pack_tools(pack)
    assert set(tools) == expected, (
        f"Rule 1 ({DOC}, Contract tests), server laws: tools {sorted(tools)}, "
        f"expected {sorted(expected)}: the tools of this document and the pack's extra_tools"
    )
    for name, tool in tools.items():
        for direction, advertised in (
            ("input", tool.input_schema),
            ("output", tool.output_schema),
        ):
            file = json.loads((SCHEMAS / f"laws.{name}.{direction}.json").read_text())
            assert advertised == file, (
                f"Rule 1 ({DOC}, Server conventions), server laws, tool {name}: advertised "
                f"{direction} schema differs from schemas/laws.{name}.{direction}.json"
            )


def test_rule2_3_4_examples(pack, example, laws_server, frozen_today):
    server, fixtures = laws_server(pack)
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
    if frozen_today == "offline":
        return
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
    for e in examples(pack, "laws"):
        if not with_errors and "expect_error" in e:
            continue
        if e["tool"].startswith("get_") and e["tool"] not in seen:
            seen[e["tool"]] = e.get("args", {})
    return seen


def test_rule5_not_found(pack, laws_server):
    server, _ = laws_server(pack)
    for tool, args in _get_examples(pack).items():
        args = {k: MADE_UP_ID if k.endswith("_id") else v for k, v in args.items()}
        check_error(
            call(server, tool, args), tool, "not_found", where(5, "Errors", tool, args)
        )


def test_rule5_invalid_input(pack, laws_server):
    server, _ = laws_server(pack)
    for tool in sorted(pack_tools(pack)):
        args = {"govbot_unknown_argument": 1}
        check_error(
            call(server, tool, args),
            tool,
            "invalid_input",
            where(5, "Errors", tool, args),
        )


def test_rule5_source_unavailable(pack, laws_server, tmp_path):
    server, _ = laws_server(
        pack, transport=Unavailable(), empty_index=True, tmp=tmp_path
    )
    for tool, args in _get_examples(pack, with_errors=False).items():
        check_error(
            call(server, tool, args),
            tool,
            "source_unavailable",
            where(5, "Errors", tool, args),
        )


def test_rule6_empty_search(pack, laws_server):
    server, _ = laws_server(pack)
    for tool in sorted(pack_tools(pack)):
        schema = json.loads((SCHEMAS / f"laws.{tool}.input.json").read_text())
        if "query" not in schema["properties"]:
            continue
        args = {"query": NO_HITS}
        label = where(6, "Contract tests", tool, args)
        result = call(server, tool, args)
        assert not result.is_error, f"{label}: {result.content[0].text}"
        assert result.structured_content["results"] == [], (
            f"{label}: expected no results"
        )
        check_sources(result.structured_content, label)


def test_examples_cover_every_tool(pack):
    found = examples(pack, "laws")
    tools = pack_tools(pack)
    assert len(found) >= 10 and tools <= {e["tool"] for e in found}, (
        f"Rule 2 ({DOC}, Contract tests): countries/{pack.name}/examples.yaml needs ten or more "
        f"laws examples with at least one per tool {sorted(tools)}"
    )
