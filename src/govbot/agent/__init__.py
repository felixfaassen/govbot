"""The agent: answers a visitor's question with a language model and the two MCP servers.

`answer()` is the interface the website uses; the flow is "Flows: Agent" in docs/architecture.md.
"""

import asyncio
import functools
import json
import os
import re
import time
import uuid
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack
from datetime import UTC, date, datetime
from functools import partial
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from mcp.client import Client

from govbot.agent import llm
from govbot.agent.citations import Numbering, check, strip_markers
from govbot.agent.language import language as language_of
from govbot.core import config as country_config
from govbot.core.errors import UNREACHABLE
from govbot.core.log import log

MAX_TOOL_CALLS = 10
# shortcut: a long result (a whole law's table of contents) is cut, not paged; page it if answers need more
MAX_RESULT_CHARS = 20_000
MAX_CHARTS = 3  # vote charts under one answer
VOTE_FETCH_SECONDS = 8  # for all of the agent's own get_vote calls together
VOTE_POSITIONS = ("for", "against", "abstain", "not_participating")


def vote_tool(name: str) -> str | None:
    """get_vote, search_votes or count_votes, also as an added pack's "<pack>_get_vote";
    else None."""
    for tool in ("get_vote", "search_votes", "count_votes"):
        prefix = name.removesuffix(tool)
        if name == tool or (prefix.endswith("_") and "_" not in prefix[:-1]):
            return tool
    return None


# the model's one-word answers that the agent replaces by a fixed message
FIXED = {"DECLINE": "decline", "OFF_TOPIC": "off_topic"}
LAST_TURN = (
    "You have used all tool calls. Answer the visitor now from the tool results above, with "
    "markers: give the part you found, and say in one sentence what you did not find, with the "
    "marker of the search that came up empty."
)

# a question about why someone acted or what they said
WHY_OR_SAID = re.compile(
    r"\b(waarom|why|wat (zei|zeiden|vindt|vinden)|wat (heeft|hebben)\b.{0,80}\bgezegd|"
    r"what (did|has|have)\b.{0,80}\b(say|said))\b",
    re.IGNORECASE,
)
SPEECHES = (
    "This question asks why someone acted or what they said. Before you answer, call "
    "search_speeches: with the debate's report_id and the party, or with the party, one or two Dutch "
    "subject words and a date_from. Name each speaker you quote."
)
EU_ACT = (
    "Before you answer, call eu_get_law for the EU act the transposition names, and cite it "
    "with its own marker."
)

SENATE_BILLS = (
    "A bill becomes law when the Eerste Kamer adopts it. Before you answer, call "
    "search_decisions again with the same type, outcome, date_from and query and chamber "
    "eerste-kamer, and name each bill with its date and chamber."
)

SENATE_LETTER = (
    "You read the Senate's letter to the House about its decision on a bill. The letter gives no "
    "day for the vote. The date in 'op ... aan haar door de Tweede Kamer toegezonden' is when "
    "the House sent the bill to the Senate: leave that date out of your answer unless the visitor "
    "asks when the bill was sent. Answer with the outcome and the date of the letter itself, and "
    "say nothing about the day of the vote unless another source gives it."
)

FIND_LETTER = (
    "The search for a Senate vote on this bill found nothing, but votes appear there about six "
    "weeks late. Before you answer, call search_documents without chamber, with the query "
    "'besluit Eerste Kamer' and one or two words of the bill's title. When a letter 'Besluit "
    "Eerste Kamer inzake ...' on this bill is found, read it with get_document and read_file "
    "true. When none is found, answer with what you have."
)
READ_LETTER = (
    "The results hold a letter 'Besluit Eerste Kamer inzake ...' that you did not read. Its title "
    "does not say whether the bill was adopted or rejected: never give an outcome from the title. "
    "When it is on the bill the visitor asks about and you found no Senate vote on that bill, "
    "call get_document with its document_id and read_file true before you answer. When its text "
    "cannot be read, say only that there is a decision letter of that date."
)
LETTER = "Besluit Eerste Kamer"
# a question about a vote of the Senate
SENATE_VOTE = re.compile(
    r"(?=.*\b(eerste kamer|sena(at|te|tor)))(?=.*(stem|aangenomen|aanvaard|verworpen|"
    r"goedgekeurd|\bvot|adopt|pass|reject|approv))",
    re.IGNORECASE | re.DOTALL,
)
MOTION = re.compile(r"\b(motie|motion)", re.IGNORECASE)

PUBLISHERS = (
    "The announcements you found come from more than one government, and a visitor does not know "
    "that one place can need a permit from each. Answer the question again, complete. For each "
    "government in the results (`kind` and `body`) give the application it announced there and, "
    "when the results hold it, its decision on that application. A `date` is the day of "
    "publication: write that it was announced on that day, not applied for or granted. Give "
    "every announcement its marker."
)

# a question about the outcome of a permit, which the title of a decision often leaves out
GRANTED = re.compile(
    r"\b(verleend|verleende|afgegeven|vergund|vergunde|geweigerd|geweigerde|afgewezen|"
    r"goedgekeurd|goedgekeurde|"
    r"granted|refused|rejected|approved|issued)\b",
    re.IGNORECASE,
)
DECIDED = "The visitor asks how permits were decided, and many titles do not say it."
# what a permit's title says it is, the first that matches; the rest are decisions, and "Besluit
# aanvraag omgevingsvergunning" does not say whether the permit was granted
# the title gives no outcome
UNDECIDED = r"^(?!.*(verle+n(?!g)|weiger|afgewezen|afgegeven|vergund|goedgekeurd))"
OTHER_STEPS = {
    "ontwerpbesluiten (drafts)": r"ontwerp",
    "verlengingen (extended decision periods)": UNDECIDED
    + r".*((beslis|beslissings|behandel)termijn|verleng\w* (van de )?termijn)",
    "ingetrokken (withdrawn)": r"^(?!.*(\bverlenen\b|verle(end|ning).*intrekk))"
    r".*(ingetrokken|intrekk)",
    "aanvragen (applications)": UNDECIDED
    + r"(?!.*(besluit|beschikking)).*(aan(ge)?vra|ingediend|ingekomen|ontvangen)",
    "meldingen (notifications)": UNDECIDED + r".*\bmelding\b",
}
MAX_OPEN = 5  # of the MAX_TOOL_CALLS


def _decided(calls: list[dict], given: set[str]) -> str | None:
    """The instruction for a question about granted permits: the decisions to open, and how many
    of the announcements are something else. Left to itself the model opens the wrong ones and
    miscounts. Given again only when it left a decision unopened."""
    found, more = {}, False
    for call in calls:
        if call["tool"] != "search_council_announcements":
            continue
        try:
            result = json.loads(call["result"])
        except ValueError:
            continue  # a failed call: instruction text
        results = result.get("results", [])
        more = more or result.get("total", 0) > len(results)
        for r in results:
            if "vergunning" in f"{r['type']} {r['title']}".lower():
                found[r["document_id"]] = r
    decisions, others = [], Counter()
    for r in sorted(found.values(), key=lambda r: r["date"], reverse=True):
        steps = (
            n for n, p in OTHER_STEPS.items() if re.search(p, r["title"], re.IGNORECASE)
        )
        if step := next(steps, None):
            others[step] += 1
        else:
            decisions.append(r)
    if not decisions:
        return None
    opened = {(c.get("args") or {}).get("document_id") for c in calls}
    to_open = [i for r in decisions[:MAX_OPEN] if (i := r["document_id"]) not in opened]
    if given and not to_open:
        return None
    text = DECIDED
    if to_open:
        text += (
            f" First call get_council_document for each of these: {', '.join(to_open)}."
        )
    listed = "; ".join(
        f"{r['document_id']} ({r['title']})" for r in decisions[:MAX_OPEN]
    )
    text += (
        f" The results hold {len(decisions)} decisions: {listed}. Answer with every one of "
        "these that has the outcome the visitor asks about, as its text says, also when it is "
        "near the place, each with what it is for and its marker, and with their number. Say of "
        "each one you could not open that you did not check it. Name a "
        "decision you leave out and why; it is not one of the others below."
    )
    if len(decisions) > MAX_OPEN:
        text += f" Say that you did not check the {len(decisions) - MAX_OPEN} older decisions."
    if others:
        rest = ", ".join(f"{n} {step}" for step, n in others.items())
        text += (
            f" Close with one sentence that says there are {len(found)} announcements about "
            f"permits{' among the newest results' if more else ''}, and that the others are "
            f"{rest}, with the marker of one of them."
        )
    return text


def _several_publishers(call: dict) -> bool:
    """A search for announcements by words, such as a street, that found those of more than one
    kind of government. Without words the results are only the newest of a whole municipality."""
    if call["tool"] != "search_council_announcements":
        return False
    if not (call.get("args") or {}).get("query"):
        return False
    try:
        result = json.loads(call["result"])
    except ValueError:
        return False  # a failed call: instruction text
    return len({r.get("kind") for r in result.get("results", [])}) > 1


def _senate_letter(call: dict) -> bool:
    """A letter of the Senate on its decision, read. The model takes the day the House sent the
    bill, the only date in its sentence, for the day of the vote."""
    if call["tool"] != "get_document":
        return False
    result = _result(call)
    return result.get("title", "").startswith(LETTER) and bool(result.get("text"))


def _result(call: dict) -> dict:
    """The result of a call; empty for a failed one, whose result is instruction text."""
    try:
        return json.loads(call["result"])
    except ValueError:
        return {}


def _senate_votes(calls: list[dict]) -> list[dict]:
    """The searches for votes or decisions of the Senate: those with its chamber, and those on a
    dossier number without a chamber, which the server also sends there."""
    return [
        c
        for c in calls
        if c["tool"] in ("search_votes", "search_decisions")
        and (
            (a := c.get("args") or {}).get("chamber") == "eerste-kamer"
            or not a.get("chamber")
            and re.match(r"\s*\d{5}\b", str(a.get("case_number") or ""))
        )
    ]


def _letters(calls: list[dict]) -> dict[str, str]:
    """The Senate's decision letters in the document searches on a bill, by its words or its
    dossier, by id; a search for these letters in general finds those on any bill."""
    general = {*LETTER.lower().split(), "inzake"}
    return {
        r["document_id"]: r["title"]
        for c in calls
        if c["tool"] == "search_documents"
        and (
            (a := c.get("args") or {}).get("dossier")
            or set(str(a.get("query", "")).lower().split()) - general
        )
        for r in _result(c).get("results", [])
        if r["title"].startswith(LETTER)
    }


def _unread_letter(question: str, calls: list[dict]) -> bool:
    """A letter found and none read, for a question about a Senate vote that no search found."""
    if any(map(_senate_letter, calls)):
        return False
    searches = _senate_votes(calls)
    if not searches and not SENATE_VOTE.search(question):
        return False
    read = {
        a.get("document_id")
        for c in calls
        if c["tool"] == "get_document" and (a := c.get("args") or {}).get("read_file")
    }
    # the letter's title holds the title of its bill
    voted = [
        r["case"]["title"].strip().lower()
        for c in searches
        for r in _result(c).get("results", [])
        if (r.get("case") or {}).get("title")
    ]
    return any(
        i not in read and not any(v in title.lower() for v in voted)
        for i, title in _letters(calls).items()
    )


def _letter_not_searched(question: str, calls: list[dict]) -> bool:
    """Searches for a Senate vote on one bill that all came up empty, with no search for the
    letter. A search for the letter with the chamber finds none: the House publishes it."""
    if MOTION.search(question):
        return False
    results = [
        _result(c).get("results")
        for c in _senate_votes(calls)
        if (a := c.get("args") or {}).get("type") != "motion"
        and not a.get("outcome")  # a list of adopted bills
        and (a.get("query") or a.get("case_number"))
    ]
    searched = any(
        c["tool"] == "search_documents"
        and (a := c.get("args") or {}).get("chamber") != "eerste-kamer"
        and LETTER.lower() in str(a.get("query", "")).lower()
        for c in calls
    )
    # a failed search has no results at all
    empty = bool(results) and all(r == [] for r in results)
    return empty and not searched and not _letters(calls)


def _names_act(call: dict) -> bool:
    """A transposition search whose results name an EU act; an empty or failed one does not."""
    if call["tool"] != "eu_search_transpositions":
        return False
    try:
        result = json.loads(call["result"])
    except ValueError:
        return False  # a failed call: instruction text
    return any(isinstance(r, dict) and r.get("act") for r in result.get("results", []))


def nudge(question: str, calls: list[dict], given: set[str]) -> str | None:
    """One extra turn for a step the model skipped, each at most once: speeches for a why or
    said question about parliament, the EU act itself after a transposition search found one,
    the Senate's decisions after a search for bills in the House only, the Senate's letter on
    its decision when no vote was found, which date in it is not that of the vote, the text of
    the decisions when the visitor asks which permits were granted, and every government that
    announced something on the place asked about."""
    tools = {c["tool"] for c in calls}
    parliament = {"search_votes", "get_vote", "search_documents", "get_document"}
    if (
        SPEECHES not in given
        and WHY_OR_SAID.search(question)
        and tools & (parliament | {"search_debates"})
        and not tools & {"search_speeches", "get_report"}
    ):
        return SPEECHES
    if (
        EU_ACT not in given
        and any(map(_names_act, calls))
        and "eu_get_law" not in tools
    ):
        return EU_ACT
    if SENATE_LETTER not in given and any(map(_senate_letter, calls)):
        return SENATE_LETTER
    if READ_LETTER not in given and _unread_letter(question, calls):
        return READ_LETTER
    if FIND_LETTER not in given and _letter_not_searched(question, calls):
        return FIND_LETTER
    before = {g for g in given if g.startswith(DECIDED)}
    if (
        len(before) < 2
        and GRANTED.search(question)
        and (text := _decided(calls, before))
    ):
        return text
    # the instruction above already covers the decisions of every government
    if PUBLISHERS not in given and not before and any(map(_several_publishers, calls)):
        return PUBLISHERS
    bills = [
        a
        for c in calls
        if c["tool"] in ("search_decisions", "search_votes")
        and (a := c.get("args") or {}).get("type") == "bill"
        and a.get("outcome") == "adopted"
    ]
    if (
        SENATE_BILLS not in given
        and bills
        and not any(a.get("chamber") == "eerste-kamer" for a in bills)
    ):
        return SENATE_BILLS
    return None


MESSAGES = {
    "no_source": {
        "nl": "Ik heb hier geen bron voor gevonden in de wetten of bij het parlement, "
        "dus ik kan deze vraag niet beantwoorden. Probeer een vraag over een wet, "
        "een stemming of een debat.",
        "en": "I found no source for this in the laws or in parliament, "
        "so I cannot answer this question. Try a question about a law, a vote or a debate.",
    },
    "offer": {
        "nl": "Zal ik dit document [{n}] voor je lezen?",
        "en": "Shall I read this document [{n}] for you?",
    },
    "decline": {
        "nl": "Ik geef geen stemadvies en geen mening. Ik kan wel laten zien wat er in de "
        "wet staat, hoe partijen hebben gestemd of wat er in een debat is gezegd.",
        "en": "I do not give voting advice or opinions. I can show what a law says, how "
        "parties voted, or what was said in a debate.",
    },
    "off_topic": {
        "nl": "Hier heb ik geen bronnen voor. Ik weet alleen iets over wetten, over de "
        "Tweede en Eerste Kamer, en over gemeenteraden, provincies en waterschappen.",
        "en": "I have no sources for this. I only know about laws, the House of "
        "Representatives and the Senate, and municipal councils, provinces and water boards.",
    },
    "model_unavailable": {
        "nl": "Het taalmodel is nu niet bereikbaar. Probeer het over een paar minuten opnieuw.",
        "en": "The language model cannot be reached right now. Try again in a few minutes.",
    },
    "tools_unavailable": {
        "nl": "De bronnen zijn nu niet bereikbaar. Probeer het over een paar minuten opnieuw.",
        "en": "The sources cannot be reached right now. Try again in a few minutes.",
    },
    "foreign": {
        "nl": "Dit antwoord kon niet in het Nederlands worden gegeven.",
        "en": "This answer could not be given in English; its sources are in Dutch.",
    },
    "internal": {
        "nl": "Er ging iets mis bij het maken van het antwoord.",
        "en": "Something went wrong while making the answer.",
    },
}
# a one-time request when the answer came out in the other language than the page's
RETELL = (
    "Rewrite the answer below in {language}: the same statements in the same order, each "
    "with the same markers such as [1] in the same place. Add nothing and leave nothing out. "
    "Keep quotes, the titles of laws, motions and documents, and numbers as they are. Reply "
    "with the rewritten answer only."
)
# The visitor's view of a tool call: per tool on its server, templates in order of preference;
# the first whose arguments the call has wins, so the last one takes none.
STEPS = {
    "search_laws": {
        "nl": ["Zoekt in de wetten naar “{query}”", "Zoekt in de wetten"],
        "en": ["Searches the laws for “{query}”", "Searches the laws"],
    },
    "get_law": {
        "nl": ["Leest de {law}", "Leest een wet"],
        "en": ["Reads “{law}”", "Reads a law"],
    },
    "get_article": {
        "nl": [
            "Leest artikel {article} van de {law}",
            "Leest artikel {article} van een wet",
            "Leest een artikel",
        ],
        "en": [
            "Reads article {article} of “{law}”",
            "Reads article {article} of a law",
            "Reads an article",
        ],
    },
    "search_transpositions": {
        "nl": [
            "Zoekt welke EU-regels de {law} omzet",
            "Zoekt hoe EU-regels zijn omgezet",
        ],
        "en": [
            "Searches which EU acts “{law}” transposes",
            "Searches how EU acts were transposed",
        ],
    },
    "search_documents": {
        "nl": ["Zoekt Kamerstukken over “{query}”", "Zoekt Kamerstukken"],
        "en": [
            "Searches parliamentary papers for “{query}”",
            "Searches parliamentary papers",
        ],
    },
    "get_document": {
        "nl": ["Leest “{document}”", "Leest een document"],
        "en": ["Reads “{document}”", "Reads a document"],
    },
    "search_debates": {
        "nl": ["Zoekt debatten over “{query}”", "Zoekt debatten"],
        "en": ["Searches debates on “{query}”", "Searches debates"],
    },
    "search_speeches": {
        "nl": [
            "Zoekt in debatten wat {speaker} zei over “{query}”",
            "Zoekt in debatten wat {party} zei over “{query}”",
            "Zoekt in debatten wat {speaker} zei",
            "Zoekt in debatten wat {party} zei",
            "Zoekt in debatten naar “{query}”",
            "Zoekt in debatten wat er gezegd is",
        ],
        "en": [
            "Searches debates for what {speaker} said on “{query}”",
            "Searches debates for what {party} said on “{query}”",
            "Searches debates for what {speaker} said",
            "Searches debates for what {party} said",
            "Searches debates for “{query}”",
            "Searches debates for what was said",
        ],
    },
    "get_report": {
        "nl": ["Leest het verslag van “{report}”", "Leest het verslag van een debat"],
        "en": ["Reads the report of “{report}”", "Reads the report of a debate"],
    },
    "search_decisions": {
        "nl": ["Zoekt besluiten over “{query}”", "Zoekt besluiten"],
        "en": ["Searches decisions on “{query}”", "Searches decisions"],
    },
    "search_votes": {
        "nl": [
            "Zoekt stemmingen van {party} over “{query}”",
            "Zoekt stemmingen over “{query}”",
            "Zoekt stemmingen van {party}",
            "Zoekt stemmingen",
        ],
        "en": [
            "Searches votes of {party} on “{query}”",
            "Searches votes on “{query}”",
            "Searches votes of {party}",
            "Searches votes",
        ],
    },
    "get_vote": {
        "nl": [
            "Leest de uitslag van de stemming over “{vote}”",
            "Leest de uitslag van een stemming",
        ],
        "en": [
            "Reads the result of the vote on “{vote}”",
            "Reads the result of a vote",
        ],
    },
    "list_parties": {
        "nl": ["Zoekt de fracties op {date}", "Zoekt de fracties"],
        "en": [
            "Looks up the parliamentary groups on {date}",
            "Looks up the parliamentary groups",
        ],
    },
    "count_votes": {
        "nl": [
            "Telt de stemmen van {party} over “{query}”",
            "Telt de stemmen over “{query}”",
            "Telt de stemmen van {party}",
            "Telt de stemmen per partij",
        ],
        "en": [
            "Counts the votes of {party} on “{query}”",
            "Counts the votes on “{query}”",
            "Counts the votes of {party}",
            "Counts the votes per party",
        ],
    },
    "council_coverage": {
        "nl": ["Kijkt wat Govbot heeft over {body}", "Kijkt welke raden Govbot heeft"],
        "en": [
            "Checks what Govbot holds on {body}",
            "Checks which councils Govbot holds",
        ],
    },
    "search_council_documents": {
        "nl": [
            "Zoekt in de stukken van {body} naar “{query}”",
            "Zoekt in de stukken van {body}",
            "Zoekt raadsstukken",
        ],
        "en": [
            "Searches the papers of {body} for “{query}”",
            "Searches the papers of {body}",
            "Searches council papers",
        ],
    },
    "search_council_announcements": {
        "nl": [
            "Zoekt in de bekendmakingen van {body} naar “{query}”",
            "Zoekt in de bekendmakingen van {body}",
            "Zoekt bekendmakingen",
        ],
        "en": [
            "Searches the announcements of {body} for “{query}”",
            "Searches the announcements of {body}",
            "Searches announcements",
        ],
    },
    "get_council_document": {
        "nl": ["Leest “{document}”", "Leest een raadsstuk"],
        "en": ["Reads “{document}”", "Reads a council paper"],
    },
    "get_council_meeting": {
        "nl": ["Leest de agenda van een vergadering"],
        "en": ["Reads the agenda of a meeting"],
    },
    "search_council_motions": {
        "nl": [
            "Zoekt moties van {party} in {body} over “{query}”",
            "Zoekt moties in {body} over “{query}”",
            "Zoekt moties van {party} in {body}",
            "Zoekt moties in {body}",
            "Zoekt moties",
        ],
        "en": [
            "Searches motions of {party} in {body} on “{query}”",
            "Searches motions in {body} on “{query}”",
            "Searches motions of {party} in {body}",
            "Searches motions in {body}",
            "Searches motions",
        ],
    },
    "get_council_motion": {
        "nl": [
            "Leest de stemming over “{motion}”",
            "Leest een motie en de stemming",
        ],
        "en": ["Reads the vote on “{motion}”", "Reads a motion and its vote"],
    },
    "search_council_speeches": {
        "nl": [
            "Zoekt in de vergaderingen van {body} naar “{query}”",
            "Zoekt in de vergaderingen van {body}",
            "Zoekt in vergaderingen",
        ],
        "en": [
            "Searches the meetings of {body} for “{query}”",
            "Searches the meetings of {body}",
            "Searches meetings",
        ],
    },
    "count_council_votes": {
        "nl": [
            "Telt de stemmen van {party} in {body} over “{query}”",
            "Telt de stemmen in {body} over “{query}”",
            "Telt de stemmen van {party} in {body}",
            "Telt de stemmen per fractie in {body}",
            "Telt de stemmen per fractie",
        ],
        "en": [
            "Counts the votes of {party} in {body} on “{query}”",
            "Counts the votes in {body} on “{query}”",
            "Counts the votes of {party} in {body}",
            "Counts the votes per group in {body}",
            "Counts the votes per group",
        ],
    },
}
UNKNOWN_STEP = {"nl": "Gebruikt {tool}", "en": "Uses {tool}"}
OUTCOMES = {
    "nl": {
        "found": "{n} gevonden",
        "none": "geen resultaten",
        "counted": "{n} stemmingen geteld",
        "counted_one": "1 stemming geteld",
        "down": "bron niet bereikbaar",
    },
    "en": {
        "found": "{n} found",
        "none": "no results",
        "counted": "{n} votes counted",
        "counted_one": "1 vote counted",
        "down": "source not reachable",
    },
}
MAX_STEP_VALUE = 60
# an id argument a label shows as the title an earlier result gave it, never as the id itself
TITLED = {
    "law_id": "law",
    "document_id": "document",
    "vote_id": "vote",
    "report_id": "report",
    "motion_id": "motion",
}


def learn_titles(whole: str, titles: dict[tuple[str, str], str]) -> None:
    """Adds the titles a tool result gives its laws, documents, votes and debate reports to
    `titles`, keyed by (argument, id), for the labels of later steps."""
    try:
        result = json.loads(whole)
    except ValueError:
        return  # a failed call
    if not isinstance(result, dict):
        return
    # a council result's votes is a flag (null or false), not a list
    lists = [result.get(k) for k in ("results", "votes")]
    for item in [result, *(i for v in lists if isinstance(v, list) for i in v)]:
        if not isinstance(item, dict):
            continue
        title = item.get("title") or (item.get("case") or {}).get("title")
        for key in TITLED:
            # a transposition's own title is the measure's; its law has law_title
            named = item.get("law_title") or title if key == "law_id" else title
            if (
                isinstance(item.get(key), str)
                and isinstance(named, str)
                and named.strip()
            ):
                titles[(key, item[key])] = named.strip()


def step_label(
    tool: str,
    args: dict,
    language: str,
    pack: str = "",
    titles: dict[tuple[str, str], str] | None = None,
) -> str:
    """A tool call in plain words, from the tool's template and at most two of its arguments,
    each cut to MAX_STEP_VALUE characters; an added pack's call ends in its code ("(EU)").
    An id argument shows as its title from `titles`, or not at all."""
    named = {
        TITLED[k]: (titles or {}).get((k, str(v)), "")
        for k, v in args.items()
        if k in TITLED
    }
    values = {
        k: v if len(v) <= MAX_STEP_VALUE else v[: MAX_STEP_VALUE - 1] + "…"
        for k, v in ((k, str(v).strip()) for k, v in (args | named).items())
        if v and k not in TITLED
    }
    templates = STEPS.get(tool, {}).get(language, [UNKNOWN_STEP[language]])
    values.setdefault("tool", tool)
    label = next(
        t.format_map(values)
        for t in templates
        if all(f in values for f in re.findall(r"{(\w+)}", t))
    )
    return f"{label} ({pack.upper()})" if pack else label


def step_outcome(tool: str, whole: str, language: str) -> str:
    """What a call found, from the result the trace keeps: a count, or that the source could
    not be reached; "" when the result has no count."""
    words = OUTCOMES[language]
    if UNREACHABLE in whole or whole == _failed(tool):
        return words["down"]
    try:
        result = json.loads(whole)
    except ValueError:
        return ""  # another error message: the model corrects its call
    if tool in ("count_votes", "count_council_votes") and isinstance(
        result.get("counted"), int
    ):
        n = result["counted"]
        return words["counted_one" if n == 1 else "counted"].format(n=n)
    if isinstance(result.get("results"), list):
        n = result.get("total")
        n = n if isinstance(n, int) else len(result["results"])
        return words["found"].format(n=n) if n else words["none"]
    return ""


Model = Callable[[list[dict], list[dict] | None], Awaitable[tuple[dict, dict]]]


def prompt_parts(servers) -> list[str]:
    """What prompt() adds for these servers: each added pack, and "council" for the council
    server."""
    return sorted({pack_of(name) or name for name in servers} - {"laws", "parliament"})


def prompt(packs: list[str] | tuple[str, ...] = ()) -> str:
    """prompts/agent.md, followed by prompts/agent-<pack>.md of each added pack that has one,
    and prompts/agent-council.md with "council"."""
    # shortcut: prompts/ sits next to src/ and is not in the wheel; GOVBOT_PROMPTS overrides
    folder = Path(
        os.environ.get("GOVBOT_PROMPTS")
        or Path(__file__).resolve().parents[3] / "prompts"
    )
    paths = [folder / "agent.md"] + [folder / f"agent-{p}.md" for p in packs]
    return "\n\n".join(
        p.read_text(encoding="utf-8")
        for p in paths
        if p.name == "agent.md" or p.is_file()
    )


# The website serves the Dutch servers; "today" is Dutch today, as in the country pack's config.
TIMEZONE = ZoneInfo("Europe/Amsterdam")


def today(now: datetime | None = None) -> date:
    return (now or datetime.now(UTC)).astimezone(TIMEZONE).date()


def default_servers(unions: bool = True) -> dict[str, str]:
    """The servers of the country GOVBOT_COUNTRY (default nl) and, with `unions`, those of each
    pack in its member_of, named "<pack>-laws" and "<pack>-parliament", and then the country's
    council server when GOVBOT_COUNCIL_URL is set. Without `unions` it is laws and parliament
    only, the servers the facts agent uses."""
    servers = {
        "laws": os.environ.get("GOVBOT_LAWS_URL", "http://localhost:8001/mcp"),
        "parliament": os.environ.get(
            "GOVBOT_PARLIAMENT_URL", "http://localhost:8002/mcp"
        ),
    }
    if not unions:
        return servers
    country = country_config.load(os.environ.get("GOVBOT_COUNTRY", "nl"))
    for i, union in enumerate(country.member_of):
        for j, kind in enumerate(("laws", "parliament")):
            servers[f"{union}-{kind}"] = os.environ.get(
                f"GOVBOT_{union.upper()}_{kind.upper()}_URL",
                f"http://localhost:{8003 + 2 * i + j}/mcp",
            )
    council = os.environ.get("GOVBOT_COUNCIL_URL")
    return servers | ({"council": council} if council else {})


@functools.cache
def pack_name(code: str) -> str:
    """The name of a pack, as its country.yaml gives it; fixed while the process runs."""
    return country_config.load(code).data["name"]


def pack_of(server: str) -> str:
    """The added pack a server name belongs to ("eu" for "eu-laws"); "" for the country's own."""
    return server.rpartition("-")[0]


def _failed(tool: str) -> str:
    return (
        f"Error in {tool}: the call failed. Tell the user this information cannot be "
        "retrieved right now. Do not answer from memory and do not guess."
    )


# Fields the model does not see. count_votes lists up to 500 votes for the website; their
# Dutch titles fill the model's view and pull English answers into Dutch.
HIDDEN = {"count_votes": {"votes"}}


def _titled(item: dict) -> bool:
    """An item that names what it is: a title of its own, or one level down (case.title)."""
    return any(
        k.endswith("title") and isinstance(v, str) and v.strip()
        for d in [item, *(v for v in item.values() if isinstance(v, dict))]
        for k, v in d.items()
    )


def slim_sources(seen: dict) -> list[dict]:
    """The sources as the model sees them: the number to cite and the date, and the title only
    of a source that no titled item cites, such as get_vote's motion paper. The url goes: the
    website links each cited source from the full numbering."""
    named: set[int] = set()

    def walk(value):
        if isinstance(value, dict):
            if isinstance(value.get("source"), int) and _titled(value):
                named.add(value["source"])
            for k, v in value.items():
                if k != "sources":
                    walk(v)
        elif isinstance(value, list):
            for v in value:
                walk(v)

    walk(seen)
    return [
        {"n": s["n"], "date": s["date"]}
        | ({} if s["n"] in named else {"title": s["title"]})
        for s in seen["sources"]
    ]


def whole_numbers(args: dict, schema: dict) -> dict:
    """The arguments, with a whole number sent as text ("10") as a number where the tool's
    input schema asks for an integer; the server's validation judges everything else."""
    defs = schema.get("$defs", {})  # limit and offset are a $ref to "#/$defs/<name>"
    types = {
        k: defs.get(p.get("$ref", "").removeprefix("#/$defs/"), p).get("type")
        for k, p in schema.get("properties", {}).items()
    }
    return {
        k: int(v)
        if types.get(k) == "integer"
        and isinstance(v, str)
        and re.fullmatch(r"-?[0-9]{1,18}", v)
        else v
        for k, v in args.items()
    }


async def _call(
    client: Client, tool: str, args: dict, numbering: Numbering, remote: str = ""
) -> tuple[str, str]:
    """The text the model sees for one tool call, and the whole numbered result for the
    trace; a failed call is the instruction only, in both. `remote` is the tool's name on its
    server when the model knows it by a prefixed name."""
    # an empty argument means "no value": the model writes query "" for a search by party
    args = {k: v for k, v in args.items() if v not in ("", None)}
    try:
        result = await client.call_tool(remote or tool, args)
    except Exception as e:  # noqa: BLE001 - any failure is a failed call, never a fact
        log("warning", "agent_tool_failed", tool=tool, exception=type(e).__name__)
        return _failed(tool), _failed(tool)
    if result.is_error:
        text = result.content[0].text if result.content else ""
        text = text if text.startswith("Error in ") else _failed(tool)
        return text, text
    data = result.structured_content
    if not isinstance(data, dict) or not data.get("sources"):
        return _failed(tool), _failed(tool)
    hidden = HIDDEN.get(remote or tool, set())
    numbered = numbering.number(data, hidden)
    seen = {k: v for k, v in numbered.items() if k not in hidden}
    seen["sources"] = slim_sources(seen)
    return (
        json.dumps(seen, ensure_ascii=False),
        json.dumps(numbered, ensure_ascii=False),
    )


def user_text(messages: list[dict]) -> str:
    """Everything the visitor wrote in the conversation: its numbers back an answer too."""
    return " ".join(
        str(m.get("content", "")) for m in messages if m.get("role") == "user"
    )


def finish(
    text: str,
    sources: dict[int, dict],
    texts: dict[int, str],
    unread: set[tuple[str, str]],
    asked: str,
    language: str,
    calls: list[dict] = (),
) -> tuple[str, list[dict], int, list[str]]:
    """What the visitor sees of the model's final text: the decline or off-topic message, or the checked
    answer (when nothing cited is left, the no-source message, or the sources-unavailable
    message when one of the tool `calls` could not reach its source or failed in the agent)
    with an offer to read a cited
    file the server has not read. Returns the text, the cited sources, how many markers
    pointed to no source, and the parts left out. The question set's --rescore calls this
    too, with the `texts` and `unread` the agent stored in its trace."""
    if text.strip() in FIXED:
        return MESSAGES[FIXED[text.strip()]][language], [], 0, []
    checked, cited, dropped, removed = check(text, sources, texts, asked)
    if not cited:
        down = any(
            UNREACHABLE in (r := c.get("result", "")) or r == _failed(c["tool"])
            for c in calls
        )
        checked = MESSAGES["tools_unavailable" if down else "no_source"][language]
    files = [c for c in cited if (c["url"], c.get("identifier", "")) in unread]
    if files and not checked.rstrip().endswith("?"):
        # the prompt asks for this offer; the model often leaves it out
        offer = MESSAGES["offer"][language].format(n=files[0]["n"])
        checked = f"{checked}\n\n{offer}"
    return checked, cited, dropped, removed


async def in_language(
    model: Model,
    text: str,
    check_again: Callable[[str], tuple[str, list[dict], int, list[str]]],
    language: str,
    trace: dict,
) -> tuple[str, list[dict], int, list[str]]:
    """The finished answer in the page's language: when it came out in the other one, the
    model rewrites it once, and the rewrite goes through the citation check again. When that
    fails too, the first answer stays, with a note."""
    finished = check_again(text)
    checked, cited = finished[0], finished[1]
    titles = [c.get("title") or "" for c in cited]
    # the model's own text: the offer to read a file, added in the page language, would hide it
    if not cited or language_of(text, titles) in (None, language):
        return finished
    trace["retold"] = True
    name = "Dutch" if language == "nl" else "English"
    try:
        message, usage = await model(
            [
                {"role": "system", "content": RETELL.format(language=name)},
                {"role": "user", "content": text},
            ],
            None,
        )
        for key in usage:
            trace["usage"][key] += usage[key]
        retold = message.get("content") or ""
        again = check_again(retold)
    except llm.ModelError as e:
        log("error", "agent_retell", detail=str(e))
        again = None
    if again and again[1] and language_of(retold, titles) in (None, language):
        trace["raw"] = retold
        return again
    log("warning", "agent_language", language=language)
    return (f"{checked}\n\n{MESSAGES['foreign'][language]}", *finished[1:])


def chart_vote(vote: dict) -> dict:
    """A vote from get_vote or search_votes as the website's chart draws it: the totals and,
    from get_vote, the for, against and not participating per group, a roll call counted from
    the members' votes, and the abstentions where the chamber records them. When the source
    has no seats per group (a group split off since the election), `seats` is false and each
    group carries only its position."""
    if vote.get("method") == "by_member":
        counted = [(m["party"], m["position"], 1) for m in vote.get("members", [])]
    else:
        counted = [
            (p["party"], p["position"], p["seats"]) for p in vote.get("parties", [])
        ]
    totals = vote.get("totals") or vote
    seats = totals.get("for") is not None and all(n is not None for *_, n in counted)
    abstained = totals.get("abstain") or any(p == "abstain" for _, p, _ in counted)
    positions = [p for p in VOTE_POSITIONS if abstained or p != "abstain"]
    groups: dict[str, dict] = {}
    for party, position, n in counted:
        if position not in positions:
            continue
        if seats:
            groups.setdefault(party, dict.fromkeys(positions, 0))[position] += n
        else:
            groups[party] = {"position": position}
    return {
        "source": vote["source"],
        "title": (vote.get("case") or {}).get("title", "").strip(),
        "date": vote.get("date", ""),
        "outcome": vote.get("outcome", ""),
        "seats": seats,
        **{p: totals.get(p) if seats else None for p in positions},
        "parties": [{"party": party} | group for party, group in groups.items()],
    }


def cited_votes(
    calls: list[dict], numbered: dict[int, dict], cited: list[dict]
) -> list[dict]:
    return _shown(_cited_votes(calls, numbered, cited).values())


def _cited_votes(
    calls: list[dict], numbered: dict[int, dict], cited: list[dict]
) -> dict[str, dict]:
    """The votes behind the cited sources, in order of citation, at most MAX_CHARTS; a vote
    get_vote returned wins over the same vote in search_votes, which has no groups.

    The tool results number the sources as `numbered` does; check() renumbered the cited ones,
    so a vote reaches its new number through its source's url and identifier, and carries it.
    A get_vote result counts as cited through any source it lists (its record or the motion
    paper, which search_votes gives as the vote's source), under the first cited of them."""
    new = {(s["url"], s.get("identifier", "")): s["n"] for s in cited}

    def renumbered(old: object) -> int | None:
        source = numbered.get(old)
        return source and new.get((source["url"], source.get("identifier", "")))

    found: dict[str, dict] = {}
    for call in calls:
        tool = vote_tool(call["tool"])
        if not tool:
            continue
        try:
            result = json.loads(call["result"])
        except ValueError:  # a failed call is a plain message
            continue
        if tool == "count_votes":
            # a count of one vote is charted as that vote, under the count's source
            listed = result.get("votes", [])
            if result.get("counted") != 1 or len(listed) != 1:
                continue
            one = listed[0]
            result = {
                "results": [
                    one
                    | {"source": result.get("source"), "case": {"title": one["title"]}}
                ]
            }
        for vote in result.get("results", [result]):
            olds = [vote.get("source")]
            if tool == "get_vote":
                olds += [s.get("n") for s in result.get("sources", [])]
            n = min(filter(None, map(renumbered, olds)), default=None)
            if (
                "vote_id" in vote
                and n
                and (tool == "get_vote" or vote["vote_id"] not in found)
            ):
                # the get_vote of the same server, to fetch the groups of a search's vote
                getter = call["tool"].removesuffix(tool) + "get_vote"
                found[vote["vote_id"]] = chart_vote(vote) | {
                    "source": n,
                    "_get": getter,
                }
    ordered = sorted(found.items(), key=lambda item: item[1]["source"])
    return dict(ordered[:MAX_CHARTS])


def _shown(votes) -> list[dict]:
    return [{k: v for k, v in vote.items() if k != "_get"} for vote in votes]


async def votes_with_groups(
    clients: dict[str, Client],
    remote: dict[str, str],
    calls: list[dict],
    numbering: Numbering,
    cited: list[dict],
) -> list[dict]:
    """The cited votes to chart, each found only by search_votes (totals, no groups) fetched
    again with the get_vote of the same server, outside the model's view; a failed call, or
    all of them taking longer than VOTE_FETCH_SECONDS, leaves the votes as they were."""
    votes = _cited_votes(calls, numbering.sources, cited)
    missing = [
        (vote_id, v["_get"])
        for vote_id, v in votes.items()
        if not v["parties"] and v["_get"] in clients
    ]
    if not missing:
        return _shown(votes.values())
    # its own numbering: the trace finish() and --rescore check stays as the model saw it
    scratch = Numbering()
    try:
        fetched = await asyncio.wait_for(
            asyncio.gather(
                *(
                    _call(
                        clients[get], get, {"vote_id": i}, scratch, remote.get(get, "")
                    )
                    for i, get in missing
                )
            ),
            VOTE_FETCH_SECONDS,
        )
    except TimeoutError:
        log("warning", "agent_vote_fetch_timeout", votes=len(missing))
        return _shown(votes.values())
    fresh = {}
    for (vote_id, _), (_, whole) in zip(missing, fetched, strict=True):
        try:
            vote = json.loads(whole)
        except ValueError:  # a failed call is a plain message
            continue
        if vote.get("vote_id") == vote_id:
            fresh[vote_id] = chart_vote(vote) | {"source": votes[vote_id]["source"]}
    return _shown(sorted((votes | fresh).values(), key=lambda v: v["source"]))


COUNT_ROWS = {
    "parties": "parties",
    "agreement": "agreement",
    "over_time": "periods",
    "areas": "areas",
}


def cited_counts(
    calls: list[dict], numbered: dict[int, dict], cited: list[dict]
) -> list[dict]:
    """The count_votes results behind the cited sources, in order of citation, at most
    MAX_CHARTS, each under its new number; a count of fewer than two votes draws nothing. Each keeps its
    view's rows (as `rows`), the party-line changes and the vote list the model never saw."""
    new = {(s["url"], s.get("identifier", "")): s["n"] for s in cited}
    found: dict[int, dict] = {}
    for call in calls:
        if call["tool"] != "count_votes":
            continue
        try:
            result = json.loads(call["result"])
        except ValueError:  # a failed call is a plain message
            continue
        source = numbered.get(result.get("source"))
        n = source and new.get((source["url"], source.get("identifier", "")))
        # a count of one vote is no share: _cited_votes charts it as that vote
        if not n or result.get("counted", 0) < 2 or n in found:
            continue
        rows = COUNT_ROWS.get(result.get("view"), "")
        found[n] = {
            "source": n,
            "view": result["view"],
            "selection": result.get("selection", {}),
            "counted": result["counted"],
            "by_member": result.get("by_member", 0),
            "data_until": result.get("data_until", ""),
            "rows": result.get(rows, []),
            "changes": [
                {k: c.get(k) for k in ("date", "party", "previous")}
                for c in result.get("changes", [])
            ],
            "votes": result.get("votes", []),
        }
    return sorted(found.values(), key=lambda c: c["source"])[:MAX_CHARTS]


async def answer(
    messages: list[dict],
    language: str,
    *,
    servers: dict[str, Any] | None = None,
    model: Model | None = None,
    trace: dict | None = None,
) -> AsyncIterator[dict]:
    """Stream the answer to the last message as events (see the website interface).

    `servers` maps "laws" and "parliament" to anything mcp's Client accepts (a URL by default),
    `model` replaces the configured language model, and `trace`, when given, collects the tool
    calls, token usage and raw answer for the question set.
    """
    request_id = uuid.uuid4().hex[:16]
    language = language if language in ("nl", "en") else "en"
    trace = trace if trace is not None else {}
    trace.update(
        tool_calls=[],
        usage={"prompt_tokens": 0, "completion_tokens": 0, "cached_tokens": 0},
        raw="",
        dropped=0,
    )
    started = time.monotonic()

    def error(code: str) -> dict:
        log(
            "error",
            "agent_failed",
            request_id=request_id,
            code=code,
            duration_ms=round((time.monotonic() - started) * 1000),
        )
        return {
            "type": "error",
            "code": code,
            "message": MESSAGES[code][language],
            "request_id": request_id,
        }

    try:
        model = model or partial(llm.chat, llm.settings("AGENT"))
        servers = servers or default_servers()
        system = prompt(prompt_parts(servers))
    except (llm.ModelError, OSError, country_config.ConfigError):
        yield error("internal")
        return

    # The sessions live in their own task, which enters and leaves them: when the website stops
    # reading (a visitor closes the tab), the stream cancels that task instead of closing the
    # sessions from a GeneratorExit or from another task, which anyio refuses.
    events: asyncio.Queue[dict | None] = asyncio.Queue()
    numbering = Numbering()
    trace["sources"] = numbering.sources
    # what finish() checks against, so --rescore needs no cut tool results
    trace["texts"], trace["unread"] = numbering.texts, numbering.unread

    async def run() -> tuple[str, tuple, list[dict]] | None:
        async with AsyncExitStack() as stack:
            # Tools of an added pack reach the model as "<pack>_<tool>", so its search_laws
            # stays apart from the country's own; remote holds the name on the server.
            clients: dict[str, Client] = {}
            server_of: dict[str, str] = {}
            remote: dict[str, str] = {}
            schemas: dict[str, dict] = {}
            fills_language: set[str] = set()
            tools: list[dict] = []
            try:
                skipped = set()
                for name, target in servers.items():
                    pack = pack_of(name)
                    try:
                        client = await stack.enter_async_context(Client(target))
                        listed = (await client.list_tools()).tools
                    except Exception as e:
                        if name in ("laws", "parliament"):
                            raise
                        # laws and parliament still answer; the visitor loses only this server
                        log(
                            "warning",
                            "agent_server_skipped",
                            server=name,
                            exception=type(e).__name__,
                            detail=str(e),
                        )
                        skipped.add(pack or name)
                        continue
                    label = f"{pack_name(pack)}: " if pack else ""
                    for tool in listed:
                        named = f"{pack}_{tool.name}" if pack else tool.name
                        clients[named] = client
                        server_of[named] = name
                        remote[named] = tool.name
                        schemas[named] = tool.input_schema
                        # an added pack's text, and council_coverage's link to the page
                        if (pack or name == "council") and "language" in (
                            tool.input_schema.get("properties", {})
                        ):
                            fills_language.add(named)
                        tools.append(
                            {
                                "type": "function",
                                "function": {
                                    "name": named,
                                    "description": label + (tool.description or ""),
                                    "parameters": tool.input_schema,
                                },
                            }
                        )
            except Exception as e:  # noqa: BLE001 - a server that cannot be reached
                log("error", "agent_servers", exception=type(e).__name__, detail=str(e))
                events.put_nowait(error("tools_unavailable"))
                return None

            # no prompt text about the tools of a skipped pack or council server
            conversation = [
                {
                    "role": "system",
                    "content": prompt(
                        [p for p in prompt_parts(servers) if p not in skipped]
                    )
                    if skipped
                    else system,
                },
            ] + [
                {"role": m["role"], "content": strip_markers(m["content"])}
                for m in messages
                if m.get("role") in ("user", "assistant")
            ]
            # in front of the question, the model's copy only: out of the system prompt, which
            # the chat template puts before the tools, a prefix that is cached only while fixed;
            # in the question itself, as some chat templates refuse two user turns in a row
            day = (
                f"Today is {today().isoformat()}. The website page is in "
                f"{'Dutch' if language == 'nl' else 'English'}."
            )
            asked = next(
                (m for m in reversed(conversation) if m["role"] == "user"), None
            )
            if asked:
                asked["content"] = f"{day}\n\n{asked['content']}"
            else:
                conversation.append({"role": "user", "content": day})
            calls = steps = 0
            titles: dict[tuple[str, str], str] = {}  # for the step labels
            text = ""
            nudged: set[str] = set()
            while True:
                if (
                    calls >= MAX_TOOL_CALLS
                ):  # without this, gpt-oss answers the last turn empty
                    conversation.append({"role": "system", "content": LAST_TURN})
                try:
                    message, usage = await model(
                        conversation, tools if calls < MAX_TOOL_CALLS else None
                    )
                except llm.ModelError as e:
                    log("error", "agent_model", detail=str(e))
                    events.put_nowait(error("model_unavailable"))
                    return None
                for key in usage:
                    trace["usage"][key] += usage[key]
                tool_calls = message.get("tool_calls") or []
                more = (
                    None
                    if tool_calls or calls >= MAX_TOOL_CALLS
                    else nudge(
                        str(messages[-1].get("content", "")),
                        trace["tool_calls"],
                        nudged,
                    )
                )
                if more:
                    nudged.add(more)
                    conversation.append({"role": "system", "content": more})
                    continue
                if not tool_calls or calls >= MAX_TOOL_CALLS:
                    text = message.get("content") or ""
                    break
                conversation.append(
                    {
                        "role": "assistant",
                        "content": message.get("content") or "",
                        "tool_calls": tool_calls,
                    }
                )
                for call in tool_calls:
                    name = call["function"]["name"]
                    calls += 1
                    raw = call["function"].get("arguments") or "{}"
                    try:  # some providers send the arguments as an object
                        args = raw if isinstance(raw, dict) else json.loads(raw)
                    except (TypeError, ValueError):
                        args = None
                    if isinstance(
                        args, dict
                    ):  # gpt-oss sends null for arguments it leaves out
                        args = {k: v for k, v in args.items() if v is not None}
                    if name not in clients or not isinstance(args, dict):
                        content = (
                            f"Error in {name}: unknown tool or arguments that are not a "
                            "JSON object. Correct the call."
                        )
                    elif calls > MAX_TOOL_CALLS:
                        content = "No more tool calls: answer with what you have."
                    else:
                        args = whole_numbers(args, schemas[name])
                        if name in fills_language:  # in the page language
                            args.setdefault("language", language)
                        steps += 1
                        events.put_nowait(
                            {
                                "type": "step",
                                "id": steps,
                                "label": step_label(
                                    remote[name],
                                    args,
                                    language,
                                    pack_of(server_of[name]),
                                    titles,
                                ),
                            }
                        )
                        content, whole = await _call(
                            clients[name], name, args, numbering, remote[name]
                        )
                        learn_titles(whole, titles)
                        events.put_nowait(
                            {
                                "type": "step_done",
                                "id": steps,
                                "outcome": step_outcome(remote[name], whole, language),
                            }
                        )
                        trace["tool_calls"].append(
                            {"tool": name, "args": args, "result": whole}
                        )
                    # the trace keeps the whole result for scoring; the model gets it cut
                    conversation.append(
                        {
                            "role": "tool",
                            "tool_call_id": call["id"],
                            "content": content[:MAX_RESULT_CHARS],
                        }
                    )

            def checked_answer(raw: str) -> tuple[str, list[dict], int, list[str]]:
                return finish(
                    raw,
                    numbering.sources,
                    numbering.texts,
                    numbering.unread,
                    user_text(messages),
                    language,
                    trace["tool_calls"],
                )

            finished = await in_language(model, text, checked_answer, language, trace)
            # a question about one party's vote gets no charts: they show all parties
            by_party = any(
                vote_tool(c["tool"]) in ("search_votes", "count_votes")
                and c["args"].get("party")
                # agreement compares parties with that party: all parties are the answer
                and c["args"].get("view") != "agreement"
                for c in trace["tool_calls"]
            )
            votes = (
                []
                if by_party
                else await votes_with_groups(
                    clients, remote, trace["tool_calls"], numbering, finished[1]
                )
            )
            return trace["raw"] or text, finished, votes  # raw is set by a rewrite

    task = asyncio.create_task(run())
    task.add_done_callback(lambda _: events.put_nowait(None))
    try:
        while (event := await events.get()) is not None:
            yield event
    finally:
        task.cancel()
        await asyncio.wait(
            [task]
        )  # unlike await task, does not raise the task's error here
        # every model call runs in the task, so this counts them all, also of a closed stream
        log("info", "agent_usage", request_id=request_id, **trace["usage"])
    try:
        done = task.result()
    except Exception as e:  # noqa: BLE001 - an odd model reply or a session that fails to close
        log("error", "agent_internal", exception=type(e).__name__, detail=str(e))
        yield error("internal")
        return
    if done is None:
        return

    trace["raw"], (checked, cited, trace["dropped"], trace["removed"]), votes = done
    for piece in re.findall(r"\S+\s*", checked):
        yield {"type": "text", "text": piece}
    yield {
        "type": "sources",
        "sources": cited,
        "votes": votes,
        "counts": cited_counts(trace["tool_calls"], numbering.sources, cited),
    }
    yield {"type": "done", "request_id": request_id}
