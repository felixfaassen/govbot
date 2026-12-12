"""The councils page: what Govbot holds per municipality, province and water board, from the
council adapter's daily bodies (the recordings of 2026-12-12), only while council is on."""

import asyncio
import re
from html import unescape
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient

from countries.nl import council as council_pack
from govbot.core.errors import GovbotError, SourceUnavailable
from govbot.servers import council
from govbot.web import fake_agent
from govbot.web.app import make_app

FILES = Path(__file__).resolve().parent / "files"
RECORDED = {"/api/dcat": "ori-dcat.json", "/api/status": "ori-status.json"}


@pytest.fixture
def calls():
    return []


def site(calls, broken=False):
    def handler(request):
        calls.append(request.url.path)
        if broken:
            return httpx.Response(503)
        return httpx.Response(
            200, content=(FILES / RECORDED[request.url.path]).read_bytes()
        )

    adapter = council.make_adapter("nl", transport=httpx.MockTransport(handler))
    return TestClient(make_app(agent=fake_agent.answer, council=adapter))


def text(response) -> str:
    words = " ".join(unescape(re.sub(r"<[^>]+>", " ", response.text)).split())
    return words.replace(" .", ".")


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("GOVBOT_COUNCIL_URL", "http://council/mcp")


@pytest.mark.parametrize("lang", ["nl", "en"])
def test_without_council_the_page_and_its_link_are_absent(monkeypatch, lang):
    monkeypatch.delenv("GOVBOT_COUNCIL_URL", raising=False)
    client = TestClient(make_app(agent=fake_agent.answer))
    assert client.get(f"/{lang}/councils").status_code == 404
    assert "/councils" not in client.get(f"/{lang}/sources").text


def test_the_page_shows_each_body_from_one_daily_fetch(on, calls):
    client = site(calls)
    nl = client.get("/nl/councils")
    en = client.get("/en/councils")
    assert nl.status_code == en.status_code == 200
    assert '<html lang="en">' in en.text
    assert sorted(calls) == ["/api/dcat", "/api/status"]  # both pages, one fetch
    page = text(nl)
    # totals over all bodies of each kind, stadsdelen left out
    assert "4 van de 5 gemeenten" in page
    assert "3 van de 4 provincies" in page and "3 van de 4 waterschappen" in page
    assert "3 of the 4 water boards" in text(en)
    # a covered body: from which year, its newest meeting, votes
    assert (
        "Houten Sinds 2014. Nieuwste vergadering: donderdag 10 december 2026. "
        "Stemmen per raadslid: alleen als de raad digitaal stemt." in page
    )
    assert 'href="https://openbesluitvorming.nl/?organization=houten"' in nl.text
    # an old newest meeting is marked; Notubiz publishes no member votes
    assert (
        "Leiden Sinds 2013. Nieuwste vergadering: woensdag 30 maart 2022 langer dan "
        "een maand geleden. Stemmen per raadslid: nee." in page
    )
    # not covered, with the reason
    assert "Alphen aan den Rijn Govbot heeft hier niets over" in page
    assert "awaits municipality approval" in page
    # stadsdelen under their city, before the next municipality
    city = page.index("Amsterdam Sinds")
    assert city < page.index("Stadsdeel Amsterdam Noord") < page.index("Groningen")
    assert city < page.index("Stadsdeel Stadsgebied Weesp") < page.index("Groningen")
    # anchors per body and per kind
    assert 'id="houten"' in nl.text and 'href="#water_board"' in nl.text


def test_the_sources_page_links_to_it_when_council_is_on(on, calls):
    client = site(calls)
    assert 'href="/nl/councils"' in client.get("/nl/sources").text
    assert 'href="/en/councils"' in client.get("/en/sources").text
    assert calls == []  # the sources page fetches nothing


def test_the_search_works_without_javascript(on, calls):
    client = site(calls)
    page = text(client.get("/nl/councils", params={"q": "noord"}))
    assert "Stadsdeel Amsterdam Noord" in page and "Amsterdam Sinds" in page
    assert "Weesp" not in page and "Houten" not in page
    assert "Geen provincies met “noord” in de naam." in page
    assert "4 van de 5 gemeenten" in page  # the totals stay those of all bodies
    limburg = text(client.get("/nl/councils", params={"q": "límburg"}))
    assert limburg.count("Limburg Sinds") == 2  # the province and the water board


def test_a_failing_source_gives_a_page_that_says_so(on, calls):
    response = site(calls, broken=True).get("/en/councils")
    assert response.status_code == 503
    assert "temporarily unavailable" in response.text


def outage_adapter(calls, down):
    """The nl council adapter on the recordings, failing while down[0] is true."""

    def handler(request):
        calls.append(request.url.path)
        if down[0]:
            return httpx.Response(503)
        return httpx.Response(
            200, content=(FILES / RECORDED[request.url.path]).read_bytes()
        )

    return council.make_adapter("nl", transport=httpx.MockTransport(handler))


def coverage(adapter):
    return asyncio.run(adapter.council_coverage({"body": "Houten"}))


def test_after_a_failed_fetch_no_request_repeats_for_a_while(on, calls):
    adapter = outage_adapter(calls, down := [True])
    with pytest.raises(GovbotError):
        coverage(adapter)
    tried = len(calls)
    adapter.failed_at -= council_pack.BODIES_RETRY - 5  # a few seconds left
    with pytest.raises(SourceUnavailable):
        coverage(adapter)
    page = TestClient(make_app(agent=fake_agent.answer, council=adapter))
    response = page.get("/nl/councils")
    assert response.status_code == 503
    assert "tijdelijk niet beschikbaar" in response.text
    assert len(calls) == tried  # neither the tool nor the page asked again
    down[0] = False
    adapter.failed_at -= 10  # the window is over: the next one tries again
    assert coverage(adapter)["covered"] is True
    assert len(calls) == tried + 2


def test_during_an_outage_the_last_good_copy_serves(on, calls):
    adapter = outage_adapter(calls, down := [False])
    assert coverage(adapter)["newest_meeting"] == "2026-12-10"
    page = TestClient(make_app(agent=fake_agent.answer, council=adapter))
    assert "niet bereikbaar" not in page.get("/nl/councils").text
    down[0] = True
    adapter._loaded_at -= council_pack.BODIES_TTL + 1  # a day later, when the
    for cache in adapter.http._caches.values():  # hour-long HTTP cache has expired too
        cache.clear()
    result = coverage(adapter)  # the failed refresh serves the copy it has
    assert result["newest_meeting"] == "2026-12-10"
    assert result["sources"][0]["date"] == "2026-12-12"  # the copy's age
    tried = len(calls)
    response = page.get("/nl/councils")
    assert response.status_code == 200
    assert "Dit is de stand van zaterdag 12 december 2026." in text(response)
    assert "Houten" in response.text
    assert len(calls) == tried  # within the window: no new request
