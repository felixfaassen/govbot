"""The facts agent with fake tools and a fake language model."""

import asyncio
import json
import sqlite3
from datetime import date
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from starlette.testclient import TestClient

from govbot.agent import llm
from govbot.agent.citations import Numbering
from govbot.facts import (
    PER_DAY,
    add,
    collect_laws,
    find_speech,
    ranked,
    repeat,
    run,
    store,
    subject_words,
    vote_fact,
    wanted,
    written,
)
from govbot.web import fake_agent
from govbot.web.app import make_app

TZ = ZoneInfo("Europe/Amsterdam")
TODAY = date(2026, 12, 9)


def source(name: str, day: str = "2026-12-08") -> dict:
    return {
        "title": f"Stemming {name}",
        "publisher": "Tweede Kamer der Staten-Generaal",
        "url": f"https://www.tweedekamer.nl/{name}",
        "identifier": name,
        "date": day,
        "retrieved_at": "2026-12-09T10:00:00Z",
        "licence": "CC0 1.0",
    }


def vote(
    vote_id: str,
    day: str = "2026-12-08",
    yes: int = 76,
    no: int = 74,
    kind: str = "motion",
    outcome: str = "adopted",
) -> dict:
    return {
        "vote_id": vote_id,
        "date": day,
        "outcome": outcome,
        "outcome_text": "Aangenomen.",
        "method": "by_party",
        "case": {
            "case_id": f"case-{vote_id}",
            "number": "2026Z00001",
            "title": "Motie van het lid Jansen over fietsparkeerplekken bij stations",
            "type": kind,
        },
        "debate": {
            "debate_id": "d1",
            "report_id": "r1",
            "title": "Debat over fietsen",
            "date": day,
        },
        "totals": {"for": yes, "against": no, "not_participating": 0},
        "parties": [
            {"party": "AA", "seats": yes, "position": "for"},
            {"party": "BB", "seats": no, "position": "against"},
        ],
        "members": [],
        "source": 0,
        "sources": [source(vote_id, day)],
    }


def found(v: dict) -> dict:
    """A vote as search_votes lists it."""
    return {
        "vote_id": v["vote_id"],
        "date": v["date"],
        "outcome": v["outcome"],
        "method": v["method"],
        "for": v["totals"]["for"],
        "against": v["totals"]["against"],
        "case": v["case"],
        "debate": v["debate"],
        "source": 0,
    }


class Tools:
    """search_votes and get_vote over a list of votes; `broken` ids fail."""

    def __init__(self, votes: list[dict], broken=(), speeches=None):
        self.votes = {v["vote_id"]: v for v in votes}
        self.broken = set(broken)
        self.speeches = speeches or []
        self.calls: list[tuple[str, dict]] = []

    async def call(self, tool: str, args: dict) -> dict | None:
        self.calls.append((tool, args))
        if tool == "search_votes":
            hits = [
                found(v)
                for v in self.votes.values()
                if args["date_from"] <= v["date"] <= args["date_to"]
            ]
            page = hits[args["offset"] : args["offset"] + args["limit"]]
            more = args["offset"] + args["limit"]
            return {
                "results": page,
                "total": len(hits),
                "next_offset": more if more < len(hits) else None,
                "sources": [source("zoek")],
            }
        if tool == "get_vote":
            if args["vote_id"] in self.broken:
                return None
            return self.votes[args["vote_id"]]
        if tool == "search_speeches":
            return {
                "results": self.speeches,
                "total": len(self.speeches),
                "next_offset": None,
                "searched": {"date_from": "2026-12-01", "date_to": "2026-12-08"},
                "sources": [source("verslag")],
            }
        return None


def good_text(messages: list[dict]) -> str:
    if messages[1]["content"].startswith("Title: "):  # the subject of a vote
        return json.dumps(
            {"nl": "fietsparkeerplekken bij stations", "en": "bicycle parking"}
        )
    return json.dumps(
        {
            "nl": {
                "headline": "Kamer nam motie over fietsen aan",
                "text": "De motie is aangenomen met 76 stemmen voor en 74 tegen [1].",
            },
            "en": {
                "headline": "House adopts motion on bicycles",
                "text": "The motion was adopted by 76 votes to 74 [1].",
            },
        }
    )


def model(text=good_text):
    async def write(messages):
        return {"role": "assistant", "content": text(messages)}, {}

    return write


@pytest.fixture
def db():
    return store.connect(":memory:")


def go(db, tools, write=None, today=TODAY, laws_index=None, days=7):
    asyncio.run(
        run(
            db,
            tools.call,
            write or model(),
            today,
            laws_index or Path("/nonexistent"),
            TZ,
            days,
        )
    )


# --- rules ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("yes", "no", "kind", "outcome", "expected"),
    [
        (100, 50, "bill", "adopted", True),  # a bill, however wide the margin
        (80, 70, "motion", "adopted", True),  # ten seats: close
        (81, 70, "motion", "rejected", False),  # eleven seats
        (85, 65, "motion", "adopted", False),
        (76, 74, "motion", "withdrawn", False),
        (0, 0, "bill", "adopted", False),
        (75, 74, "motion", "rejected", False),  # the outcome contradicts the seats
        (74, 76, "motion", "adopted", False),
        (75, 75, "motion", "rejected", True),  # a tie is rejected
    ],
)
def test_which_votes_are_candidates(yes, no, kind, outcome, expected):
    v = found(vote("v", yes=yes, no=no, kind=kind, outcome=outcome))
    assert wanted(v) is expected


def test_ranking_puts_laws_first_then_the_smallest_margin_then_the_newest(db):
    rows = [
        ("vote:wide", "vote", 40, "2026-12-08"),
        ("vote:close-old", "vote", 2, "2026-12-07"),
        ("vote:close-new", "vote", 2, "2026-12-08"),
        ("speech:close-new", "speech", 2, "2026-12-08"),
        ("law:L1", "law", None, "2026-12-01"),
    ]
    for cid, kind, margin, happened in rows:
        add(db, cid, kind, "2026-12-09", margin, happened, [])
    assert [r["id"] for r in ranked(db, "2026-12-09")] == [
        "law:L1",
        "vote:close-new",
        "speech:close-new",
        "vote:close-old",
        "vote:wide",
    ]


def test_subject_words_come_from_what_the_motion_is_about():
    assert subject_words(
        "Motie van het lid Bontenbal over fietsparkeerplekken bij stations"
    ) == ["fietsparkeerplekken", "stations"]


# --- a run ----------------------------------------------------------------------------------


def test_at_most_five_facts_a_day(db):
    votes = [vote(f"v{i}", day="2026-12-09", yes=76 + i, no=74) for i in range(8)]
    for i, v in enumerate(votes):  # eight members, so none is a near-duplicate
        v["case"] = v["case"] | {"title": f"Motie van het lid Lid{i} over fietsen"}
    plain = json.dumps(
        {
            "nl": {
                "headline": "Kamer stemde over fietsen",
                "text": "De Kamer stemde [1].",
            },
            "en": {
                "headline": "House votes on bicycles",
                "text": "The House voted [1].",
            },
        }
    )
    go(db, Tools(votes), write=model(lambda m: plain))
    count = db.execute(
        "SELECT count(*) FROM facts WHERE day = '2026-12-09'"
    ).fetchone()[0]
    assert count == PER_DAY
    left = db.execute(
        "SELECT count(*) FROM candidates WHERE status = 'new'"
    ).fetchone()[0]
    assert left == len(votes) - PER_DAY


def test_a_failing_tool_call_skips_the_candidate_and_is_tried_again(db):
    votes = [vote("ok"), vote("broken")]
    go(db, Tools(votes, broken={"broken"}))
    ids = {r[0] for r in db.execute("SELECT id FROM candidates")}
    assert ids == {"vote:ok"}
    # the look back failed in part, so the next run scans from its start again
    assert (
        db.execute("SELECT value FROM state WHERE key = 'votes_through'").fetchone()[0]
        == "2026-12-03"
    )
    go(db, Tools(votes))
    assert "vote:broken" in {r[0] for r in db.execute("SELECT id FROM candidates")}


@pytest.mark.parametrize(
    "text",
    [
        "De motie is aangenomen met 76 stemmen voor en 74 tegen.",  # no marker
        "De motie is aangenomen met 76 stemmen voor en 74 tegen [7].",  # no such source
        "De motie is aangenomen met 77 stemmen voor [1].",  # a figure the source lacks
        "De motie is aangenomen [1]. Er stemden 76 voor [1]. En 74 tegen [1].",  # 3 sentences
        "De motie is aangenomen. Er stemden 76 voor [1].",  # one sentence without a marker
        "De Kamer stemt de motion aan met 76 voor [1].",  # English in the Dutch text
        "Lid Keijzer stemde voor, 76 voor en 74 tegen [1].",  # a one-member group as a party
        "De motie is aangenomen omdat 76 leden voor stemden [1].",  # a causal link
        "Lid\u00a0Keijzer stemde voor, 76 voor [1].",  # also with a non-breaking space
        "De motie van Van der Plas Plas is aangenomen [1].",  # a doubled word
        "De Kamer adopteerde de motie met 76 voor [1].",  # an anglicism
        "De Kamer nam het Jansen-c.s. motie aan met 76 voor [1].",  # a garbled submitter
        "De motie is tegen het advies in aangenomen met 76 voor [1].",  # weighs the advice
        "De Kamer neemt de motie aan met 76 voor [1].",  # present tense
        "De Kamer verwierpt de motie met 76 voor [1].",  # a misspelt past tense
        "De Kamer stemde de motie aan met 76 voor [1].",  # not Dutch
    ],
)
def test_a_text_the_model_wrote_without_its_source_is_never_published(text):
    # the checks for the law and speech facts the model writes
    language = {"headline": "Kamer nam motie aan", "text": text}
    numbering = numbered({"totals": {"for": 76, "against": 74}})
    assert isinstance(written(language, numbering, "nl"), str)


def test_an_unreadable_subject_falls_back_to_the_title(db):
    go(db, Tools([vote("v1")]), write=model(lambda m: "geen json"))
    fact = json.loads(db.execute("SELECT fact FROM facts").fetchone()[0])
    assert fact["nl"]["text"] == (
        "De Tweede Kamer heeft op 8 december 2026 de motie van Jansen over "
        "fietsparkeerplekken bij stations aangenomen, met 76 stemmen voor en 74 tegen [1]."
    )
    assert fact["nl"]["headline"] == (
        "Kamer nam motie-Jansen over fietsparkeerplekken bij stations aan"
    )
    assert fact["en"]["text"] == (
        "On 8 December 2026 the House of Representatives adopted the motion by Jansen on "
        "“fietsparkeerplekken bij stations”, by 76 votes to 74 [1]."
    )


VOTE_SLIPS = [
    "verwerpte motie",  # #12: a misspelt past tense
    "Kamer nam het voorstel aan",  # #11, #19: a sentence
    "de Motie over fietsen",  # #8: English capitals in Dutch, a word not in the title
    "het Kostić c.s. voorstel",  # #20: a submitter, not a subject
    "keurde fietsen goed",  # #19
    "vermogenswinstbelasting",  # #18: one word, not in the title
    "motie 2026Z24711",  # #12: a number not in the title
    "fietsparkeerplekken [1]",  # a source number
    "fietsparkeerplekken omdat stations",  # a causal link
]


@pytest.mark.parametrize("slip", VOTE_SLIPS)
def test_a_vote_subject_that_slips_is_left_for_the_titles_own(db, slip):
    go(
        db,
        Tools([vote("v1")]),
        write=model(lambda m: json.dumps({"nl": slip, "en": slip})),
    )
    fact = json.loads(db.execute("SELECT fact FROM facts").fetchone()[0])
    assert slip not in fact["nl"]["text"] + fact["nl"]["headline"]
    assert "over fietsparkeerplekken bij stations aangenomen" in fact["nl"]["text"]


@pytest.mark.parametrize(
    ("title", "kind", "outcome", "nl", "head"),
    [
        (
            "Nader gewijzigd amendement van het lid Jansen ter vervanging van nr. 23",
            "amendment",
            "adopted",
            "op 8 december 2026 het gewijzigde amendement van Jansen aangenomen",
            "Kamer nam amendement-Jansen aan",
        ),
        (
            "Motie inzake fietsen",
            "motion",
            "rejected",
            "de motie “Motie inzake fietsen” verworpen",
            "Kamer verwierp motie “Motie inzake fietsen”",
        ),
        (
            "Gewijzigde motie van het Kostić c.s. over geen steun voor BECCS (t.v.v. 37020-XXIII-36)",
            "motion",
            "adopted",
            "de gewijzigde motie van Kostić c.s. over geen steun voor BECCS aangenomen",
            "Kamer nam motie-Kostić c.s. over geen steun voor BECCS aan",
        ),
        (
            "Amendement van de leden Inge van Dijk en Van Eijk over een forfaitair deel",
            "amendment",
            "rejected",
            "het amendement van Inge van Dijk en Van Eijk over een forfaitair deel verworpen",
            "Kamer verwierp amendement-Inge van Dijk c.s. over een forfaitair deel",
        ),
        (
            "Motie van de leden Nanninga en Van der Plas Plas over de Ster",
            "motion",
            "rejected",
            "de motie van Nanninga en Van der Plas over de Ster verworpen",
            "Kamer verwierp motie-Nanninga c.s. over de Ster",
        ),
        (
            "Goedkeuring van het Verdrag inzake luchtdiensten (Trb. 2024, 68)",
            "bill",
            "adopted",
            "het wetsvoorstel over goedkeuring van het Verdrag inzake luchtdiensten aangenomen",
            "Kamer nam wetsvoorstel over goedkeuring van het Verdrag inzake luchtdiensten aan",
        ),
        (
            (
                "Motie van het lid Kostić c.s. over de uitvoering van de motie-Stoffer c.s. "
                "(32852, nr. 372) concretiseren (37020-XXIII, nr. 34)"
            ),
            "motion",
            "adopted",
            (
                "de motie van Kostić c.s. over de uitvoering van de motie-Stoffer c.s. "
                "concretiseren aangenomen"
            ),
            (
                "Kamer nam motie-Kostić c.s. over de uitvoering van de motie-Stoffer c.s. "
                "concretiseren aan"
            ),
        ),
        (
            (
                "Goedkeuring van het op 23 mei 2024 te Abidjan tot stand gekomen Verdrag inzake "
                "luchtdiensten tussen het Koninkrijk der Nederlanden en de Republiek Ivoorkust, "
                "met Bijlage (Trb. 2024, 68)"
            ),
            "bill",
            "adopted",
            "Ivoorkust, met Bijlage aangenomen",
            (
                "Kamer nam wetsvoorstel over goedkeuring van het op 23 mei 2024 te Abidjan tot "
                "stand … aan"
            ),
        ),
        (
            "Wijziging van enkele belastingwetten en enige andere wetten (Belastingplan 2027)",
            "bill",
            "adopted",
            "het wetsvoorstel Belastingplan 2027 aangenomen",
            "Kamer nam wetsvoorstel Belastingplan 2027 aan",
        ),
    ],
)
def test_code_writes_the_vote_fact_from_the_title(title, kind, outcome, nl, head):
    v = vote("v1", kind=kind, outcome=outcome)
    v["case"] = v["case"] | {"title": title}
    fact = vote_fact(v, {"nl": None, "en": None})
    assert nl in fact["nl"]["text"]
    assert fact["nl"]["headline"] == head


def test_model_unavailable_leaves_the_candidate_for_the_next_run(db):
    async def down(messages):
        raise llm.ModelError("down")

    go(db, Tools([vote("v1")]), write=down)
    assert db.execute("SELECT status FROM candidates").fetchone()[0] == "new"


def test_a_run_logs_its_token_usage(db, capsys):
    async def write(messages):
        message, _ = await model()(messages)
        return message, {"prompt_tokens": 7, "completion_tokens": 3}

    go(db, Tools([vote("v1")]), write=write)
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    usage = next(line for line in lines if line["event"] == "facts_usage")
    assert usage["prompt_tokens"] > 0 and usage["prompt_tokens"] % 7 == 0
    assert usage["completion_tokens"] * 7 == usage["prompt_tokens"] * 3


def test_published_fact_has_both_languages_with_sources(db):
    go(db, Tools([vote("v1")]))
    fact = json.loads(db.execute("SELECT fact FROM facts").fetchone()[0])
    for lang in ("nl", "en"):
        assert fact[lang]["sources"][0]["url"] == "https://www.tweedekamer.nl/v1"
        assert fact[lang]["text"].endswith("[1].")
        assert fact[lang]["question"]


def test_backfill_files_each_vote_under_its_own_day_then_runs_file_under_today(db):
    votes = [
        vote("old", day="2026-12-01"),
        vote("in", day="2026-12-04"),
        vote("new", day="2026-12-08"),
    ]
    tools = Tools(votes)
    go(db, tools)
    days = dict(db.execute("SELECT id, day FROM candidates"))
    # 2026-12-01 is before the seven days up to 2026-12-09
    assert days == {"vote:in": "2026-12-04", "vote:new": "2026-12-08"}
    assert {r[0] for r in db.execute("SELECT day FROM facts")} == {
        "2026-12-04",
        "2026-12-08",
    }
    assert tools.calls[0] == (
        "search_votes",
        {"date_from": "2026-12-03", "date_to": "2026-12-09", "limit": 50, "offset": 0},
    )

    tools.votes["late"] = vote("late", day="2026-12-09")
    go(db, tools, today=date(2026, 12, 10))
    assert (
        db.execute("SELECT day FROM candidates WHERE id = 'vote:late'").fetchone()[0]
        == "2026-12-10"
    )
    # the next run rescans a few days back for votes the source published late
    assert (
        "search_votes",
        {"date_from": "2026-12-08", "date_to": "2026-12-10", "limit": 50, "offset": 0},
    ) in tools.calls


@pytest.mark.parametrize("setting", ["", "on"])
def test_a_published_vote_brings_a_speech_only_with_the_setting_on(
    db, monkeypatch, setting
):
    monkeypatch.setenv("GOVBOT_FACTS_SPEECHES", setting)
    turn = {
        "report_id": "r1",
        "debate_id": "d1",
        "title": "Debat over fietsen",
        "kind": "plenary",
        "date": "2026-12-08",
        "speaker": "Jansen",
        "party": "BB",
        "role": None,
        "passage": "Meer fietsparkeerplekken kosten te veel.",
        "status": "draft",
        "source": 0,
    }
    chair = turn | {"role": "chair", "party": None, "speaker": "Voorzitter"}
    tools = Tools([vote("v1")], speeches=[chair, turn])
    go(db, tools)
    row = db.execute("SELECT results FROM candidates WHERE id = 'speech:v1'").fetchone()
    if not setting:  # off by default: no debate search at all
        assert row is None
        assert "search_speeches" not in {tool for tool, _ in tools.calls}
        return
    assert json.loads(row[0])[1]["results"] == [turn]


def test_one_fact_for_two_motions_by_the_same_member_on_the_same_subject(db):
    first, second = vote("v1"), vote("v2", yes=77, no=73)
    second["case"] = second["case"] | {
        "title": "Motie van het lid Jansen over meer fietsparkeerplekken in steden"
    }
    go(db, Tools([first, second]))
    assert db.execute("SELECT count(*) FROM facts").fetchone()[0] == 1
    reason = db.execute("SELECT reason FROM candidates WHERE id = 'vote:v2'").fetchone()
    assert reason[0] == "same member and subject as vote:v1"


@pytest.mark.parametrize(
    "change",
    [
        {"passage": "Verzoekt de regering meer fietsparkeerplekken te maken."},
        {"date": "2026-12-09"},  # after the vote
    ],
)
def test_no_speech_from_the_motion_text_or_after_the_vote(change):
    turn = {
        "party": "AA",
        "role": None,
        "date": "2026-12-01",
        "passage": "Meer fietsparkeerplekken zijn nodig.",
    }
    good = asyncio.run(find_speech(Tools([], speeches=[turn]).call, vote("v1")))
    assert good["results"] == [turn]
    tools = Tools([], speeches=[turn | change])
    assert asyncio.run(find_speech(tools.call, vote("v1"))) is None


def test_no_speech_fact_when_no_turn_names_the_subject():
    turn = {
        "party": "AA",
        "role": None,
        "date": "2026-12-01",
        "passage": "Ik wil iets anders zeggen.",
    }
    tools = Tools([], speeches=[turn])
    assert asyncio.run(find_speech(tools.call, vote("v1"))) is None


def test_laws_that_came_into_force_from_the_index_reports(db, tmp_path):
    index = tmp_path / "laws.sqlite"
    with sqlite3.connect(index) as laws:
        laws.execute(
            "CREATE TABLE index_reports (refreshed_at TEXT PRIMARY KEY, report_json TEXT NOT NULL)"
        )
        for at, added in [
            ("2026-12-07T04:00:00+00:00", ["OLD"]),
            ("2026-12-08T04:00:00+00:00", ["NEW", "META"]),
        ]:
            laws.execute(
                "INSERT INTO index_reports VALUES (?, ?)",
                (at, json.dumps({"laws_added": added})),
            )

    async def call(tool, args):
        version = {"NEW": "2026-12-08", "META": "2019-01-01", "OLD": "2026-12-07"}[
            args["law_id"]
        ]
        return {
            "law_id": args["law_id"],
            "version_date": version,
            "contents": [1],
            "sources": [source("w")],
        }

    handled = asyncio.run(
        collect_laws(db, call, index, "2026-12-07T04:00:00+00:00", None, TZ)
    )
    assert handled == "2026-12-08T04:00:00+00:00"
    rows = db.execute("SELECT id, day, results FROM candidates").fetchall()
    assert [(r[0], r[1]) for r in rows] == [("law:NEW", "2026-12-08")]
    assert "contents" not in json.loads(rows[0][2])[0]


def numbered(*items: dict) -> Numbering:
    """A numbering that has seen one tool result per item, each with a source of its own."""
    numbering = Numbering()
    for i, item in enumerate(items, 1):
        numbering.number(item | {"source": 0, "sources": [source(f"v{i}")]})
    return numbering


def test_a_vote_subject_that_fails_in_one_language_is_left_out_in_both(db):
    answer = json.dumps({"nl": "verwerpte motie", "en": "bicycle parking"})
    go(db, Tools([vote("v1")]), write=model(lambda m: answer))
    fact = json.loads(db.execute("SELECT fact FROM facts").fetchone()[0])
    assert fact["en"]["headline"] == (
        "House adopted motion by Jansen on “fietsparkeerplekken bij stations”"
    )


def test_a_vote_fact_uses_the_models_subject_in_text_and_headline(db):
    go(db, Tools([vote("v1")]))
    fact = json.loads(db.execute("SELECT fact FROM facts").fetchone()[0])
    assert fact["nl"]["headline"] == (
        "Kamer nam motie-Jansen over fietsparkeerplekken bij stations aan"
    )
    assert fact["en"]["headline"] == "House adopted motion by Jansen on bicycle parking"
    assert "the motion by Jansen on bicycle parking, by 76" in fact["en"]["text"]


def test_written_moves_a_marker_after_the_stop_and_keeps_a_quote_with_its_marker():
    fact = written(
        {
            "headline": "Jansen (AA) in debat over fietsen",
            "text": "Jansen vroeg: “Kan het sneller?” [1] AA stemde voor de motie. [2]",
        },
        numbered({"passage": "Kan het sneller?"}, {"party": "AA", "position": "for"}),
        "nl",
    )
    assert (
        fact["text"]
        == "Jansen vroeg: “Kan het sneller?” [1] AA stemde voor de motie [2]."
    )


def test_written_drops_markers_from_the_headline():
    fact = written(
        {"headline": "Kop [1]", "text": "Zin met 76 [1]."}, numbered({"a": 76}), "nl"
    )
    assert fact["headline"] == "Kop" and fact["sources"][0]["n"] == 1


# --- the website ----------------------------------------------------------------------------


@pytest.fixture
def site(tmp_path, monkeypatch):
    path = tmp_path / "facts.sqlite"
    monkeypatch.setenv("GOVBOT_FACTS_DB", str(path))
    return path, TestClient(make_app(agent=fake_agent.answer))


def test_pages_show_the_empty_state_without_facts(site):
    _, client = site
    assert "Hier komen de nieuwste wetten" in client.get("/nl/").text
    assert "Er zijn nog geen weetjes" in client.get("/nl/facts").text


def test_pages_show_facts(site):
    path, client = site
    with store.connect(path) as db:
        go(
            db,
            Tools([vote(f"v{d}", day=f"2026-12-0{d}") for d in range(1, 10)]),
            days=9,
        )
    home = client.get("/nl/").text
    assert home.count('class="card fact"') == 5
    assert "Kamer nam motie-Jansen over fietsparkeerplekken bij stations aan" in home
    assert 'href="https://www.tweedekamer.nl/v9"' in home
    ask = '<form class="more" action="/nl/chat" method="post" data-home>'
    assert home.count(ask) == 5
    question = home.split(ask)[1].split('value="')[1].split('"')[0]
    assert question.startswith("Vertel me meer over: Kamer")
    # "Ask more" posts the fact's question and the chat answers it at once
    answered = client.post("/nl/chat", data={"try": question}).text
    assert question in answered and 'id="s1-1"' in answered

    page = client.get("/en/facts").text
    assert (
        "Wednesday 9 December 2026" in page
        and "House adopted motion by Jansen on bicycle parking" in page
    )
    assert page.count("<h2>") == 7
    assert page.count('<form class="more" action="/en/chat" method="post"') == 7
    assert '<script src="/assets/chat.js' in page
    assert 'href="/en/facts?before=2026-12-03"' in page
    earlier = client.get("/en/facts?before=2026-12-03").text
    assert "Wednesday 2 December 2026" in earlier and "?before=" not in earlier


def test_chat_fills_in_the_question(site):
    _, client = site
    page = client.get("/nl/chat", params={"q": 'Vertel me meer over: "fietsen"'}).text
    assert 'value="Vertel me meer over: &#34;fietsen&#34;"' in page


# --- the loop -------------------------------------------------------------------------------


def test_a_failed_run_is_retried_sooner_backing_off_to_the_interval(capsys):
    outcomes = iter(["fail", "fail", "fail", "fail", "fail", "ok", "fail", "stop"])
    waits: list[float] = []

    async def once():
        outcome = next(outcomes)
        if outcome == "stop":
            raise KeyboardInterrupt  # ends the loop in the test
        if outcome == "fail":
            raise ExceptionGroup("in a TaskGroup", [ConnectionError("refused")])

    async def sleep(seconds):
        waits.append(seconds)

    with pytest.raises(KeyboardInterrupt):
        asyncio.run(repeat(once, 3600, sleep))
    assert waits == [60, 120, 240, 480, 960, 3600, 60]
    logged = capsys.readouterr().out
    assert (
        '"exception": "ConnectionError"' in logged and '"detail": "refused"' in logged
    )


def test_without_every_one_run():
    runs = []

    async def once():
        runs.append(1)

    asyncio.run(repeat(once, None))
    assert runs == [1]


def test_a_look_back_whose_publishing_failed_is_finished_by_a_later_run(db):
    votes = [vote("a", day="2026-12-04"), vote("b", day="2026-12-08")]
    votes[1]["case"] = votes[1]["case"] | {
        "title": "Motie van het lid Smit over treinen"
    }

    async def broken(messages):
        raise llm.ModelError("down")

    go(db, Tools(votes), write=broken)
    assert db.execute("SELECT count(*) FROM facts").fetchone()[0] == 0

    go(db, Tools(votes), today=date(2026, 12, 10))
    days = {r[0] for r in db.execute("SELECT day FROM facts")}
    assert days == {"2026-12-04", "2026-12-08"}


@pytest.mark.parametrize(
    ("appreciation", "nl", "en"),
    [
        (
            "Ontraden",
            "Het kabinet had de motie ontraden [1].",
            "The cabinet had advised against the motion [1].",
        ),
        (
            "Oordeel Kamer",
            "Het kabinet had het oordeel over de motie aan de Kamer gelaten [1].",
            "The cabinet had left the motion to the judgement of the House [1].",
        ),
        (
            "Verzocht motie aan te houden",
            "Het kabinet had gevraagd de motie aan te houden [1].",
            "The cabinet had asked for the motion to be held over [1].",
        ),
        (
            "Zie brief",
            "Het oordeel van het kabinet over de motie: “Zie brief” [1].",
            "The cabinet's appreciation of the motion: “Zie brief” (in Dutch) [1].",
        ),
        (None, None, None),
    ],
)
def test_a_vote_fact_names_the_cabinets_appreciation(db, appreciation, nl, en):
    v = vote("v1")
    if appreciation:
        v["case"] = v["case"] | {"appreciation": appreciation}
    go(db, Tools([v]))
    fact = json.loads(db.execute("SELECT fact FROM facts").fetchone()[0])
    written_nl = (
        "De Tweede Kamer heeft op 8 december 2026 de motie van Jansen over "
        "fietsparkeerplekken bij stations aangenomen, met 76 stemmen voor en 74 tegen [1]."
    )
    assert fact["nl"]["text"] == (f"{written_nl} {nl}" if nl else written_nl)
    assert fact["en"]["text"].endswith(en or "by 76 votes to 74 [1].")
    assert len(fact["nl"]["sources"]) == 1  # the sentence cites the vote's own source


def test_a_candidate_that_fails_to_write_never_blocks_the_next(db, monkeypatch):
    from govbot import facts

    real = facts.vote_fact

    def broken(v, subject):
        if v["vote_id"] == "bad":
            raise AttributeError("boom")
        return real(v, subject)

    monkeypatch.setattr(facts, "vote_fact", broken)
    bad = vote("bad", yes=76, no=75)  # the smaller margin, so it is written first
    bad["case"] = bad["case"] | {"title": "Motie van het lid Smit over treinen"}
    go(db, Tools([bad, vote("good")]))
    rows = dict(db.execute("SELECT id, status FROM candidates"))
    assert rows == {"vote:bad": "rejected", "vote:good": "published"}
    reason = db.execute(
        "SELECT reason FROM candidates WHERE id = 'vote:bad'"
    ).fetchone()
    assert "boom" in reason[0]


# --- the vote chart -------------------------------------------------------------------------

FILES = Path(__file__).resolve().parent / "files"


def recorded(name: str) -> dict:
    return json.loads((FILES / f"vote-{name}.json").read_text())


def publish(path: Path, facts: dict[str, dict]) -> None:
    with store.connect(path) as db:
        for i, (fact_id, fact) in enumerate(facts.items()):
            db.execute(
                "INSERT INTO facts VALUES (?, 'vote', '2026-12-08', ?, ?)",
                (fact_id, f"2026-12-09T0{i}:00:00Z", json.dumps(fact)),
            )


def test_a_vote_fact_keeps_what_its_chart_needs():
    v = recorded("by-party")
    chart = vote_fact(v, {"nl": None, "en": None})["vote"]
    assert chart["seats"] is True
    assert (chart["for"], chart["against"]) == (54, 96)
    pvv = {"party": "PVV", "for": 19, "against": 0, "not_participating": 0}
    assert pvv in chart["parties"] and len(chart["parties"]) == len(v["parties"])


def test_vote_facts_show_their_chart_and_older_facts_none(site):
    path, client = site
    old = vote_fact(recorded("by-party"), {"nl": None, "en": None})
    publish(path, {"vote:new": dict(old), "vote:old": old | {"vote": None}})
    page = client.get("/nl/facts").text
    assert page.count('<figure class="chart compact"') == 1
    assert "54 voor, 96 tegen." in page
    # compact: the totals bar shows, the groups' bars and table wait behind one disclosure
    before, _, inside = page.partition('">Bekijk per partij</summary>')
    # the fact names the motion in its headline: its chart has no caption
    assert "<figcaption" not in page and "Meerderheid: meer dan 75 stemmen." in before
    assert "<span>Totaal</span>" in before and "<span>PVV</span>" not in before
    assert "<span>PVV</span>" in inside and "Bekijk de cijfers als tabel" not in page
    assert (
        '<tr><th scope="row">PVV</th><td class="num">19</td><td class="num">0</td>'
        in inside
    )
    assert client.get("/nl/").text.count('<figure class="chart compact"') == 1


def test_a_fact_card_shows_the_outcome_in_one_line_and_folds_the_rest(site):
    path, client = site
    fact = vote_fact(recorded("by-party"), {"nl": None, "en": None})
    publish(path, {"vote:new": dict(fact), "vote:old": fact | {"vote": None}})
    page = client.get("/nl/facts").text
    assert (
        '<p class="outcome"><strong>Verworpen</strong>, 54 voor en 96 tegen</p>' in page
    )
    assert "Adopted" not in page and page.count('class="outcome"') == 1
    # the fact with a vote folds its chart and sources, the older one only its sources
    assert page.count("<summary>Toon stemming en bronnen</summary>") == 1
    assert page.count("<summary>Toon bronnen</summary>") == 1
    card = page.split('<li class="card fact">')[1]
    folded = card.split('<details class="fact-more">')[1].split('<form class="more"')[0]
    assert (
        '<figure class="chart compact"' in folded and 'class="fact-sources"' in folded
    )
    english = client.get("/en/facts").text
    assert "<strong>Rejected</strong>, 54 for and 96 against</p>" in english
    assert "<summary>Show vote and sources</summary>" in english
    assert "<summary>Show sources</summary>" in english


def test_a_footnote_points_at_its_source_inside_the_closed_details(site):
    path, client = site
    fact = vote_fact(recorded("by-party"), {"nl": None, "en": None})
    publish(path, {"vote:new": fact})
    page = client.get("/nl/facts").text
    target = page.split('<sup><a href="#')[1].split('"')[0]
    text, _, folded = page.partition('<details class="fact-more">')
    assert f'href="#{target}"' in text and f'id="{target}"' in folded
    assert '<details class="fact-more" open' not in page
