"""The councils page: what Govbot holds per municipality, province and water board, from the
council adapter's daily bodies (the recordings of 2026-12-12), only while council is on."""

import asyncio
import json
import re
import shutil
import subprocess
from html import unescape
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient

from countries.nl import council as council_pack
from countries.nl import council_index
from govbot.core.errors import GovbotError, SourceUnavailable
from govbot.servers import council
from govbot.web import fake_agent
from govbot.web.app import make_app

FILES = Path(__file__).resolve().parent / "files"
RECORDED = {"/api/dcat": "ori-dcat.json", "/api/status": "ori-status.json"}


@pytest.fixture
def calls():
    return []


def site(calls, broken=False, index_path=None):
    def handler(request):
        calls.append(request.url.path)
        if broken:
            return httpx.Response(503)
        return httpx.Response(
            200, content=(FILES / RECORDED[request.url.path]).read_bytes()
        )

    adapter = council.make_adapter(
        "nl", transport=httpx.MockTransport(handler), index_path=index_path
    )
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


def test_the_search_sits_above_the_totals_with_jump_links(on, calls):
    response = site(calls).get("/nl/councils")
    html = response.text
    assert html.index('id="q"') < html.index('class="figures"')
    assert "Gemeenten · Provincies · Waterschappen · Archief" in text(response)
    assert 'role="status"' in html and "/assets/councils.js?v=" in html
    assert '<li id="houten" data-name="Houten">' in html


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


def test_former_municipalities_have_an_archive_block(on, calls, monkeypatch):
    client = site(calls)
    nl = client.get("/nl/councils")
    page = text(nl)
    # ORI's status names the merger, as CBS lists it: Weesp into Amsterdam on 24 March 2022
    archive = page.index("Voormalige gemeenten (archief)")
    assert page.index("Waterschappen") < archive < page.index("Weesp Opgegaan in")
    assert "Weesp Opgegaan in Amsterdam in 2022. Sinds 2009." in page
    assert "4 van de 5 gemeenten" in page  # the totals count current bodies only
    assert "Former municipalities (archive)" in text(client.get("/en/councils"))
    found = text(client.get("/nl/councils", params={"q": "weesp"}))
    assert "Weesp Opgegaan in Amsterdam" in found  # the archive stays findable
    assert "Stadsdeel Stadsgebied Weesp" in found
    # no archive block when no former municipality matches
    assert "archief" not in text(client.get("/nl/councils", params={"q": "houten"}))


@pytest.mark.parametrize("lang", ["nl", "en"])
def test_the_footer_links_to_the_page_only_when_council_is_on(monkeypatch, lang):
    monkeypatch.delenv("GOVBOT_COUNCIL_URL", raising=False)
    off = TestClient(make_app(agent=fake_agent.answer)).get(f"/{lang}/about").text
    assert "/councils" not in off
    monkeypatch.setenv("GOVBOT_COUNCIL_URL", "http://council/mcp")
    on = site([]).get(f"/{lang}/about").text
    assert f'href="/{lang}/councils"' in on


def test_coverage_names_a_merger_and_links_the_page_for_an_uncovered_body(calls):
    adapter = outage_adapter(calls, [False])
    weesp = asyncio.run(adapter.council_coverage({"body": "Weesp"}))
    assert weesp["kind"] == "municipality" and weesp["covered"] is True
    assert (weesp["merged_into"], weesp["merged_year"]) == ("Amsterdam", 2022)
    assert weesp["page"] is None
    alphen = asyncio.run(
        adapter.council_coverage({"body": "Alphen aan den Rijn", "language": "en"})
    )
    assert alphen["page"] == "https://gov-bot.org/en/councils#alphen_aan_den_rijn"
    assert alphen["merged_into"] is None
    houten = asyncio.run(adapter.council_coverage({"body": "Houten"}))
    assert houten["page"] is None and houten["merged_year"] is None
    drenthe = asyncio.run(adapter.council_coverage({"body": "Drenthe"}))
    assert drenthe["page"].startswith("https://gov-bot.org/nl/councils#")


def test_a_hanging_source_also_starts_the_pause(calls):
    async def hang(request):
        calls.append(request.url.path)
        await asyncio.sleep(60)

    adapter = council.make_adapter("nl", transport=httpx.MockTransport(hang))

    async def twice():
        # as ToolServer cuts a call off at its time limit
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(adapter.council_coverage({"body": "Houten"}), 0.1)
        with pytest.raises(SourceUnavailable):  # a regression times out instead
            await asyncio.wait_for(adapter.council_coverage({"body": "Houten"}), 1)

    asyncio.run(twice())
    assert calls == ["/api/dcat"]  # the second call asked nothing


@pytest.mark.parametrize("query", ["gemeente Houten", "Gemeente-Houten", "houten"])
def test_the_search_takes_a_kind_word_in_front(on, calls, query):
    page = text(site(calls).get("/nl/councils", params={"q": query}))
    assert "Houten Sinds 2014" in page and "Leiden" not in page


def test_the_search_finds_a_kind_word_in_the_name(on, calls):
    client = site(calls)
    page = text(client.get("/nl/councils", params={"q": "hoogheemraadschap"}))
    assert "Hoogheemraadschap Van Delfland Sinds 2007" in page
    assert "Houten" not in page
    page = text(client.get("/nl/councils", params={"q": "Provincie Limburg"}))
    assert "Limburg Sinds 2005" in page and "Limburg Sinds 2017" in page


# one list for Bodies.matches and its copy in councils.js, so the two keep the same rule
MATCHES = [
    ("Provincie Utrecht", "Provincie Utrecht", True),
    ("Provincie Utrecht", "Utrecht", True),
    ("Wetterskip", "Wetterskip Fryslân", True),
    ("gemeente Houten", "Houten", True),
    ("gemeente Houten", "Leiden", False),
    ("fryslan", "Wetterskip Fryslân", True),
    ("LÍMBURG", "Provincie Limburg", True),
    ("amsterdam-noord", "Amsterdam Noord", True),
    ("Noord  ", "Amsterdam-Noord", True),
    ("waterschap van", "Waterschap Aa en Maas", False),
    ("hoogheemraadschap van delfland", "Hoogheemraadschap van Delfland", True),
    ("", "Houten", True),
]


@pytest.mark.parametrize("query, name, found", MATCHES)
def test_matches_strips_the_kind_word_from_the_query_only(query, name, found):
    assert council_pack.Bodies.matches(query, name) is found


def test_the_script_filters_by_the_same_rule():
    node = shutil.which("node")
    if not node:
        pytest.skip("no node")
    script = (
        Path(council_pack.__file__).parents[2] / "src/govbot/web/static/councils.js"
    )
    check = (
        "const m = require(process.argv[1]);"
        "const cases = JSON.parse(require('fs').readFileSync(0, 'utf8'));"
        "console.log(JSON.stringify(cases.map(([q, n]) => m(q, n))))"
    )
    run = subprocess.run(
        [node, "-e", check, str(script)],
        input=json.dumps(MATCHES),
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(run.stdout) == [found for _, _, found in MATCHES]


@pytest.mark.parametrize("lang", ["nl", "en"])
@pytest.mark.parametrize("page", ["", "sources", "sponsors", "developers", "about"])
def test_the_site_names_the_councils_only_when_council_is_on(monkeypatch, lang, page):
    water = "waterschappen" if lang == "nl" else "water boards"
    monkeypatch.delenv("GOVBOT_COUNCIL_URL", raising=False)
    off = text(TestClient(make_app(agent=fake_agent.answer)).get(f"/{lang}/{page}"))
    assert "Open Besluitvorming" not in off
    if page:  # the home page's news line may announce the councils already
        assert water not in off
    monkeypatch.setenv("GOVBOT_COUNCIL_URL", "http://council/mcp")
    on = text(site([]).get(f"/{lang}/{page}"))
    assert water in on
    if page != "about":
        assert "Open Besluitvorming" in on


def test_the_home_card_links_to_the_councils_page(on):
    home = site([]).get("/nl/").text
    assert (
        '<a class="more" href="/nl/councils">Staat jouw gemeente erbij? →</a>' in home
    )


def test_the_page_says_yes_where_the_index_holds_member_votes(on, calls, tmp_path):
    index = council_index.CouncilIndex(tmp_path / "council.sqlite")
    index.create()
    vote = {"option": "voor", "voter": "p1", "voter_name": "A", "group": "g1"}
    index.put(
        [
            {
                "entity_id": "motion:ibabs:gemeente:houten:1",
                "source_key": "houten",
                "payload": {"name": "Motie", "result": "aangenomen", "votes": [vote]},
            }
        ]
    )
    client = site(calls, index_path=index.path)
    houten = (
        "Nieuwste vergadering: donderdag 10 december 2026. Stemmen per raadslid: ja."
    )
    assert houten in text(client.get("/nl/councils"))
    assert "2026. Votes per member: yes." in text(client.get("/en/councils"))
