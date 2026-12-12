"""The council server of the nl pack: its tools match schemas/council.*, and every tool answers
not_found until the Open Raadsinformatie adapter is built (issue #15)."""

import asyncio
import json
from pathlib import Path

import httpx
import pytest
from mcp.client import Client

from govbot.core import config
from govbot.core import http as http_module
from govbot.core.errors import SourceUnavailable, error_object
from govbot.servers import council

SCHEMAS = Path(__file__).resolve().parents[1] / "schemas"
TOOLS = sorted(p.name.split(".")[1] for p in SCHEMAS.glob("council.*.input.json"))
# a value for each required argument of the council tools
ARGS = {"body": "Houten", "query": "begroting"}


@pytest.fixture(scope="module")
def server():
    return council.make_server(council.make_adapter("nl"))


def schema(tool: str, direction: str) -> dict:
    return json.loads((SCHEMAS / f"council.{tool}.{direction}.json").read_text())


def test_the_server_lists_its_tools_with_the_schemas(server):
    async def listing():
        async with Client(server.server) as client:
            return (await client.list_tools()).tools

    tools = asyncio.run(listing())
    assert sorted(t.name for t in tools) == TOOLS == sorted(council.DESCRIPTIONS)
    for tool in tools:
        assert tool.input_schema == schema(tool.name, "input"), tool.name
        assert tool.output_schema == schema(tool.name, "output"), tool.name


@pytest.mark.parametrize("tool", TOOLS)
def test_each_tool_answers_not_found(server, tool):
    required = schema(tool, "input")["required"]
    args = {name: ARGS.get(name, "made-up-id") for name in required}

    async def call():
        async with Client(server.server) as client:
            return await client.call_tool(tool, args)

    result = asyncio.run(call())
    assert result.is_error
    error = result.structured_content["error"]
    assert error["code"] == "not_found" and error["retryable"] is False
    assert result.content[0].text.startswith(f"Error in {tool}: ")


@pytest.mark.parametrize("section", ["council:\n", "council: {}\n"])
def test_an_empty_council_section_is_a_config_error(tmp_path, monkeypatch, section):
    nl = (config.countries_dir() / "nl" / "country.yaml").read_text()
    (tmp_path / "xx").mkdir()
    text = nl.replace("code: nl", "code: xx", 1).replace("member_of: [eu]", "")
    start, end = text.index("\ncouncil:"), text.index("\nlinks:")
    (tmp_path / "xx" / "country.yaml").write_text(
        text[:start] + "\n" + section + text[end:]
    )
    monkeypatch.setenv("GOVBOT_COUNTRIES", str(tmp_path))
    with pytest.raises(config.ConfigError, match="missing value council"):
        config.load("xx")


def ori_adapter(handler):
    """The nl council adapter, its requests answered by handler."""
    return council.make_adapter("nl", transport=httpx.MockTransport(handler))


def test_the_ttl_for_open_besluitvorming_is_read_from_config():
    ttl = config.load("nl").cache_ttl("council")["openbesluitvorming.nl"]
    assert ttl == 3600
    cache = ori_adapter(lambda r: httpx.Response(200)).http._caches
    assert cache["openbesluitvorming.nl"].ttl == ttl


def test_open_besluitvorming_gets_the_user_agent():
    seen = []

    def handler(request):
        seen.append(request.headers["User-Agent"])
        return httpx.Response(200, json={})

    http = ori_adapter(handler).http
    asyncio.run(http.get("https://openbesluitvorming.nl/api/stats"))
    assert seen == ["Govbot (https://gov-bot.org; info@gov-bot.org)"]


def test_a_429_from_open_besluitvorming_is_retried_once_then_unavailable(monkeypatch):
    calls, sleeps = [], []

    async def sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(http_module.asyncio, "sleep", sleep)

    def handler(request):
        calls.append(request.url)
        return httpx.Response(429, headers={"Retry-After": "30"})

    http = ori_adapter(handler).http
    with pytest.raises(SourceUnavailable) as raised:
        asyncio.run(http.get("https://openbesluitvorming.nl/api/search?query=x"))
    assert len(calls) == 2 and sleeps == [1.0]  # Retry-After is not waited for
    assert raised.value.status == 429
    error = error_object(raised.value.code, raised.value.message, "test")["error"]
    assert error["code"] == "source_unavailable" and error["retryable"] is True
