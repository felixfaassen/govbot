"""Unit tests for the Senate: the chair's result sentences in saved Handelingen items and the
seats per group from the Kiesraad's election results."""

import xml.etree.ElementTree as ET
from pathlib import Path

from countries.nl.senate import (
    case_number,
    covers,
    dossier_forms,
    election_on,
    elections,
    group_of,
    hammered,
    is_dossier,
    votes_in,
)
from govbot.servers.parliament import make_adapter

FILES = Path(__file__).parent / "files"


def _item(name: str, dossiers: list[str]) -> tuple[ET.Element, dict]:
    root = ET.parse(FILES / f"{name}.xml").getroot()
    return root, {"identifier": name, "title": "", "dossiers": dossiers, "date": ""}


def _parsed(name, dossiers=()):
    root, meta = _item(name, list(dossiers))
    return votes_in(root, meta)


def test_a_vote_by_party_names_the_groups_for_against_and_absent():
    (vote,) = _parsed("h-ek-20262027-6-9", ["36938"])
    assert vote["paper"] == "36938"
    assert vote["kind"] == "bill" and vote["outcome"] == "adopted"
    assert vote["method"] == "by_party"
    assert len(vote["for"]) == 17 and "de PvdD" in vote["for"]
    assert vote["against"] == ["de PVV", "Fractie-Visseren-Hamakers"]
    assert vote["absent"] == ["Fractie-Van de Sanden"]
    assert vote["title"].endswith("(Fiscale verzamelwet 2027)")


def test_each_motion_of_an_item_is_a_vote_of_its_own():
    votes = _parsed("h-ek-20262027-6-6", ["36917;H", "36917;I"])
    assert [v["paper"] for v in votes] == [f"36917-{x}" for x in "HIJKL"]
    assert [v["outcome"] for v in votes] == [
        "adopted",
        "rejected",
        "rejected",
        "rejected",
        "adopted",
    ]
    assert all(v["kind"] == "motion" for v in votes)
    assert votes[0]["title"].startswith("Motie-Roovers c.s. over de verdeelsleutel")
    assert votes[4]["against"] == ["JA21"]
    assert all(v["absent"] == ["Fractie-Van de Sanden"] for v in votes)


def test_a_roll_call_lists_every_member():
    (vote,) = _parsed("h-ek-20252026-34-14", ["36178"])
    assert vote["method"] == "by_member" and vote["outcome"] == "adopted"
    positions = [m["position"] for m in vote["members"]]
    assert positions.count("for") == 57 and positions.count("against") == 15
    assert {"name": "Walenkamp", "position": "against"} in vote["members"]


def test_a_unanimous_vote_counts_every_group_for():
    (vote,) = _parsed("h-ek-20232024-14-13")
    assert vote["unanimous"] and vote["outcome"] == "adopted"
    adapter = make_adapter("nl")
    meta = {"identifier": "h-ek-20232024-14-13", "date": "2024-01-30"}
    result = adapter.senate._vote(meta, vote)
    assert result["totals"] == {"for": 75, "against": 0, "not_participating": 0}


def test_hamerstukken_pass_without_a_vote():
    root, _ = _item("h-ek-20262027-3-5", [])
    found = hammered(root)
    assert [h["paper"] for h in found][:4] == ["36920", "36932", "36937", "36939"]
    assert "zonder stemming" in found[0]["text"]
    assert found[1]["title"].startswith(
        "Wijziging van de Algemene wet inkomensafhankelijke"
    )


def test_seats_come_from_the_election_the_members_sat_from():
    assert all(sum(g["seats"] for g in e["groups"].values()) == 75 for e in elections())
    assert election_on("2015-06-08") is None
    assert election_on("2019-06-10")["election"] == "2015-05-26"
    assert election_on("2019-06-11")["election"] == "2019-05-27"
    now = election_on("2026-10-27")
    assert group_of(now, "de PvdD") == ("PvdD", 3)
    assert group_of(now, "het CDA") == ("CDA", 6)
    assert group_of(now, "GroenLinks-PvdA") == ("PRO", 14)
    # a group formed after the election has no seats of its own
    assert group_of(now, "Fractie-Walenkamp") == ("Fractie-Walenkamp", 0)
    assert group_of(election_on("2017-01-01"), "de OSF") == ("OSF", 1)
    assert group_of(election_on("2020-01-01"), "FvD") == ("FVD", 12)


def test_case_numbers_take_every_written_form():
    assert case_number("36917, letter H") == "36917-H"
    assert case_number("36917 H") == "36917-H"
    assert case_number("36917;H") == "36917-H"
    assert case_number("36800-XVII, letter G") == "36800-XVII-G"
    assert dossier_forms("36938") == ["36938"]
    assert dossier_forms("36917-H") == ["36917-H", "36917;H"]
    assert dossier_forms("36800-XVII-G") == ["36800-XVII-G", "36800-XVII;G"]


def test_a_vote_with_a_group_split_off_since_the_election_has_no_seat_counts():
    root, meta = _item("h-ek-20262027-6-6", [])
    vote = votes_in(root, meta)[0]
    result = make_adapter("nl").senate._vote({**meta, "date": "2026-10-27"}, vote)
    assert result["totals"] == {"for": None, "against": None, "not_participating": None}
    assert all(p["seats"] is None for p in result["parties"])
    assert "Fractie-Walenkamp" in [p["party"] for p in result["parties"]]
    assert result["seats_note"].startswith("Seats unknown")


def test_a_dossier_covers_its_motions():
    assert covers("36917", "36917") and covers("36917", "36917-H")
    assert covers("36917-H", "36917-H") and not covers("36917-H", "36917")
    assert not covers("3691", "36917")


def test_a_dossier_number_is_a_senate_case_number():
    assert is_dossier("36938") and is_dossier("36917-H") and is_dossier("36800-XVII-G")
    assert not is_dossier("2026Z26127") and not is_dossier(None)
