"""The council server of the nl pack: its tools match schemas/council.*, and every tool answers
not_found until the Open Raadsinformatie adapter is built (issue #15)."""

import asyncio
import json
from pathlib import Path

import pytest
from mcp.client import Client

from govbot.core import config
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
