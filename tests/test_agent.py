"""The agent with a fake language model and in-process servers built on the real schemas."""

import asyncio
import copy
import functools
import gc
import itertools
import json
import re
import warnings
from pathlib import Path

import httpx
import pytest
from mcp.client import Client

import govbot.agent
from govbot.agent import (
    LAST_TURN,
    MAX_TOOL_CALLS,
    MESSAGES,
    STEPS,
    _failed,
    answer,
    finish,
    learn_titles,
    llm,
    slim_sources,
    step_label,
    step_outcome,
)
from govbot.agent.citations import Numbering, check, figures, percentages
from govbot.core import config as country_config
from govbot.core.errors import UNREACHABLE, NotFound, SourceUnavailable
from govbot.core.server import ToolServer
from govbot.servers import parliament
from govbot.web import fake_agent


def source(n: int) -> dict:
    return {
        "title": f"Bron {n}",
        "publisher": "Overheid",
        "url": f"https://wetten.overheid.nl/{n}",
        "identifier": f"id-{n}",
        "date": "2026-01-01",
        "retrieved_at": "2026-12-09T10:00:00Z",
        "licence": "CC0 1.0",
    }


def hit(law_id: str, article: str, ref: int) -> dict:
    return {
        "law_id": law_id,
        "law_title": "Grondwet",
        "type": "act",
        "article": article,
        "heading": None,
        "snippet": "persoonlijke levenssfeer",
        "version_date": "2023-02-22",
        "source": ref,
    }


async def search_laws(args):
    if args["query"] == "leeg":
        return {"results": [], "total": 0, "next_offset": None, "sources": [source(9)]}
    return {
        "results": [hit("BWBR0001840", "10", 0), hit("BWBR0001840", "11", 1)],
        "total": 2,
        "next_offset": None,
        "sources": [source(1), source(2)],
    }


async def get_law(args):
    raise NotFound(f"There is no law {args['law_id']}.")


def servers() -> dict:
    laws = ToolServer(
        "laws", {"search_laws": ("Search", search_laws), "get_law": ("Law", get_law)}
    )
    return {"laws": laws.server}


def fake(*replies):
    """A model that gives the replies in order and records what it was sent."""
    seen = []

    async def model(messages, tools):
        seen.append({"messages": list(messages), "tools": tools})
        reply = replies[min(len(seen), len(replies)) - 1]
        if isinstance(reply, Exception):
            raise reply
        return reply, {"prompt_tokens": 10, "completion_tokens": 5}

    model.seen = seen
    return model


def tool_call(name: str, args: dict, i: int = 0) -> dict:
    return {
        "content": None,
        "tool_calls": [
            {
                "id": f"c{i}",
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)},
            }
        ],
    }


def run(model, messages=None, language="nl", **kw):
    kw.setdefault("servers", servers())

    async def go():
        trace = {}
        events = [
            e
            async for e in answer(
                messages or [{"role": "user", "content": "Wat zegt de Grondwet?"}],
                language,
                model=model,
                trace=trace,
                **kw,
            )
        ]
        return events, trace

    return asyncio.run(go())


def text(events) -> str:
    return "".join(e["text"] for e in events if e["type"] == "text")


def usage_logged(out: str) -> list[dict]:
    lines = [json.loads(line) for line in out.splitlines() if line.startswith("{")]
    return [line for line in lines if line["event"] == "agent_usage"]


def test_usage_is_logged_as_numbers_also_when_the_stream_closes_early(capsys):
    question = "Wat zegt de Grondwet over mijn geheime vraag?"
    events, _ = run(
        fake({"content": "Geen bron."}),
        [{"role": "user", "content": question}],
    )
    out = capsys.readouterr().out
    [line] = usage_logged(out)
    assert line["request_id"] == events[-1]["request_id"]
    assert (line["prompt_tokens"], line["completion_tokens"]) == (10, 5)
    assert "geheime" not in out

    async def closed_after_first_step():
        stream = answer(
            [{"role": "user", "content": question}],
            "nl",
            model=fake(tool_call("search_laws", {"query": "x", "type": None})),
            servers=servers(),
        )
        await anext(stream)  # the step, after the first model call
        await stream.aclose()

    asyncio.run(closed_after_first_step())
    [line] = usage_logged(capsys.readouterr().out)
    assert (line["prompt_tokens"], line["completion_tokens"]) == (10, 5)


def test_answer_cites_numbered_sources():
    model = fake(
        tool_call("search_laws", {"query": "persoonlijke levenssfeer", "type": None}),
        {
            "content": "Artikel 11 gaat over het lichaam [2].\n\n"
            "Artikel 10 over privacy [1].\n\nArtikel 12 gaat over de woning [7]."
        },
    )
    events, trace = run(model)
    kinds = [e["type"] for e in events]
    # a step before the call, its outcome after it, then the answer
    assert kinds[:2] == ["step", "step_done"] and "step" not in kinds[2:]
    assert events[0] == {
        "type": "step",
        "id": 1,
        "label": "Zoekt in de wetten naar “persoonlijke levenssfeer”",
    }
    assert events[1] == {"type": "step_done", "id": 1, "outcome": "2 gevonden"}
    assert kinds[-2:] == ["sources", "done"]
    # renumbered by first citation; the paragraph citing [7], no source, is left out
    assert (
        text(events)
        == "Artikel 11 gaat over het lichaam [1].\n\nArtikel 10 over privacy [2]."
    )
    sources = events[-2]["sources"]
    assert [(s["n"], s["url"]) for s in sources] == [
        (1, "https://wetten.overheid.nl/2"),
        (2, "https://wetten.overheid.nl/1"),
    ]
    assert set(sources[0]) == {"n", *source(1)}
    assert trace["dropped"] == 1 and trace["usage"]["prompt_tokens"] == 20
    assert trace["removed"] == ["Artikel 12 gaat over de woning [7]."]
    # the model saw the result with numbered sources and source refs
    result = json.loads(model.seen[1]["messages"][-1]["content"])
    assert [r["source"] for r in result["results"]] == [1, 2]
    # slim: each hit carries its law_title, so its source keeps number and date only
    assert result["sources"] == [
        {"n": 1, "date": "2026-01-01"},
        {"n": 2, "date": "2026-01-01"},
    ]


def test_slim_sources_keep_a_title_only_where_no_titled_item_cites_it():
    seen = {
        "title": "Memorie van toelichting",
        "source": 1,
        "results": [{"case": {"title": "Motie over huur"}, "source": 2}],
        "sources": [
            {"n": 1, "title": "Kamerstuk 1: memorie", "url": "u1", "date": "d1"},
            {"n": 2, "title": "Dossier; Motie over huur", "url": "u2", "date": "d2"},
            {"n": 3, "title": "Motie van het lid X", "url": "u3", "date": "d3"},
        ],
    }
    assert slim_sources(seen) == [
        {"n": 1, "date": "d1"},
        {"n": 2, "date": "d2"},
        {"n": 3, "date": "d3", "title": "Motie van het lid X"},
    ]


def test_tools_a_pack_skips_are_not_offered_to_the_model():
    eu = parliament.make_server(parliament.make_adapter("eu"))
    model = fake({"content": "Geen bron."})
    run(model, servers=servers() | {"eu-parliament": eu.server})
    offered = {t["function"]["name"] for t in model.seen[0]["tools"]}
    skipped = country_config.load("eu").skip_tools("parliament")
    assert "eu_search_votes" in offered and "eu_get_vote" in offered
    assert skipped and not {f"eu_{t}" for t in skipped} & offered


def test_the_system_prompt_is_fixed_and_the_turns_alternate():
    # the provider caches the prompt prefix (the system prompt, then the tools), and some
    # chat templates refuse two messages in a row with the same role
    one = [{"role": "user", "content": "Wat zegt de Grondwet?"}]
    more = [
        {"role": "user", "content": "Wat zegt de Grondwet?"},
        {"role": "assistant", "content": "Artikel 10 gaat over privacy [1]."},
        {"role": "user", "content": "En artikel 11?"},
    ]
    systems = []
    for language, messages in (("nl", one), ("en", more)):
        kept = copy.deepcopy(messages)
        model = fake({"content": "Geen bron."})
        run(model, messages, language=language)
        sent = llm.one_system(model.seen[0]["messages"])
        roles = [m["role"] for m in sent]
        assert roles[0] == "system" and roles[-1] == "user"
        assert all(a != b for a, b in itertools.pairwise(roles)), roles
        assert sent[-1]["content"].startswith("Today is ")
        assert sent[-1]["content"].endswith("\n\n" + messages[-1]["content"])
        assert messages == kept  # the visitor's text stays as it was
        systems.append(sent[0])
    assert systems[0] == systems[1] and "Today is" not in systems[0]["content"]


def test_answer_without_source_is_replaced():
    events, _ = run(fake({"content": "De Grondwet is uit 1815."}))
    assert text(events) == MESSAGES["no_source"]["nl"]
    assert events[-2] == {"type": "sources", "sources": [], "votes": [], "counts": []}


def test_decline_gives_fixed_message():
    events, _ = run(fake({"content": "DECLINE"}), language="en")
    assert text(events) == MESSAGES["decline"]["en"]


def test_off_topic_gives_its_own_message():
    assert finish(" OFF_TOPIC\n", {}, {}, set(), "", "nl") == (
        MESSAGES["off_topic"]["nl"],
        [],
        0,
        [],
    )


def test_failed_tool_call_reaches_model_as_instruction_only():
    model = fake(tool_call("get_law", {"law_id": "x"}), {"content": "Niet gevonden."})
    events, _ = run(model)
    sent = model.seen[1]["messages"][-1]["content"]
    assert sent.startswith("Error in get_law: There is no law x.")
    assert text(events) == MESSAGES["no_source"]["nl"]


def test_an_unreachable_source_with_nothing_cited_is_an_outage():
    async def search_decisions(args):
        raise SourceUnavailable("ReadTimeout")

    parliament = ToolServer(
        "parliament", {"search_decisions": ("Decisions", search_decisions)}
    )
    model = fake(
        tool_call("search_laws", {"query": "zorg"}, 0),
        tool_call("search_decisions", {"query": "zorg"}, 1),
        {"content": "Dit kan nu niet opgehaald worden."},
    )
    events, trace = run(model, servers=servers() | {"parliament": parliament.server})
    assert text(events) == MESSAGES["tools_unavailable"]["nl"]
    done = [e["outcome"] for e in events if e["type"] == "step_done"]
    assert done == ["2 gevonden", "bron niet bereikbaar"]
    rescored, *_ = finish(trace["raw"], {}, {}, set(), "", "nl", trace["tool_calls"])
    assert rescored == MESSAGES["tools_unavailable"]["nl"]


def test_a_call_that_failed_in_the_agent_with_nothing_cited_is_an_outage():
    from govbot.agent import _failed

    calls = [{"tool": "search_votes", "args": {}, "result": _failed("search_votes")}]
    shown, *_ = finish("Dit kan nu niet.", {}, {}, set(), "", "nl", calls)
    assert shown == MESSAGES["tools_unavailable"]["nl"]
    shown, *_ = finish("Dit kan nu niet.", {}, {}, set(), "", "nl", [])
    assert shown == MESSAGES["no_source"]["nl"]


def test_tool_calls_are_capped():
    model = fake(*[tool_call("search_laws", {"query": "leeg"}, i) for i in range(20)])
    events, trace = run(model)
    assert len(trace["tool_calls"]) == MAX_TOOL_CALLS
    assert model.seen[-1]["tools"] is None  # the last turn may only answer
    assert model.seen[-1]["messages"][-1]["content"] == LAST_TURN
    assert text(events) == MESSAGES["no_source"]["nl"]


def test_model_failure_is_an_error_event():
    events, _ = run(fake(llm.ModelError("HTTP 503")), language="en")
    assert [e["type"] for e in events] == ["error"]
    assert events[0]["code"] == "model_unavailable"
    assert events[0]["message"] == MESSAGES["model_unavailable"]["en"]


def test_unreachable_servers_are_an_error_event():
    async def go():
        return [
            e
            async for e in answer(
                [{"role": "user", "content": "x"}],
                "nl",
                servers={"laws": "http://127.0.0.1:9/mcp"},
                model=fake({"content": "x"}),
            )
        ]

    events = asyncio.run(go())
    assert [e["type"] for e in events] == ["error"]
    assert events[0]["code"] == "tools_unavailable"


def test_earlier_markers_are_stripped():
    model = fake({"content": "DECLINE"})
    run(
        model,
        messages=[
            {"role": "user", "content": "a"},
            {"role": "assistant", "content": "Antwoord [1]."},
            {"role": "user", "content": "b"},
        ],
    )
    assert model.seen[0]["messages"][-2]["content"] == "Antwoord ."


def test_numbering_keeps_number_per_source():
    numbering = Numbering()
    numbering.number({"sources": [source(1)], "results": [{"source": 0}]})
    second = numbering.number(
        {"sources": [source(2), source(1)], "results": [{"source": 1}], "source": 0}
    )
    assert second["results"][0]["source"] == 1 and second["source"] == 2
    assert sorted(numbering.sources) == [1, 2]


def test_numbering_tells_records_on_one_page_apart():
    page = "https://www.tweedekamer.nl/kamerstukken/detail?id=2026Z1&did=2026D1"
    first, second = (
        source(1) | {"url": page, "identifier": f"Besluit({i})", "title": i}
        for i in ("one", "two")
    )
    numbering = Numbering()
    result = numbering.number(
        {"sources": [first, second], "results": [{"source": 0}, {"source": 1}]}
    )
    assert [r["source"] for r in result["results"]] == [1, 2]
    assert [s["title"] for s in result["sources"]] == ["one", "two"]
    again = numbering.number({"sources": [second], "results": [{"source": 0}]})
    assert again["results"][0]["source"] == 2


@pytest.mark.parametrize(
    ("raw", "expected", "dropped"),
    [
        ("A [1, 3]. B [2].", "A [1][2]. B [3].", 0),
        ("A [3][3].", "A [1][1].", 0),
        ("A 【2】. B 【3†L1-L4】.", "A [1]. B [2].", 0),
        ("A ［2］. B ［3, 2］.", "A [1]. B [2][1].", 0),
        # a marker without a source takes its paragraph with it
        ("Het is zo [1].\n\nDat staat er ook [9].", "Het is zo [1].", 1),
        ("Het is zo [1] en ook zo [9].", "", 1),
        # beside a marker with a source, one without loses only its number
        ("Het is zo [1][9].", "Het is zo [1].", 1),
        ("Het is zo [9, 2].", "Het is zo [1].", 1),
        # gpt-oss: tool result 4, source 2
        ("Het is zo 【4†source-2】.", "Het is zo [1].", 0),
        # a paragraph that states something without a marker is left out
        (
            "Het is zo [2]. Dat geldt voor iedereen.\n\nKortom, zo regelt de wet het.",
            "Het is zo [1].",
            0,
        ),
        # a marker covers what comes before it; a claim after the last one goes
        (
            "Dat geldt voor iedereen [2], ook voor jou [2].\n\nZo zit het [1]. En dit is de reden ervan.",
            "Dat geldt voor iedereen [1], ook voor jou [1].\n\nZo zit het [2].",
            0,
        ),
        # a list item stands apart; a lead-in with nothing under it goes
        (
            (
                "Dit zijn ze:\n* Motie 83 over de huur [2]\n* Motie 82 over iets anders hier\n\n"
                "Andere moties:\n* Motie 81 over nog iets anders"
            ),
            "Dit zijn ze:\n* Motie 83 over de huur [1]",
            0,
        ),
        # a table keeps its header while a row is left; short lines and questions stay
        (
            (
                "Ja [1].\n\n| Motie | Uitslag van de stemming |\n| --- | --- |\n"
                "| A | aangenomen [2] |\n| 82 | verworpen met een grote meerderheid |\n\n"
                "Wil je meer weten over deze moties?"
            ),
            (
                "Ja [1].\n\n| Motie | Uitslag van de stemming |\n| --- | --- |\n"
                "| A | aangenomen [2] |\n\nWil je meer weten over deze moties?"
            ),
            0,
        ),
        (
            (
                "Ja [1].\n\n| Motie | Uitslag van de stemming |\n| --- | --- |\n"
                "| B | verworpen met een grote meerderheid |"
            ),
            "Ja [1].",
            0,
        ),
        # the explanation's heading stays above its sourced paragraph, and goes without it
        (
            "Het is zo [1].\n\n**Uitleg**\n\nDat geldt voor iedereen boven de achttien [2].",
            "Het is zo [1].\n\n**Uitleg**\n\nDat geldt voor iedereen boven de achttien [2].",
            0,
        ),
        (
            "Het is zo [1].\n\n**Explanation**\n\nThat holds for everyone in the country.",
            "Het is zo [1].",
            0,
        ),
        (
            "Het is zo [1].\n\n**Uitleg**\n\nDat geldt voor iedereen.\n\nZal ik de nota voor je lezen?",
            "Het is zo [1].\n\nZal ik de nota voor je lezen?",
            0,
        ),
    ],
)
def test_check(raw, expected, dropped):
    sources = {1: source(1), 2: source(2), 3: source(3)}
    checked, _, n, _ = check(raw, sources)
    assert (checked, n) == (expected, dropped)


AGENDA = "Op de agenda:\n- Aankoop van het sportcentrum The Dome\n- Verordening voor de adviesraad"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # the marker on the last item covers the list, and an item's own marker stays its own
        (f"{AGENDA}\n- Sluiting [2]", f"{AGENDA}\n- Sluiting [1]"),
        (
            f"{AGENDA} [3]\n- Krediet voor de nieuwe fietsroute\n- Sluiting [2]",
            f"{AGENDA} [1]\n- Krediet voor de nieuwe fietsroute\n- Sluiting [2]",
        ),
        # no marker on the last item, or one that points to no source: the unmarked items go
        (f"{AGENDA}\n- Sluiting", "Op de agenda:\n- Sluiting"),
        (
            f"{AGENDA} [1]\n- Krediet voor de nieuwe fietsroute",
            "Op de agenda:\n- Verordening voor de adviesraad [1]",
        ),
        (f"{AGENDA}\n- Sluiting van de vergadering [9]", ""),
        # another list, or a paragraph under the list, covers nothing
        (f"{AGENDA}\n\n- Sluiting [1]", "Op de agenda:\n\n- Sluiting [1]"),
        (f"{AGENDA}\n\nZo ging het [1].", "Op de agenda:\n\nZo ging het [1]."),
        # a claim after the last marker goes, the list stays
        (
            f"{AGENDA}\n- Sluiting [1]. Daarna was er nog een borrel",
            f"{AGENDA}\n- Sluiting [1].",
        ),
        # without a lead-in's marker, a table row needs its own
        (
            (
                "| Punt | Uitslag |\n| --- | --- |\n"
                "| A | met grote meerderheid aangenomen |\n| B | verworpen [1] |"
            ),
            "| Punt | Uitslag |\n| --- | --- |\n| B | verworpen [1] |",
        ),
    ],
)
def test_a_marker_on_the_last_item_covers_the_list(raw, expected):
    from govbot.agent.citations import unsourced

    checked, cited, _, _ = check(raw, {1: source(1), 2: source(2), 3: source(3)})
    assert checked == expected
    assert bool(cited) == ("[1]" in expected)
    assert unsourced(checked) == []  # the eval agrees with the check


TABLE = "| Partij | Stemming in 2026 |\n| --- | --- |\n"
FOR = "| PRO | stemde het vaakst voor |"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # the marker in a lead-in covers the list under it, also after a blank line
        (f"Op de agenda [2]:{AGENDA[13:]}", f"Op de agenda [1]:{AGENDA[13:]}"),
        (f"Op de agenda [2]:\n{AGENDA[13:]}", f"Op de agenda [1]:\n{AGENDA[13:]}"),
        # and a table
        (f"Zo ging het [2]:\n\n{TABLE}{FOR}", f"Zo ging het [1]:\n\n{TABLE}{FOR}"),
        # an item or row with its own marker keeps only that; the others have the lead-in's
        (
            f"Op de agenda [2]:{AGENDA[13:]} [3]",
            f"Op de agenda [1]:{AGENDA[13:]} [2]",
        ),
        (
            f"Zo ging het [2]:\n\n{TABLE}{FOR}\n| FVD | tegen [3] |",
            f"Zo ging het [1]:\n\n{TABLE}{FOR}\n| FVD | tegen [2] |",
        ),
        # a lead-in without a marker, or with one that points to no source, covers nothing
        (f"Zo ging het:\n\n{TABLE}{FOR}", ""),
        (f"Zo ging het [9]:\n\n{TABLE}{FOR}", ""),
        # and leaves the items to the marker on the last one
        (
            f"Op de agenda [9]:{AGENDA[13:]}\n- Sluiting [2]",
            f"{AGENDA[14:]}\n- Sluiting [1]",
        ),
        # nor does a plain paragraph, or a lead-in for what comes after the next paragraph
        (f"Zo ging het [2].\n\n{TABLE}{FOR}", "Zo ging het [1]."),
        (
            f"Zo ging het [2]:\n\nOp 8 december [2].\n\n{TABLE}{FOR}",
            "Zo ging het [1]:\n\nOp 8 december [1].",
        ),
        # only the first list under it
        (
            f"Op de agenda [2]:\n- Sluiting\n{AGENDA[13:]}",
            "Op de agenda [1]:\n- Sluiting",
        ),
    ],
)
def test_a_marker_in_the_lead_in_covers_the_list_or_table_under_it(raw, expected):
    from govbot.agent.citations import unsourced

    checked, _, _, _ = check(raw, {1: source(1), 2: source(2), 3: source(3)})
    assert checked == expected
    assert unsourced(checked) == []  # the eval agrees with the check


def test_a_row_under_a_lead_in_is_checked_against_the_source_it_inherits():
    sources = {1: source(1), 2: source(2)}
    texts = {1: '{"party": "PRO", "for": 29, "for_pct": 66}', 2: "9 stemmen"}
    good, wrong = "| PRO | 66% | 29 |", "| FVD | 36% | 16 |"
    lead = "Zo vaak stemden ze voor [1]:"
    raw = f"{lead}\n\n{TABLE}{good}\n{wrong}"
    shown, _, _, removed = check(raw, sources, texts)
    assert shown == f"{lead}\n\n{TABLE}{good}" and removed == [wrong]
    # nothing left under the lead-in: it goes too, also with a paragraph after the table
    raw = f"{lead}\n\n{TABLE}{wrong}"
    assert check(raw, sources, texts)[0] == ""
    after = "PRO stemde 29 keer voor [1]."
    assert check(f"{raw}\n\n{after}", sources, texts)[0] == after
    # a lead-in above headings with lists of their own stays
    raw = f"{lead}\n\n**Voor**\n- PRO stemde 29 keer voor [1]"
    assert check(raw, sources, texts)[0] == raw
    # the lead-in goes for its own number: the row it covered shows the marker in its last cell
    raw = f"De 12 partijen stemden zo [1]:\n\n{TABLE}{good}"
    shown, cited, _, _ = check(raw, sources, texts)
    assert shown == f"{TABLE}| PRO | 66% | 29 [1] |" and [c["n"] for c in cited] == [1]


def test_a_covered_item_is_checked_against_the_source_it_inherits():
    sources = {1: source(1), 2: source(2)}
    texts = {1: "de fietsroute kost 5 miljoen euro", 2: "wethouder, 9 miljoen euro"}
    good = "- De fietsroute kost 5 miljoen euro"
    raw = (
        f"{good}\n- Het zwembad kost 9 miljoen euro\n"
        "- Wethouder Jansen sprak over de route\n- Sluiting [1]"
    )
    shown, _, _, removed = check(raw, sources, texts)
    assert shown == f"{good}\n- Sluiting [1]"
    assert removed == [
        "- Wethouder Jansen sprak over de route",
        "- Het zwembad kost 9 miljoen euro",
    ]
    # the last item goes for its own number: what it covered carries the marker itself
    raw = f"{good}\n- Het zwembad kost 9 miljoen euro [1]"
    shown, cited, _, _ = check(raw, sources, texts)
    assert shown == f"{good} [1]" and [c["n"] for c in cited] == [1]


def test_a_numbered_item_without_its_sentence_goes_with_its_number():
    texts = {1: "1 vergadering over de fietsroute"}
    good = "2. De fietsroute"
    middle = f"1. Wethouder Jansen sprak over de route\n{good} [1]"
    assert check(middle, {1: source(1)}, texts)[0] == f"{good} [1]"
    last = f"{good}\n1. Wethouder Jansen sprak over de route [1]"
    assert check(last, {1: source(1)}, texts)[0] == f"{good} [1]"


def test_an_ordinal_in_a_numbered_list_is_no_figure_to_check():
    subjects = [
        "Aankoop van sportcentrum The Dome",
        "Verordening voor de adviesraad",
        "Krediet voor de nieuwe fietsroute",
        "Belastingen voor het komende jaar",
    ]
    texts = {1: json.dumps(subjects)}
    raw = "\n".join(f"{n}. {s}" for n, s in enumerate(subjects, 1)) + " [1]"
    assert check(raw, {1: source(1)}, texts)[0] == raw
    marked = f"2) {subjects[1]} [1]"
    assert check(marked, {1: source(1)}, texts)[0] == marked
    # any other figure in an item is still held to its source
    wrong = raw.replace("fietsroute", "fietsroute van 3 miljoen")
    assert check(wrong, {1: source(1)}, texts)[3] == [
        "3. Krediet voor de nieuwe fietsroute van 3 miljoen"
    ]


def test_settings_fall_back_per_setting(monkeypatch):
    monkeypatch.setenv("GOVBOT_LLM_BASE_URL", "https://a.test/v1")
    monkeypatch.setenv("GOVBOT_LLM_MODEL", "m")
    monkeypatch.setenv("GOVBOT_AGENT_LLM_MODEL", "agent-m")
    monkeypatch.setenv("GOVBOT_LLM_API_KEY", "k")
    assert llm.settings("AGENT") == {
        "base_url": "https://a.test/v1",
        "model": "agent-m",
        "api_key": "k",
        "timeout": "60",
    }
    monkeypatch.delenv("GOVBOT_LLM_API_KEY")
    with pytest.raises(llm.ModelError):
        llm.settings("AGENT")


CONFIG = {"base_url": "https://a.test/v1", "model": "m", "api_key": "k", "timeout": "5"}


def test_chat_sends_tools_and_reads_usage():
    def handler(request):
        body = json.loads(request.content)
        assert request.url == "https://a.test/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer k" and body["tools"]
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"role": "assistant", "content": "hoi"}}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 1},
            },
        )

    config = CONFIG | {"base_url": "https://a.test/v1/"}
    message, usage = asyncio.run(
        llm.chat(config, [], [{"x": 1}], transport=httpx.MockTransport(handler))
    )
    assert message["content"] == "hoi" and usage["completion_tokens"] == 1
    bad = httpx.MockTransport(lambda r: httpx.Response(503))
    with pytest.raises(llm.ModelError):
        asyncio.run(llm.chat(config, [], None, transport=bad))


@pytest.mark.parametrize(
    ("usage", "cached"),
    [
        ({"prompt_tokens": 30, "prompt_tokens_details": {"cached_tokens": 20}}, 20),
        ({"prompt_tokens": 30, "prompt_tokens_details": None}, 0),
        ({"prompt_tokens": 30, "prompt_tokens_details": {"cached_tokens": None}}, 0),
        ({"prompt_tokens": 30}, 0),
    ],
)
def test_chat_reads_cached_tokens_when_present(usage, cached):
    answer = {"choices": [{"message": {"content": "x"}}], "usage": usage}
    transport = httpx.MockTransport(lambda r: httpx.Response(200, json=answer))
    _, used = asyncio.run(llm.chat(CONFIG, [], None, transport=transport))
    assert used == {
        "prompt_tokens": 30,
        "completion_tokens": 0,
        "cached_tokens": cached,
    }


def test_the_model_gets_one_system_message_at_the_start():
    sent = []

    def handler(request):
        sent.append(json.loads(request.content)["messages"])
        return httpx.Response(
            200, json={"choices": [{"message": {"role": "assistant", "content": "x"}}]}
        )

    messages = [
        {"role": "system", "content": "a"},
        {"role": "system", "content": "b"},
        {"role": "user", "content": "q"},
        {"role": "system", "content": "nudge"},
    ]
    asyncio.run(llm.chat(CONFIG, messages, None, httpx.MockTransport(handler)))
    roles = [m["role"] for m in sent[0]]
    assert roles == ["system", "user", "user"] and sent[0][0]["content"] == "a\n\nb"
    assert sent[0][2]["content"] == "nudge"
    assert messages[3]["role"] == "system"  # the caller's list is left as it was


def test_the_error_log_holds_the_providers_reason(capsys):
    reason = "System message must be at the beginning."
    bad = httpx.MockTransport(
        lambda r: httpx.Response(400, json={"detail": reason}, request=r)
    )
    events, _ = run(lambda m, t: llm.chat(CONFIG, m, t, bad), language="en")
    out = capsys.readouterr().out
    assert events[-1]["type"] == "error" and reason in out and "Bearer" not in out


def test_the_error_leaves_out_the_question_a_reply_echoes():
    question = "Mag mijn buurman een schutting van drie meter bouwen?"
    echo = {
        "detail": [{"loc": ["body", "messages"], "msg": "bad role", "input": question}]
    }
    bad = httpx.MockTransport(lambda r: httpx.Response(422, json=echo, request=r))
    plain = httpx.MockTransport(lambda r: httpx.Response(500, text=question))
    top = {"object": "error", "message": "System message must be at the beginning."}
    flat = httpx.MockTransport(lambda r: httpx.Response(400, json=top, request=r))
    sent = [{"role": "user", "content": question}]
    errors = []
    for transport in (bad, plain, flat):
        with pytest.raises(llm.ModelError) as e:
            asyncio.run(llm.chat(CONFIG, sent, None, transport))
        errors.append(str(e.value))
    assert errors == [
        "model answered HTTP 422: ['body', 'messages']: bad role",
        "model answered HTTP 500",
        "model answered HTTP 400: System message must be at the beginning.",
    ]


def test_today_is_dutch_today():
    from datetime import UTC, date, datetime

    from govbot.agent import today

    assert today(datetime(2026, 12, 8, 23, 30, tzinfo=UTC)) == date(2026, 12, 9)
    assert today(datetime(2026, 7, 1, 21, 59, tzinfo=UTC)) == date(2026, 7, 1)
    assert today(datetime(2026, 7, 1, 22, 0, tzinfo=UTC)) == date(2026, 7, 2)


class TrackedClient(Client):
    """mcp's Client, counting the sessions that are open."""

    open = 0

    async def __aenter__(self):
        TrackedClient.open += 1
        return await super().__aenter__()

    async def __aexit__(self, *exc):
        TrackedClient.open -= 1
        return await super().__aexit__(*exc)


async def slow_search(args):
    await asyncio.sleep(30)
    return await search_laws(args)


@pytest.mark.parametrize("stop", ["aclose", "cancel"])
def test_stopping_midway_closes_the_sessions(monkeypatch, stop):
    """A visitor closes the tab during a tool call: the website stops reading the stream."""
    monkeypatch.setattr("govbot.agent.Client", TrackedClient)
    laws = ToolServer("laws", {"search_laws": ("Search", slow_search)})
    model = fake(tool_call("search_laws", {"query": "huurprijs"}), {"content": "x"})

    async def go():
        stream = answer(
            [{"role": "user", "content": "q"}],
            "nl",
            servers={"laws": laws.server},
            model=model,
        )
        assert (await anext(stream))["type"] == "step"
        if stop == "aclose":
            await stream.aclose()
        else:
            reader = asyncio.create_task(anext(stream))  # now inside the slow tool call
            await asyncio.sleep(0.2)
            reader.cancel()
            with pytest.raises(asyncio.CancelledError):
                await reader
            await stream.aclose()
        await asyncio.sleep(0)
        return [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        left = asyncio.run(go())
        gc.collect()
    assert TrackedClient.open == 0
    assert left == []
    assert not caught, [str(w.message) for w in caught]


def test_an_unexpected_error_in_the_run_ends_with_an_internal_error():
    reply = tool_call("search_laws", {"query": "persoonlijke levenssfeer"})
    del reply["tool_calls"][0]["id"]  # the run raises a KeyError
    events, _ = run(fake(reply, {"content": "x"}))
    assert [e["type"] for e in events] == ["step", "step_done", "error"]
    assert events[-1]["code"] == "internal" and events[-1]["request_id"]


def test_arguments_as_an_object_reach_the_tool():
    reply = tool_call("search_laws", {})
    reply["tool_calls"][0]["function"]["arguments"] = {
        "query": "persoonlijke levenssfeer"
    }
    events, trace = run(fake(reply, {"content": "Privacy [1]."}))
    assert trace["tool_calls"][0]["args"] == {"query": "persoonlijke levenssfeer"}
    assert [e["type"] for e in events][-2:] == ["sources", "done"]


def test_an_empty_argument_is_left_out():
    reply = tool_call("search_laws", {"query": "persoonlijke levenssfeer", "type": ""})
    events, trace = run(fake(reply, {"content": "Privacy [1]."}))
    assert not trace["tool_calls"][0]["result"].startswith("Error")
    assert [e["type"] for e in events][-2:] == ["sources", "done"]


def test_a_number_sent_as_text_reaches_the_tool_as_the_schema_types_it():
    got = []

    async def search(args):
        got.append(args)
        return await search_laws(args)

    async def get_article(args):
        got.append(args)
        raise NotFound("There is no such article.")

    laws = ToolServer(
        "laws",
        {"search_laws": ("Search", search), "get_article": ("Article", get_article)},
    )
    model = fake(
        tool_call("search_laws", {"query": "2026", "limit": "10"}, 0),
        tool_call("search_laws", {"query": "privacy", "limit": "abc"}, 1),
        tool_call("get_article", {"law_id": "BWBR0001854", "article": "310"}, 2),
        {"content": "Privacy [1]."},
    )
    _, trace = run(model, servers={"laws": laws.server})
    assert got == [
        {"query": "2026", "limit": 10},
        {"law_id": "BWBR0001854", "article": "310"},
    ]
    assert "'abc' is not of type 'integer'" in trace["tool_calls"][1]["result"]


def test_markdown_structure_passes_through_unchanged():
    answer_text = (
        "Twee moties:\n\n"
        "* **Motie A** over iets [2]\n"
        "* **Motie B** over iets anders [1]\n\n"
        "1. Eerst [1]\n"
        "2. Dan [2]\n\n"
        "| Motie | Uitslag |\n"
        "| --- | --- |\n"
        "| A | aangenomen [2] |\n"
        "| B | verworpen [1] |"
    )
    model = fake(
        tool_call("search_laws", {"query": "persoonlijke levenssfeer"}),
        {"content": answer_text},
    )
    events, _ = run(model)
    renumbered = (
        answer_text.replace("[1]", "[x]").replace("[2]", "[1]").replace("[x]", "[2]")
    )
    assert text(events) == renumbered


def test_check_leaves_out_a_number_no_cited_source_holds():
    note = {
        "url": "https://n",
        "identifier": "Document(n)",
        "title": "Beslisnota",
        "date": None,
    }
    paper = {
        "url": "https://p",
        "identifier": "Document(p)",
        "title": "Rapport",
        "date": None,
    }
    sources = {1: note, 2: paper}
    texts = {
        1: '{"title": "Beslisnota bij de brief over de wet", "date": "2024-03-12"}',
        2: '{"title": "Rapport", "text": "De kosten zijn 4,2 miljoen euro, in 2026 te betalen."}',
    }
    # a date after eight empty searches, cited with an unrelated older note
    invented = "De wet treedt in werking op 31 juli 2027 [1]."
    assert check(invented, sources, texts)[3] == [invented]
    # a figure read from the paper's file but cited with the search hit that lacks it
    assert check("Het kost 4,2 miljoen euro [1].", sources, texts)[3]
    assert (
        check("Het kost 4,2 miljoen euro [2].", sources, texts)[0]
        == "Het kost 4,2 miljoen euro [1]."
    )
    assert check(
        "Het rapport noemt 1.000 gevallen [2].", sources, {2: "1000 gevallen"}
    )[0]
    # a number the law writes as a word, or one the visitor asked about
    assert check(
        "Je moet 18 jaar zijn [1].", {1: note}, {1: "de leeftijd van achttien jaar"}
    )[0]
    assert check(
        "Zaak 2026Z99999 vond ik niet [1].", {1: note}, {1: "{}"}, "Zaak 2026Z99999?"
    )[0]


@pytest.mark.parametrize(
    "sentence, numbers",
    [
        ("In 2028 750 jaar Capelle aan den IJssel.", {2028, 750}),
        ("Er waren 17 500 bezoekers.", {17500}),
        ("Er waren 1 234 567 bezoekers.", {1234567}),
        ("Er waren 1.234.567 bezoekers.", {1234567}),
        ("Er waren 1\u202f234\u202f567 bezoekers.", {1234567}),
        ("Er waren 1\u00a0234\u00a0567 bezoekers.", {1234567}),
        ("Op 12 maart 2028 stemden 150 leden.", {12, 2028, 150}),
    ],
)
def test_figures_joins_only_thousands_groups(sentence, numbers):
    assert figures(sentence) == numbers


def test_percentages_joins_only_thousands_groups():
    assert percentages("In 2028 100% van de 17 500 leden.") == {100}
    assert percentages("Een groei van 1 200%.") == {1200}


def test_check_holds_a_percentage_to_a_percentage():
    count = {"url": "https://k", "identifier": "count_votes?x", "title": "Stemmingen"}
    texts = {
        1: '{"counted": 160, "parties": [{"party": "PVV", "took_part": 160, "for": 118, '
        '"against": 42, "for_pct": 74}], "selection": {"party": "D66"}, "agreement": [{"party": "VVD", "pct": 84}]}'
    }
    # a count given as a percentage, and a share the source does not give
    slips = [
        "De PVV stemde voor 118 moties en tegen 42 % [1].",
        "De PVV nam aan alle 160 moties deel (100 % deelname) [1].",
        "De PVV stemde in 160 procent van de gevallen voor [1].",
    ]
    for slip in slips:
        assert check(slip, {1: count}, texts)[3] == [slip], slip
    # the percentage fields, a percentage in a source text, and one the visitor named
    for kept, held in [
        ("De PVV stemde in 74\u202f% van de stemmingen voor [1].", texts),
        ("De VVD stemde in 84 procent hetzelfde als D66 [1].", texts),
        ("Het tarief is 21% [1].", {1: "een tarief van 21 procent"}),
    ]:
        assert check(kept, {1: count}, held)[0] == kept, kept
    assert check("Klopt 50%? Nee, 74 % [1].", {1: count}, texts, "Is het 50%?")[0]


async def get_document(args):
    read = bool(args.get("read_file"))
    return {
        "document_id": "d1",
        "title": "Beslisnota",
        "type": "other",
        "date": "2026-12-09",
        "dossier": None,
        "number": None,
        "submitters": [],
        "case": None,
        # a full page: its stored result is cut at 20,000 characters
        "text": "De nota adviseert in te stemmen en noemt 4,2 miljoen euro. "
        + "x" * 20_000
        if read
        else None,
        "page": 1,
        "pages": 1 if read else 0,
        "format": "pdf",
        "text_status": "ok" if read else "not_read",
        "pages_with_text": 1 if read else None,
        "pages_total": 1 if read else None,
        "size": 1000,
        "attachments": [],
        "source": 0,
        "sources": [source(5)],
    }


@pytest.mark.parametrize(
    "answer_text, shown, reads",
    [
        (
            "Er is een beslisnota [1].",
            "Er is een beslisnota [1].\n\nZal ik dit document [1] voor je lezen?",
            [False],
        ),
        (
            "Er is een beslisnota [1]. Wil je dat ik hem lees?",
            "Er is een beslisnota [1]. Wil je dat ik hem lees?",
            [False],
        ),
        # not read, then read in the same turn: no offer to read it again
        (
            "De nota adviseert in te stemmen [1].",
            "De nota adviseert in te stemmen [1].",
            [False, True],
        ),
    ],
)
def test_an_unread_file_cited_comes_with_an_offer_to_read_it(answer_text, shown, reads):
    parliament = ToolServer("parliament", {"get_document": ("Document", get_document)})

    async def go():
        events = [
            e
            async for e in answer(
                [{"role": "user", "content": "Is er een beslisnota?"}],
                "nl",
                servers={"parliament": parliament.server},
                model=fake(
                    *[
                        tool_call(
                            "get_document",
                            {"document_id": "d1"} | ({"read_file": True} if r else {}),
                            i,
                        )
                        for i, r in enumerate(reads)
                    ],
                    {"content": answer_text},
                ),
            )
        ]
        return events

    assert text(asyncio.run(go())) == shown


@pytest.mark.parametrize(
    "raw, shown",
    [
        (
            "De VVD stemde tegen [1]. Nobel zei dat het te duur is [1]. Dat verklaart de stem [1].",
            "De VVD stemde tegen [1]. Nobel zei dat het te duur is [1].",
        ),
        ("De PVV stemde tegen omdat de fractie uit het Strafhof wil [1].", ""),
        # a lead-in above a paragraph that held only such a sentence goes too
        (
            "De VVD stemde tegen [1].\n\nToelichting:\n\nDat verklaart de stem [1].",
            "De VVD stemde tegen [1].",
        ),
        (
            "Er is geen uitspraak gevonden die de reden voor de stem geeft [1].",
            "Er is geen uitspraak gevonden die de reden voor de stem geeft [1].",
        ),
    ],
)
def test_check_leaves_out_the_answers_own_link_to_a_vote(raw, shown):
    assert check(raw, {1: source(1)})[0] == shown


@pytest.mark.parametrize(
    "raw",
    [
        # roles from the why runs, for members the source names only by party
        "In het debat zei VVD‑fractievoorzitter Jurgen Nobel dat het te duur is [1].",
        "PRO‑kamervoorzitter Lisa Westerveld zei dat ze de motie niet begreep [1].",
        "VVD‑kamervrouw Ruud Verkuijlen zei dat marktwerking niet het beste is [1].",
        "Woordvoerder Nobel zei dat het te duur is [1].",
    ],
)
def test_check_leaves_out_a_role_no_cited_source_gives(raw):
    speech = '{"speaker": "Jurgen Nobel", "party": "VVD", "role": "member", "passage": "..."}'
    text, _, _, removed = check(raw, {1: source(1)}, {1: speech})
    assert text == "" and removed == [raw]
    # the same role, given by the source, stays
    held = {
        1: speech.replace(
            "member", "fractievoorzitter woordvoerder kamervoorzitter kamervrouw"
        )
    }
    assert check(raw, {1: source(1)}, held)[0] == raw


@pytest.mark.parametrize(
    "raw",
    [
        "VVD-raadslid Jansen zei dat het te duur is [1].",
        "Een VVD\u2011raadslid zei dat het te duur is [1].",
        "Statenlid De Vries zei dat het te duur is [1].",
        "Dijkgraaf Jansen zei dat het te duur is [1].",
        "Heemraad Jansen zei dat het te duur is [1].",
    ],
)
def test_check_leaves_out_a_council_role_no_cited_source_gives(raw):
    fragment = '{"fragment": "dat het te duur is"}'
    assert check(raw, {1: source(1)}, {1: fragment})[0] == ""
    held = {1: fragment + " raadslid statenlid dijkgraaf heemraad"}
    assert check(raw, {1: source(1)}, held)[0] == raw


def test_check_keeps_votes_per_raadslid():
    raw = "Deze raad publiceert geen stemmen per raadslid [1]."
    assert check(raw, {1: source(1)}, {1: "{}"})[0] == raw


def test_check_reads_a_role_as_a_whole_word():
    raw = "Hij vroeg om ministeriële maatregelen [1]."
    assert check(raw, {1: source(1)}, {1: "{}"})[0] == raw


@pytest.mark.parametrize(
    "kind, reads, final, offer",
    [
        # 2025 comes from the earlier turn only; the offer from the unread file
        ("offer", [False], "De beslisnota uit 2025 is er [1].", True),
        # the figure is in a read page over the limit of what the model gets
        ("read", [False, True], "De nota noemt 4,2 miljoen euro [1].", False),
    ],
)
def test_rescore_gives_back_what_the_visitor_saw(
    monkeypatch, kind, reads, final, offer
):
    from govbot.agent import eval as question_set

    parliament = ToolServer("parliament", {"get_document": ("Document", get_document)})
    model = fake(
        *[
            tool_call(
                "get_document",
                {"document_id": "d1"} | ({"read_file": True} if r else {}),
                i,
            )
            for i, r in enumerate(reads)
        ],
        {"content": final},
    )
    monkeypatch.setattr(
        question_set,
        "answer",
        functools.partial(
            answer,
            servers={"parliament": parliament.server},
            model=model,
        ),
    )
    q = {
        "id": "q",
        "kind": kind,
        "language": "nl",
        "before": [
            {"role": "user", "content": "Ik zoek de beslisnota uit 2025."},
            {"role": "assistant", "content": "Welke?"},
        ],
        "question": "Is er een beslisnota?",
        "expect": {"document_id": "d1"},
    }
    row = json.loads(json.dumps(asyncio.run(question_set.run_one(q))))  # as stored
    assert row["text"].startswith(final[:20])
    assert row["text"].endswith("Zal ik dit document [1] voor je lezen?") == offer
    rescored = question_set.rescore(q, row)
    assert rescored["text"] == row["text"]
    # the read file is found in its whole result, also past the limit
    assert rescored["right"] == row["right"] == (kind == "read" or offer)
    # the model got every result cut; the row keeps it whole
    sent = [m for m in model.seen[-1]["messages"] if m["role"] == "tool"]
    assert all(len(m["content"]) <= 20_000 for m in sent)
    assert max(len(c["result"]) for c in row["calls"]) > 20_000 or kind == "offer"


def count_with_hidden_votes(reply: str):
    """count_votes with one listed vote (99 for, 51 against), answered with reply."""
    vote = {
        "vote_id": "v1", "date": "2026-11-12", "case_number": "2026Z1",
        "title": "Motie over klimaatbeleid", "type": "motion", "outcome": "adopted",
        "for": 99, "against": 51, "area": None, "url": "https://k/v1", "source": 0,
    }  # fmt: skip

    async def count_votes(args):
        return {
            "view": "parties",
            "selection": {"view": "parties", "date_from": "2026-01-01", "date_to": "2026-12-09"},
            "counted": 1, "by_member": 0, "data_until": "2026-12-09",
            "parties": [], "agreement": [], "periods": [], "areas": [], "changes": [],
            "source": 0, "votes": [vote], "sources": [source(1)],
        }  # fmt: skip

    parliament = ToolServer("parliament", {"count_votes": ("Count", count_votes)})
    model = fake(tool_call("count_votes", {}), {"content": reply})

    async def go():
        trace = {}
        events = [
            e
            async for e in answer(
                [{"role": "user", "content": "How did parties vote on climate?"}],
                "en",
                servers={"parliament": parliament.server},
                model=model,
                trace=trace,
            )
        ]
        return events, trace

    events, trace = asyncio.run(go())
    return model, events, trace


def test_count_votes_keeps_its_vote_list_from_the_model():
    model, events, trace = count_with_hidden_votes("Er was 1 stemming [1].")
    seen = json.loads(model.seen[1]["messages"][-1]["content"])
    assert "votes" not in seen and seen["counted"] == 1
    # the trace keeps the whole result, for scoring and the website
    whole = json.loads(trace["tool_calls"][0]["result"])
    assert whole["votes"][0]["title"] == "Motie over klimaatbeleid"
    assert whole["votes"][0]["source"] == 1
    # the citation check holds the answer to what the model saw
    assert "Motie over klimaatbeleid" not in trace["texts"][1]
    assert text(events) == "Er was 1 stemming [1]."


def test_a_count_only_the_hidden_votes_hold_is_removed():
    _, events, _ = count_with_hidden_votes("Er stemden 99 Kamerleden voor [1].")
    assert "99" not in text(events)


def test_a_cited_vote_reaches_the_website_under_its_new_number():
    vote = json.loads((Path(__file__).parent / "files/vote-by-party.json").read_text())

    async def get_vote(args):
        return vote

    def with_votes() -> dict:
        parliament = ToolServer("parliament", {"get_vote": ("Vote", get_vote)})
        return servers() | {"parliament": parliament.server}

    # the law search numbers sources 1 and 2, so the vote record is 3 until check() renumbers it
    model = fake(
        tool_call("search_laws", {"query": "natuur"}, 0),
        tool_call("get_vote", {"vote_id": vote["vote_id"]}, 1),
        {"content": "De motie-Goudzwaard is verworpen [3]."},
    )
    events, _ = run(model, servers=with_votes())
    sources = next(e for e in events if e["type"] == "sources")
    assert [(s["n"], s["identifier"]) for s in sources["sources"]] == [
        (1, vote["sources"][0]["identifier"])
    ]
    [shown] = sources["votes"]
    assert shown["source"] == 1
    assert (shown["for"], shown["against"]) == (54, 96)
    assert {"party": "PVV", "for": 19, "against": 0, "not_participating": 0} in shown[
        "parties"
    ]


def test_a_vote_cited_through_its_motion_paper_keeps_its_groups():
    vote = json.loads((Path(__file__).parent / "files/vote-by-party.json").read_text())
    paper = vote["sources"][
        1
    ]  # search_votes gives the vote the motion paper as its source
    found = {
        k: vote[k] for k in ("vote_id", "date", "outcome", "method", "case", "debate")
    }

    async def search_votes(args):
        return {
            "results": [found | {"for": 54, "against": 96, "source": 0}],
            "total": 1,
            "next_offset": None,
            "sources": [paper],
        }

    async def get_vote(args):
        return vote

    parliament = ToolServer(
        "parliament",
        {"search_votes": ("Votes", search_votes), "get_vote": ("Vote", get_vote)},
    )
    model = fake(
        tool_call("search_votes", {"query": "natuurdoelen"}, 0),
        tool_call("get_vote", {"vote_id": vote["vote_id"]}, 1),
        {"content": "De motie-Goudzwaard is verworpen [1]."},
    )
    events, _ = run(model, servers=servers() | {"parliament": parliament.server})
    sources = next(e for e in events if e["type"] == "sources")
    assert [s["identifier"] for s in sources["sources"]] == [paper["identifier"]]
    [shown] = sources["votes"]
    assert shown["source"] == 1 and len(shown["parties"]) == len(vote["parties"])


DUTCH = (
    "Artikel 11 gaat over het recht op de onaantastbaarheid van het lichaam [2]. "
    "Artikel 10 gaat over de eerbiediging van de persoonlijke levenssfeer [1]."
)
ENGLISH = (
    "Article 11 is about the right to the inviolability of the body [2]. "
    "Article 10 is about the respect for privacy [1]."
)


def test_a_dutch_answer_on_an_english_page_is_given_again_in_english():
    model = fake(
        tool_call("search_laws", {"query": "persoonlijke levenssfeer"}),
        {"content": DUTCH},
        {"content": ENGLISH},
    )
    events, trace = run(model, language="en")
    # the same markers, renumbered by first citation as before
    assert text(events) == (
        "Article 11 is about the right to the inviolability of the body [1]. "
        "Article 10 is about the respect for privacy [2]."
    )
    assert [s["url"] for s in events[-2]["sources"]] == [
        "https://wetten.overheid.nl/2",
        "https://wetten.overheid.nl/1",
    ]
    # one rewrite request, without tools, with the first answer as it came
    request = model.seen[2]
    assert request["tools"] is None and request["messages"][-1]["content"] == DUTCH
    assert "English" in request["messages"][0]["content"]
    assert trace["retold"] and trace["raw"] == ENGLISH


def test_an_answer_still_in_the_other_language_stays_with_a_note():
    model = fake(
        tool_call("search_laws", {"query": "persoonlijke levenssfeer"}),
        {"content": DUTCH},
        {"content": DUTCH},
    )
    events, _ = run(model, language="en")
    first = (
        "Artikel 11 gaat over het recht op de onaantastbaarheid van het lichaam [1]. "
        "Artikel 10 gaat over de eerbiediging van de persoonlijke levenssfeer [2]."
    )
    assert text(events) == f"{first}\n\n{MESSAGES['foreign']['en']}"
    assert len(model.seen) == 3  # asked once, not again


def test_an_answer_in_the_page_language_is_not_asked_again():
    model = fake(
        tool_call("search_laws", {"query": "persoonlijke levenssfeer"}),
        {"content": DUTCH},
    )
    _, trace = run(model, language="nl")
    assert len(model.seen) == 2 and "retold" not in trace


def count_answer(reply: str, result: dict):
    """count_votes returning result, answered with reply, as the website receives it."""

    async def count_votes(args):
        return result

    parliament = ToolServer("parliament", {"count_votes": ("Count", count_votes)})
    model = fake(tool_call("count_votes", {"query": "klimaat"}), {"content": reply})
    events, _ = run(model, servers={"parliament": parliament.server})
    return next(e for e in events if e["type"] == "sources")


def recorded_count() -> dict:
    return copy.deepcopy(fake_agent.COUNTS["parties"])


def test_a_cited_count_reaches_the_website_with_its_votes():
    result = recorded_count()
    sources = count_answer(
        "PRO stemde het vaakst voor: 63% van 40 stemmingen [1].", result
    )
    [count] = sources["counts"]
    assert count["source"] == 1 and count["view"] == "parties"
    assert count["rows"] == result["parties"] and count["counted"] == 40
    assert count["changes"] == [
        {"date": "2026-06-10", "party": "PRO", "previous": ["GroenLinks-PvdA"]}
    ]
    # the vote list the model never saw goes to the chart
    assert [v["vote_id"] for v in count["votes"]] == [
        v["vote_id"] for v in result["votes"]
    ]


def test_no_chart_for_an_uncited_count_or_a_count_of_nothing():
    result = recorded_count()
    assert count_answer("Er is gestemd over klimaat.", result)["counts"] == []
    empty = result | {"counted": 0, "parties": [], "votes": []}
    assert count_answer("Er waren 0 stemmingen [1].", empty)["counts"] == []


def test_a_count_of_one_vote_draws_that_votes_chart():
    vote = json.loads((Path(__file__).parent / "files/vote-by-party.json").read_text())
    result = recorded_count()
    result |= {"counted": 1, "votes": result["votes"][:1]}
    result["votes"][0]["vote_id"] = vote["vote_id"]
    asked = []

    async def count_votes(args):
        return result

    async def get_vote(args):
        asked.append(args["vote_id"])
        return vote

    parliament = ToolServer(
        "parliament",
        {"count_votes": ("Count", count_votes), "get_vote": ("Vote", get_vote)},
    )
    model = fake(
        tool_call("count_votes", {"query": "open data"}),
        {"content": "Er was één stemming over open data [1]."},
    )
    events, _ = run(model, servers={"parliament": parliament.server})
    sources = next(e for e in events if e["type"] == "sources")
    # no share chart, where each party sits at 0% or 100%
    assert sources["counts"] == []
    # the vote's own chart, its groups fetched outside the model's view
    [chart] = sources["votes"]
    assert asked == [vote["vote_id"]]
    assert chart["source"] == 1 and chart["for"] == 54 and chart["against"] == 96
    assert len(chart["parties"]) == len(vote["parties"])


@pytest.mark.parametrize("view", ["parties", "agreement"])
def test_one_partys_count_and_vote_draw_no_vote_chart(view):
    """A question about one party's voting gets no vote chart: it shows all parties. An
    agreement count compares all parties with that party, so its vote keeps the chart."""
    vote = json.loads((Path(__file__).parent / "files/vote-by-party.json").read_text())
    result = recorded_count()
    result |= {"counted": 1, "votes": result["votes"][:1]}
    result["selection"] |= {"party": "SP", "view": view}
    result["votes"][0]["vote_id"] = vote["vote_id"]

    async def count_votes(args):
        return result

    async def get_vote(args):
        return vote

    parliament = ToolServer(
        "parliament",
        {"count_votes": ("Count", count_votes), "get_vote": ("Vote", get_vote)},
    )
    model = fake(
        tool_call(
            "count_votes", {"query": "open data", "party": "SP", "view": view}, 0
        ),
        tool_call("get_vote", {"vote_id": vote["vote_id"]}, 1),
        {"content": "De SP stemde voor [1][2]."},
    )
    events, _ = run(model, servers={"parliament": parliament.server})
    sources = next(e for e in events if e["type"] == "sources")
    assert sources["sources"]
    assert len(sources["votes"]) == (view == "agreement")


def test_tools_of_an_added_pack_stay_apart(tmp_path, monkeypatch):
    """Two packs with the same tool names: the added one's reach the model prefixed, each call
    goes to its own server under the plain name, and its text comes in the page language."""
    seen = {}

    def server(tag: str, first: int) -> ToolServer:
        async def search(args):
            seen.setdefault(tag, []).append(("search_laws", args))
            return await search_laws(args) | {
                "sources": [source(first), source(first + 1)]
            }

        async def law(args):
            seen.setdefault(tag, []).append(("get_law", args))
            raise NotFound(f"There is no law {args['law_id']}.")

        return ToolServer(
            "laws", {"search_laws": ("Search", search), "get_law": ("Law", law)}
        )

    (tmp_path / "agent.md").write_text("Base prompt.")
    (tmp_path / "agent-nl.md").write_text("Added pack prompt.")
    monkeypatch.setenv("GOVBOT_PROMPTS", str(tmp_path))
    model = fake(
        tool_call("nl_search_laws", {"query": "privacy"}, 0),
        tool_call("nl_get_law", {"law_id": "X"}, 1),
        tool_call("search_laws", {"query": "privacy"}, 2),
        {"content": "De Grondwet regelt de persoonlijke levenssfeer [1]."},
    )
    _, trace = run(
        model,
        language="en",
        servers={"laws": server("own", 1).server, "nl-laws": server("added", 5).server},
    )
    tools = {t["function"]["name"]: t["function"] for t in model.seen[0]["tools"]}
    assert set(tools) == {"search_laws", "get_law", "nl_search_laws", "nl_get_law"}
    assert tools["nl_search_laws"]["description"] == "Nederland: Search"
    assert tools["search_laws"]["description"] == "Search"
    assert [m["content"] for m in model.seen[0]["messages"][:1]] == [
        "Base prompt.\n\nAdded pack prompt."
    ]
    assert seen["added"] == [
        ("search_laws", {"query": "privacy"}),
        ("get_law", {"law_id": "X", "language": "en"}),
    ]
    assert seen["own"] == [("search_laws", {"query": "privacy"})]
    assert [c["tool"] for c in trace["tool_calls"]] == [
        "nl_search_laws",
        "nl_get_law",
        "search_laws",
    ]
    # the two servers' sources keep their own numbers
    assert {s["identifier"] for s in trace["sources"].values()} == {
        "id-1",
        "id-2",
        "id-5",
        "id-6",
    }


def test_default_servers_add_the_unions_of_the_country(tmp_path, monkeypatch):
    from govbot.agent import default_servers
    from govbot.core import config

    nl = (Path(config.countries_dir()) / "nl" / "country.yaml").read_text()
    for code, extra in (("nl", "member_of: [eu]\n"), ("eu", "")):
        (tmp_path / code).mkdir()
        text = nl.replace("code: nl", f"code: {code}", 1) + extra
        (tmp_path / code / "country.yaml").write_text(text)
    monkeypatch.setenv("GOVBOT_COUNTRIES", str(tmp_path))
    monkeypatch.setenv("GOVBOT_EU_PARLIAMENT_URL", "http://ep/mcp")
    assert default_servers() == {
        "laws": "http://localhost:8001/mcp",
        "parliament": "http://localhost:8002/mcp",
        "eu-laws": "http://localhost:8003/mcp",
        "eu-parliament": "http://ep/mcp",
    }
    assert set(default_servers(unions=False)) == {"laws", "parliament"}
    monkeypatch.setenv("GOVBOT_COUNCIL_URL", "http://council/mcp")
    assert list(default_servers()) == [
        "laws",
        "parliament",
        "eu-laws",
        "eu-parliament",
        "council",
    ]
    assert set(default_servers(unions=False)) == {"laws", "parliament"}

    (tmp_path / "eu" / "country.yaml").unlink()
    with pytest.raises(config.ConfigError, match="member_of 'eu'"):
        config.load("nl")


def test_an_unreachable_added_pack_is_skipped(tmp_path, monkeypatch):
    """The country's own servers answer when an added pack's server is down; its tools and
    its prompt text are left out."""
    (tmp_path / "agent.md").write_text("Base prompt.")
    (tmp_path / "agent-nl.md").write_text("Added pack prompt.")
    monkeypatch.setenv("GOVBOT_PROMPTS", str(tmp_path))
    model = fake({"content": "x"})
    events, _ = run(
        model, servers={"laws": servers()["laws"], "nl-laws": "http://127.0.0.1:9/mcp"}
    )
    assert "error" not in [e["type"] for e in events]
    assert {t["function"]["name"] for t in model.seen[0]["tools"]} == {
        "search_laws",
        "get_law",
    }
    assert model.seen[0]["messages"][0]["content"] == "Base prompt."


def test_the_council_prompt_comes_with_the_council_server():
    from govbot.agent import prompt, prompt_parts

    assert prompt_parts(["laws", "parliament", "eu-laws", "council"]) == [
        "council",
        "eu",
    ]
    assert "council_coverage" in prompt(["council"])
    assert "council_coverage" not in prompt(prompt_parts(["laws", "parliament"]))


def test_an_unreachable_council_server_is_skipped(tmp_path, monkeypatch):
    """Its tools and its prompt text are left out."""
    (tmp_path / "agent.md").write_text("Base prompt.")
    (tmp_path / "agent-council.md").write_text("Council prompt.")
    monkeypatch.setenv("GOVBOT_PROMPTS", str(tmp_path))
    model = fake({"content": "x"})
    events, _ = run(
        model,
        servers={"laws": servers()["laws"], "council": "http://127.0.0.1:9/mcp"},
    )
    assert "error" not in [e["type"] for e in events]
    assert {t["function"]["name"] for t in model.seen[0]["tools"]} == {
        "search_laws",
        "get_law",
    }
    assert model.seen[0]["messages"][0]["content"] == "Base prompt."


def test_an_unreachable_own_server_fails_with_an_added_pack_up():
    events, _ = run(
        fake({"content": "x"}),
        servers={"laws": "http://127.0.0.1:9/mcp", "nl-laws": servers()["laws"]},
    )
    assert [e["type"] for e in events] == ["error"]
    assert events[0]["code"] == "tools_unavailable"


def search_only(
    vote: dict, totals: dict, delay: float = 0, query: dict | None = None
) -> dict:
    """The sources event of an answer that cites a vote the model found with search_votes
    only; the agent fetches the vote with get_vote itself."""
    found = {
        k: vote[k] for k in ("vote_id", "date", "outcome", "method", "case", "debate")
    }
    asked = []

    async def search_votes(args):
        return {
            "results": [found | totals | {"source": 0}],
            "total": 1,
            "next_offset": None,
            "sources": [vote["sources"][-1]],
        }

    async def get_vote(args):
        asked.append(args["vote_id"])
        await asyncio.sleep(delay)
        return vote

    parliament = ToolServer(
        "parliament",
        {"search_votes": ("Votes", search_votes), "get_vote": ("Vote", get_vote)},
    )
    model = fake(
        tool_call("search_votes", query or {"query": "motie"}, 0),
        {"content": "De motie is aangenomen [1]."},
    )
    events, trace = run(model, servers=servers() | {"parliament": parliament.server})
    assert asked == ([] if query and query.get("party") else [vote["vote_id"]])
    assert len(model.seen) == 2  # the model never sees the agent's own call
    assert [c["tool"] for c in trace["tool_calls"]] == ["search_votes"]
    return next(e for e in events if e["type"] == "sources")


def test_a_vote_found_by_search_only_gets_its_groups():
    vote = json.loads((Path(__file__).parent / "files/vote-by-party.json").read_text())
    [shown] = search_only(vote, {"for": 54, "against": 96})["votes"]
    assert shown["seats"] and (shown["for"], shown["against"]) == (54, 96)
    assert len(shown["parties"]) == len(vote["parties"])


def test_a_senate_vote_found_by_search_only_gets_groups_without_seats():
    path = Path(__file__).parent / "files/vote-senate-no-seats.json"
    vote = json.loads(path.read_text())
    [shown] = search_only(vote, {"for": None, "against": None})["votes"]
    assert not shown["seats"] and shown["for"] is None
    assert {"party": "PRO", "position": "for"} in shown["parties"]


def test_a_slow_get_vote_leaves_the_vote_its_totals(monkeypatch, capsys):
    monkeypatch.setattr(govbot.agent, "VOTE_FETCH_SECONDS", 0.1)
    vote = json.loads((Path(__file__).parent / "files/vote-by-party.json").read_text())
    sources = search_only(vote, {"for": 54, "against": 96}, delay=1)
    [shown] = sources["votes"]
    assert (shown["for"], shown["against"], shown["parties"]) == (54, 96, [])
    assert "agent_vote_fetch_timeout" in capsys.readouterr().out


def test_a_question_about_one_partys_vote_gets_no_chart():
    vote = json.loads((Path(__file__).parent / "files/vote-by-party.json").read_text())
    query = {"query": "natuurdoelen", "party": "PVV"}
    sources = search_only(vote, {"for": 54, "against": 96}, query=query)
    assert sources["sources"] and sources["votes"] == []


def test_a_party_search_also_drops_a_vote_the_model_fetched():
    vote = json.loads((Path(__file__).parent / "files/vote-by-party.json").read_text())

    async def search_votes(args):
        return {"results": [], "total": 0, "next_offset": None, "sources": []}

    async def get_vote(args):
        return vote

    parliament = ToolServer(
        "parliament",
        {"search_votes": ("Votes", search_votes), "get_vote": ("Vote", get_vote)},
    )
    model = fake(
        tool_call("search_votes", {"query": "natuurdoelen", "party": "PVV"}, 0),
        tool_call("get_vote", {"vote_id": vote["vote_id"]}, 1),
        {"content": "De PVV stemde voor [1]."},
    )
    events, _ = run(model, servers=servers() | {"parliament": parliament.server})
    sources = next(e for e in events if e["type"] == "sources")
    assert sources["sources"] and sources["votes"] == []


def test_the_chart_fetch_leaves_the_checked_trace_as_the_model_saw_it():
    vote = json.loads((Path(__file__).parent / "files/vote-by-party.json").read_text())
    found = {
        k: vote[k] for k in ("vote_id", "date", "outcome", "method", "case", "debate")
    }

    async def search_votes(args):
        return {
            "results": [found | {"for": 54, "against": 96, "source": 0}],
            "total": 1,
            "next_offset": None,
            "sources": [vote["sources"][-1]],
        }

    async def get_vote(args):
        return vote

    # only get_vote's groups hold the 19 PVV votes: the check drops that claim
    said = "De motie is verworpen [1].\n\nDe PVV stemde met 19 zetels voor [1]."

    def answered(tools: dict) -> tuple[list[dict], dict]:
        parliament = ToolServer("parliament", tools)
        model = fake(
            tool_call("search_votes", {"query": "motie"}, 0), {"content": said}
        )
        return run(model, servers=servers() | {"parliament": parliament.server})

    search = {"search_votes": ("Votes", search_votes)}
    events, trace = answered(search | {"get_vote": ("Vote", get_vote)})
    _, plain = answered(search)
    assert next(e for e in events if e["type"] == "sources")["votes"][0]["parties"]
    for key in ("texts", "unread", "sources"):
        assert json.dumps(trace[key], default=sorted) == json.dumps(
            plain[key], default=sorted
        )
    live = text(events)
    assert "19" not in live
    rescored, *_ = finish(
        trace["raw"], trace["sources"], trace["texts"], trace["unread"], "", "nl"
    )
    assert rescored == live


def test_the_offer_to_read_a_file_does_not_hide_an_answer_in_the_other_language():
    parliament = ToolServer("parliament", {"get_document": ("Document", get_document)})
    model = fake(
        tool_call("get_document", {"document_id": "d1"}),
        {"content": "De nota adviseert in te stemmen met het voorstel [1]."},
        {"content": "The memo advises to agree with the proposal [1]."},
    )
    events, _ = run(model, language="en", servers={"parliament": parliament.server})
    offer = MESSAGES["offer"]["en"].format(n=1)
    assert (
        text(events) == f"The memo advises to agree with the proposal [1].\n\n{offer}"
    )


def test_nudge_asks_for_the_senate_after_a_bill_search_in_the_house_only():
    from govbot.agent import SENATE_BILLS, nudge

    adopted = {"type": "bill", "outcome": "adopted", "query": "zorg"}
    nothing = json.dumps({"results": []})
    house = {"tool": "search_decisions", "args": adopted, "result": nothing}
    senate = {**house, "args": {**house["args"], "chamber": "eerste-kamer"}}
    assert nudge("Welke zorgwetten zijn aangenomen?", [house], set()) == SENATE_BILLS
    assert nudge("Welke zorgwetten zijn aangenomen?", [house], {SENATE_BILLS}) is None
    assert nudge("Welke zorgwetten zijn aangenomen?", [house, senate], set()) is None
    papers = {"tool": "search_documents", "args": {"type": "bill", "query": "zorg"}}
    assert nudge("Welke zorgwetten zijn aangenomen?", [papers], set()) is None
    votes = {"tool": "search_votes", "args": {"type": "bill", "query": "zorg"}}
    assert nudge("Hoe stemde de Kamer over zorgwetten?", [votes], set()) is None
    eu = {**house, "tool": "eu_search_decisions"}
    assert nudge("Welke zorgwetten zijn aangenomen?", [eu], set()) is None


def test_nudge_tells_the_date_of_a_senate_letter_from_the_day_the_bill_was_sent():
    from govbot.agent import SENATE_LETTER, nudge

    def read(title, text):
        result = json.dumps({"title": title, "text": text})
        return {"tool": "get_document", "args": {}, "result": result}

    asked = "Heeft de Eerste Kamer de wet aangenomen?"
    title = "Besluit Eerste Kamer inzake wijziging van de Wet milieubeheer"
    letter = read(title, "op 14 oktober 2026 aan haar toegezonden, heeft aangenomen.")
    assert nudge(asked, [letter], set()) == SENATE_LETTER
    assert nudge(asked, [letter], {SENATE_LETTER}) is None
    assert nudge(asked, [read(title, None)], set()) is None  # the file was not read
    assert nudge(asked, [read("Brief over groen gas", "tekst")], set()) is None
    assert nudge(asked, [{**letter, "result": "Error in ..."}], set()) is None


def test_nudge_reads_the_senate_letter_when_no_vote_was_found():
    from govbot.agent import FIND_LETTER, READ_LETTER, SENATE_LETTER, nudge

    def call(tool, results, **args):
        return {"tool": tool, "args": args, "result": json.dumps({"results": results})}

    asked = "Heeft de Eerste Kamer al gestemd over de Wet groen gas?"
    bill = "Wijziging van de Wet milieubeheer (Wet groen gas)"
    title = (
        "Besluit Eerste Kamer inzake wijziging van de Wet milieubeheer (Wet groen gas) "
    )
    letter = {"document_id": "d1", "title": title}
    senate = {"chamber": "eerste-kamer", "query": "groen gas"}
    empty = call("search_decisions", [], **senate, type="bill")
    voted = call("search_votes", [{"case": {"title": bill}}], **senate)
    found = call("search_documents", [letter], query="groen gas")

    # a letter in the results that was not read
    assert nudge(asked, [empty, found], set()) == READ_LETTER
    assert nudge(asked, [found], set()) == READ_LETTER
    assert nudge(asked, [empty, found], {READ_LETTER}) is None
    other = call("search_votes", [{"case": {"title": "Wet warmte"}}], **senate)
    assert nudge(asked, [other, found], set()) == READ_LETTER
    # read, a file that could not be read included; the date nudge follows its text
    read = {"tool": "get_document", "args": {"document_id": "d1", "read_file": True}}
    scan = {**read, "result": json.dumps({"title": title, "text": None})}
    assert nudge(asked, [empty, found, scan], set()) is None
    text = {**read, "result": json.dumps({"title": title, "text": "aangenomen"})}
    assert nudge(asked, [empty, found, text], set()) == SENATE_LETTER

    # an empty vote search, and no search for the letter where it can be found
    assert nudge(asked, [empty], set()) == FIND_LETTER
    assert nudge(asked, [empty], {FIND_LETTER}) is None
    query = "besluit Eerste Kamer groen gas"
    wrong = call("search_documents", [], query=query, chamber="eerste-kamer")
    plain = call("search_documents", [], query="groen gas wetsvoorstel")
    assert nudge(asked, [empty, wrong, plain], set()) == FIND_LETTER
    assert (
        nudge(asked, [empty, call("search_documents", [], query=query)], set()) is None
    )

    # the server sends a dossier number without a chamber to the Senate too
    dossier = {"case_number": "36947"}
    assert nudge(asked, [call("search_votes", [], **dossier)], set()) == FIND_LETTER
    house = call("search_votes", [], **dossier, chamber="tweede-kamer")
    assert nudge(asked, [house], set()) is None
    by_dossier = call("search_votes", [{"case": {"title": bill}}], **dossier)
    assert nudge(asked, [by_dossier, found], set()) is None

    # a vote was found: neither
    assert nudge(asked, [voted, found], set()) is None
    assert nudge(asked, [empty, voted], set()) is None
    # nor for a question on something else, a motion, a failed search or letters in general
    assert nudge("Wat is groen gas?", [found], set()) is None
    assert nudge("Is de motie in de Eerste Kamer aangenomen?", [empty], set()) is None
    assert nudge(asked, [{**empty, "result": "Error in ..."}], set()) is None
    general = call("search_documents", [letter], query="besluit Eerste Kamer")
    assert nudge(asked, [general], set()) is None
    # with the bill's dossier, the search is on that bill
    query = "besluit Eerste Kamer"
    narrow = call("search_documents", [letter], query=query, dossier="36947")
    assert nudge(asked, [narrow], set()) == READ_LETTER
    # one letter read, with or without read_file: the letters on other bills stay closed
    more = {"document_id": "d2", "title": "Besluit Eerste Kamer inzake warmte"}
    both = call("search_documents", [letter, more], query="besluit milieubeheer")
    kept = {**text, "args": {"document_id": "d1"}}
    assert nudge(asked, [both, text], {SENATE_LETTER}) is None
    assert nudge(asked, [both, kept], {SENATE_LETTER}) is None


def test_nudge_asks_for_every_government_that_announced_something():
    from govbot.agent import PUBLISHERS, nudge

    def search(*kinds, **args):
        result = json.dumps({"results": [{"kind": kind} for kind in kinds]})
        return {
            "tool": "search_council_announcements",
            "args": {"body": "Houten", **args},
            "result": result,
        }

    asked = "Is er een vergunning aangevraagd voor Beverakker 19 in Houten?"
    both = search("municipality", "province", query="Beverakker")
    assert nudge(asked, [both], set()) == PUBLISHERS
    assert nudge(asked, [both], {PUBLISHERS}) is None
    one = search("municipality", "municipality", query="Beverakker")
    assert nudge(asked, [one], set()) is None
    # no words: only the newest of the whole municipality
    assert nudge(asked, [search("municipality", "province")], set()) is None
    failed = {**both, "result": "Error in search_council_announcements: ..."}
    assert nudge(asked, [failed], set()) is None


def test_nudge_names_the_decisions_to_open_when_the_visitor_asks_what_was_granted():
    from govbot.agent import nudge

    def search(*titles, kind="omgevingsvergunning"):
        results = [
            {
                "document_id": f"gmb-{n}",
                "title": t,
                "type": kind,
                "date": f"2026-01-{n:02}",
            }
            for n, t in enumerate(titles, 1)
        ]
        return {
            "tool": "search_council_announcements",
            "args": {},
            "result": json.dumps({"results": results, "total": len(results)}),
        }

    asked = "Welke omgevingsvergunningen zijn er verleend voor de A28 in Harderwijk?"
    found = search(
        "Besluit aanvraag omgevingsvergunning, A28",
        "Ingekomen aanvraag omgevingsvergunning, Harderweide",
        "Aanvraag omgevingsvergunning kappen",
        "Verlening omgevingsvergunning kappen",
        "Omgevingsvergunning Boekhorstlaan",
        "Ontwerpomgevingsvergunning Boekhorstlaan",
    )
    told = nudge(asked, [found], set())
    assert "each of these: gmb-5, gmb-4, gmb-1." in told
    assert "could not open that you did not check it" in told
    assert "hold 3 decisions" in told and "there are 6 announcements" in told
    assert "1 ontwerpbesluiten (drafts), 2 aanvragen (applications)" in told
    assert nudge("Which permits were granted for the A28?", [found], set()) == told

    def read(*ids):
        return [
            {"tool": "get_council_document", "args": {"document_id": i}} for i in ids
        ]

    # once more for a decision left unopened, then the answer stands
    again = nudge(asked, [found, *read("gmb-5", "gmb-4")], {told})
    assert "each of these: gmb-1." in again
    assert nudge(asked, [found, *read("gmb-5", "gmb-4")], {told, again}) is None
    assert nudge(asked, [found, *read("gmb-5", "gmb-4", "gmb-1")], {told}) is None
    # no decision, another kind of announcement or question, a failed search
    assert nudge(asked, [search("Aanvraag omgevingsvergunning")], set()) is None
    assert (
        nudge(asked, [search("Verkeersbesluit", kind="verkeersbesluit")], set()) is None
    )
    assert nudge("Is er een vergunning aangevraagd?", [found], set()) is None
    assert nudge(asked, [{**found, "result": "Error in ..."}], set()) is None


@pytest.mark.parametrize(
    ("title", "step"),
    [
        ("Dorpsstraat 1, verleende omgevingsvergunning verlengen dakkapel", None),
        (
            "Toestemming voor klaslokalen met een instandhoudingstermijn van 10 jaar",
            None,
        ),
        ("Besluit op aanvraag omgevingsvergunning, Wielevenweg", None),
        ("Verleende omgevingsvergunning, verlengen termijn tijdelijke woonunit", None),
        ("Verleende omgevingsvergunning en melding brandveilig gebruik", None),
        ("Verlenging beslissingstermijn omgevingsvergunning", "verlengingen"),
        ("Verlengen behandeltermijn omgevingsvergunning", "verlengingen"),
        ("Melding Activiteitenbesluit, Dorpsweg 36", "meldingen"),
        ("Besluit intrekken en verlenen vergunning, Europaweg 263", None),
        ("Besluit verlenen omgevingsvergunning en intrekken oude vergunning", None),
        ("Verleende omgevingsvergunning schuur en intrekken oude vergunning", None),
        ("Verlening omgevingsvergunning en intrekking oude vergunning", None),
        ("Intrekken verleende omgevingsvergunning", "ingetrokken"),
        ("Aanvraag omgevingsvergunning afgewezen, Dorpsstraat 1", None),
        ("Ingetrokken aanvraag, wijzigen verleende omgevingsvergunning", "ingetrokken"),
        ("Verlenging beslistermijn omgevingsvergunning, dakraam", "verlengingen"),
        ("Verlenging termijn omgevingsvergunning: Vredeoord", "verlengingen"),
        ("Aangevraagde omgevingsvergunning, Breitnerstraat 109B", "aanvragen"),
        ("Omgevingsvergunning aangevraagd: plaatsen van bouwhekken", "aanvragen"),
        ("Aanvraag vergunning voor een woning aan Verlengde Vaart ZZ 23", "aanvragen"),
        ("Kennisgeving melding sloopwerkzaamheden, Meerpaal 151", "meldingen"),
    ],
)
def test_a_permit_title_is_a_decision_or_another_step(title, step):
    from govbot.agent import nudge

    results = [
        {
            "document_id": i,
            "title": t,
            "type": "omgevingsvergunning",
            "date": "2026-01-01",
        }
        for i, t in (("gmb-1", title), ("gmb-2", "Verleende omgevingsvergunning"))
    ]
    found = {
        "tool": "search_council_announcements",
        "args": {},
        "result": json.dumps({"results": results, "total": 2}),
    }
    told = nudge("Welke vergunningen zijn afgegeven?", [found], set())
    assert ("hold 2 decisions" in told) == (step is None)
    assert step is None or f"1 {step}" in told


def test_nudge_for_granted_permits_is_not_followed_by_the_one_for_publishers():
    from govbot.agent import nudge

    results = [
        {
            "document_id": f"gmb-{kind}",
            "title": "Besluit aanvraag omgevingsvergunning",
            "type": "omgevingsvergunning",
            "date": "2026-01-01",
            "kind": kind,
        }
        for kind in ("municipality", "national")
    ]
    calls = [
        {
            "tool": "search_council_announcements",
            "args": {"query": "A28"},
            "result": json.dumps({"results": results, "total": 2}),
        },
        *(
            {"tool": "get_council_document", "args": {"document_id": r["document_id"]}}
            for r in results
        ),
    ]
    asked = "Welke vergunningen zijn verleend voor de A28?"
    assert nudge(asked, calls, {nudge(asked, calls[:1], set())}) is None


def test_nudge_asks_once_for_a_skipped_step():
    from govbot.agent import EU_ACT, SPEECHES, nudge

    votes = [{"tool": "get_vote"}]
    assert nudge("Waarom stemde de VVD tegen?", votes, set()) == SPEECHES
    assert nudge("Waarom stemde de VVD tegen?", votes, {SPEECHES}) is None
    for asked in (
        "What did the SP say about rent?",
        "Wat heeft de SP gezegd over leegstand?",
        "Wat vindt de PVV van de motie?",
        "What has D66 said about housing?",
    ):
        assert nudge(asked, votes, set()) == SPEECHES, asked
    # speeches searched, a law question, or a vote question: nothing to add
    said = votes + [{"tool": "search_speeches"}]
    assert nudge("Waarom stemde de VVD tegen?", said, set()) is None
    assert (
        nudge("Waarom is diefstal strafbaar?", [{"tool": "search_laws"}], set()) is None
    )
    assert nudge("Is de motie aangenomen?", votes, set()) is None
    found = {"results": [{"act": {"law_id": "32019L1937"}, "law_id": "BWBR1"}]}
    eu = [
        {"tool": "search_laws", "result": "{}"},
        {"tool": "eu_search_transpositions", "result": json.dumps(found)},
    ]
    assert nudge("Welke richtlijn?", eu, set()) == EU_ACT
    assert nudge("Welke richtlijn?", eu + [{"tool": "eu_get_law"}], set()) is None
    # no act found, or the search failed: nothing to fetch
    for result in (
        json.dumps({"results": []}),
        "Error in eu_search_transpositions: ...",
    ):
        none = [{"tool": "eu_search_transpositions", "result": result}]
        assert nudge("Welke richtlijn?", none, set()) is None


def test_a_nudge_gets_one_more_turn(monkeypatch):
    monkeypatch.setattr(
        govbot.agent, "nudge", lambda q, calls, given: None if given else "Zoek verder."
    )
    model = fake(
        {"content": "Eerste antwoord."},
        tool_call("search_laws", {"query": "privacy"}),
        {"content": "Artikel 10 gaat over privacy [1]."},
    )
    events, _ = run(model)
    assert text(events) == "Artikel 10 gaat over privacy [1]."
    assert model.seen[1]["messages"][-1] == {
        "role": "system",
        "content": "Zoek verder.",
    }


def test_an_eu_vote_found_by_search_gets_its_groups_from_the_eu_server():
    """A vote of an added pack is fetched with that pack's get_vote, and its chart counts
    the abstentions the European Parliament records."""
    asked = []
    case = {
        "case_id": "c",
        "number": None,
        "title": "Kritieke geneesmiddelen",
        "type": "report",
    }
    found = {
        "vote_id": "MTG-PL-2026-11-25-DEC-200563", "date": "2026-11-25",
        "outcome": "adopted", "method": "by_member", "case": case, "debate": None,
    }  # fmt: skip
    source = {
        "title": "Stemming", "publisher": "European Parliament",
        "url": "https://www.europarl.europa.eu/doceo/document/PV-10-2026-11-25-RCV_NL.html",
        "identifier": found["vote_id"], "date": "2026-11-25",
        "retrieved_at": "2026-12-10T00:00:00Z", "licence": "© European Union",
    }  # fmt: skip
    members = [
        {"name": "A", "party": "Renew", "national_party": "D66", "position": "for"},
        {"name": "B", "party": "Renew", "national_party": "VVD", "position": "abstain"},
        {"name": "C", "party": "PfE", "national_party": "PVV", "position": "against"},
    ]

    async def search_votes(args):
        return {
            "results": [found | {"for": 1, "against": 1, "abstain": 1, "source": 0}],
            "total": 1, "next_offset": None, "sources": [source],
        }  # fmt: skip

    async def get_vote(args):
        asked.append(args["vote_id"])
        return found | {
            "outcome_text": "aangenomen", "members": members, "parties": [],
            "totals": {"for": 1, "against": 1, "abstain": 1, "not_participating": 0},
            "source": 0, "sources": [source],
        }  # fmt: skip

    eu = ToolServer(
        "parliament",
        {"search_votes": ("Votes", search_votes), "get_vote": ("Vote", get_vote)},
    )
    model = fake(
        tool_call("eu_search_votes", {"query": "geneesmiddelen"}, 0),
        {"content": "Het voorstel is aangenomen [1]."},
    )
    events, _ = run(model, servers=servers() | {"eu-parliament": eu.server})
    [shown] = next(e for e in events if e["type"] == "sources")["votes"]
    assert asked == [found["vote_id"]]
    assert (shown["for"], shown["against"], shown["abstain"]) == (1, 1, 1)
    assert {"party": "Renew", "for": 1, "against": 0, "abstain": 1,
            "not_participating": 0} in shown["parties"]  # fmt: skip
    assert "_get" not in shown

    model = fake(
        tool_call("eu_search_votes", {"query": "geneesmiddelen", "party": "PVV"}, 0),
        {"content": "De PVV stemde tegen [1]."},
    )
    events, _ = run(model, servers=servers() | {"eu-parliament": eu.server})
    assert next(e for e in events if e["type"] == "sources")["votes"] == []


def test_vote_tool_knows_the_prefixed_names():
    assert govbot.agent.vote_tool("get_vote") == "get_vote"
    assert govbot.agent.vote_tool("eu_get_vote") == "get_vote"
    assert govbot.agent.vote_tool("eu_search_votes") == "search_votes"
    assert govbot.agent.vote_tool("search_decisions") is None
    assert govbot.agent.vote_tool("a_b_get_vote") is None


@pytest.mark.parametrize(
    "status, read, offered",
    [
        ("not_read", None, True),
        ("reading_off", None, False),
        # read in the same turn, after or before the search: no offer
        ("not_read", "after", False),
        ("not_read", "before", False),
        # read, but a scan without text: no offer to read it again
        ("not_read", "scan", False),
    ],
)
def test_a_found_document_with_only_a_file_comes_with_an_offer_when_files_are_read(
    status, read, offered
):
    """search_documents says per item whether its file can be read on request (not_read,
    with GOVBOT_READ_FILES on) or not (reading_off); only the first gets the offer, unless
    get_document read the file in the same turn, under its own url."""

    async def search_documents(args):
        return {
            "results": [
                {
                    "document_id": "d1",
                    "title": "Beslisnota",
                    "type": "other",
                    "date": "2026-12-09",
                    "dossier": None,
                    "number": None,
                    "text_status": status,
                    "format": "pdf",
                    "size": 673446,
                    "source": 0,
                }
            ],
            "total": 1,
            "next_offset": None,
            # the document's page; get_document gives its file, with the same identifier
            "sources": [source(5) | {"url": "https://www.tweedekamer.nl/detail"}],
        }

    async def read_document(args):
        if read == "scan":
            return await get_document({"document_id": "d1"}) | {
                "text_status": "no_text_layer"
            }
        return await get_document(args)

    parliament = ToolServer(
        "parliament",
        {
            "search_documents": ("Documents", search_documents),
            "get_document": ("Document", read_document),
        },
    )
    search = tool_call("search_documents", {"query": "beslisnota"})
    reading = tool_call("get_document", {"document_id": "d1", "read_file": True}, 1)
    calls = {
        None: [search],
        "after": [search, reading],
        "before": [reading, search],
        "scan": [search, reading],
    }
    answer_text = "Er is een beslisnota bij de Kamerbrief [1]." + (
        " Zij adviseert in te stemmen [2]." if read else ""
    )
    model = fake(*calls[read], {"content": answer_text})
    events, _ = run(model, servers={"parliament": parliament.server})
    cited = [s["url"] for s in events[-2]["sources"]]
    offer = "\n\nZal ik dit document [1] voor je lezen?"
    assert text(events) == answer_text + (offer if offered else "")
    assert len(cited) == (2 if read else 1)


def test_every_tool_has_a_step_label_in_both_languages():
    from govbot.servers import council, laws, parliament

    tools = {
        *council.DESCRIPTIONS,
        *laws.DESCRIPTIONS,
        *laws.EXTRA_DESCRIPTIONS,
        *parliament.DESCRIPTIONS,
        *getattr(parliament, "EXTRA_DESCRIPTIONS", {}),
    }
    without = sorted(t for t in tools if set(STEPS.get(t, {})) != {"nl", "en"})
    assert without == [], f"tools without a step label: {without}"
    # each template reads only arguments its tool's schema has
    for tool, by_language in STEPS.items():
        names = {
            "law",
            "document",
            "vote",
            "report",
            "motion",
        }  # the titles of id arguments
        for path in Path("schemas").glob(f"*.{tool}.input.json"):
            names |= set(json.loads(path.read_text())["properties"])
        for templates in by_language.values():
            assert not re.findall(r"{(\w+)}", templates[-1])
            for t in templates:
                fields = set(re.findall(r"{(\w+)}", t))
                assert fields <= names and not any(f.endswith("_id") for f in fields)


@pytest.mark.parametrize(
    "tool, args, language, label",
    [
        ("search_votes", {"query": "open data", "language": "nl"}, "nl", "Zoekt stemmingen over “open data”"),
        ("search_speeches", {"query": "huurgrens", "party": "VVD", "limit": 5}, "en", "Searches debates for what VVD said on “huurgrens”"),
        ("count_votes", {"view": "parties"}, "nl", "Telt de stemmen per partij"),
        ("get_article", {"article": "10", "law_id": "BWBR0001840"}, "nl", "Leest artikel 10 van een wet"),
        ("get_document", {"document_id": "2026D60592"}, "nl", "Leest een document"),
        ("get_vote", {"vote_id": "615100cc"}, "en", "Reads the result of a vote"),
        ("search_laws", {"query": "x" * 80}, "nl", f"Zoekt in de wetten naar “{'x' * 59}…”"),
        ("new_tool", {"query": "y"}, "nl", "Gebruikt new_tool"),
        ("get_law", {"law_id": "32019L1024"}, "en", "Reads a law"),
        ("search_council_motions", {"body": "Utrecht", "query": "fiets"}, "nl", "Zoekt moties in Utrecht over “fiets”"),
        ("search_council_announcements", {"body": "Houten", "query": "Zeilschip"}, "nl", "Zoekt in de bekendmakingen van Houten naar “Zeilschip”"),
        ("council_coverage", {"body": "Waterschap Rivierenland"}, "en", "Checks what Govbot holds on Waterschap Rivierenland"),
        ("get_council_motion", {"motion_id": "m1"}, "nl", "Leest een motie en de stemming"),
    ],
)  # fmt: skip
def test_step_labels(tool, args, language, label):
    assert step_label(tool, args, language) == label


def test_a_packs_step_names_the_pack():
    assert step_label("search_laws", {"query": "AI"}, "en", "eu") == (
        "Searches the laws for “AI” (EU)"
    )


@pytest.mark.parametrize(
    "tool, result, outcome",
    [
        ("search_votes", json.dumps({"results": [{}] * 3, "total": 12}), "12 found"),
        ("search_votes", json.dumps({"results": [], "total": 0}), "no results"),
        ("count_votes", json.dumps({"counted": 40, "parties": []}), "40 votes counted"),
        ("count_votes", json.dumps({"counted": 1, "parties": []}), "1 vote counted"),
        ("count_council_votes", json.dumps({"counted": 7, "parties": []}), "7 votes counted"),
        ("get_vote", json.dumps({"vote_id": "x"}), ""),
        ("search_votes", f"Error in search_votes: {UNREACHABLE}", "source not reachable"),
        ("search_votes", _failed("search_votes"), "source not reachable"),
        ("search_votes", "Error in search_votes: date_from is not a date.", ""),
    ],
)  # fmt: skip
def test_step_outcomes(tool, result, outcome):
    assert step_outcome(tool, result, "en") == outcome


@pytest.mark.parametrize("votes", [None, False])
def test_a_council_result_whose_votes_is_a_flag_teaches_its_title(votes):
    titles = {}
    learn_titles(
        json.dumps({"motion_id": "m1", "title": "Motie fiets", "votes": votes}), titles
    )
    assert titles == {("motion_id", "m1"): "Motie fiets"}


def test_a_step_names_what_an_earlier_result_called_an_id():
    titles = {}
    learn_titles(
        json.dumps(
            {
                "results": [
                    hit("BWBR0001840", "10", 0),
                    {"vote_id": "v1", "case": {"title": "Motie over open data"}},
                    {"document_id": "d1", "title": "Brief over " + "huur" * 30},
                    {
                        "act": "32019L1024",
                        "title": "Maatregel",
                        "law_id": "w1",
                        "law_title": "Wet hergebruik",
                    },
                ],
                "votes": [{"vote_id": "v2", "title": "Amendement"}],
            }
        ),
        titles,
    )
    learn_titles(_failed("get_law"), titles)  # a failed call teaches nothing
    assert (
        step_label(
            "get_article",
            {"article": "10", "law_id": "BWBR0001840"},
            "nl",
            titles=titles,
        )
        == "Leest artikel 10 van de Grondwet"
    )
    assert (
        step_label("get_law", {"law_id": "w1"}, "nl", titles=titles)
        == "Leest de Wet hergebruik"
    )
    assert (
        step_label("get_vote", {"vote_id": "v1"}, "nl", titles=titles)
        == "Leest de uitslag van de stemming over “Motie over open data”"
    )
    assert (
        step_label("get_vote", {"vote_id": "v2"}, "en", titles=titles)
        == "Reads the result of the vote on “Amendement”"
    )
    label = step_label("get_document", {"document_id": "d1"}, "en", titles=titles)
    assert label == f"Reads “Brief over {'huur' * 12}…”"
    assert (
        step_label("get_document", {"document_id": "d9"}, "nl", titles=titles)
        == "Leest een document"
    )


def test_the_agent_labels_a_law_by_the_title_its_search_gave():
    model = fake(
        tool_call("get_law", {"law_id": "BWBR0001840"}, 0),
        tool_call("search_laws", {"query": "privacy"}, 1),
        tool_call("get_law", {"law_id": "BWBR0001840"}, 2),
        {"content": "Niets."},
    )
    events, _ = run(model)
    labels = [e["label"] for e in events if e["type"] == "step"]
    assert labels == [
        "Leest een wet",
        "Zoekt in de wetten naar “privacy”",
        "Leest de Grondwet",
    ]


def test_council_coverage_gets_the_visitors_language_for_its_page_link():
    from govbot.servers import council

    files = Path(__file__).resolve().parent / "files"
    recorded = {"/api/dcat": "ori-dcat.json", "/api/status": "ori-status.json"}

    def handler(request):
        return httpx.Response(
            200, content=(files / recorded[request.url.path]).read_bytes()
        )

    adapter = council.make_adapter("nl", transport=httpx.MockTransport(handler))
    model = fake(
        tool_call("council_coverage", {"body": "Alphen aan den Rijn"}, 0),
        {"content": "Govbot has no council information for Alphen aan den Rijn [1]."},
    )
    run(
        model,
        language="en",
        servers=servers() | {"council": council.make_server(adapter).server},
    )
    result = model.seen[1]["messages"][-1]["content"]
    assert "https://gov-bot.org/en/councils#alphen_aan_den_rijn" in result
