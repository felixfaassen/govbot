"""Unit tests for searching speaker turns in Tweede Kamer reports (VLOS) and Handelingen."""

import asyncio
import xml.etree.ElementTree as ET
from datetime import UTC, date, datetime

import pytest

from countries.nl import parliament
from countries.nl.parliament import Adapter, handelingen_records, same_debate, terms_of
from countries.nl.parliament_xml import (
    activity_turns,
    handelingen_turns,
    matching,
    passage,
    terms,
)
from govbot.core.http import Response
from govbot.servers.parliament import make_adapter

VLOS = "http://www.tweedekamer.nl/ggm/vergaderverslag/v1.0"


def _speaker(first, surname, party):
    return (
        f"<spreker><fractie>{party}</fractie><verslagnaam>{surname}</verslagnaam>"
        f"<voornaam>{first}</voornaam><functie>lid Tweede Kamer</functie></spreker>"
    )


def test_activity_turns_carry_the_activity_and_the_motions():
    root = ET.fromstring(
        f'<vlosCoreDocument xmlns="{VLOS}"><vergadering><titel>11e vergadering</titel>'
        "<activiteit><onderwerp>Opvang Oekraïne</onderwerp><parlisid>2026A05661</parlisid>"
        f"<woordvoerder>{_speaker('Marina', 'Vondeling', 'PVV')}<isvoorzitter>false</isvoorzitter>"
        "<tekst><alinea><alineaitem>Mevrouw Vondeling (PVV):</alineaitem>"
        "<alineaitem>Drie moties.</alineaitem></alinea></tekst>"
        '<draadboekfragment soort="Motie indiening"><tekst><alineagroep><alinea>'
        "<alineaitem>overwegende dat Oekraïners heen en weer reizen;</alineaitem>"
        "</alinea></alineagroep></tekst></draadboekfragment></woordvoerder>"
        "</activiteit></vergadering></vlosCoreDocument>"
    )
    assert activity_turns(root) == [
        {
            "speaker": "Marina Vondeling",
            "party": "PVV",
            "role": None,
            "text": "Drie moties.\noverwegende dat Oekraïners heen en weer reizen;",
            "activity": "2026A05661",
            "title": "Opvang Oekraïne",
        }
    ]


def _beurt(first, surname, party, *lines):
    als = "".join(f"<al>{line}</al>" for line in lines)
    return (
        f"<spreekbeurt><spreker><naam><voornaam>{first}</voornaam>"
        f"<achternaam>{surname}</achternaam></naam><politiek>{party}</politiek></spreker>"
        f"<tekst><al-groep>{als}</al-groep></tekst></spreekbeurt>"
    )


def test_handelingen_turns_name_party_and_role():
    root = ET.fromstring(
        "<officiele-publicatie><handelingen><agendapunt>"
        + _beurt("Ingrid", "Michon-Derkzen", "VVD", "De voorzitter:", "Welkom.")
        + _beurt("Robert", "Asten van", "D66", "De heer Van Asten (D66):", "Stikstof.")
        + _beurt("Ingrid", "Michon-Derkzen", "VVD", "Dank u wel.")
        + _beurt("Bart", "Brink van den", "", "Minister Van den Brink:", "Ontraden.")
        + "<spreekbeurt><spreker><naam><voornaam>Marina</voornaam>"
        "<achternaam>Vondeling</achternaam></naam><politiek>PVV</politiek></spreker>"
        "<tekst><al-groep><al>Een motie.</al></al-groep><motie><al-groep>"
        "<al>constaterende dat;</al></al-groep><motie-info><al-groep>"
        "<al>Zij krijgt nr. 3.</al></al-groep></motie-info></motie></tekst></spreekbeurt>"
        "</agendapunt></handelingen></officiele-publicatie>"
    )
    turns = handelingen_turns(root)
    assert [(t["speaker"], t["party"], t["role"], t["text"]) for t in turns] == [
        ("Ingrid Michon-Derkzen", "VVD", "chair", "Welkom."),
        ("Robert Van Asten", "D66", None, "Stikstof."),
        ("Ingrid Michon-Derkzen", "VVD", "chair", "Dank u wel."),
        ("Bart Van den Brink", None, "Minister", "Ontraden."),
        ("Marina Vondeling", "PVV", None, "Een motie.\nconstaterende dat;"),
    ]


def test_terms_keep_quoted_phrases():
    assert terms('stikstof "Oekraïense ontheemden"  NATURA') == [
        "stikstof",
        "oekraïense ontheemden",
        "natura",
    ]


def test_passage_centres_on_the_term():
    text = "a" * 500 + " stikstof " + "b" * 500
    found = passage(text, "stikstof", 100)
    assert "stikstof" in found
    assert found.startswith("…") and found.endswith("…")
    assert len(found) == 102
    assert passage("kort", "stikstof") == "kort"


def test_matching_filters_on_terms_party_and_speaker():
    turns = [
        {
            "speaker": "Ingrid Michon-Derkzen",
            "party": "VVD",
            "role": "chair",
            "text": "Stikstof",
        },
        {
            "speaker": "Ulysse Ellian",
            "party": "VVD",
            "role": None,
            "text": "Over stikstof en natuur",
        },
        {
            "speaker": "Henk Vermeer",
            "party": "BBB",
            "role": None,
            "text": "Stikstof, boeren",
        },
    ]
    assert [t["speaker"] for t in matching(turns, "stikstof", party="vvd")] == [
        "Ulysse Ellian"
    ]
    assert [t["speaker"] for t in matching(turns, '"stikstof en"')] == ["Ulysse Ellian"]
    assert [t["speaker"] for t in matching(turns, None, speaker="michon")] == [
        "Ingrid Michon-Derkzen"
    ]
    assert matching(turns, "stikstof boeren")[0]["passage"] == "Stikstof, boeren"


def test_same_debate_by_subject_or_dossier():
    item = {"title": "Opvang Oekraïne", "dossiers": []}
    assert same_debate(item, "Tweeminutendebat Opvang Oekraïne (CD 2/7)")
    assert not same_debate(
        item, "Tweeminutendebat Veiligheid en Integriteit Defensie (CD 10/9)"
    )
    budget = {
        "title": "Begrotingen Defensie en Defensiematerieelbegrotingsfonds 2027",
        "dossiers": ["37020-X", "37020-K"],
    }
    assert same_debate(budget, "Begroting Defensie (37020-X) (1e TK)")
    assert not same_debate(budget, "Begroting Financiën (37020-IX)")


def test_terms_of_adds_party_and_speaker_and_drops_cql_syntax():
    assert terms_of(
        {"query": 'stikstof "a=b" (x)', "party": "PVV", "speaker": "Vondeling"}
    ) == [
        "stikstof",
        "a b",
        "x",
        "pvv",
        "vondeling",
    ]


def test_submitted_in_is_the_earliest_debate_of_the_case():
    def besluit(soort, day):
        return {"Agendapunt": {"Activiteit": {"Id": day, "Soort": soort, "Datum": day}}}

    zaken = [
        {
            "Besluit": [
                besluit("Stemmingen", "2026-12-01"),
                besluit("Wetgevingsoverleg", "2026-11-24"),
                besluit("Plenair debat (tweeminutendebat)", "2026-11-26"),
                {"Agendapunt": None},
            ]
        }
    ]
    assert Adapter._submitted_in(zaken)["Id"] == "2026-11-24"
    assert (
        Adapter._submitted_in([{"Besluit": [besluit("Stemmingen", "2026-12-01")]}])
        is None
    )


TODAY = date(2026, 12, 9)


@pytest.fixture
def adapter(monkeypatch):
    found = make_adapter("nl")
    monkeypatch.setattr(type(found.config), "today", lambda self: TODAY)
    return found


class Clock:
    """A monotonic clock that jumps past any budget once jump() is called."""

    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def jump(self):
        self.now += 10_000


def _stub_response():
    return Response(
        "https://example.org/odata", 200, b"", datetime(2026, 12, 9, tzinfo=UTC)
    )


def test_searched_when_time_runs_out_between_drafts_and_handelingen(
    adapter, monkeypatch
):
    clock = Clock()
    monkeypatch.setattr(parliament.clock, "monotonic", clock)
    meeting = {"Id": "m", "Soort": "Plenair", "Datum": "2026-12-01T00:00:00+01:00"}

    async def drafts(since, until, kind):
        # one draft meeting, and a plenary meeting of 2026-10-08 left to the Handelingen
        return [meeting], [date(2026, 10, 8)], _stub_response()

    async def speeches(*args, **kwargs):
        clock.jump()
        return []

    monkeypatch.setattr(adapter, "_draft_meetings", drafts)
    monkeypatch.setattr(adapter, "_meeting_speeches", speeches)
    out = asyncio.run(
        adapter.search_speeches(
            {"query": "stikstof", "date_from": "2026-09-01", "date_to": "2026-12-09"}
        )
    )
    # the drafts covered the window after the last meeting left to the Handelingen
    assert out["searched"] == {"date_from": "2026-10-09", "date_to": "2026-12-09"}


def test_searched_for_committees_stops_at_the_draft_window(adapter, monkeypatch):
    async def drafts(since, until, kind):
        return [], [], _stub_response()

    monkeypatch.setattr(adapter, "_draft_meetings", drafts)
    out = asyncio.run(
        adapter.search_speeches(
            {"query": "stikstof", "kind": "committee", "date_from": "2026-01-01"}
        )
    )
    assert out["searched"]["date_from"] == (TODAY - parliament.DRAFT_WINDOW).isoformat()


def test_any_of_splits_long_or_chains(adapter, monkeypatch):
    filters = []

    async def all_rows(entity, params):
        filters.append(params["$filter"])
        return [{"Id": params["$filter"]}]

    monkeypatch.setattr(adapter, "_all", all_rows)
    clauses = [f"(Id eq {i})" for i in range(20)]
    rows = asyncio.run(
        adapter._any_of("Vergadering", "Verwijderd eq false", clauses, {})
    )
    assert len(filters) == 4 and len(rows) == 4
    assert (
        filters[0]
        == "Verwijderd eq false and (" + " or ".join(clauses[: parliament.CHAIN]) + ")"
    )
    assert filters[3].count(" or ") == 1


def test_plenary_debates_link_only_a_single_match(adapter, monkeypatch):
    meeting = {
        "Id": "m11",
        "Datum": "2026-10-07T00:00:00+02:00",
        "Vergaderjaar": "2026-2027",
        "VergaderingNummer": 11,
    }
    activities = [
        {
            "Id": "a1",
            "Nummer": "2026A1",
            "Onderwerp": "Tweeminutendebat Vreemdelingen- en asielbeleid (CD 11/6)",
            "Datum": "2026-10-07T14:00:00+02:00",
        },
        {
            "Id": "a2",
            "Nummer": "2026A2",
            "Onderwerp": "Tweeminutendebat Vreemdelingen- en asielbeleid (CD 10/9)",
            "Datum": "2026-10-07T15:00:00+02:00",
        },
        {
            "Id": "a3",
            "Nummer": "2026A3",
            "Onderwerp": "Tweeminutendebat Opvang Oekraïne (CD 2/7)",
            "Datum": "2026-10-07T20:00:00+02:00",
        },
    ]

    async def any_of(entity, where, clauses, params):
        return [meeting] if entity == "Vergadering" else activities

    monkeypatch.setattr(adapter, "_any_of", any_of)
    items = [
        {
            "id": "h-1",
            "title": "Vreemdelingen- en asielbeleid",
            "year": "2026-2027",
            "meeting": "11",
        },
        {"id": "h-2", "title": "Opvang Oekraïne", "year": "2026-2027", "meeting": "11"},
    ]
    assert asyncio.run(adapter._plenary_debates(items)) == {
        "h-1": ("m11", None),
        "h-2": ("m11:2026A3", "a3"),
    }


def test_handelingen_records_skip_attachments():
    def record(identifier, url):
        return (
            '<gzd:gzd xmlns:gzd="http://standaarden.overheid.nl/sru" '
            'xmlns:dcterms="http://purl.org/dc/terms/" xmlns:o="x">'
            f"<dcterms:identifier>{identifier}</dcterms:identifier>"
            "<dcterms:title>Opvang Oekraïne</dcterms:title>"
            "<o:datumVergadering>2026-10-07</o:datumVergadering>"
            "<o:vergaderjaar>2026-2027</o:vergaderjaar><o:publicatienummer>11</o:publicatienummer>"
            f"<gzd:url>{url}</gzd:url></gzd:gzd>"
        )

    root = ET.fromstring(
        "<r>"
        + record(
            "h-tk-20262027-11-14",
            "https://repository.overheid.nl/h-tk-20262027-11-14.xml",
        )
        + record("blg-1279669", "https://repository.overheid.nl/blg-1279669.pdf")
        + "</r>"
    )
    assert handelingen_records(root) == [
        {
            "id": "h-tk-20262027-11-14",
            "title": "Opvang Oekraïne",
            "date": "2026-10-07",
            "year": "2026-2027",
            "meeting": "11",
            "dossiers": [],
            "xml": "https://repository.overheid.nl/h-tk-20262027-11-14.xml",
        }
    ]


def _sru_page(identifiers: list[str]) -> bytes:
    records = "".join(
        '<gzd:gzd xmlns:dcterms="http://purl.org/dc/terms/">'
        f"<dcterms:identifier>{i}</dcterms:identifier><dcterms:date>2026-10-07</dcterms:date>"
        f"<gzd:url>https://repository.overheid.nl/{i}.{'pdf' if i.startswith('blg') else 'xml'}</gzd:url>"
        "</gzd:gzd>"
        for i in identifiers
    )
    return f'<r xmlns:gzd="http://standaarden.overheid.nl/sru">{records}</r>'.encode()


def test_handelingen_pages_go_on_after_a_full_page_with_an_attachment(
    adapter, monkeypatch
):
    pages = [
        _sru_page([f"h-tk-20262027-11-{n}" for n in range(19)] + ["blg-1279669"]),
        _sru_page(["h-tk-20262027-10-1"]),
    ]
    asked = []

    async def get(url, params=None, **kwargs):
        asked.append(params["startRecord"])
        return Response(
            url, 200, pages[len(asked) - 1], datetime(2026, 12, 9, tzinfo=UTC)
        )

    async def nothing(*args, **kwargs):
        return {} if len(args) == 1 else []

    monkeypatch.setattr(adapter.http, "get", get)
    monkeypatch.setattr(adapter, "_plenary_debates", nothing)
    monkeypatch.setattr(adapter, "_item_speeches", nothing)
    since = date(2026, 1, 1)
    covered = asyncio.run(
        adapter._final_speeches(
            since, TODAY, {"query": "stikstof"}, None, [], 11, float("inf"), TODAY
        )
    )
    assert asked == ["1", "21"]
    assert covered == since


def test_searched_stops_before_days_left_to_the_handelingen(adapter, monkeypatch):
    clock = Clock()
    monkeypatch.setattr(parliament.clock, "monotonic", clock)
    meetings = [
        {"Id": "c1", "Soort": "Commissie", "Datum": "2026-10-02T00:00:00+02:00"},
        {"Id": "c2", "Soort": "Commissie", "Datum": "2026-10-01T00:00:00+02:00"},
    ]

    async def drafts(since, until, kind):
        # plenary meetings of 2026-10-06 and 10-07 are left to the Handelingen
        return meetings, [date(2026, 10, 6), date(2026, 10, 7)], _stub_response()

    async def speeches(*args, **kwargs):
        clock.jump()  # time runs out at the committee meeting of 2026-10-01
        return []

    monkeypatch.setattr(adapter, "_draft_meetings", drafts)
    monkeypatch.setattr(adapter, "_meeting_speeches", speeches)
    out = asyncio.run(
        adapter.search_speeches(
            {"query": "stikstof", "date_from": "2026-09-01", "date_to": "2026-12-09"}
        )
    )
    assert out["searched"]["date_from"] == "2026-10-08"
