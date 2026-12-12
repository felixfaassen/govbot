"""govbot-facts: turns new laws and votes into short facts with their sources.

The flow is "Flows: Facts agent" in docs/architecture.md. Figures and sources come from the MCP
tools over HTTP, like any client; the laws index is read only for its refresh reports.
"""

import argparse
import asyncio
import json
import os
import re
import sqlite3
import sys
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack, closing, redirect_stdout
from datetime import UTC, date, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any, Self

from mcp.client import Client

from govbot.agent import chart_vote, default_servers, llm
from govbot.agent.citations import MARKER, Numbering, check, figures
from govbot.core import store as object_store
from govbot.core.config import load
from govbot.core.log import log
from govbot.facts import store

PER_DAY = 5
FACTS_KEY = "facts.sqlite"  # the object key of facts.sqlite in the store
CLOSE = 10  # a vote decided by this many seats or fewer is close
BACKFILL_DAYS = 7
RESCAN_DAYS = 2  # votes appear at the source a day or two after they were cast
MAX_RESULT_CHARS = 20_000
LAWS_TOOLS = {"search_laws", "get_law", "get_article"}
# words of a motion's subject that say nothing about it
STOP = {
    "aanvullende",
    "afschaffen",
    "behoud",
    "betreffende",
    "bijvoorbeeld",
    "daarbij",
    "gewijzigde",
    "invoering",
    "kabinet",
    "minister",
    "mogelijk",
    "mogelijkheden",
    "nadere",
    "onderzoek",
    "regering",
    "regels",
    "staatssecretaris",
    "uitvoering",
    "verbeteren",
    "verzoekt",
    "voorgesteld",
    "wetsvoorstel",
    "wijziging",
    "zorgen",
}
# a turn that reads out a motion's own text says nothing of its own
DICTUM = re.compile(
    r"verzoekt de regering|constaterende dat|overwegende dat|gaat over tot de orde"
)
ABBREVIATIONS = re.compile(r"\b(c\.s|o\.a|d\.w\.z|bijv|nr|art|e\.d|i\.p\.v|t\.o\.v)\.")

Call = Callable[[str, dict], Awaitable[dict | None]]
Write = Callable[[list[dict]], Awaitable[tuple[dict, dict]]]


class Tools:
    """The MCP servers as one `call`: a result with sources, or None for any failure."""

    def __init__(self, servers: dict[str, Any] | None = None):
        self.targets = servers or default_servers(unions=False)
        self.stack = AsyncExitStack()
        self.clients: dict[str, Client] = {}

    async def __aenter__(self) -> Self:
        for name, target in self.targets.items():
            self.clients[name] = await self.stack.enter_async_context(Client(target))
        return self

    async def __aexit__(self, *exc) -> None:
        await self.stack.aclose()

    async def call(self, tool: str, args: dict) -> dict | None:
        client = self.clients["laws" if tool in LAWS_TOOLS else "parliament"]
        try:
            result = await client.call_tool(tool, args)
        except Exception as e:  # noqa: BLE001 - any failure skips the candidate
            log("warning", "facts_tool_failed", tool=tool, exception=type(e).__name__)
            return None
        data = result.structured_content
        if result.is_error or not isinstance(data, dict) or not data.get("sources"):
            log("warning", "facts_tool_failed", tool=tool, args=args)
            return None
        return data


# --- state ----------------------------------------------------------------------------------


def state(db: sqlite3.Connection, key: str) -> str | None:
    row = db.execute("SELECT value FROM state WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def set_state(db: sqlite3.Connection, key: str, value: str) -> None:
    db.execute("INSERT OR REPLACE INTO state VALUES (?, ?)", (key, value))
    db.commit()


def known(db: sqlite3.Connection, candidate_id: str) -> bool:
    return bool(
        db.execute("SELECT 1 FROM candidates WHERE id = ?", (candidate_id,)).fetchone()
    )


def add(
    db: sqlite3.Connection,
    candidate_id: str,
    kind: str,
    day: str,
    margin: int | None,
    happened: str,
    results: list[dict],
) -> None:
    db.execute(
        "INSERT OR IGNORE INTO candidates (id, kind, day, margin, happened, results) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (
            candidate_id,
            kind,
            day,
            margin,
            happened,
            json.dumps(results, ensure_ascii=False),
        ),
    )
    db.commit()


# --- candidates -----------------------------------------------------------------------------


def consistent(outcome: str, yes: int, no: int) -> bool:
    """Adopted with more seats for than against, or rejected without; the source holds a
    few votes whose outcome contradicts the seats it lists, and those are left out."""
    return (outcome == "adopted" and yes > no) or (outcome == "rejected" and yes <= no)


def wanted(vote: dict) -> bool:
    """A vote on a bill, or a close vote, that was decided."""
    seats = vote["for"] + vote["against"]
    return (
        consistent(vote["outcome"], vote["for"], vote["against"])
        and seats > 0
        and (
            vote["case"]["type"] == "bill"
            or abs(vote["for"] - vote["against"]) <= CLOSE
        )
    )


async def collect_votes(
    db: sqlite3.Connection, call: Call, date_from: date, date_to: date, day: str | None
) -> bool:
    """Store the wanted votes cast between the dates; `day` None files each under its own date.
    Returns whether every tool call succeeded."""
    offset: int | None = 0
    ok = True
    while offset is not None:
        page = await call(
            "search_votes",
            {
                "date_from": date_from.isoformat(),
                "date_to": date_to.isoformat(),
                "limit": 50,
                "offset": offset,
            },
        )
        if page is None:
            return False
        for vote in page["results"]:
            candidate_id = f"vote:{vote['vote_id']}"
            if not wanted(vote) or known(db, candidate_id):
                continue
            full = await call("get_vote", {"vote_id": vote["vote_id"]})
            if full is None:
                ok = False
                continue
            margin = abs(full["totals"]["for"] - full["totals"]["against"])
            add(
                db,
                candidate_id,
                "vote",
                day or full["date"],
                margin,
                full["date"],
                [full],
            )
        offset = page["next_offset"]
    return ok


def reports(laws_index: Path, after: str) -> list[tuple[str, dict, str]]:
    """Each refresh report after `after`, with the day of the report before it (its own day for
    the first)."""
    if not laws_index.is_file():
        return []
    with closing(
        sqlite3.connect(f"file:{laws_index.resolve()}?mode=ro", uri=True)
    ) as db:
        rows = db.execute(
            "SELECT refreshed_at, report_json FROM index_reports ORDER BY refreshed_at"
        ).fetchall()
    out, previous = [], None
    for refreshed_at, report in rows:
        if refreshed_at > after:
            out.append(
                (refreshed_at, json.loads(report), (previous or refreshed_at)[:10])
            )
        previous = refreshed_at
    return out


async def collect_laws(
    db: sqlite3.Connection,
    call: Call,
    laws_index: Path,
    after: str,
    day: str | None,
    tz,
) -> str:
    """Store laws that came into force from the reports after `after`; returns the newest report
    fully handled, so a failed call is tried again next run."""
    handled = after
    for refreshed_at, report, since in reports(laws_index, after):
        for law_id in report.get("laws_added", []):
            if known(db, f"law:{law_id}"):
                continue
            law = await call("get_law", {"law_id": law_id})
            if law is None:
                return handled
            if law["version_date"] >= since:
                law = {k: v for k, v in law.items() if k != "contents"}
                own = (
                    datetime.fromisoformat(refreshed_at)
                    .astimezone(tz)
                    .date()
                    .isoformat()
                )
                add(
                    db,
                    f"law:{law_id}",
                    "law",
                    day or own,
                    None,
                    law["version_date"],
                    [law],
                )
        handled = refreshed_at
    return handled


def subject(title: str) -> set[str]:
    """The distinctive words of what a motion is about: its title after "over"."""
    about = title.split(" over ", 1)[1] if " over " in title else title
    return {
        w for w in re.findall(r"\w+", about.lower()) if len(w) >= 6 and w not in STOP
    }


def subject_words(title: str) -> list[str]:
    """The two longest distinctive words of what a motion is about."""
    return sorted(subject(title), key=lambda w: (-len(w), w))[:2]


async def find_speech(call: Call, vote: dict) -> dict | None:
    """A turn in the vote's debate by a member of a party that voted for or against, whose
    passage names the motion's subject; the search result cut to that turn."""
    report_id = (vote.get("debate") or {}).get("report_id")
    words = subject_words(vote["case"]["title"])
    if not report_id or not words:
        return None
    positions = {p["party"]: p["position"] for p in vote["parties"]}
    for word in words:
        found = await call(
            "search_speeches", {"report_id": report_id, "query": word, "limit": 20}
        )
        for turn in (found or {}).get("results", []):
            passage = turn["passage"].lower()
            if (
                turn["role"] is None
                and turn["date"] <= vote["date"]
                and positions.get(turn["party"]) in ("for", "against")
                and any(w in passage for w in words)
                and not DICTUM.search(passage)
            ):
                return found | {"results": [turn], "total": 1, "next_offset": None}
    return None


def ranked(db: sqlite3.Connection, day: str) -> list[sqlite3.Row]:
    """New laws first, then the smallest margin, then the newest; a speech after its vote."""
    rows = db.execute(
        "SELECT * FROM candidates WHERE day = ? AND status = 'new'", (day,)
    ).fetchall()
    rows.sort(key=lambda r: (r["happened"], r["kind"] != "speech"), reverse=True)
    rows.sort(key=lambda r: (r["kind"] != "law", r["margin"] or 0))
    return rows


# --- writing --------------------------------------------------------------------------------


def prompt(name: str = "facts.md") -> str:
    # shortcut: prompts/ sits next to src/ and is not in the wheel; GOVBOT_PROMPTS overrides
    folder = Path(
        os.environ.get("GOVBOT_PROMPTS")
        or Path(__file__).resolve().parents[3] / "prompts"
    )
    return (folder / name).read_text(encoding="utf-8")


def sentences(text: str) -> list[str]:
    """The sentences of a text; a marker or a closing quote after the stop stays with it."""
    protected = ABBREVIATIONS.sub(lambda m: m.group(0).replace(".", "\0"), text)
    return [
        s for s in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9“\"‘'])", protected.strip()) if s
    ]


# words that link a vote to what was said, or that leave English in the Dutch text
LINKS = re.compile(
    r"\b(omdat|daarom|dat is de reden|dit verklaart|ten grondslag|because|therefore|"
    r"which explains|the reason)\b",
    re.IGNORECASE,
)
ENGLISH = re.compile(
    r"\b(the|and|motion|amendment|vote|votes|voted|house|adopted|rejected|passed|"
    r"adopteerde|adopteren|geadopteerd)\b",
    re.IGNORECASE,
)
# present tense, a misspelt past tense and "stemde ... aan" for an outcome
TENSE = re.compile(
    r"\b(neemt|verwerpt|verwierpt|stemt)\b|\bstemde\b[^.]*\baan\b", re.IGNORECASE
)
# "het Kostić-c.s." for "de motie van Kostić c.s."
SUBMITTER = re.compile(r"\w-c\.s\.")
# the outcome weighed against the cabinet's advice, which a fixed sentence reports instead
ADVICE = re.compile(
    r"\b(advies|ontraden|oordeel kamer|ondanks|advice|advised|despite)\b", re.IGNORECASE
)
ONE_MEMBER = re.compile(r"\bLid\s+[A-Z]")  # how the source names a one-member group


def written(language: dict, numbering: Numbering, lang: str) -> dict | str:
    """One language of a fact, checked: a headline, one or two sentences that each cite a
    source, and no number the cited results do not hold. The reason it fails, as text,
    otherwise."""
    # gpt-oss writes non-breaking hyphens, which some fonts and screen readers stumble on
    headline = MARKER.sub("", str(language.get("headline") or "")).strip()
    headline = headline.replace("\u2011", "-")
    text = str(language.get("text") or "").replace("\u2011", "-")
    text = re.sub(r"\.\s*((?:\[\d+\])+)", r" \1.", text)  # "tegen. [1]" as "tegen [1]."
    # the agent's check, with the results each source came with: a claim without its source
    # or with a number its sources do not hold is removed
    text, cited, dropped, removed = check(text, numbering.sources, numbering.texts)
    held = set().union(
        *(figures(numbering.texts.get(s["n"], ""), words=True) for s in cited)
    )
    parts = sentences(text)
    both = headline + " " + text
    for failed, reason in [
        (not headline or len(headline) > 120, "headline missing or too long"),
        (not cited or dropped, "no source, or a marker that points to none"),
        (bool(removed), "a claim without its source or with a number it does not hold"),
        (not 1 <= len(parts) <= 2, "not one or two sentences"),
        (not all(MARKER.search(p) for p in parts), "a sentence without a marker"),
        (not figures(headline) <= held, "a number in the headline the sources lack"),
        (bool(LINKS.search(both)), "a causal link"),
        (
            lang == "nl" and bool(ENGLISH.search(both)),
            "English words in the Dutch text",
        ),
        (bool(ONE_MEMBER.search(both)), "a one-member group named as a party"),
        (bool(re.search(r"\b(\w+)\s+\1\b", both)), "a doubled word"),
        (lang == "nl" and bool(SUBMITTER.search(both)), "a garbled submitter name"),
        (
            lang == "nl" and bool(TENSE.search(both)),
            "not the past tense aangenomen/verworpen",
        ),
        (
            bool(ADVICE.search(both)),
            "the cabinet's appreciation, which Govbot adds itself",
        ),
    ]:
        if failed:
            return f"{lang}: {reason}"
    return {
        "headline": headline,
        "text": text,
        "sources": [
            {k: s[k] for k in ("n", "title", "publisher", "date", "url")} for s in cited
        ],
    }


QUESTION = {
    "nl": "Vertel me meer over: {}",
    "en": "Tell me more about: {}",
}


# the cabinet's appreciation in a fixed sentence, so it reports the advice and never weighs
# the outcome against it; {} is the motion or the amendment
APPRECIATION = {
    "Ontraden": ("Het kabinet had {} ontraden.", "The cabinet had advised against {}."),
    "Oordeel Kamer": (
        "Het kabinet had het oordeel over {} aan de Kamer gelaten.",
        "The cabinet had left {} to the judgement of the House.",
    ),
    "Ontijdig": (
        "Het kabinet had {} ontijdig genoemd.",
        "The cabinet had called {} premature.",
    ),
    "Overbodig": (
        "Het kabinet had {} overbodig genoemd.",
        "The cabinet had called {} unnecessary.",
    ),
}
HOLD_OVER = (
    "Het kabinet had gevraagd {} aan te houden.",
    "The cabinet had asked for {} to be held over.",
)
APPRECIATION |= {
    "Verzocht motie aan te houden": HOLD_OVER,
    "Verzocht aan te houden": HOLD_OVER,
}
CASE_WORD = {
    "motion": ("de motie", "the motion"),
    "amendment": ("het amendement", "the amendment"),
}


def with_appreciation(fact: dict, vote: dict, lang: str) -> dict:
    """The fact with one sentence on the cabinet's appreciation of the motion or amendment,
    cited to the vote, when the source gives one."""
    case = vote.get("case") or {}
    value = case.get("appreciation")
    if not value or case.get("type") not in CASE_WORD:
        return fact
    i = 0 if lang == "nl" else 1
    word = CASE_WORD[case["type"]][i]
    if value in APPRECIATION:
        sentence = APPRECIATION[value][i].format(word)
    else:  # a value the table does not know, quoted as the source gives it
        sentence = (
            f"Het oordeel van het kabinet over {word}: “{value}”."
            if i == 0
            else f"The cabinet's appreciation of {word}: “{value}” (in Dutch)."
        )
    source = vote["sources"][vote["source"]]
    sources = list(fact["sources"])
    n = next((s["n"] for s in sources if s["url"] == source["url"]), None)
    if n is None:
        n = len(sources) + 1
        sources.append(
            {"n": n} | {k: source[k] for k in ("title", "publisher", "date", "url")}
        )
    return fact | {
        "text": f"{fact['text']} {sentence[:-1]} [{n}].",
        "sources": sources,
    }


MONTHS = {
    "nl": [
        "januari",
        "februari",
        "maart",
        "april",
        "mei",
        "juni",
        "juli",
        "augustus",
        "september",
        "oktober",
        "november",
        "december",
    ],
    "en": [
        "January",
        "February",
        "March",
        "April",
        "May",
        "June",
        "July",
        "August",
        "September",
        "October",
        "November",
        "December",
    ],
}
# "Gewijzigde motie van de leden A en B ter vervanging van nr. 3 over ... (t.v.v. ...)"
CASE_TITLE = re.compile(
    r"^(?P<changed>(?:Nader )?[Gg]ewijzigde? )?(?P<kind>[Mm]otie|[Aa]mendement) van "
    r"(?:het lid |de leden |het )?(?P<names>.+?)(?: ter vervanging van nr\. \d+)?"
    r"(?: over (?P<subject>.+?))?\s*(?:\(?t\.v\.v\..*)?$"
)
# a bill's short title in brackets at the end, such as "(Belastingplan 2027)"
SHORT_TITLE = re.compile(r"\((?!Trb\.|Stb\.|t\.v\.v\.)([^()]+)\)\s*$")
# finite verbs, which make a subject a sentence
FINITE = re.compile(
    r"\b(is|zijn|was|waren|wordt|worden|werd|werden|heeft|hebben|had|hadden|nam|namen|"
    r"verwierp|verwierpen|stemde|stemden|keurde|keurden|neemt|verwerpt|verwerpte|"
    r"are|were|has|have|adopted|rejected|voted|approved)\b",
    re.IGNORECASE,
)


# a case reference in brackets: "(32852, nr. 372)", "(37020-XXIII, nr. 34)", "(Trb. 2024, 68)"
REFERENCE = re.compile(r"\s*\((?:[^()]*\bnr\.|\d{5}|Trb\.|Stb\.)[^()]*\)")


def shortened(subject: str, size: int = 60) -> str:
    """The subject cut at a word boundary to about `size` characters."""
    if len(subject) <= size:
        return subject
    return subject[:size].rsplit(" ", 1)[0].rstrip(",;:") + " …"


def title_parts(case: dict) -> dict:
    """Who submitted the motion or amendment and what it is about, as its title gives them;
    for a bill, its short title."""
    title = " ".join(str(case.get("title") or "").split())
    match = CASE_TITLE.match(title)
    if match:
        return {
            "changed": bool(match["changed"]),
            # the source doubles a word now and then: "Van der Plas Plas"
            "names": re.sub(r"\b(\w+) \1\b", r"\1", match["names"]),
            "subject": REFERENCE.sub("", match["subject"] or "") or None,
        }
    short = SHORT_TITLE.search(title)
    plain = REFERENCE.sub("", title)
    return {
        "short": short[1] if short else None,
        "subject": plain[:1].lower() + plain[1:],
    }


def subject_ok(subject: object, title: str, lang: str) -> bool:
    """A short noun phrase the model made of the case title: no sentence, no figure or word
    of its own, and none of the words the fact checks reject."""
    if not isinstance(subject, str):
        return False
    words = subject.split()
    plain = title.lower()
    return (
        2 <= len(words) <= 12
        and len(subject) <= 90
        and "[" not in subject
        and set(re.findall(r"\d+", subject)) <= set(re.findall(r"\d+", title))
        and all(w.lower() in plain for w in FINITE.findall(subject))
        and not LINKS.search(subject)
        and not ADVICE.search(subject)
        and (
            lang == "en"
            or (
                not ENGLISH.search(subject)
                # the Dutch subject keeps the title's own words
                and all(
                    w.lower() in plain for w in re.findall(r"[^\W\d_]{5,}", subject)
                )
            )
        )
    )


async def subjects(case: dict, write: Write) -> dict[str, str | None]:
    """The model's short subject of the case in both languages; None where it fails."""
    message, _ = await write(
        [
            {"role": "system", "content": prompt("subject.md")},
            {"role": "user", "content": f"Title: {case.get('title') or ''}"},
        ]
    )
    raw = re.sub(r"^```(?:json)?|```$", "", (message.get("content") or "").strip())
    try:
        answer = json.loads(raw.strip())
    except ValueError:
        answer = None
    answer = answer if isinstance(answer, dict) else {}
    found = {}
    for lang in ("nl", "en"):
        subject = answer.get(lang)
        if isinstance(subject, str):
            subject = subject.strip().rstrip(".").replace("\u2011", "-")
        ok = subject_ok(subject, str(case.get("title") or ""), lang)
        found[lang] = subject if ok else None
        if not ok:
            log("info", "facts_subject_rejected", lang=lang, subject=subject)
    # one language's subject alone would make the two facts differ
    return found if all(found.values()) else {"nl": None, "en": None}


def vote_fact(vote: dict, subject: dict[str, str | None]) -> dict:
    """The fact on a vote, in both languages, written from the vote's own data: the model
    gives at most the subject."""
    case = vote["case"]
    parts = title_parts(case)
    adopted = vote["outcome"] == "adopted"
    day = date.fromisoformat(vote["date"][:10])
    yes, no = vote["totals"]["for"], vote["totals"]["against"]
    source = vote["sources"][vote["source"]]
    sources = [{"n": 1} | {k: source[k] for k in ("title", "publisher", "date", "url")}]
    names = parts.get("names")
    first = names and re.split(r" en | c\.s\.", names)[0]
    short = first and first + (" c.s." if first != names else "")
    fact = {}
    for lang in ("nl", "en"):
        nl = lang == "nl"
        # a bill with a short title is named by it, which says what it is about
        about = None if parts.get("short") else subject[lang]
        title_subject = parts["subject"] and (
            parts["subject"] if nl else f"“{parts['subject']}”"
        )
        if case["type"] in CASE_WORD:
            word = CASE_WORD[case["type"]][0 if nl else 1]
            if parts.get("changed"):
                word = (
                    word.replace("de ", "de gewijzigde ")
                    .replace("het ", "het gewijzigde ")
                    .replace("the ", "the amended ")
                )
            noun = word.split()[-1]
            if names:
                who = names if nl else names.replace(" en ", " and ")
                named = f"{word} van {who}" if nl else f"{word} by {who}"
                head = f"{noun}-{short}" if nl else f"{noun} by {short}"
            else:  # a title the pattern does not know: name the case by it
                title = " ".join(str(case.get("title") or "").split())
                named, head = f"{word} “{title}”", f"{noun} “{shortened(title)}”"
                title_subject = None
        else:
            bill = "het wetsvoorstel" if nl else "the bill"
            named = f"{bill} {parts['short']}" if parts.get("short") else bill
            head = named.split(" ", 1)[1]
            title_subject = None if parts.get("short") else title_subject
        over = " over " if nl else " on "
        text_subject = about or title_subject
        named_full = named + (over + text_subject if text_subject else "")
        when = f"{day.day} {MONTHS[lang][day.month - 1]} {day.year}"
        if nl:
            text = (
                f"De Tweede Kamer heeft op {when} {named_full} "
                f"{'aangenomen' if adopted else 'verworpen'}, "
                f"met {yes} stemmen voor en {no} tegen [1]."
            )
            headline = f"Kamer {'nam' if adopted else 'verwierp'} {head}"
        else:
            text = (
                f"On {when} the House of Representatives "
                f"{'adopted' if adopted else 'rejected'} {named_full}, "
                f"by {yes} votes to {no} [1]."
            )
            headline = f"House {'adopted' if adopted else 'rejected'} {head}"
        if about and len(headline) + len(about) < 110:
            headline += over + about
        elif title_subject:  # the title's own subject, shortened
            cut = shortened(parts["subject"])
            headline += over + (cut if nl else f"“{cut}”")
        if nl and adopted:
            headline += " aan"
        checked = {"headline": headline, "text": text, "sources": sources}
        checked = with_appreciation(checked, vote, lang)
        fact[lang] = checked | {"question": QUESTION[lang].format(headline)}
    fact["vote"] = chart_vote(vote)  # what the website's chart draws, in both languages
    return fact


async def write_fact(candidate: sqlite3.Row, write: Write, today: date) -> dict | str:
    """The fact in both languages, or the reason the model's text fails the checks.
    A model that cannot be reached raises llm.ModelError."""
    results = json.loads(candidate["results"])
    if candidate["kind"] == "vote":
        return vote_fact(results[0], await subjects(results[0]["case"], write))
    numbering = Numbering()
    shown = [
        json.dumps(numbering.number(r), ensure_ascii=False)[:MAX_RESULT_CHARS]
        for r in results
    ]
    message, _ = await write(
        [
            {"role": "system", "content": prompt()},
            {
                "role": "user",
                "content": f"Today is {today.isoformat()}. Kind of fact: {candidate['kind']}.\n"
                "Tool results:\n" + "\n".join(shown),
            },
        ]
    )
    raw = re.sub(
        r"^```(?:json)?|```$", "", (message.get("content") or "").strip()
    ).strip()
    try:
        answer = json.loads(raw)
    except ValueError:
        answer = None
    if not isinstance(answer, dict):
        return "the model's answer is not a JSON object"
    fact = {}
    for lang in ("nl", "en"):
        part = answer.get(lang)
        checked = (
            written(part, numbering, lang)
            if isinstance(part, dict)
            else f"{lang}: missing"
        )
        if isinstance(checked, str):
            return checked
        fact[lang] = checked | {"question": QUESTION[lang].format(checked["headline"])}
    return fact


def submitters(title: str) -> str:
    """Who submitted a motion or amendment: "het lid Jansen" in "Motie van het lid Jansen over"."""
    match = re.search(r" van (?:het lid|de leden) (.+?)(?: c\.s\.)? over ", title)
    return match.group(1) if match else ""


def duplicate(db: sqlite3.Connection, candidate: sqlite3.Row) -> str | None:
    """A vote published that day on a motion by the same members about the same subject."""
    if candidate["kind"] != "vote":
        return None
    title = json.loads(candidate["results"])[0]["case"]["title"]
    who, words = submitters(title), {w[:8] for w in subject(title)}
    if not who:
        return None
    for row in db.execute(
        "SELECT id, results FROM candidates WHERE day = ? AND kind = 'vote' "
        "AND status = 'published'",
        (candidate["day"],),
    ):
        other = json.loads(row["results"])[0]["case"]["title"]
        if submitters(other) == who and words & {w[:8] for w in subject(other)}:
            return row["id"]
    return None


def speeches() -> bool:
    """Speech facts only with GOVBOT_FACTS_SPEECHES on: the turns found were mostly questions."""
    return os.environ.get("GOVBOT_FACTS_SPEECHES", "").lower() in {
        "1",
        "true",
        "on",
        "yes",
    }


async def publish_day(
    db: sqlite3.Connection, day: str, call: Call, write: Write, today: date
) -> None:
    """Publish the best-ranked candidates of `day` until it has PER_DAY facts."""
    while True:
        count = db.execute(
            "SELECT count(*) FROM facts WHERE day = ?", (day,)
        ).fetchone()[0]
        best = ranked(db, day)[:1] if count < PER_DAY else []
        if not best:
            return
        candidate = best[0]
        twin = duplicate(db, candidate)
        try:
            fact = (
                f"same member and subject as {twin}"
                if twin
                else await write_fact(candidate, write, today)
            )
        except llm.ModelError:
            raise
        except Exception as e:  # noqa: BLE001 - one bad candidate never blocks the day
            log("warning", "facts_write_failed", id=candidate["id"], error=repr(e))
            fact = f"an error while writing: {e!r}"
        if isinstance(fact, str):
            log("info", "facts_rejected", id=candidate["id"], reason=fact)
            db.execute(
                "UPDATE candidates SET status = 'rejected', reason = ? WHERE id = ?",
                (fact, candidate["id"]),
            )
            db.commit()
            continue
        db.execute(
            "INSERT INTO facts VALUES (?, ?, ?, ?, ?)",
            (
                candidate["id"],
                candidate["kind"],
                day,
                datetime.now(UTC).isoformat(),
                json.dumps(fact, ensure_ascii=False),
            ),
        )
        db.execute(
            "UPDATE candidates SET status = 'published' WHERE id = ?",
            (candidate["id"],),
        )
        db.commit()
        log("info", "facts_published", id=candidate["id"], day=day)
        if candidate["kind"] == "vote" and speeches():
            vote = json.loads(candidate["results"])[0]
            speech = await find_speech(call, vote)
            if speech is not None:
                add(
                    db,
                    f"speech:{vote['vote_id']}",
                    "speech",
                    day,
                    candidate["margin"],
                    candidate["happened"],
                    [vote, speech],
                )


# --- a run ----------------------------------------------------------------------------------


async def run(
    db: sqlite3.Connection,
    call: Call,
    write: Write,
    today: date,
    laws_index: Path,
    tz,
    days: int = BACKFILL_DAYS,
) -> None:
    """One run. An empty database starts with a look back over `days` days, each filed under
    its own day; later runs file what they find under today."""
    backfill = state(db, "votes_through") is None
    first = today - timedelta(days=days - 1)
    day = None if backfill else today.isoformat()

    since = today - timedelta(days=RESCAN_DAYS) if not backfill else first
    if not backfill:
        since = min(since, date.fromisoformat(state(db, "votes_through")))
    if await collect_votes(db, call, since, today, day):
        set_state(db, "votes_through", today.isoformat())
    elif backfill:  # keep the look back's start, so the next run fills the gap
        set_state(db, "votes_through", first.isoformat())

    after = state(db, "laws_through") or (
        datetime.combine(first, datetime.min.time(), tz).astimezone(UTC).isoformat()
        if backfill
        else ""
    )
    set_state(
        db, "laws_through", await collect_laws(db, call, laws_index, after, day, tz)
    )

    # every day of the window that still holds unpublished candidates, oldest first, so a
    # look back whose publishing failed is finished by a later run
    waiting = {
        r[0]
        for r in db.execute(
            "SELECT DISTINCT day FROM candidates WHERE status = 'new' AND day >= ?",
            (first.isoformat(),),
        )
    }
    usage = {"prompt_tokens": 0, "completion_tokens": 0, "cached_tokens": 0}

    async def counted(messages: list[dict]) -> tuple[dict, dict]:
        message, used = await write(messages)
        for key in usage:
            usage[key] += used.get(key, 0)
        return message, used

    try:
        for day in sorted(waiting | {today.isoformat()}):
            await publish_day(db, day, call, counted, today)
    except llm.ModelError as e:
        log("error", "facts_model", detail=str(e))
    finally:
        log("info", "facts_usage", **usage)


def _title(results: list[dict]) -> str:
    first = results[0] if results else {}
    return (first.get("case") or {}).get("title") or first.get("title") or ""


def dump(db: sqlite3.Connection) -> dict:
    """Candidates and facts as JSON, for a review before anything is published."""
    return {
        "candidates": [
            {
                k: r[k]
                for k in ("id", "kind", "day", "margin", "happened", "status", "reason")
            }
            | {"title": _title(json.loads(r["results"]))}
            for r in db.execute("SELECT * FROM candidates ORDER BY day, id")
        ],
        "facts": [
            {"id": r["id"], "kind": r["kind"], "day": r["day"], **json.loads(r["fact"])}
            for r in db.execute("SELECT * FROM facts ORDER BY day, published_at")
        ],
    }


RETRY = (
    60  # seconds before the first retry of a failed run; it doubles up to the interval
)


def leaves(error: BaseException) -> list[BaseException]:
    """The exceptions inside an exception group, which the MCP client raises from its tasks."""
    if isinstance(error, BaseExceptionGroup):
        return [leaf for e in error.exceptions for leaf in leaves(e)]
    return [error]


async def repeat(
    once: Callable[[], Awaitable[None]],
    every: int | None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> None:
    """Run `once`, then again every `every` seconds; once only without `every`. A failed run,
    such as one that starts before the servers listen, is tried again sooner."""
    failures = 0
    while True:
        try:
            await once()
            failures = 0
        except Exception as e:  # noqa: BLE001 - a failed run is tried again
            failures += 1
            for leaf in leaves(e):
                log(
                    "error",
                    "facts_run_failed",
                    exception=type(leaf).__name__,
                    detail=str(leaf),
                )
        if not every:
            return
        await sleep(min(every, RETRY * 2 ** (failures - 1)) if failures else every)


def main() -> None:
    parser = argparse.ArgumentParser(prog="govbot-facts", description=__doc__)
    parser.add_argument("--country", required=True)
    parser.add_argument(
        "--every", type=int, help="run again after this many seconds, until stopped"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="look back over --days in memory and print candidates and facts as JSON",
    )
    parser.add_argument("--days", type=int, default=BACKFILL_DAYS)
    args = parser.parse_args()
    try:
        once = runner(args.country, args.days, upload=not args.dry_run)
    except llm.ModelError as e:
        raise SystemExit(f"govbot-facts: {e}") from None

    if args.dry_run:
        with closing(store.connect(":memory:")) as db:
            with redirect_stdout(sys.stderr):  # the log lines; stdout is the JSON alone
                asyncio.run(once(db))
            print(json.dumps(dump(db), ensure_ascii=False, indent=2))
        return

    asyncio.run(forever(once, args.every))


def runner(
    country: str,
    days: int = BACKFILL_DAYS,
    servers: dict[str, Any] | None = None,
    upload: bool = True,
    fetch_index: bool = True,
) -> Callable[[sqlite3.Connection], Awaitable[None]]:
    """One run against `servers` (default_servers() without them). With the store set, it
    first fetches the laws index (unless `fetch_index` is off, for a process that follows
    it already) and afterwards uploads facts.sqlite (when `upload`). Raises llm.ModelError
    when the model is not configured."""
    config = load(country)
    laws_index = Path(config.section("laws")["index"]["path"])
    write = partial(llm.chat, llm.settings("FACTS"))
    remote = object_store.Store.from_env()

    async def once(db: sqlite3.Connection) -> None:
        if (
            remote and fetch_index
        ):  # the laws index is read only; a failed download fails the run
            for local, key in object_store.index_files(config, "laws"):
                remote.download(local, key)
        async with Tools(servers) as tools:
            await run(
                db, tools.call, write, config.today(), laws_index, config.tz, days
            )
        if remote and upload:
            # the facts agent is the only writer of facts.sqlite: see store.synced
            remote.upload(store.path(), FACTS_KEY)

    return once


async def forever(
    once: Callable[[sqlite3.Connection], Awaitable[None]], every: int | None
) -> None:
    remote = object_store.Store.from_env()
    if remote:
        remote.download(store.path(), FACTS_KEY)
    with closing(store.connect(store.path())) as db:
        await repeat(partial(once, db), every)
