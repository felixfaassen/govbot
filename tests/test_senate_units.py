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


# A fake client for the Senate: SRU answers built from records, items from tests/files.

SRU_RECORD = (
    "<gzd:gzd><dcterms:identifier>{id}</dcterms:identifier>"
    "<dcterms:title>{id}</dcterms:title><w:datumVergadering>2026-10-27</w:datumVergadering>"
    "<gzd:url>https://repository.overheid.nl/{id}.xml</gzd:url></gzd:gzd>"
)


def _sru(ids: list[str]) -> bytes:
    body = "".join(SRU_RECORD.format(id=i) for i in ids)
    return (
        '<r xmlns:gzd="http://standaarden.overheid.nl/sru" xmlns:dcterms="http://purl.org/dc/'
        f'terms/" xmlns:w="http://standaarden.overheid.nl/wetgeving/">{body}</r>'
    ).encode()


class FakeHttp:
    """Answers every SRU query with the given items; each item fetch takes `seconds` of the
    fake clock."""

    def __init__(self, items: list[str], clock: list[float], seconds: float = 0.0):
        self.items, self.clock, self.seconds, self.fetched = items, clock, seconds, []

    async def get(self, url, params=None, **_):
        from datetime import UTC, datetime

        from govbot.core.http import Response

        if url.endswith(".xml"):
            name = url.rsplit("/", 1)[-1]
            self.fetched.append(name)
            self.clock[0] += self.seconds
            content = (FILES / name).read_bytes()
        else:
            content = _sru(self.items)
        return Response(url, 200, content, datetime.now(UTC))


def _senate(http):
    from countries.nl.senate import Senate

    return Senate(make_adapter("nl").config, http, "Eerste Kamer der Staten-Generaal")


def test_a_search_goes_to_the_senate_only_for_it():
    from countries.nl.senate import wanted

    assert wanted({"chamber": "eerste-kamer"})
    assert wanted({"case_number": "36938"})  # no chamber: a dossier is the Senate's
    assert not wanted({"case_number": "36938", "chamber": "tweede-kamer"})
    assert not wanted({"case_number": "2026Z26127"})


def test_get_vote_takes_the_paper_in_any_case_and_names_the_chamber():
    import asyncio

    senate = _senate(FakeHttp(["h-ek-20262027-6-6"], [0.0]))
    for vote_id in ("h-ek-20262027-6-6:36917-h", "H-EK-20262027-6-6:36917 H"):
        vote = asyncio.run(senate.get_vote({"vote_id": vote_id}))
        assert vote["case"]["number"] == "36917-H" and vote["chamber"] == "eerste-kamer"
        # the seats are null, so the Kiesraad's seats are no source of this answer
        assert [x["publisher"] for x in vote["sources"]] == [
            "Eerste Kamer der Staten-Generaal"
        ]


def test_a_search_stops_at_its_time_budget_and_when_it_has_enough(monkeypatch):
    import asyncio

    from countries.nl import senate as module

    now = [0.0]
    monkeypatch.setattr(module.clock, "monotonic", lambda: now[0])
    items = ["h-ek-20262027-6-6", "h-ek-20262027-6-9", "h-ek-20252026-34-14"]
    slow = FakeHttp(items, now, seconds=15.0)  # two fetches pass the 20 s budget
    asyncio.run(_senate(slow).search_votes({"chamber": "eerste-kamer", "limit": 50}))
    assert slow.fetched == ["h-ek-20262027-6-6.xml", "h-ek-20262027-6-9.xml"]
    now[0] = 0.0
    fast = FakeHttp(items, now)
    asyncio.run(_senate(fast).search_votes({"chamber": "eerste-kamer", "limit": 2}))
    assert fast.fetched == ["h-ek-20262027-6-6.xml"]  # five votes: enough for 2 + 1


def test_a_sentence_without_groups_and_a_vote_before_2015_get_no_seat_counts():
    from countries.nl.senate import NO_ELECTION, UNREAD

    adapter = make_adapter("nl")
    base = {"paper": "36917-H", "title": "", "kind": "motion", "outcome": "adopted"}
    base |= {"method": "by_party", "absent": [], "members": [], "unanimous": False}
    for text, groups in (
        ("Ik constateer dat de motie is aangenomen.", ([], [])),
        (
            (
                "Ik constateer dat de leden van de fracties van de VVD en het CDA voor deze "
                "motie hebben gestemd en de leden van de overige fracties ertegen, zodat zij is "
                "aanvaard."
            ),
            (["de VVD", "het CDA"], []),
        ),
    ):
        vote = {**base, "text": text, "for": groups[0], "against": groups[1]}
        meta = {"identifier": "h-ek-20262027-6-6", "date": "2026-10-27"}
        result = adapter.senate._vote(meta, vote)
        assert result["totals"]["for"] is None and result["seats_note"] == UNREAD
    old = {**base, "text": "", "for": ["de VVD"], "against": ["het CDA"]}
    result = adapter.senate._vote({"identifier": "h-ek-x", "date": "2014-01-01"}, old)
    assert result["totals"]["for"] is None and result["seats_note"] == NO_ELECTION


def test_a_vote_after_the_terms_first_split_has_no_seat_counts():
    from countries.nl.senate import SEATS_UNKNOWN

    (vote,) = _parsed("h-ek-20232024-14-13")  # unanimous: no group named
    senate = make_adapter("nl").senate
    result = senate._vote({"identifier": "h-ek-x", "date": "2026-10-27"}, vote)
    assert result["outcome"] == "adopted" and result["seats_note"] == SEATS_UNKNOWN
    assert result["totals"]["for"] is None
    assert all(p["seats"] is None for p in result["parties"])
    assert election_on("2026-10-27")["first_split"]["date"] == "2025-05-20"


def test_ids_route_to_the_senate_in_any_case(monkeypatch):
    import asyncio

    adapter = make_adapter("nl")
    seen = []

    async def vote(args):
        seen.append(args["vote_id"])
        return {}

    async def paper(key):
        seen.append(key)
        raise RuntimeError("stop")

    monkeypatch.setattr(adapter.senate, "get_vote", vote)
    monkeypatch.setattr(adapter.senate, "paper", paper)
    asyncio.run(adapter.get_vote({"vote_id": " H-EK-20262027-6-6:36917 H"}))
    for key in (" KST-36947-k", "kst-33519-a-N1"):
        try:
            asyncio.run(adapter.get_document({"document_id": key}))
        except RuntimeError:
            pass
    assert seen == [" H-EK-20262027-6-6:36917 H", "kst-36947-K", "kst-33519-A-n1"]


def test_parties_after_the_terms_first_split_have_no_seats():
    import asyncio

    from countries.nl.senate import GROUP_SIZES_UNKNOWN

    senate = make_adapter("nl").senate
    now = asyncio.run(senate.list_parties({"date": "2026-12-01"}))
    assert now["seats_note"] == GROUP_SIZES_UNKNOWN
    assert all(p["seats"] is None for p in now["parties"])
    assert now["parties"][0]["abbreviation"] == "BBB"
    assert "BBB 16" in now["sources"][0]["title"]
    assert "niet de huidige fractiegroottes" in now["sources"][0]["title"]
    # the citations key sources by url and identifier: the two titles need two keys
    assert now["sources"][0]["identifier"] == "EK2023-lijsten"
    then = asyncio.run(senate.list_parties({"date": "2024-12-01"}))
    assert then["seats_note"] is None and then["parties"][0]["seats"] == 16
    assert then["sources"][0]["identifier"] == "EK2023"


class QueryHttp(FakeHttp):
    """A FakeHttp that keeps the SRU queries it was asked."""

    def __init__(self, items):
        super().__init__(items, [0.0])
        self.queries = []

    async def get(self, url, params=None, **kw):
        if params:
            self.queries.append(params["query"])
        return await super().get(url, params, **kw)


def test_a_votes_debate_is_found_by_its_dossier_without_the_motions_letter():
    import asyncio

    http = QueryHttp(["h-ek-20262027-5-2"])
    case = {"number": "36800-XVII-G", "type": "motion"}
    debate = asyncio.run(_senate(http).debate_of("2026-12-09", case))
    assert 'w.behandeldDossier="36800 XVII"' in http.queries[0]
    assert "dt.date<=2026-12-09" in http.queries[0]
    assert debate["debate_id"] == debate["report_id"] == "h-ek-20262027-5-2"


def test_senate_speeches_come_from_one_item_or_none_for_committees():
    import asyncio

    http = QueryHttp(["h-ek-20262027-6-6"])
    senate = _senate(http)
    found = asyncio.run(
        senate.search_speeches({"report_id": "H-EK-20262027-6-6", "party": "PVV"})
    )
    (turn,) = found["results"]
    assert turn["speaker"] == "Ton Van Kesteren" and "stemverklaring" in turn["passage"]
    assert turn["report_id"] == "h-ek-20262027-6-6" and turn["status"] == "final"
    assert found["searched"] == {"date_from": "2026-10-27", "date_to": "2026-10-27"}
    http.queries.clear()
    none = asyncio.run(senate.search_speeches({"query": "omroep", "kind": "committee"}))
    assert none["results"] == [] and not http.queries
    assert "commissievergaderingen" in none["sources"][0]["title"]


def test_a_speech_search_stops_at_its_budget_and_says_which_days_it_searched(
    monkeypatch,
):
    import asyncio

    from countries.nl import senate as module

    now = [0.0]
    monkeypatch.setattr(module.clock, "monotonic", lambda: now[0])
    # one item fetch passes the 20 s budget, so the scan stops before the next item
    items = ["h-ek-20262027-6-6", "h-ek-20262027-6-6-n1", "h-ek-20262027-6-9"]
    slow = FakeHttp(items, now, seconds=25.0)
    found = asyncio.run(
        _senate(slow).search_speeches({"chamber": "eerste-kamer", "party": "PVV"})
    )
    assert slow.fetched == ["h-ek-20262027-6-6.xml"]
    # the items of 27 October may go on: only the days after it were searched in full
    assert found["searched"]["date_from"] == "2026-10-28"
    assert len(found["results"]) == 1


def test_a_republished_item_is_read_once():
    import asyncio

    http = FakeHttp(["h-ek-20262027-6-6", "h-ek-20262027-6-6-n1"], [0.0])
    found = asyncio.run(
        _senate(http).search_speeches({"chamber": "eerste-kamer", "party": "PVV"})
    )
    assert http.fetched == ["h-ek-20262027-6-6.xml"] and len(found["results"]) == 1


class BusyDebates(FakeHttp):
    """Answers the debate lookup with HTTP 429, as the repository does under a burst."""

    async def get(self, url, params=None, **kw):
        if params and "Plenair debat" in params["query"]:
            from datetime import UTC, datetime

            from govbot.core.http import Response

            return Response(url, 429, b"", datetime.now(UTC))
        return await super().get(url, params, **kw)


def test_a_failed_debate_lookup_keeps_the_vote():
    import asyncio

    from countries.nl.senate import DEBATE_UNKNOWN

    senate = _senate(BusyDebates(["h-ek-20262027-6-6"], [0.0]))
    vote = asyncio.run(senate.get_vote({"vote_id": "h-ek-20262027-6-6:36917-H"}))
    assert vote["outcome"] == "adopted" and vote["debate"] is None
    assert vote["debate_note"] == DEBATE_UNKNOWN


def test_a_type_keeps_only_votes_on_cases_of_that_type():
    senate = _senate(None)
    bill = {"outcome": "adopted", "case": {"number": "36938", "type": "bill"}}
    assert senate._matches({"type": "bill"}, bill)
    assert not senate._matches({"type": "motion"}, bill)
