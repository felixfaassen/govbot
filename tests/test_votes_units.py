"""Unit tests for the votes index and the counting behind count_votes."""

import asyncio
import json
from datetime import date

import httpx
import pytest

from countries.nl import votes_index as counting
from govbot.core.errors import GovbotError, InvalidInput
from govbot.servers.parliament import make_adapter

LINES = [
    {
        "party": "New",
        "party_id": "new",
        "date": "2026-06-01",
        "follows": [{"party": "Old", "party_id": "old"}],
        "source": {
            "title": "t",
            "publisher": "p",
            "url": "https://e.org",
            "licence": "l",
        },
    }
]


def vote(n, day, outcome, area=None):
    return {"id": n, "day": day, "outcome": outcome, "area": area, "area_name": area}


# five hand-made votes: a roll call in which B splits, B absent from one and not
# participating in another, a member of A absent while the other votes for, and Old renamed New in June
VOTES = [  # newest first, as the index gives them
    vote(5, "2026-08-10", "rejected", "FIN"),
    vote(4, "2026-07-10", "adopted", "FIN"),
    vote(3, "2026-03-10", "adopted"),
    vote(2, "2026-02-10", "rejected", "DEF"),
    vote(1, "2026-01-10", "adopted", "FIN"),
]


def rows(*held):
    return [{"party_id": p.lower(), "party": p, "position": pos} for p, pos in held]


POSITIONS = {
    1: rows(("A", "for"), ("B", "against"), ("Old", "for")),
    2: rows(("A", "against"), ("B", "against"), ("Old", "against")),
    3: rows(("A", "for"), ("A", "for"), ("B", "for"), ("B", "against"), ("Old", "for")),
    4: rows(("A", "for"), ("New", "for")),
    5: rows(
        ("A", "for"),
        ("A", "not_participating"),
        ("B", "not_participating"),
        ("New", "against"),
    ),
}


def counted(votes=VOTES, party=None):
    present = {p["party_id"] for v in votes for p in POSITIONS[v["id"]]}
    lines = counting.line_of(LINES, present)
    return counting.sides(votes, POSITIONS, lines)


@pytest.mark.parametrize(
    ("part", "whole", "expected"),
    [
        (1, 2, 50),
        (1, 3, 33),
        (2, 3, 67),
        (1, 8, 13),
        (0, 5, 0),
        (5, 5, 100),
        (0, 0, None),
    ],
)
def test_pct_rounds_halves_up(part, whole, expected):
    assert counting.pct(part, whole) == expected


def test_parties_counted_by_hand():
    by_vote, names = counted()
    assert counting.count_parties(by_vote, names) == [
        {"party": "A", "party_id": "a", "took_part": 5, "for": 4, "against": 1,
         "split": 0, "not_participating": 0, "for_pct": 80, "against_pct": 20},
        # Old and New are one line, named as in the newest vote
        {"party": "New", "party_id": "new", "took_part": 5, "for": 3, "against": 2,
         "split": 0, "not_participating": 0, "for_pct": 60, "against_pct": 40},
        {"party": "B", "party_id": "b", "took_part": 3, "for": 0, "against": 2,
         "split": 1, "not_participating": 1, "for_pct": 0, "against_pct": 67},
    ]  # fmt: skip


def test_rename_before_it_keeps_the_old_name():
    by_vote, names = counted(VOTES[2:])  # January to March: New is not yet seated
    assert {r["party"] for r in counting.count_parties(by_vote, names)} == {
        "A",
        "B",
        "Old",
    }
    assert counting.changes(LINES, {"a", "old"}) == []
    assert counting.changes(LINES, {"old", "new"}) == LINES


def test_ties_sort_by_name():
    by_vote = {1: {"z": "for", "y": "for", "x": "against"}}
    rows_ = counting.count_parties(by_vote, {"z": "Z", "y": "y", "x": "X"})
    assert [r["party"] for r in rows_] == ["y", "Z", "X"]


def test_agreement_skips_splits_and_absence():
    by_vote, names = counted()
    assert counting.count_agreement(by_vote, names, "a") == [
        {"party": "New", "party_id": "new", "same": 4, "both": 5, "pct": 80},
        {"party": "B", "party_id": "b", "same": 1, "both": 2, "pct": 50},
    ]


def test_periods_by_month_with_and_without_party():
    by_vote, _ = counted()
    start, end = date(2026, 1, 1), date(2026, 8, 31)
    adopted = counting.count_periods(VOTES, by_vote, start, end, None)
    assert [r["period"] for r in adopted][:3] == ["2026-01", "2026-02", "2026-03"]
    assert len(adopted) == 8
    assert adopted[0] == {
        "period": "2026-01",
        "counted": 1,
        "adopted": 1,
        "adopted_pct": 100,
        "for": None,
        "for_pct": None,
    }
    assert adopted[3] == {"period": "2026-04", "counted": 0, "adopted": 0,
                          "adopted_pct": None, "for": None, "for_pct": None}  # fmt: skip
    b = counting.count_periods(VOTES, by_vote, start, end, "b")
    # B voted against in January and February, split in March, sat out July and August
    assert [r["for_pct"] for r in b] == [0, 0, 0, None, None, None, None, None]
    assert b[0] == {"period": "2026-01", "counted": 1, "adopted": 1,
                    "adopted_pct": 100, "for": 0, "for_pct": 0}  # fmt: skip


@pytest.mark.parametrize(
    ("start", "end", "first"),
    [
        (date(2025, 1, 1), date(2025, 12, 31), "2025-01"),
        (date(2023, 1, 1), date(2026, 12, 31), "2023-Q1"),
        (date(2008, 9, 1), date(2026, 12, 9), "2008"),
    ],
)
def test_period_units(start, end, first):
    periods = counting.periods_between(start, end, counting.period_unit(start, end))
    assert periods[0] == first
    assert len(periods) <= 19


def test_areas():
    assert counting.count_areas(VOTES) == [
        {"area": "FIN", "name": "FIN", "counted": 3, "adopted": 2, "rejected": 1},
        {"area": "DEF", "name": "DEF", "counted": 1, "adopted": 0, "rejected": 1},
        {"area": None, "name": None, "counted": 1, "adopted": 1, "rejected": 0},
    ]


COMMITTEES = {
    "plenary": (None, ""),
    "k": ("K&GG", "Klimaat en Groene Groei"),
    "f": ("FIN", "Financiën"),
}


def test_area_from_debate_then_dossier():
    debate = {
        "Voortouwcommissie_Id": "plenary",
        "ActiviteitActor": [
            {"Relatie": "Volgcommissie", "Commissie_Id": "f"},
            {"Relatie": "Voortouwcommissie", "Commissie_Id": "k"},
        ],
    }
    assert counting.area_of([], debate, COMMITTEES) == COMMITTEES["k"]
    dossier = [
        {
            "ZaakActor": [{"Relatie": "Voortouwcommissie", "Commissie_Id": "plenary"}],
            "Kamerstukdossier": [
                {
                    "Zaak": [
                        {
                            "ZaakActor": [
                                {"Relatie": "Voortouwcommissie", "Commissie_Id": "f"}
                            ]
                        }
                    ]
                }
            ],
        }
    ]
    assert counting.area_of(dossier, None, COMMITTEES) == COMMITTEES["f"]
    assert counting.area_of([], None, COMMITTEES) is None


# Index build and refresh, from hand-made OData pages


def besluit(
    key, day, positions, onderwerp="Motie over klimaatbeleid", changed="2026-11-01"
):
    return {
        "Id": key,
        "BesluitSoort": "Stemmen - aangenomen",
        "StemmingsSoort": "Met handopsteken",
        "GewijzigdOp": f"{changed}T10:00:00+01:00",
        "Verwijderd": False,
        "Agendapunt": {"Id": "ap", "Activiteit": {"Datum": f"{day}T14:00:00+01:00"}},
        "Stemming": [
            {"Soort": soort, "FractieGrootte": seats, "ActorNaam": party,
             "ActorFractie": party, "Fractie_Id": party.lower(), "Fractie": {"Afkorting": party}}
            for party, soort, seats in positions
        ],
        "Zaak": [
            {"Id": f"z{key}", "Nummer": f"2026Z{key}", "Soort": "Motie", "Onderwerp": onderwerp,
             "Document": [{"DocumentNummer": f"2026D{key}", "Datum": day, "Volgnummer": 1}],
             "ZaakActor": [{"Relatie": "Voortouwcommissie", "Commissie_Id": "k"}],
             "Besluit": [], "Kamerstukdossier": []}
        ],
    }  # fmt: skip


class Source:
    """Answers the OData requests of a build and a refresh from hand-made rows."""

    def __init__(self):
        self.besluiten = {
            "00000001": besluit("00000001", "2026-11-24", [("VVD", "Voor", 22), ("SP", "Tegen", 3)]),
            "00000002": besluit("00000002", "2026-11-25", [("VVD", "Tegen", 22), ("SP", "Tegen", 3)],
                                "Motie over woningbouw"),
        }  # fmt: skip
        self.changed_stemming: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path, params = request.url.path, dict(request.url.params)
        where = params.get("$filter", "")
        if path.endswith("/Commissie"):
            value = [
                {"Id": "k", "Afkorting": "K&GG", "NaamNL": "Klimaat en Groene Groei "}
            ]
        elif path.endswith("/Stemming"):
            value = [{"Besluit_Id": key} for key in self.changed_stemming]
        elif "Id in (" in where:
            value = [b for k, b in self.besluiten.items() if k in where]
        elif "Id gt" in where:
            value = []
        else:
            value = sorted(self.besluiten.values(), key=lambda b: b["Id"])
        return httpx.Response(200, json={"value": value})


def test_build_refresh_and_count(tmp_path):
    source = Source()
    adapter = make_adapter("nl", httpx.MockTransport(source), tmp_path / "votes.sqlite")
    report = asyncio.run(adapter.refresh_index(full=True))
    assert report == {"changed": 2, "votes": 2, "positions": 4}

    args = {"date_from": "2026-11-01", "date_to": "2026-11-30"}
    result = asyncio.run(adapter.count_votes(args))
    assert result["counted"] == 2
    assert {r["party"]: r["for_pct"] for r in result["parties"]} == {"VVD": 50, "SP": 0}
    assert result["votes"][0]["url"].startswith(
        "https://www.tweedekamer.nl/kamerstukken/detail"
    )
    assert result["selection"] == args | {"view": "parties"}
    found = asyncio.run(adapter.count_votes(args | {"query": "klimaat"}))
    assert [v["vote_id"] for v in found["votes"]] == ["00000001"]
    areas = asyncio.run(adapter.count_votes(args | {"view": "areas"}))
    assert areas["areas"] == [
        {
            "area": "K&GG",
            "name": "Klimaat en Groene Groei",
            "counted": 2,
            "adopted": 2,
            "rejected": 0,
        }
    ]

    # SP changes its position on the first vote: the refresh counts it again
    source.besluiten["00000001"] = besluit(
        "00000001", "2026-11-24", [("VVD", "Voor", 22), ("SP", "Voor", 3)]
    )
    source.changed_stemming = ["00000001"]
    asyncio.run(adapter.refresh_index())
    result = asyncio.run(adapter.count_votes(args))
    assert {r["party"]: r["for_pct"] for r in result["parties"]} == {
        "VVD": 50,
        "SP": 50,
    }
    assert result["votes"][-1]["for"] == 25


def test_count_refuses_unknown_area_and_party(tmp_path):
    adapter = make_adapter(
        "nl", httpx.MockTransport(Source()), tmp_path / "votes.sqlite"
    )
    asyncio.run(adapter.refresh_index(full=True))
    with pytest.raises(InvalidInput, match="K&GG"):
        asyncio.run(adapter.count_votes({"area": "Ruimtevaart"}))
    with pytest.raises(InvalidInput, match="list_parties"):
        asyncio.run(adapter.count_votes({"view": "agreement", "party": "XYZ"}))
    with pytest.raises(InvalidInput, match="needs a party"):
        asyncio.run(adapter.count_votes({"view": "agreement"}))


def test_count_without_index(tmp_path):
    adapter = make_adapter(
        "nl", httpx.MockTransport(Source()), tmp_path / "none.sqlite"
    )
    with pytest.raises(GovbotError, match="missing"):
        asyncio.run(adapter.count_votes({}))


def test_identifier_tells_selections_apart(tmp_path):
    adapter = make_adapter(
        "nl", httpx.MockTransport(Source()), tmp_path / "votes.sqlite"
    )
    asyncio.run(adapter.refresh_index(full=True))
    one = asyncio.run(
        adapter.count_votes({"date_to": "2026-11-30", "query": "klimaat"})
    )
    two = asyncio.run(
        adapter.count_votes({"date_to": "2026-11-30", "query": "woningbouw"})
    )
    assert one["sources"][0]["identifier"] != two["sources"][0]["identifier"]
    assert one["sources"][0]["url"] == two["sources"][0]["url"]
    assert json.dumps(one).index('"votes"') > json.dumps(one).index('"parties"')


def test_party_with_two_groups_counts_as_one(tmp_path):
    """50PLUS returned to the chamber as a new group: both count as the party asked for."""
    adapter = make_adapter(
        "nl", httpx.MockTransport(Source()), tmp_path / "votes.sqlite"
    )
    adapter.index.create()
    base = dict.fromkeys(counting.VOTE_COLUMNS, "x") | {
        "seats_for": 0,
        "seats_against": 0,
    }

    def put(vote_id, day, held):
        positions = [
            {
                "party_id": pid,
                "party": name,
                "position": pos,
                "seats": 1,
                "member": None,
            }
            for pid, name, pos in held
        ]
        adapter.index.put([(base | {"vote_id": vote_id, "day": day}, positions)])

    put("v1", "2019-05-01", [("old50", "50PLUS", "for"), ("vvd", "VVD", "for")])
    put("v2", "2026-05-01", [("new50", "50PLUS", "against"), ("vvd", "VVD", "for")])
    args = {"date_from": "2019-01-01", "date_to": "2026-12-31", "view": "agreement"}
    result = asyncio.run(adapter.count_votes(args | {"party": "50plus"}))
    assert result["agreement"] == [
        {"party": "VVD", "party_id": "vvd", "same": 1, "both": 2, "pct": 50}
    ]
