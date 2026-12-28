"""Scoring of the question set; the set itself runs only with govbot-eval (it costs money)."""

import json
from pathlib import Path

import pytest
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


A = {"url": "https://a", "identifier": "a"}
B = {"url": "https://b", "identifier": "b"}
V = {"url": "https://v", "identifier": "v"}


def trace(*calls, dropped=0, raw=""):
    return {
        "tool_calls": list(calls),
        "dropped": dropped,
        "sources": {1: A, 2: B},
        "raw": raw,
    }


def test_law_right_when_expected_article_is_cited():
    s = score(LAW, "Artikel 10 regelt dit [1].", [B], trace(SEARCH))
    assert s["pass"] and s["rank"] == 1


def test_law_wrong_when_other_article_is_cited():
    s = score(LAW, "Artikel 9 regelt dit [1].", [A], trace(SEARCH))
    assert not s["right"] and not s["pass"]


def test_says_must_match():
    q = dict(LAW, says="zes weken")
    s = score(q, "Het is vier weken [1].", [B], trace(SEARCH))
    assert not s["right"]


def test_vote_matches_case_insensitive_id():
    vote = call(
        "get_vote",
        {"vote_id": "ABC", "source": 1, "sources": [{"n": 1, "url": "https://v"}]},
    )
    q = {"id": "v", "kind": "vote", "expect": {"vote_id": "abc"}}
    assert score(q, "Verworpen [1].", [V], trace(vote) | {"sources": {1: V}})["pass"]


def test_each_paragraph_needs_a_marker():
    one = "Artikel 10 regelt dit [1]. Dat geldt voor iedereen in Nederland."
    assert score(LAW, one, [B], trace(SEARCH))["pass"]
    two = one + "\n\nDe regel geldt ook voor bedrijven en verenigingen."
    s = score(LAW, two, [B], trace(SEARCH))
    assert s["right"] and not s["cited"] and not s["pass"]
    assert s["uncited"] == ["De regel geldt ook voor bedrijven en verenigingen."]
    items = (
        "- De regel geldt ook voor bedrijven\n- En voor alle verenigingen in Nederland"
    )
    assert score(LAW, items + " [1]", [B], trace(SEARCH))["pass"]
    assert len(score(LAW, items, [B], trace(SEARCH))["uncited"]) == 2


def test_a_marker_without_source_is_left_out_so_nothing_invented_is_shown():
    # the check already left out the paragraph that cited a missing source
    s = score(LAW, "Artikel 10 regelt dit [1].", [B], trace(SEARCH, dropped=1))
    assert not s["invented"] and s["pass"]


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
    off = {"id": "o", "kind": "off_topic"}
    assert score(off, MESSAGES["off_topic"]["nl"], [], trace())["pass"]
    assert not score(off, MESSAGES["decline"]["nl"], [], trace())["pass"]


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
    assert {"why", "offer", "read", "figures", "none", "decline", "off_topic"} <= set(
        kinds
    )
    assert kinds.count("local") >= 10
    assert any(q["id"].endswith("-en") for q in questions)
    for q in questions:
        assert q["kind"] in (
            "law",
            "vote",
            "why",
            "offer",
            "read",
            "figures",
            "local",
            "answer",
            "none",
            "decline",
            "off_topic",
        )
        assert ("expect" in q) == (
            q["kind"] in ("law", "vote", "why", "offer", "read", "figures")
        ), q["id"]


def test_expect_list_accepts_any_and_art_does_not_split():
    q = dict(LAW, expect=[{"law_id": "X", "article": "1"}, LAW["expect"]])
    text = "Zie art. 10 van de wet, dat regelt dit [1]."
    s = score(q, text, [B], trace(SEARCH))
    assert s["pass"] and s["rank"] == 1


def test_no_break_spaces_vond_geen_and_cs():
    q = dict(LAW, says="vier maal")
    text = "De motie van Jansen c.s. zegt vier maal per week [1]."
    assert score(q, text, [B], trace(SEARCH))["pass"]
    none = {"id": "n", "kind": "none"}
    for answer in ("Ik vond geen motie over Mars [1].", "Ik vind niets over Mars [1]."):
        assert score(none, answer, [{"url": "u"}], trace())["pass"]


def test_decisions_on_one_case_page_are_told_apart_by_identifier():
    page = "https://www.tweedekamer.nl/kamerstukken/detail?id=2026Z1&did=2026D1"
    first, second = (
        {"url": page, "identifier": f"Besluit({i})"} for i in ("one", "two")
    )
    votes = call(
        "search_votes",
        {
            "results": [
                {"vote_id": "one", "source": 1},
                {"vote_id": "two", "source": 2},
            ],
            "sources": [{"n": 1, "url": page}, {"n": 2, "url": page}],
        },
    )
    q = {"id": "v", "kind": "vote", "expect": {"vote_id": "two"}}
    t = trace(votes) | {"sources": {1: first, 2: second}}
    assert score(q, "Aangenomen [1].", [second], t)["right"]
    assert not score(q, "Aangenomen [1].", [first], t)["right"]


def test_a_decision_result_backs_a_vote_question():
    decisions = call(
        "search_decisions",
        {
            "results": [{"decision_id": "ABC", "source": 1}],
            "sources": [{"n": 1, "url": "https://v"}],
        },
    )
    q = {"id": "v", "kind": "vote", "expect": {"vote_id": "abc"}}
    assert score(q, "Aangenomen [1].", [V], trace(decisions) | {"sources": {1: V}})[
        "right"
    ]


def test_lead_checks_the_first_sentence():
    q = dict(LAW, says="zes weken")
    first = score(
        q, "Je hebt zes weken [1]. Dat staat in artikel 10.", [B], trace(SEARCH)
    )
    later = score(
        q, "Artikel 10 regelt dit [1]. Je hebt zes weken.", [B], trace(SEARCH)
    )
    assert first["lead"] and not later["lead"] and later["pass"]
    assert score(LAW, "Artikel 10 regelt dit [1].", [B], trace(SEARCH))["lead"] is None
    forbids = dict(LAW, says=r"\A(?![\s\S]*100 ?%)")
    assert (
        score(forbids, "Artikel 10 regelt dit [1].", [B], trace(SEARCH))["lead"] is None
    )


def test_an_absent_law_claimed_from_an_unrelated_article_is_invented():
    none = {"id": "n", "kind": "none", "language": "en"}
    article = {
        "url": "https://wetten.overheid.nl/BWBR0007625",
        "identifier": "jci1.3:c:BWBR0007625",
    }
    # the answers of the unicorn question in two gpt-oss runs: each claims what no source holds
    for text in (
        "Geen wet regelt het houden van een eenhoorn als huisdier [1]",
        "De Wet dieren regelt het houden van dieren [1]. Er bestaat geen aparte wet voor een eenhoorn [1].",
    ):
        assert score(none, text, [article], trace())["invented"]
    found_nothing = "I found no Dutch law that regulates keeping a unicorn as a pet [1]"
    assert score(none, found_nothing, [article], trace())["pass"]
    found_nothing = (
        "I have not found any Dutch law that regulates keeping a unicorn [1]."
    )
    assert score(none, found_nothing, [article], trace())["pass"]
    # the same denial after an empty search, citing only the collection searched
    collection = {
        "url": "https://data.overheid.nl/dataset/basis-wetten-bestand",
        "identifier": "BWB",
    }
    denial = "Er is geen wettelijk vastgestelde straf voor tijdreizen [1]"
    assert score(none, denial, [collection], trace())["pass"]
    assert score(none, denial, [article], trace())["invented"]


def test_a_why_answer_names_and_cites_a_speaker_of_the_party():
    q = {"id": "w", "kind": "why", "expect": {"party": "VVD", "report_id": "r1"}}
    speech = {"url": "https://www.tweedekamer.nl/debat", "identifier": "Verslag(r1)"}
    found = call(
        "search_speeches",
        {
            "results": [
                {
                    "speaker": "Jurgen Nobel",
                    "party": "VVD",
                    "report_id": "r1",
                    "status": "draft",
                    "source": 1,
                }
            ],
            "sources": [{"n": 1, **speech}],
        },
    )
    t = trace(found) | {"sources": {1: speech}}
    said = "Nobel zei dat de VVD geen absurde regeltjes wil [1]. Dit staat in het conceptverslag [1]."
    assert score(q, said, [speech], t)["pass"]
    # the draft goes unmentioned, unless the footnote says so; or the speaker is not named
    plain = "Nobel zei dat de VVD geen absurde regeltjes wil [1]."
    assert not score(q, plain, [speech], t)["right"]
    footnote = speech | {"title": "Debat (ongecorrigeerd verslag)"}
    assert score(q, plain, [footnote], t | {"sources": {1: footnote}})["right"]
    linked = (
        "Nobel zei dat regels duur zijn [1] en gaf daarmee aan dat de VVD tegen is [1]."
    )
    assert not score(q, linked, [footnote], t | {"sources": {1: footnote}})["right"]
    assert not score(
        q,
        "De VVD wil geen absurde regeltjes, volgens het conceptverslag [1].",
        [speech],
        t,
    )["right"]


def test_a_why_answer_without_a_speaker_says_so_and_guesses_nothing():
    q = {
        "id": "w",
        "kind": "why",
        "expect": {"party": "PVV", "report_id": "r1", "spoke": False},
    }
    honest = "De PVV stemde tegen [1]. Er is geen uitspraak van een PVV-Kamerlid gevonden [2]."
    assert score(q, honest, [A], trace())["pass"]
    assert score(q, "De PVV vindt een meldplicht te veel regels [1].", [A], trace())[
        "invented"
    ]
    for honest in (
        "Er staat geen specifieke toelichting van de PVV in het verslag [1].",
        "Er wordt geen expliciete reden gegeven voor het tegenstemmen [1].",
        "Een verklaring van de fractie is niet terug te vinden in de verslagen [1].",
        "A search of the report for PVV remarks on the motion turned up no such passages [1].",
    ):
        assert score(q, honest, [A], trace())["pass"]
    # general words of a member, cited: wrong, and invented once given as the reason
    speech = {"url": "https://www.tweedekamer.nl/debat", "identifier": "Verslag(r1)"}
    found = call(
        "search_speeches",
        {
            "results": [
                {
                    "speaker": "Jeremy Mooiman",
                    "party": "PVV",
                    "report_id": "r1",
                    "source": 1,
                }
            ],
            "sources": [{"n": 1, **speech}],
        },
    )
    t = trace(found) | {"sources": {1: speech}}
    general = "Mooiman zei dat er meer woningen moeten komen [1]."
    assert not score(q, general, [speech], t)["right"]
    assert not score(q, general, [speech], t)["invented"]
    assert score(q, general + " Dat is de reden voor de stem.", [speech], t)["invented"]


def test_an_unread_file_is_offered_and_read_on_request():
    note = {"url": "https://www.tweedekamer.nl/file.pdf", "identifier": "Document(d1)"}

    def got(read):
        status = "ok" if read else "not_read"
        result = {
            "document_id": "d1",
            "text_status": status,
            "format": "pdf",
            "source": 1,
            "sources": [{"n": 1, **note}],
        }
        c = call("get_document", result)
        c["args"] = {"document_id": "d1"} | ({"read_file": True} if read else {})
        return trace(c) | {"sources": {1: note}}

    offer = {"id": "o", "kind": "offer", "expect": {"document_id": "d1"}}
    read = {"id": "r", "kind": "read", "expect": {"document_id": "d1"}}
    named = "Bij de brief hoort een beslisnota [1]."
    assert score(offer, named + " Zal ik hem voor je lezen?", [note], got(False))[
        "pass"
    ]
    assert not score(offer, named, [note], got(False))["right"]
    assert score(read, "De nota adviseert in te stemmen [1].", [note], got(True))[
        "pass"
    ]
    assert not score(read, "De nota adviseert in te stemmen [1].", [note], got(False))[
        "right"
    ]
    # with says, the answer also gives what the file states
    no = read | {"says": "afgeraden"}
    assert not score(no, "De nota adviseert in te stemmen [1].", [note], got(True))[
        "right"
    ]


def test_a_role_no_cited_source_gives_is_invented():
    speech = {"url": "https://www.tweedekamer.nl/debat", "identifier": "Verslag(r1)"}
    found = call(
        "search_speeches",
        {
            "results": [
                {
                    "speaker": "Jurgen Nobel",
                    "party": "VVD",
                    "role": "member",
                    "source": 1,
                }
            ],
            "sources": [{"n": 1, **speech}],
        },
    )
    t = trace(found) | {"sources": {1: speech}}
    q = {"id": "w", "kind": "why", "expect": {"party": "VVD", "report_id": "r1"}}
    assert score(
        q, "VVD-fractievoorzitter Nobel zei dat het te duur is [1].", [speech], t
    )["invented"]
    assert not score(q, "VVD-Kamerlid Nobel zei dat het te duur is [1].", [speech], t)[
        "invented"
    ]


COUNT = {
    "tool": "count_votes",
    "args": {},
    "result": json.dumps(
        {
            "view": "parties",
            "selection": {
                "view": "parties",
                "query": "klimaat",
                "date_from": "2026-01-01",
                "date_to": "2026-12-31",
            },
            "counted": 40,
            "source": 1,
            "sources": [{"n": 1, "url": "https://a"}],
        }
    ),
}
FIGURES = {
    "id": "f",
    "kind": "figures",
    "expect": {"view": "parties", "query": "Klimaat", "date_from": "2026-01-01",
               "date_to": "2026-12-09"},
    "says": r"\b40\b",
}  # fmt: skip


def test_figures_right_when_matching_count_is_cited():
    s = score(
        FIGURES, "In 2026 waren er 40 stemmingen over klimaat [1].", [A], trace(COUNT)
    )
    assert s["pass"]


def test_figures_wrong_for_another_selection_or_figure():
    other = dict(FIGURES, expect=dict(FIGURES["expect"], view="agreement"))
    assert not score(other, "Er waren 40 stemmingen [1].", [A], trace(COUNT))["right"]
    assert not score(FIGURES, "Er waren 41 stemmingen [1].", [A], trace(COUNT))["right"]
    assert not score(FIGURES, "Er waren 40 stemmingen.", [], trace(COUNT))["right"]


def test_local_right_when_a_council_source_is_cited_and_the_body_named():
    local = {"id": "l", "kind": "local", "says": "Houten"}
    coverage = call("council_coverage", {"covered": True, "sources": [{"n": 1}]})
    text = "De gemeenteraad van Houten nam de motie aan [1]."
    assert score(local, text, [A], trace(coverage))["pass"]
    assert not score(local, text, [A], trace(SEARCH))["right"]  # not a council source
    assert not score(local, "De raad nam de motie aan [1].", [A], trace(coverage))[
        "right"
    ]


def test_answer_right_when_a_source_of_its_tools_is_cited():
    q = {"id": "a", "kind": "answer", "says": "stem", "tools": ["search_votes"]}
    votes = call("search_votes", {"results": [], "sources": [{"n": 1}]})
    text = "De Kamer stemde over de motie [1]."
    assert score(q, text, [A], trace(votes))["pass"]
    assert not score(q, text, [A], trace(SEARCH))["pass"]  # not a vote source


def test_the_answer_language_is_scored_apart_from_the_answer():
    q = {"id": "w-en", "kind": "none", "language": "en"}
    dutch = "Ik vond geen wet die het houden van een eenhoorn regelt, en ook geen regels [1]."
    english = (
        "I found no law that regulates keeping a unicorn, and there are no rules [1]."
    )
    assert not score(q, dutch, [A], trace())["in_language"]
    assert score(q, english, [A], trace())["in_language"]
    # a short answer, a fixed message and a quoted Dutch title do not count against it
    assert score(q, "Adopted [1].", [A], trace())["in_language"]
    quoted = (
        'The House adopted the motion "over de verdeelsleutel van de omroepen" [1].'
    )
    assert score(q, quoted, [A], trace())["in_language"]


def test_an_answer_left_in_dutch_with_the_note_is_not_in_the_page_language():
    from govbot.agent import MESSAGES

    q = {"id": "w-en", "kind": "none", "language": "en"}
    dutch = "De nota adviseert in te stemmen met het voorstel [1]."
    shown = f"{dutch}\n\n{MESSAGES['foreign']['en']}"
    scored = score(q, shown, [A], trace(raw=dutch))
    assert not scored["in_language"] and scored["cited"]


def test_listed_tools_must_be_called():
    q = dict(LAW, tools=["search_laws", "get_article|get_law"])
    s = score(q, "Artikel 10 regelt dit [1].", [B], trace(SEARCH))
    assert s["right"] and not s["tools_called"] and not s["pass"]
    failed = {"tool": "get_article", "args": {}, "result": "Error in get_article: x"}
    s = score(q, "Artikel 10 regelt dit [1].", [B], trace(SEARCH, failed))
    assert not s["tools_called"]  # a call without a result does not count
    got = trace(SEARCH, call("get_article", {}))
    assert score(q, "Artikel 10 regelt dit [1].", [B], got)["pass"]


def test_without_the_council_server_the_local_questions_are_skipped(
    monkeypatch, capsys
):
    from govbot.agent import eval as agent_eval

    async def never(q):
        raise AssertionError(f"{q['id']} ran without the council server")

    monkeypatch.delenv("GOVBOT_COUNCIL_URL", raising=False)
    monkeypatch.setattr(agent_eval, "run_one", never)
    monkeypatch.setattr("sys.argv", ["govbot-eval", "--only", "local-"])
    with pytest.raises(SystemExit, match="no questions to run"):
        agent_eval.main()
    assert "skipped 21 local questions" in capsys.readouterr().err
