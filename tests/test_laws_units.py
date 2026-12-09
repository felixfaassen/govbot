import asyncio

import httpx
import pytest

from countries.nl.laws_index import match_expression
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
        ("wet huur", '"wet" AND "huur"*'),
        ('"recht op bijstand" OR NOT', '"recht op bijstand"'),
        ("art.10 -NEAR(", '"art" AND "10" AND "NEAR"*'),
        ('* " ( )', None),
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
