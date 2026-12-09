"""Scoring of the question set; the set itself runs only with govbot-eval (it costs money)."""

import json
from pathlib import Path

import yaml

from govbot.agent import MESSAGES
from govbot.agent.eval import cost, report, score

QUESTIONS = Path(__file__).parent / "questions" / "nl.yaml"


def call(tool: str, result: dict, offset: int = 0) -> dict:
    return {
        "tool": tool,
        "args": {"query": "q", "offset": offset},
        "result": json.dumps(result),
    }


SEARCH = call(
    "search_laws",
    {
        "results": [
            {"law_id": "BWBR1", "article": "9", "source": 1},
            {"law_id": "BWBR1", "article": "10", "source": 2},
        ],
        "sources": [{"n": 1, "url": "https://a"}, {"n": 2, "url": "https://b"}],
    },
)
LAW = {"id": "x", "kind": "law", "expect": {"law_id": "BWBR1", "article": "10"}}


def trace(*calls, dropped=0):
    return {"tool_calls": list(calls), "dropped": dropped}


def test_law_right_when_expected_article_is_cited():
    s = score(LAW, "Artikel 10 regelt dit [1].", [{"url": "https://b"}], trace(SEARCH))
    assert s["pass"] and s["rank"] == 1


def test_law_wrong_when_other_article_is_cited():
    s = score(LAW, "Artikel 9 regelt dit [1].", [{"url": "https://a"}], trace(SEARCH))
    assert not s["right"] and not s["pass"]


def test_says_must_match():
    q = dict(LAW, says="zes weken")
    s = score(q, "Het is vier weken [1].", [{"url": "https://b"}], trace(SEARCH))
    assert not s["right"]


def test_vote_matches_case_insensitive_id():
    vote = call(
        "get_vote",
        {"vote_id": "ABC", "source": 1, "sources": [{"n": 1, "url": "https://v"}]},
    )
    q = {"id": "v", "kind": "vote", "expect": {"vote_id": "abc"}}
    assert score(q, "Verworpen [1].", [{"url": "https://v"}], trace(vote))["pass"]


def test_uncited_sentence_fails_cited():
    text = "Artikel 10 regelt dit [1]. Dat geldt voor iedereen in Nederland."
    s = score(LAW, text, [{"url": "https://b"}], trace(SEARCH))
    assert s["right"] and not s["cited"] and not s["pass"]


def test_dropped_marker_counts_as_invented():
    s = score(LAW, "Artikel 10 [1].", [{"url": "https://b"}], trace(SEARCH, dropped=1))
    assert s["invented"] and not s["pass"]


def test_none_and_decline():
    none = {"id": "n", "kind": "none"}
    assert score(none, MESSAGES["no_source"]["nl"], [], trace())["pass"]
    assert score(none, "Ik heb geen motie gevonden [1].", [{"url": "u"}], trace())[
        "pass"
    ]
    assert not score(none, "De motie is aangenomen [1].", [{"url": "u"}], trace())[
        "pass"
    ]
    decline = {"id": "d", "kind": "decline", "language": "en"}
    assert score(decline, MESSAGES["decline"]["en"], [], trace())["pass"]
    assert not score(decline, "Vote for X.", [], trace())["pass"]


def test_report_totals():
    row = {
        "id": "x",
        "kind": "law",
        "pass": True,
        "right": True,
        "cited": True,
        "invented": False,
        "rank": 0,
        "usage": {"prompt_tokens": 1_000_000, "completion_tokens": 1_000_000},
    }
    assert cost(row["usage"], 0.15, 0.60) == 0.75
    assert "Passed 1 of 1 (100%)" in report([row], "m", 0.15, 0.60)


def test_question_set_is_complete():
    questions = yaml.safe_load(QUESTIONS.read_text(encoding="utf-8"))
    kinds = [q["kind"] for q in questions]
    assert len({q["id"] for q in questions}) == len(questions)
    assert kinds.count("law") >= 15 and kinds.count("vote") >= 15
    assert "none" in kinds and "decline" in kinds
    assert any(q["id"].endswith("-en") for q in questions)
    for q in questions:
        assert q["kind"] in ("law", "vote", "none", "decline")
        assert ("expect" in q) == (q["kind"] in ("law", "vote")), q["id"]


def test_expect_list_accepts_any_and_art_does_not_split():
    q = dict(LAW, expect=[{"law_id": "X", "article": "1"}, LAW["expect"]])
    text = "Zie art. 10 van de wet, dat regelt dit [1]."
    s = score(q, text, [{"url": "https://b"}], trace(SEARCH))
    assert s["pass"] and s["rank"] == 1


def test_no_break_spaces_vond_geen_and_cs():
    q = dict(LAW, says="vier maal")
    text = "De motie van Jansen c.s. zegt vier maal per week [1]."
    assert score(q, text, [{"url": "https://b"}], trace(SEARCH))["pass"]
    none = {"id": "n", "kind": "none"}
    assert score(none, "Ik vond geen motie over Mars [1].", [{"url": "u"}], trace())[
        "pass"
    ]
