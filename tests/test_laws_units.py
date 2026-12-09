import asyncio

import httpx
import pytest

from countries.nl.laws_index import Index, match_expression
from countries.nl.laws_xml import parse
from govbot.core import config, http
from govbot.core.errors import SourceUnavailable

XML = b"""<toestand bwb-id="BWBR0000001" inwerkingtreding="2024-01-01">
<wetgeving soort="AMvB"><intitule>Besluit van 1 januari</intitule>
<citeertitel>Testbesluit</citeertitel><wet-besluit><wettekst>
<hoofdstuk bwb-ng-variabel-deel="/Hoofdstuk1"><kop><label>Hoofdstuk</label><nr>1</nr>
<titel>Algemeen</titel></kop>
<artikel bwb-ng-variabel-deel="/Hoofdstuk1/Artikel1.1"><kop><label>Artikel</label><nr>1.1</nr>
<titel>Begrippen</titel></kop>
<lid><lidnr>1</lidnr><al>In dit besluit wordt verstaan onder:</al>
<lijst><li><li.nr>a.</li.nr><al>minister: <nadruk>Onze</nadruk> Minister;</al></li></lijst>
</lid><lid><lidnr>2</lidnr><al>Tweede lid.</al>
<meta-data><jcis><jci versie="1.3" verwijzing="jci1.3:c:x"/></jcis></meta-data></lid></artikel>
<artikel status="vervallen"><kop><nr>1.2</nr></kop><al>[Vervallen]</al></artikel>
</hoofdstuk>
<bijlage bwb-ng-variabel-deel="/Bijlage1" label="Bijlage 1">
<artikel bwb-ng-variabel-deel="/Bijlage1/Artikel1.1"><kop><nr>1.1</nr></kop><al>Zelfde nummer.</al></artikel>
</bijlage></wettekst></wet-besluit></wetgeving></toestand>"""


def test_parse_structure_and_text():
    law = parse(XML)
    assert (law.title, law.type, law.version_date) == (
        "Testbesluit",
        "decree",
        "2024-01-01",
    )
    first, annex = law.articles
    assert (
        first.label == "1.1"
        and first.heading == "Begrippen"
        and first.path == ["Hoofdstuk 1"]
    )
    assert first.anchor == "Hoofdstuk1_Artikel1.1"
    assert first.text == (
        "1 In dit besluit wordt verstaan onder:\na. minister: Onze Minister;\n2 Tweede lid."
    )
    assert annex.label == "1.1 (Bijlage1_Artikel1.1)" and annex.path == ["Bijlage 1"]
    assert [(c["kind"], c["depth"]) for c in law.contents] == [
        ("chapter", 0),
        ("article", 1),
        ("annex", 0),
        ("article", 1),
    ]


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("wet huur", '"wet" OR "huur"*'),
        ('"recht op bijstand" OR NOT', '"recht op bijstand"'),
        ("art.10 -NEAR(", '"art" OR "10" OR "NEAR"*'),
        ('* " ( )', None),
        ("recht op bijstand", '"recht"* OR "bijstand"*'),
        ("wat zegt de", None),
    ],
)
def test_match_expression(query, expected):
    assert match_expression(query) == expected


def test_config_refuses_unknown_key(tmp_path, monkeypatch):
    pack = tmp_path / "xx"
    pack.mkdir()
    real = (
        (config.countries_dir() / "nl" / "country.yaml")
        .read_text()
        .replace("code: nl", "code: xx")
    )
    (pack / "country.yaml").write_text(real + "\nextra: 1\n")
    monkeypatch.setenv("GOVBOT_COUNTRIES", str(tmp_path))
    with pytest.raises(config.ConfigError, match="unknown key extra"):
        config.load("xx")
    (pack / "country.yaml").write_text(
        real.replace("timezone: Europe/Amsterdam", "timezone: ''")
    )
    with pytest.raises(config.ConfigError, match="missing value timezone"):
        config.load("xx")


def test_source_client_retries_once_then_caches(monkeypatch):
    monkeypatch.setattr(http, "RETRY_DELAY", 0)
    answers = iter([503, 200, 500, 500])
    calls = []

    def handler(request):
        calls.append(request.url)
        return httpx.Response(next(answers), content=b"ok")

    client = http.SourceClient({"a.test": 60}, transport=httpx.MockTransport(handler))

    async def run():
        first = await client.get("https://a.test/x")
        again = await client.get("https://a.test/x")
        with pytest.raises(SourceUnavailable):
            await client.get("https://a.test/y")
        return first, again

    first, again = asyncio.run(run())
    assert first.status == 200 and again is first
    assert len(calls) == 4  # x: 503 then 200, cached after; y: 500 twice


def _record(law_id, version_date, valid_until, modified, xml_url):
    return {
        "law_id": law_id,
        "title": "Testbesluit",
        "type": "decree",
        "modified": modified,
        "version_date": version_date,
        "valid_until": valid_until,
        "xml_url": xml_url,
    }


def test_refresh_replaces_expired_law_and_reschedules_failure(tmp_path, monkeypatch):
    from datetime import UTC, datetime, timedelta

    from govbot.servers.laws import make_adapter

    adapter = make_adapter("nl", index_path=tmp_path / "laws.sqlite")
    today = adapter.config.today()
    yesterday = (today - timedelta(days=1)).isoformat()
    adapter.index.create()
    old = _record("BWBR0000001", "2020-01-01", yesterday, "2020-01-01", "https://x/old")
    adapter.index.put(old, parse(XML))
    adapter.index.set_meta(
        watermark="2026-01-01", refreshed_at="2026-01-01T00:00:00+00:00"
    )

    new = _record("BWBR0000001", today.isoformat(), None, "2026-11-01", "https://x/new")
    failing = _record("BWBR0000002", "2026-01-01", None, "2026-11-05", "https://x/fail")

    async def records(query):
        return [failing]  # the expired law is not among the changes since the watermark

    async def in_force(law_ids):
        if law_ids == ["BWBR0000002"]:
            raise SourceUnavailable("down")
        return {"BWBR0000001": new}

    async def law_xml(url, *, cache=True):
        return parse(XML), datetime.now(UTC)

    monkeypatch.setattr(adapter, "_records", records)
    monkeypatch.setattr(adapter, "_in_force", in_force)
    monkeypatch.setattr(adapter, "_law_xml", law_xml)
    report = asyncio.run(adapter.refresh_index())

    assert adapter.index.law("BWBR0000001")["version_date"] == today.isoformat()
    assert report.laws_updated == ["BWBR0000001"] and report.laws_removed == []
    assert adapter.index.meta("watermark") == "2026-11-05"
    assert [r["law_id"] for r in adapter.index.due(today.isoformat())] == [
        "BWBR0000002"
    ]


def test_redirect_loop_is_a_source_error():
    from govbot.core.errors import SourceError

    def handler(request):
        return httpx.Response(302, headers={"Location": str(request.url)})

    client = http.SourceClient({}, transport=httpx.MockTransport(handler))
    with pytest.raises(SourceError):
        asyncio.run(client.get("https://a.test/loop"))


def test_stdio_keeps_log_lines_off_stdout(tmp_path):
    """A failed call logs; over stdio both results must still reach the client intact."""
    import shutil
    import sys
    from pathlib import Path

    from mcp import Client, StdioServerParameters
    from mcp.client.stdio import stdio_client

    from countries.nl.laws_index import Index

    index = Index(tmp_path / "data" / "nl" / "laws.sqlite")
    index.create()
    index.put(
        _record("BWBR0000001", "2024-01-01", None, "2024-01-01", "https://x/a"),
        parse(XML),
    )
    index.set_meta(watermark="2024-01-01", refreshed_at="2026-01-01T00:00:00+00:00")
    command = shutil.which("govbot-laws", path=str(Path(sys.executable).parent))
    server = StdioServerParameters(
        command=command, args=["--country", "nl"], cwd=tmp_path
    )

    errlog = tmp_path / "stderr.log"

    async def run():
        with errlog.open("w") as err:
            async with Client(stdio_client(server, errlog=err)) as client:
                failed = await client.call_tool("get_law", {"law_id": "made-up"})
                found = await client.call_tool("search_laws", {"query": "begrippen"})
                return failed, found

    failed, found = asyncio.run(run())
    assert failed.is_error and failed.structured_content["error"]["code"] == "not_found"
    assert (
        not found.is_error
        and found.structured_content["results"][0]["law_id"] == "BWBR0000001"
    )
    assert '"event": "tool_failed"' in errlog.read_text()  # the log line went to stderr


def test_build_schedules_a_failed_law_and_refresh_indexes_it(tmp_path, monkeypatch):
    from datetime import UTC, datetime

    from govbot.servers.laws import make_adapter

    adapter = make_adapter("nl", index_path=tmp_path / "laws.sqlite")
    today = adapter.config.today().isoformat()
    record = _record("BWBR0000001", "2024-01-01", None, "2024-01-01", "https://x/a")
    source_down = True

    async def in_force(law_ids):
        return {"BWBR0000001": record}

    async def law_xml(url, *, cache=True):
        if source_down:
            raise SourceUnavailable("down")
        return parse(XML), datetime.now(UTC)

    async def records(query):
        return []

    monkeypatch.setattr(adapter, "_in_force", in_force)
    monkeypatch.setattr(adapter, "_law_xml", law_xml)
    monkeypatch.setattr(adapter, "_records", records)

    asyncio.run(adapter.refresh_index(full=True))
    assert adapter.index.law("BWBR0000001") is None
    assert [r["law_id"] for r in adapter.index.due(today)] == ["BWBR0000001"]

    source_down = False
    report = asyncio.run(adapter.refresh_index())
    assert report.laws_added == ["BWBR0000001"]
    assert (
        adapter.index.law("BWBR0000001") is not None and adapter.index.due(today) == []
    )


def test_search_ranks_an_act_above_a_regulation_with_the_same_words(tmp_path):
    index = Index(tmp_path / "laws.sqlite")
    index.create()
    law = parse(XML)
    for law_id, kind in (
        ("BWBR0000001", "ministerial_regulation"),
        ("BWBR0000002", "act"),
    ):
        record = _record(
            law_id, "2024-01-01", None, "2024-01-01", f"https://x/{law_id}"
        )
        index.put(record | {"type": kind}, law)
    rows, total = index.search(match_expression("begrippen minister"), None, 10, 0)
    assert [r["law_id"] for r in rows][:1] == ["BWBR0000002"] and total == len(rows)
    acts, _ = index.search(match_expression("begrippen"), "act", 10, 0)
    assert {r["law_id"] for r in acts} == {"BWBR0000002"}


def test_search_puts_the_named_article_of_the_named_law_first(tmp_path):
    index = Index(tmp_path / "laws.sqlite")
    index.create()
    law = parse(XML)
    for law_id, title in (
        ("BWBR0000001", "Testwet"),
        ("BWBR0000002", "Wijzigingswet Testwet"),
    ):
        record = _record(
            law_id, "2024-01-01", None, "2024-01-01", f"https://x/{law_id}"
        )
        index.put(record | {"type": "act", "title": title}, law)
    query = "Testwet artikel 1.1 minister"
    named = index.named(query, match_expression(query), None)
    assert [(r["law_id"], r["label"]) for r in named][:1] == [("BWBR0000001", "1.1")]
    assert {r["law_id"] for r in named} == {"BWBR0000001"}
    assert index.named("minister begrippen", match_expression("minister"), None) == []


def test_server_serves_extra_tools_and_checks_language():
    from mcp.client import Client

    from govbot.servers.laws import make_server

    class Stub:
        def __init__(self, extra):
            nl = config.load("nl")
            data = nl.data | {"laws": nl.data["laws"] | {"extra_tools": extra}}
            self.config = config.CountryConfig("nl", data, nl.root)

        async def get_law(self, args):
            raise AssertionError("not reached with an unknown language")

        search_laws = get_article = search_transpositions = get_law

    async def call(server, tool, args):
        async with Client(server.server) as client:
            names = {t.name for t in (await client.list_tools()).tools}
            return names, await client.call_tool(tool, args)

    server = make_server(Stub(["search_transpositions"]))
    names, result = asyncio.run(
        call(server, "get_law", {"law_id": "X", "language": "fr"})
    )
    assert "search_transpositions" in names
    assert result.structured_content["error"]["code"] == "invalid_input"
    assert "'fr'" in result.content[0].text
    with pytest.raises(config.ConfigError, match="unknown tool 'search_everything'"):
        make_server(Stub(["search_everything"]))
