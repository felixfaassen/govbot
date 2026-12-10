"""Unit tests for the eu pack: the XHTML split into articles, act numbers in a query, and the
Dutch resolver's reading of a notified measure."""

import pytest

from countries.eu.laws import named, numbered, parse
from countries.nl.eu import publication, publication_url

XHTML = b"""<html xmlns="http://www.w3.org/1999/xhtml"><body>
<div class="eli-main-title" id="tit_1"><p>RICHTLIJN (EU) 2019/1937</p></div>
<div id="cpt_I"><p class="title-division-1">HOOFDSTUK I</p>
<p class="title-division-2">TOEPASSINGSGEBIED</p>
<div class="eli-subdivision" id="art_5"><p class="title-article-norm">Artikel 5</p>
<div class="eli-title" id="art_5.tit_1"><p>Definities</p></div>
<div class="norm"><span class="no-parag">1.  </span><div><p>Voor deze richtlijn:</p>
<table><tr><td><p>a)</p></td><td><p>\xe2\x80\x9cinbreuken\xe2\x80\x9d: handelingen;</p></td></tr></table>
</div></div></div></div>
<div id="anx_I"><p>BIJLAGE I</p><p>Lijst</p></div>
</body></html>"""


def test_parse_splits_articles_and_contents():
    contents, articles = parse(XHTML)
    assert contents == [
        {
            "kind": "chapter",
            "label": "Hoofdstuk I",
            "heading": "TOEPASSINGSGEBIED",
            "depth": 0,
        },
        {"kind": "article", "label": "5", "heading": "Definities", "depth": 1},
        {"kind": "annex", "label": "Bijlage I", "heading": "Lijst", "depth": 0},
    ]
    article = articles["5"]
    assert article["path"] == ["Hoofdstuk I"] and article["anchor"] == "art_5"
    assert article["text"] == "1. Voor deze richtlijn:\na) “inbreuken”: handelingen;"


def test_numbered_reads_act_numbers():
    assert "32019L1937" in numbered("Richtlijn (EU) 2019/1937")
    assert "32016R0679" in numbered("AVG, verordening 2016/679")
    assert "31995L0046" in numbered("richtlijn 95/46/EG")
    assert "32001R0045" in numbered("Verordening (EG) nr. 45/2001")
    assert numbered("artikel 17") == []


STB = "Staatsblad (Bulletin des Lois et des Décrets royaux)"


@pytest.mark.parametrize(
    ("journal", "number", "day", "title", "kind", "expected"),
    [
        (STB, "2004/201", "2004-05-18", "x", None, "stb-2004-201"),
        (STB, "97", "2016-03-14", "x", None, "stb-2016-97"),
        (STB, "Stb. 2004, nr. 201", None, "x", None, "stb-2004-201"),
        (
            "Staatscourant (x)",
            "Stcrt. 2012, nr. 12345",
            None,
            "x",
            None,
            "stcrt-2012-12345",
        ),
        (
            STB,
            "17",
            "1992-01-24",
            "Bekendmaking, Staatscourant nummer 17 van 24/01/1992",
            None,
            "stcrt-1992-17",
        ),
        (
            None,
            "29",
            "2023-02-03",
            "Wijziging van de Wet Huis voor klokkenluiders",
            "Wet",
            "stb-2023-29",
        ),
        (None, None, None, "Wijziging (Stb. 2023, 29) en meer", None, "stb-2023-29"),
        (None, "12", "2020-01-01", "x", "Besluit", None),
        ("Administrative measures", "12", "2001-01-01", "x", None, None),
        (STB, "WJZ 1234567", "2001-01-01", "x", None, None),
        (STB, "508", "1001-01-01", "x", None, None),
    ],
)
def test_publication_of_a_measure(journal, number, day, title, kind, expected):
    assert publication(journal, number, day, title, kind) == expected


def test_publication_url_only_where_a_page_exists():
    assert (
        publication_url("stb-1983-70")
        == "https://zoek.officielebekendmakingen.nl/stb-1983-70.html"
    )
    assert publication_url("stcrt-2005-120") is None


def test_named_keeps_the_laws_a_title_names():
    laws = [
        {"law_id": "BWBR0005291", "title": "Burgerlijk Wetboek Boek 3"},
        {"law_id": "BWBR0005288", "title": "Burgerlijk Wetboek Boek 5"},
    ]
    assert named(laws, "Burgerlijk Wetboek, boek 3") == laws[:1]
    assert named(laws, "Wet van 1 januari 1991") == laws


def _stubbed(monkeypatch, path, laws, publications=1):
    """An eu adapter on `path` with one act and Dutch measures in `publications` Staatsblad
    numbers, its BWB lookup `laws`."""
    import countries.nl.eu
    from govbot.servers.laws import make_adapter

    adapter = make_adapter("eu", index_path=str(path))

    async def titles(only):
        return {
            "32019L1937": (
                "32019L1937",
                "Richtlijn (EU) 2019/1937",
                "directive",
                "2019-10-23",
            )
        }

    async def measures(authority, only):
        return [
            {
                "measure": f"72019L1937NLD_2023{n:05d}",
                "act": "32019L1937",
                "title": "Wet van 25 januari 2023",
                "journal": "Staatsblad",
                "number": f"2023/{n}",
                "jdate": "2023-02-01",
                "wdate": "2023-01-25",
            }
            for n in range(1, publications + 1)
        ]

    monkeypatch.setattr(adapter, "_titles", titles)
    monkeypatch.setattr(adapter, "_measures", measures)
    monkeypatch.setattr(countries.nl.eu, "laws", laws)
    return adapter


def test_failed_lookups_keep_the_old_index(monkeypatch, tmp_path):
    import asyncio

    from govbot.core.errors import SourceUnavailable

    path = tmp_path / "laws.sqlite"

    async def found(http, pub, today):
        return [{"law_id": "BWBR0037852", "title": "Wet bescherming klokkenluiders"}]

    async def down(http, pub, today):
        raise SourceUnavailable("zoekservice.overheid.nl did not answer")

    asyncio.run(_stubbed(monkeypatch, path, found).refresh_index(full=True))
    before = path.read_bytes()
    calls = []

    async def counted(http, pub, today):
        calls.append(pub)
        await down(http, pub, today)

    with pytest.raises(SourceUnavailable):
        adapter = _stubbed(monkeypatch, path, counted, publications=100)
        asyncio.run(adapter.refresh_index(full=True))
    assert len(calls) == 3  # 2 % of 100 publications may fail; the third stops the run
    assert path.read_bytes() == before


def test_a_first_build_writes_despite_failed_lookups(monkeypatch, tmp_path):
    import asyncio

    from govbot.core.errors import SourceUnavailable

    path = tmp_path / "laws.sqlite"

    async def down(http, pub, today):
        raise SourceUnavailable("zoekservice.overheid.nl did not answer")

    asyncio.run(_stubbed(monkeypatch, path, down).refresh_index(full=True))
    assert path.is_file()


def test_ep_document_numbers_and_deciding_votes():
    from countries.eu.parliament import _final, _number

    assert _number("eli/dl/doc/A-10-2025-0272") == "A10-0272/2025"
    assert _number("eli/dl/doc/A-10-2025-0272-AM-261") == "A10-0272/2025"
    assert _number("eli/dl/doc/RC-B-10-2026-0012") == "RC-B10-0012/2026"
    assert _number("eli/dl/doc/MTG-PL-2026-11-25-VOT-ITM-1-SPLIT-3-2") is None
    assert _final({"referenceText": {"nl": "Voorlopig akkoord"}})
    assert _final({"referenceText": {"nl": "Ontwerpresolutie (gehele tekst)"}})
    assert not _final({"referenceText": {"nl": "Na overweging 22"}})


def test_ep_party_matches_group_or_national_party():
    from countries.eu.parliament import Adapter

    member = {"party": "PfE", "national_party": "Partij voor de Vrijheid (PVV)"}
    for party in ("PfE", "pvv", "Partij voor de Vrijheid"):
        assert Adapter._matches(member, party)
    assert not Adapter._matches(member, "VVD")


def _ep(monkeypatch, sittings: int = 1, slow: float = 0):
    """An EP adapter over fake sittings, one roll call per sitting on "geneesmiddelen" in
    which two Renew members vote against and one votes for; each sitting's read takes `slow`
    of a fake clock."""
    import countries.eu.parliament as ep
    from govbot.servers.parliament import make_adapter

    adapter = make_adapter("eu")
    clock = [0.0]
    monkeypatch.setattr(ep.time, "monotonic", lambda: clock[0])
    days = [f"MTG-PL-2026-11-{d:02d}" for d in range(sittings, 0, -1)]

    async def sittings_in(date_from, date_to):
        return days

    async def items(sitting):
        clock[0] += slow
        return [{"id": f"x/{sitting}-ITM", "activity_label": {"nl": "Kritieke geneesmiddelen"},
                 "consists_of": [f"x/{sitting}-DEC-1"]}]  # fmt: skip

    async def decisions(sitting):
        return {f"{sitting}-DEC-1": {
            "activity_id": f"{sitting}-DEC-1", "activity_date": sitting[7:],
            "decision_method": "x/VOTE_ELECTRONIC_ROLLCALL", "decision_outcome": "x/ADOPTED",
            "number_of_votes_favor": 1, "number_of_votes_against": 2,
            "number_of_votes_abstention": 0, "referenceText": {"nl": "Voorlopig akkoord"},
        }}  # fmt: skip

    async def members(decision):
        return [
            {"name": "A", "party": "Renew", "national_party": "D66", "position": "for"},
            {
                "name": "B",
                "party": "Renew",
                "national_party": "VVD",
                "position": "against",
            },
            {
                "name": "C",
                "party": "Renew",
                "national_party": "VVD",
                "position": "against",
            },
        ]

    for name, fake in (("_sittings", sittings_in), ("_items", items),
                       ("_decisions", decisions), ("_members", members)):  # fmt: skip
        monkeypatch.setattr(adapter, name, fake)
    return adapter


def test_an_ep_search_cut_by_its_deadline_says_so(monkeypatch):
    import asyncio

    found = asyncio.run(
        _ep(monkeypatch, sittings=20, slow=1).search_votes(
            {"query": "geneesmiddelen", "limit": 50}
        )
    )
    assert 0 < len(found["results"]) < 20
    assert found["total"] is None and found["next_offset"] is None
    assert "date_from" in found["note"]
    whole = asyncio.run(
        _ep(monkeypatch, sittings=3).search_votes({"query": "geneesmiddelen"})
    )
    assert (whole["total"], whole["note"]) == (3, None)


def test_an_ep_party_position_counts_all_its_members(monkeypatch):
    import asyncio

    def hits(**args):
        found = asyncio.run(
            _ep(monkeypatch).search_votes({"query": "geneesmiddelen", **args})
        )
        return len(found["results"])

    # Renew split: one for, two against; the first member by name voted for
    assert hits(party="Renew", position="split") == 1
    assert hits(party="Renew", position="for") == 0
    assert hits(party="Renew", position="against") == 0
    # VVD: both against, D66: its one member for
    assert hits(party="VVD", position="against") == 1
    assert hits(party="VVD", position="for") == 0
    assert hits(party="D66", position="for") == 1


def test_an_ep_total_counts_the_results_past_the_offset(monkeypatch):
    import asyncio

    found = asyncio.run(
        _ep(monkeypatch, sittings=3).search_votes(
            {"query": "geneesmiddelen", "offset": 10}
        )
    )
    assert (found["results"], found["total"], found["next_offset"]) == ([], 3, None)


def test_a_bill_search_in_the_european_parliament_is_refused():
    import asyncio

    import httpx

    from govbot.core.errors import InvalidInput
    from govbot.servers.parliament import make_adapter

    adapter = make_adapter("eu", httpx.MockTransport(lambda r: httpx.Response(500)))
    for search in (adapter.search_decisions, adapter.search_votes):
        with pytest.raises(InvalidInput, match="no bills"):
            asyncio.run(search({"type": "bill", "date_from": "2026-11-01"}))
