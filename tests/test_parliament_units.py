"""Unit tests for the nl parliament adapter: value mappings, vote totals, text and paging,
and the change feed."""

import asyncio
import xml.etree.ElementTree as ET

import httpx
import pytest

from countries.nl.parliament import (
    ODATA,
    PARTIES_PAGE,
    activity_page,
    appreciation,
    case_page,
    document_page,
    document_type,
    outcome,
    paper_id,
    party_pages,
    seat_counts,
    vote_totals,
    words,
)
from countries.nl.parliament_xml import paginate, paper_text, report, text_pages
from govbot.core.errors import InvalidInput, SourceError
from govbot.servers.parliament import make_adapter


@pytest.mark.parametrize(
    ("soort", "expected"),
    [
        ("Wetsvoorstel", "bill"),
        ("Voorstel van wet (initiatiefvoorstel)", "bill"),
        ("Wetgeving", "bill"),
        ("Amendement (gewijzigd/nader/vervangend)", "amendment"),
        ("Motie (gewijzigd/nader)", "motion"),
        ("Brief regering", "letter"),
        ("Brief Kamer", "letter"),
        ("Schriftelijke vragen", "written_questions"),
        ("Antwoord schriftelijke vragen", "answers"),
        ("Verslag van een commissiedebat", "report"),
        ("Bijlage", "other"),
        (None, "other"),
    ],
)
def test_document_type(soort, expected):
    assert document_type(soort) == expected


@pytest.mark.parametrize(
    ("soort", "expected"),
    [
        ("Stemmen - aangenomen", "adopted"),
        ("Stemmen - zonder stemming aannemen", "adopted"),
        ("Stemmen - verworpen", "rejected"),
        ("Stemmen - ingetrokken", "withdrawn"),
        ("Stemmen - aangehouden (al tijdens debat)", "postponed"),
        ("Stemmen - uitgesteld", "postponed"),
        ("Behandelen [en afdoen]", "other"),
        (None, "other"),
    ],
)
def test_outcome(soort, expected):
    assert outcome(soort) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("Ontraden", "Ontraden"),
        ("Oordeel Kamer", "Oordeel Kamer"),
        ("Nog niet bekend", None),
        ("Niet beschikbaar bij gewijzigde moties en/of amendementen", None),
        ("Geen (expliciete) appreciatie", None),
        ("", None),
        (None, None),
    ],
)
def test_appreciation(value, expected):
    assert appreciation({"Kabinetsappreciatie": value}) == expected


def test_vote_totals_by_party_and_by_member():
    parties = [
        {"party": "A", "seats": 20, "position": "for"},
        {"party": "B", "seats": 5, "position": "against"},
        {"party": "C", "seats": 1, "position": "not_participating"},
    ]
    assert vote_totals("by_party", parties, []) == {
        "for": 20,
        "against": 5,
        "not_participating": 1,
    }
    members = [{"position": "for"}, {"position": "for"}, {"position": "against"}]
    assert vote_totals("by_member", [], members) == {
        "for": 2,
        "against": 1,
        "not_participating": 0,
    }


def test_paper_id():
    dossier = [{"Nummer": 37020, "Toevoeging": "J"}]
    assert paper_id({"Kamerstukdossier": dossier, "Volgnummer": 11}) == "kst-37020-J-11"
    assert (
        paper_id({"Kamerstukdossier": [{"Nummer": 36200}], "Volgnummer": 1})
        == "kst-36200-1"
    )
    assert paper_id({"Kamerstukdossier": [], "Volgnummer": 1}) is None
    assert (
        paper_id({"Kamerstukdossier": dossier, "Volgnummer": 11, "Soort": "Bijlage"})
        is None
    )


def test_paginate_and_text_pages():
    assert paginate(["a" * 6, "b" * 6, "c" * 3, "d" * 20], size=10) == [
        [0],
        [1, 2],
        [3],
    ]
    pages = text_pages("x" * 25 + "\nshort", size=10)
    assert all(len(p) <= 11 for p in pages)
    assert "".join(pages).replace("\n", "") == "x" * 25 + "short"


def test_paper_text_puts_blocks_on_lines():
    root = ET.fromstring(
        "<officiele-publicatie><kamerstuk><titel>MOTIE</titel>"
        "<al>De Kamer,</al><al>verzoekt   de regering</al></kamerstuk></officiele-publicatie>"
    )
    assert paper_text(root) == "MOTIE\nDe Kamer,\nverzoekt de regering"


VLOS = "http://www.tweedekamer.nl/ggm/vergaderverslag/v1.0"


def test_report_turns_of_one_activity():
    speaker = (
        "<spreker><fractie>VVD</fractie><verslagnaam>Van Campen</verslagnaam>"
        "<voornaam>Thom</voornaam><functie>lid Tweede Kamer</functie></spreker>"
    )
    root = ET.fromstring(
        f'<vlosCoreDocument xmlns="{VLOS}"><vergadering><titel>34e vergadering</titel>'
        "<datum>2026-12-08T00:00:00</datum>"
        "<activiteit><onderwerp>Other</onderwerp><parlisid>2026A00001</parlisid></activiteit>"
        "<activiteit><onderwerp>Milieuraad</onderwerp><parlisid>2026A09193</parlisid>"
        f"<woordvoerder>{speaker}<isvoorzitter>true</isvoorzitter><tekst><alinea>"
        "<alineaitem>De <nadruk>voorzitter</nadruk>:</alineaitem>"
        "<alineaitem>Ik heropen de vergadering.</alineaitem></alinea></tekst></woordvoerder>"
        "</activiteit></vergadering></vlosCoreDocument>"
    )
    found = report(root, "2026A09193")
    assert found == {
        "title": "Milieuraad",
        "date": "2026-12-08",
        "turns": [
            {
                "speaker": "Thom Van Campen",
                "party": "VVD",
                "role": "chair",
                "text": "Ik heropen de vergadering.",
            }
        ],
    }
    assert report(root, "2026A99999") is None


def _feed(category: str, entries: list[tuple[int, str]], more: str | None) -> str:
    """An Atom page; entries are (token of the entry, timestamp)."""
    tag = category.lower()
    body = "".join(
        "<entry>"
        f'<updated>{at}</updated><link rel="next" href="{FEED_URL}?skiptoken={token}&amp;category={category}"/>'
        f'<content type="application/xml"><{tag} xmlns="{TK}" id="{category}-{token}">'
        + ('<besluit ref="B-1"/>' if category == "Stemming" else "")
        + ("<soort>Commissiedebat</soort>" if category == "Activiteit" else "")
        + f"</{tag}></content></entry>"
        for token, at in entries
    )
    link = f'<link rel="next" href="{more.replace("&", "&amp;")}"/>' if more else ""
    return f'<feed xmlns="http://www.w3.org/2005/Atom">{link}{body}</feed>'


FEED_URL = "https://gegevensmagazijn.tweedekamer.nl/SyncFeed/2.0/Feed"
TK = "http://www.tweedekamer.nl/xsd/tkData/v1-0"


def test_changes_merges_categories_oldest_first_one_change_per_vote():
    pages = {
        ("Besluit", "100"): _feed(
            "Besluit",
            [(101, "2026-12-09T10:00:00Z")],
            f"{FEED_URL}?skiptoken=101&category=Besluit",
        ),
        ("Besluit", "101"): _feed("Besluit", [(105, "2026-12-09T10:04:00Z")], None),
        # two Stemming rows of one vote (Besluit B-1)
        ("Stemming", "100"): _feed(
            "Stemming",
            [(102, "2026-12-09T10:01:00Z"), (103, "2026-12-09T10:01:00Z")],
            None,
        ),
        ("Document", "100"): _feed("Document", [(104, "2026-12-09T10:02:00Z")], None),
        ("Activiteit", "100"): _feed("Activiteit", [], None),
    }

    def answer(request: httpx.Request) -> httpx.Response:
        key = (request.url.params["category"], request.url.params["skiptoken"])
        return httpx.Response(200, text=pages[key])

    adapter = make_adapter("nl", httpx.MockTransport(answer))

    async def collect():
        return [c async for c in adapter.changes("100")]

    changes = asyncio.run(collect())
    assert [(c.kind, c.id, c.cursor) for c in changes] == [
        ("decision", "Besluit-101", "101"),
        ("vote", "B-1", "103"),
        ("document", "Document-104", "104"),
        ("decision", "Besluit-105", "105"),
    ]


def test_feed_end_finds_the_last_token_with_a_change_after_it():
    last = 25_046_492  # the newest change has this token

    def answer(request: httpx.Request) -> httpx.Response:
        token = int(request.url.params["skiptoken"])
        if token > 1_000_000_000:  # the source refuses a token beyond its range
            return httpx.Response(400, json={"status": 400})
        entries = [(last, "2026-12-09T10:00:00Z")] if token < last else []
        return httpx.Response(200, text=_feed("Besluit", entries, None))

    adapter = make_adapter("nl", httpx.MockTransport(answer))
    assert asyncio.run(adapter._feed_end()) == last - 1


def test_next_page_with_unreadable_json_is_a_source_error():
    def answer(request: httpx.Request) -> httpx.Response:
        if "$skiptoken" in request.url.params:
            return httpx.Response(200, text="<html>not json</html>")
        return httpx.Response(
            200,
            json={
                "value": [{"Id": "a"}],
                "@odata.nextLink": f"{ODATA}/Fractie?$skiptoken=250",
            },
        )

    adapter = make_adapter("nl", httpx.MockTransport(answer))
    with pytest.raises(SourceError):
        asyncio.run(adapter._all("Fractie", {"$select": "Id"}))


def test_seat_counts_counts_a_seat_once_on_a_handover_day():
    seats = [
        {"FractieZetel_Id": "z1", "FractieZetel": {"Fractie_Id": "f1"}},
        {"FractieZetel_Id": "z1", "FractieZetel": {"Fractie_Id": "f1"}},  # successor
        {"FractieZetel_Id": "z2", "FractieZetel": {"Fractie_Id": "f1"}},
        {"FractieZetel_Id": "z3", "FractieZetel": {"Fractie_Id": "f2"}},
    ]
    assert seat_counts(seats) == {"f1": 2, "f2": 1}


def test_reports_today_only_for_debates_the_report_holds():
    adapter = make_adapter("nl", httpx.MockTransport(lambda r: answer_reports(r)))
    today = adapter.config.today().isoformat()

    def answer_reports(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/Vergadering"):
            meeting = {
                "Id": "m1",
                "Soort": "Plenair",
                "Titel": "35e vergadering",
                "Datum": f"{today}T00:00:00+01:00",
                "Verslag": [
                    {"Id": "v1", "Soort": "Tussenpublicatie", "GewijzigdOp": "1"},
                    {"Id": "v2", "Soort": "Tussenpublicatie", "GewijzigdOp": "2"},
                ],
            }
            return httpx.Response(200, json={"value": [meeting]})
        assert request.url.path.endswith("/Verslag(v2)/resource"), request.url
        return httpx.Response(
            200,
            text=f'<vlosCoreDocument xmlns="{VLOS}"><vergadering><activiteit>'
            "<parlisid>2026A00001</parlisid></activiteit></vergadering></vlosCoreDocument>",
        )

    held, later = (
        {
            "Id": key,
            "Soort": "Plenair debat",
            "Nummer": number,
            "Datum": f"{today}T10:00:00+01:00",
        }
        for key, number in (("a1", "2026A00001"), ("a2", "2026A00002"))
    )
    assert asyncio.run(adapter._reports([held, later])) == {"a1": "m1:2026A00001"}


def test_reports_picks_the_meeting_that_holds_the_debate_on_a_day_with_two():
    day = "2020-12-08"  # the source has two plenary meetings that day
    holds = {"v1": "2020A00001", "v2": "2020A00002"}

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/Vergadering"):
            meetings = [
                {
                    "Id": f"m{n}",
                    "Soort": "Plenair",
                    "Titel": f"{n}e vergadering",
                    "Datum": f"{day}T00:00:00+01:00",
                    "Verslag": [
                        {"Id": f"v{n}", "Soort": "Eindpublicatie", "GewijzigdOp": "1"}
                    ],
                }
                for n in (1, 2)
            ]
            return httpx.Response(200, json={"value": meetings})
        key = request.url.path.split("Verslag(")[1].split(")")[0]
        return httpx.Response(
            200,
            text=f'<vlosCoreDocument xmlns="{VLOS}"><vergadering><activiteit>'
            f"<parlisid>{holds[key]}</parlisid></activiteit></vergadering></vlosCoreDocument>",
        )

    adapter = make_adapter("nl", httpx.MockTransport(answer))
    debates = [
        {
            "Id": f"a{n}",
            "Soort": "Plenair debat",
            "Nummer": f"2020A0000{n}",
            "Datum": f"{day}T10:00:00+01:00",
        }
        for n in (1, 2, 3)
    ]
    assert asyncio.run(adapter._reports(debates)) == {
        "a1": "m1:2020A00001",
        "a2": "m2:2020A00002",
    }


def test_words_drop_stopwords_cap_and_shorten():
    query = (
        "Motie van het lid Van Brenk over de AOW-leeftijd bij dalende levensverwachting"
    )
    assert words(query) == ["Brenk", "AOW-leeft", "dalende", "levensverwacht"]
    # a long word loses its last letters, so other forms of it match too
    assert words("Stoffer intrekking") == ["Stoffer", "intrekk"]
    # a case or document number stays whole
    assert words("Stoffer 2026Z26127 2026D18307") == [
        "Stoffer",
        "2026Z26127",
        "2026D18307",
    ]
    six = "Stoffer motion withdraw intervention South Africa genocide case Israel"
    assert words(six) == [
        "Stoffer",
        "withdraw",
        "intervent",
        "South",
        "Africa",
        "genocide",
    ]
    assert words("de en") == ["de", "en"]  # nothing left: the query as typed


def test_vote_query_searches_cases_first_and_400_is_invalid_input():
    seen = []

    def answer(request):
        seen.append(request.url.path.rsplit("/", 1)[-1])
        if request.url.path.endswith("/Zaak"):
            flt = request.url.params["$filter"]
            assert "'Brenk'" in flt and "'van'" not in flt
            return httpx.Response(200, json={"value": []})
        return httpx.Response(400, json={"error": {"message": "node count"}})

    adapter = make_adapter("nl", httpx.MockTransport(answer))
    result = asyncio.run(
        adapter.search_votes({"query": "motie van het lid Van Brenk over de AOW"})
    )
    assert result["results"] == [] and seen == ["Zaak"]
    assert "Zaak" in result["sources"][0]["identifier"]
    with pytest.raises(InvalidInput):
        asyncio.run(adapter.search_votes({"party": "x"}))


def test_search_falls_back_to_the_record_when_publications_fail():
    besluit = {
        "Id": "11111111-1111-1111-1111-111111111111",
        "BesluitSoort": "Stemmen - verworpen",
        "BesluitTekst": "Verworpen.",
        "StemmingsSoort": None,
        "GewijzigdOp": "2026-12-08T12:00:00Z",
        "Agendapunt": {"Id": "a", "Activiteit": {"Datum": "2026-12-08T10:00:00"}},
        "Zaak": [
            {
                "Id": "z",
                "Nummer": "2026Z00001",
                "Soort": "Motie",
                "Titel": "Motie over iets",
                "Onderwerp": "Motie over iets",
                "Document": [
                    {
                        "Id": "d",
                        "Soort": "Motie",
                        "DocumentNummer": "2026D00007",
                        "Volgnummer": 7,
                        "Datum": "2026-12-01T00:00:00",
                        "Kamerstukdossier": [{"Nummer": 37020, "Toevoeging": "XV"}],
                    }
                ],
            }
        ],
    }

    def answer(request):
        if request.url.host != "gegevensmagazijn.tweedekamer.nl":
            return httpx.Response(500)  # the publications source is down
        return httpx.Response(200, json={"value": [besluit]})

    adapter = make_adapter("nl", httpx.MockTransport(answer))
    result = asyncio.run(adapter.search_decisions({"case_number": "2026Z00001"}))
    assert [r["decision_id"] for r in result["results"]] == [besluit["Id"]]
    assert result["sources"][0]["identifier"] == f"Besluit({besluit['Id']})"
    assert result["sources"][0]["url"] == (
        "https://www.tweedekamer.nl/kamerstukken/detail?id=2026Z00001&did=2026D00007"
    )


def test_pages_for_people():
    tk = "https://www.tweedekamer.nl"
    assert document_page("2026D1") == f"{tk}/kamerstukken/detail?id=2026D1&did=2026D1"
    assert document_page(None) is None
    zaak = {
        "Nummer": "2026Z1",
        "Document": [
            {"DocumentNummer": "2026D2", "Datum": "2026-12-02"},
            {"DocumentNummer": "2026D1", "Datum": "2026-12-01"},
            {"DocumentNummer": None, "Datum": "2026-12-03"},
        ],
    }
    assert case_page([zaak]) == f"{tk}/kamerstukken/detail?id=2026Z1&did=2026D2"
    assert case_page([{"Nummer": "2026Z1", "Document": []}]) is None
    assert case_page([]) is None
    assert activity_page(True, "2026A1").endswith(
        "/plenaire_vergaderingen/details/activiteit?id=2026A1"
    )
    assert activity_page(False, "2026A1").endswith(
        "/commissievergaderingen/details?id=2026A1"
    )
    page = (
        b'<a class="x" href="/kamerleden_en_commissies/fracties/partij_voor_de_vrijheid">'
        b"<span>Partij voor de\n Vrijheid</span></a>"
        b'<a href="/kamerleden_en_commissies/fracties/cda">Christen-Democratisch App&egrave;l</a>'
    )
    assert party_pages(page) == {
        "Partij voor de Vrijheid": f"{PARTIES_PAGE}/partij_voor_de_vrijheid",
        "Christen-Democratisch Appèl": f"{PARTIES_PAGE}/cda",
    }


def test_report_page_for_past_plenary_and_otherwise_the_debate():
    adapter = make_adapter("nl", httpx.MockTransport(lambda r: httpx.Response(500)))
    today = adapter.config.today().isoformat()
    plenary = {
        "Soort": "Plenair",
        "Datum": "2026-12-03T00:00:00+01:00",
        "Vergaderjaar": "2026-2027",
        "VergaderingNummer": 33,
    }
    assert adapter._report_page(plenary, "2026A1") == (
        "https://www.tweedekamer.nl/kamerstukken/plenaire_verslagen/detail/2026-2027/33"
    )
    ongoing = plenary | {"Datum": f"{today}T00:00:00+01:00"}
    assert adapter._report_page(ongoing, "2026A1") == activity_page(True, "2026A1")
    committee = plenary | {"Soort": "Commissie", "VergaderingNummer": 0}
    assert adapter._report_page(committee, "2026A1") == activity_page(False, "2026A1")
    assert adapter._report_page(committee, "") is None


def test_search_votes_abstain_matches_no_house_vote():
    """The House records no abstentions: position abstain filters on an empty Soort and the
    search returns an empty page, where it once raised a KeyError."""
    adapter = make_adapter("nl", httpx.MockTransport(lambda r: httpx.Response(500)))
    filters = []

    async def party_ids(party):
        return ["'id-x'"]

    async def search(entity, given, args, orderby, **detail):
        filters.extend(given)
        return [], False, None

    adapter._party_ids, adapter._search = party_ids, search
    page = asyncio.run(adapter.search_votes({"party": "X", "position": "abstain"}))
    assert any("s/Soort eq ''" in f for f in filters), filters
    assert page["results"] == [] and page["next_offset"] is None
    assert len(page["sources"]) == 1


def test_a_bill_search_filters_on_the_case_type_and_bounds_the_word_search_by_date():
    """type bill keeps decisions on bill cases; date_from also bounds the Zaak word search,
    whose sort over every match is what makes it slow."""
    requests = []

    def respond(request):
        requests.append(request.url.params["$filter"])
        return httpx.Response(200, json={"value": []})

    adapter = make_adapter("nl", httpx.MockTransport(respond))
    filters = []

    async def search(entity, given, args, orderby, **detail):
        filters.extend(given)
        return [], False, None

    adapter._search = search
    asyncio.run(adapter.search_decisions({"type": "bill", "date_from": "2026-06-01"}))
    assert "Zaak/any(z:(startswith(z/Soort,'Wetsvoorstel') or " in " ".join(filters)
    asyncio.run(adapter.search_decisions({"query": "zorg", "date_from": "2026-06-01"}))
    assert "GewijzigdOp ge 2026-06-01T00:00:00+02:00" in requests[0]


@pytest.mark.parametrize("tool", ["search_votes", "search_decisions"])
def test_a_dossier_as_house_case_number_searches_the_dossier(tool):
    """The model passes a dossier (28498, 37020-XXII) as case_number for the House, where a case
    number is a Zaak number: it searches the dossier; a paper number gets a hint (#56)."""
    adapter = make_adapter("nl", httpx.MockTransport(lambda r: httpx.Response(500)))
    filters = []

    async def search(entity, given, args, orderby, **detail):
        filters.append(" and ".join(given))
        return [], False, None

    adapter._search = search
    house = {"chamber": "tweede-kamer"}
    for number in ["28498", "37020-XXII", "37020 xxii", "2026Z12345"]:
        asyncio.run(getattr(adapter, tool)({**house, "case_number": number}))
    assert "Zaak/any(z:z/Kamerstukdossier/any(k:k/Nummer eq 28498))" in filters[0]
    dossier = "Zaak/any(z:z/Kamerstukdossier/any(k:k/Nummer eq 37020 and k/Toevoeging eq 'XXII'))"
    assert dossier in filters[1] and dossier in filters[2]
    assert "Zaak/any(z:z/Nummer eq '2026Z12345')" in filters[3]
    assert "Kamerstukdossier" not in filters[3]
    with pytest.raises(
        InvalidInput, match="get_document with document_id kst-37020-XV-21"
    ):
        asyncio.run(getattr(adapter, tool)({**house, "case_number": "37020-XV-21"}))
    # 28498-12 is a dossier with a suffix or paper 12 of dossier 28498: no row, so the hint
    with pytest.raises(
        InvalidInput, match="get_document with document_id kst-28498-12"
    ):
        asyncio.run(getattr(adapter, tool)({**house, "case_number": "28498-12"}))
    assert "k/Nummer eq 28498 and k/Toevoeging eq '12'" in filters[-1]


def test_server_refuses_an_unknown_tool_in_skip_tools():
    from govbot.core import config
    from govbot.servers.parliament import make_server

    class Stub:
        def __init__(self, skip):
            eu = config.load("eu")
            data = eu.data | {
                "parliament": eu.data["parliament"] | {"skip_tools": skip}
            }
            self.config = config.CountryConfig("eu", data, eu.root)

    with pytest.raises(config.ConfigError, match="unknown tool 'count_vote'"):
        make_server(Stub(["count_vote"]))
