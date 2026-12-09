"""Unit tests for the nl parliament adapter: value mappings, vote totals, text and paging,
and the change feed."""

import asyncio
import xml.etree.ElementTree as ET

import httpx
import pytest

from countries.nl.parliament import (
    document_type,
    outcome,
    paper_id,
    vote_totals,
)
from countries.nl.parliament_xml import paginate, paper_text, report, text_pages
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


def test_changes_merges_categories_oldest_first():
    pages = {
        ("Besluit", "100"): _feed(
            "Besluit",
            [(101, "2026-12-09T10:00:00Z")],
            f"{FEED_URL}?skiptoken=101&category=Besluit",
        ),
        ("Besluit", "101"): _feed("Besluit", [(104, "2026-12-09T10:03:00Z")], None),
        ("Stemming", "100"): _feed("Stemming", [(102, "2026-12-09T10:01:00Z")], None),
        ("Document", "100"): _feed("Document", [(103, "2026-12-09T10:02:00Z")], None),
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
        ("vote", "B-1", "102"),
        ("document", "Document-103", "103"),
        ("decision", "Besluit-104", "104"),
    ]
