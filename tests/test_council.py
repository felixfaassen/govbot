"""The council server of the nl pack: its tools match schemas/council.*, council_coverage resolves
a body from Open Besluitvorming, and every other tool answers not_found until it is built
(issue #15)."""

import asyncio
import json
from pathlib import Path

import httpx
import jsonschema
import pytest
from mcp.client import Client

from countries.nl import council as council_pack
from govbot.core import config
from govbot.core import http as http_module
from govbot.core.errors import InvalidInput, SourceUnavailable, error_object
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


@pytest.mark.parametrize("tool", [t for t in TOOLS if t != "council_coverage"])
def test_each_tool_but_coverage_answers_not_found(server, tool):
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


FILES = Path(__file__).resolve().parent / "files"


def recorded(calls):
    """A handler that answers /api/dcat and /api/status from the trimmed recordings of
    2026-12-12, and counts the requests in calls."""
    names = {"/api/dcat": "ori-dcat.json", "/api/status": "ori-status.json"}

    def handler(request):
        calls.append(request.url.path)
        return httpx.Response(
            200, content=(FILES / names[request.url.path]).read_bytes()
        )

    return handler


@pytest.fixture
def calls():
    return []


@pytest.fixture
def adapter(calls):
    return ori_adapter(recorded(calls))


def coverage(adapter, body):
    return asyncio.run(adapter.council_coverage({"body": body}))


@pytest.mark.parametrize(
    "body, key, kind, code",
    [
        ("Houten", "houten", "municipality", "gm0321"),
        ("gm0321", "houten", "municipality", "gm0321"),
        ("GM0321", "houten", "municipality", "gm0321"),
        ("Gemeente Houten", "houten", "municipality", "gm0321"),
        ("Provincie Limburg", "provincie_limburg", "province", "pv31"),
        ("pv31", "provincie_limburg", "province", "pv31"),
        ("Delfland", "hoogheemraadschap_van_delfland", "water_board", "ws0372"),
        ("ws0372", "hoogheemraadschap_van_delfland", "water_board", "ws0372"),
        ("Alphen aan den Rijn", "alphen_aan_den_rijn", "municipality", "gm0484"),
        ("Drenthe", "drenthe", "province", None),
        ("Rijnland", "rijnland", "water_board", None),
        ("Amsterdam", "amsterdam", "municipality", "gm0363"),
        ("gm0363", "amsterdam", "municipality", "gm0363"),
        ("Amsterdam-Noord", "amsterdam_noord", "district", None),
        ("amsterdam noord", "amsterdam_noord", "district", None),
        ("Stadsgebied Weesp", "amsterdam_weesp", "district", None),
    ],
)
def test_a_body_resolves_by_name_or_code(adapter, body, key, kind, code):
    found = asyncio.run(adapter.body(body))
    assert (found.key, found.kind, found.code) == (key, kind, code)


@pytest.mark.parametrize("body", ["Limburg", "Groningen"])
def test_an_ambiguous_name_names_the_candidates(adapter, body):
    with pytest.raises(InvalidInput) as raised:
        asyncio.run(adapter.body(body))
    assert "more than one body" in raised.value.message
    assert raised.value.message.count(body) >= 3  # the name asked and two candidates


def test_an_unknown_body_names_close_matches(adapter):
    with pytest.raises(InvalidInput) as raised:
        asyncio.run(adapter.body("Houtenn"))
    assert "Close matches: Houten (municipality, gm0321)" in raised.value.message
    with pytest.raises(InvalidInput, match="No municipality") as raised:
        asyncio.run(adapter.body("Atlantis"))
    assert "Close matches" not in raised.value.message


@pytest.mark.parametrize(
    "body, covered, newest",
    [
        ("Houten", True, "2026-12-10"),  # current
        ("Leiden", True, "2022-03-30"),  # stale
        ("Alphen aan den Rijn", False, None),
        ("Provincie Limburg", True, "2026-12-11"),
        ("Flevoland", True, "2021-12-22"),
        ("Drenthe", False, None),
        ("Delfland", True, "2026-12-10"),
        ("Aa en Maas", True, "2026-11-26"),
        ("Rijnland", False, None),
        ("Amsterdam", True, "2026-12-09"),
        ("Amsterdam-Noord", True, "2026-12-02"),
    ],
)
def test_coverage_validates_against_its_schema(adapter, body, covered, newest):
    result = coverage(adapter, body)
    jsonschema.validate(result, schema("council_coverage", "output"))
    assert result["covered"] is covered and result["newest_meeting"] == newest
    if covered:
        assert isinstance(result["first_year"], int)
        assert result["reason"] is None
        assert result["sources"][0]["url"].endswith(
            f"?organization={result['sources'][0]['identifier']}"
        )
    else:
        assert result["first_year"] is None
        assert "awaits municipality approval" in result["reason"]


def test_a_notubiz_council_publishes_no_votes(adapter):
    assert coverage(adapter, "Amsterdam")["votes"] is False
    assert coverage(adapter, "Houten")["votes"] is None


def test_the_bodies_are_read_once_a_day(adapter, calls, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(council_pack.time, "monotonic", lambda: clock[0])
    coverage(adapter, "Houten")
    clock[0] += 23 * 3600
    coverage(adapter, "Amsterdam")
    assert calls == ["/api/dcat", "/api/status"]
    adapter.http._caches[
        "openbesluitvorming.nl"
    ].clear()  # past the hour of the host cache
    clock[0] += 2 * 3600
    coverage(adapter, "Houten")
    assert calls == ["/api/dcat", "/api/status"] * 2


def bodies_with(*sources, datasets=()):
    """The recorded bodies, with extra /api/status sources and /api/dcat datasets."""
    dcat = json.loads((FILES / "ori-dcat.json").read_text())
    status = json.loads((FILES / "ori-status.json").read_text())
    status["sources"] += list(sources)
    dcat["@graph"] += list(datasets)
    return council_pack.Bodies(dcat, status, None)


def source(key, label, kind, **fields):
    return {
        "sourceKey": key,
        "label": label,
        "organizationType": kind,
        "supplier": "ibabs",
        "state": "not_implemented",
        **fields,
    }


def test_an_unimported_body_resolves_by_its_kind_and_name():
    # made up: no unimported body shares its name with another on 2026-12-12
    bodies = bodies_with(source("drenthe_gm", "Drenthe", "gemeente", cbsId="GM9999"))
    assert bodies.resolve("Provincie Drenthe").key == "drenthe"
    assert bodies.resolve("Gemeente Drenthe").key == "drenthe_gm"
    with pytest.raises(InvalidInput, match="more than one body"):
        bodies.resolve("Drenthe")


def test_an_odd_source_is_skipped_and_logged(capsys):
    dataset = {
        "@id": "https://openbesluitvorming.nl/api/dcat#zonder_publisher",
        "@type": ["dcat:Dataset"],
    }
    bodies = bodies_with(
        source("regio", "Regio Foodvalley", "gemeenschappelijke_regeling"),
        source("zonder_publisher", "Zonder Publisher", "gemeente"),
        datasets=[dataset],
    )
    assert "regio" not in bodies.bodies and "zonder_publisher" not in bodies.bodies
    assert bodies.resolve("Houten").key == "houten"
    logged = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    skipped = [
        line["source"] for line in logged if line["event"] == "council_source_skipped"
    ]
    assert skipped == ["regio", "zonder_publisher"]
