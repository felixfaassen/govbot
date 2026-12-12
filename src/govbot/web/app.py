"""govbot-web: the website with the chat, in Dutch and English.

Conversations live in the visitor's browser: each request carries the conversation so far in a
hidden field, and the server keeps none of it. Logs never hold question text.
"""

import argparse
import functools
import hashlib
import importlib
import ipaddress
import json
import math
import os
import re
import secrets
import time
import unicodedata
import uuid
from collections import deque
from collections.abc import AsyncIterator, Callable
from datetime import date, timedelta
from pathlib import Path

import httpx
import uvicorn
import yaml
from jinja2 import Environment, FileSystemLoader, select_autoescape
from markdown_it import MarkdownIt
from markupsafe import Markup, escape
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import (
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    StreamingResponse,
)
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from govbot.agent import default_servers, pack_of
from govbot.core import config as country_config
from govbot.core import store as object_store
from govbot.core.errors import GovbotError
from govbot.core.log import log
from govbot.facts import FACTS_KEY, MONTHS, store
from govbot.servers import council as council_server
from govbot.web.counts import clean_counts, figure
from govbot.web.text import TEXT

LANGUAGES = ("nl", "en")
PAGES = ("facts", "sources", "developers", "about", "sponsors", "new")
MAX_QUESTION = 1000
MAX_QUERY = 100  # the councils page's search
MAX_HISTORY_MESSAGES = 40
MAX_HISTORY_BYTES = 200_000
HERE = Path(__file__).resolve().parent


def design_dir() -> Path:
    # shortcut: design/ sits next to src/ and is not in the wheel; GOVBOT_DESIGN overrides
    return Path(os.environ.get("GOVBOT_DESIGN") or HERE.parents[2] / "design")


# --- the visitor and the limit -------------------------------------------------------------


def trusted_proxies() -> list:
    raw = os.environ.get("GOVBOT_TRUSTED_PROXIES", "")
    return [ipaddress.ip_network(p.strip()) for p in raw.split(",") if p.strip()]


def from_proxy(request: Request, trusted: list) -> bool:
    peer = request.client.host if request.client else ""
    try:
        return any(ipaddress.ip_address(peer) in net for net in trusted)
    except ValueError:
        return False


_warned_untrusted = False


def client_ip(request: Request, trusted: list) -> str:
    """When the peer is a trusted proxy, the rightmost X-Forwarded-For entry outside the trusted
    networks (the leftmost if all are trusted), else the peer."""
    peer = request.client.host if request.client else ""
    forwarded = request.headers.get("x-forwarded-for")
    if not forwarded:
        return peer
    if not from_proxy(request, trusted):
        global _warned_untrusted
        if not _warned_untrusted:  # once per process; the peer is a proxy, no visitor
            _warned_untrusted = True
            log("warning", "untrusted_proxy", peer=peer)
        return peer
    hops = [h.strip() for h in forwarded.split(",")]
    for hop in reversed(hops):
        try:
            if not any(ipaddress.ip_address(hop) in net for net in trusted):
                return hop
        except ValueError:
            return hop  # no IP address: untrusted, and left of the real client
    return hops[0]


def public_origin(request: Request, trusted: list) -> str:
    """GOVBOT_PUBLIC_URL, else this request's origin with the scheme a trusted proxy forwards
    (TLS ends at the proxy), for the addresses the developers page shows."""
    if setting := os.environ.get("GOVBOT_PUBLIC_URL"):
        return setting.rstrip("/")
    origin = str(request.base_url).rstrip("/")
    proto = request.headers.get("x-forwarded-proto", "").split(",")[-1].strip()
    if from_proxy(request, trusted) and proto in ("http", "https"):
        origin = proto + origin[origin.index(":") :]
    return origin


class Limit:
    """Uses per visitor per window (seconds), keyed by a salted hash of the IP, in memory."""

    def __init__(self, per: int, window: int = 3600):
        self.per, self.window = per, window
        self.salt = secrets.token_bytes(16)
        self.seen: dict[str, deque] = {}

    def _times(self, ip: str, now: float) -> deque:
        if len(self.seen) > 10_000:
            self.seen = {
                k: v for k, v in self.seen.items() if v and v[-1] > now - self.window
            }
        key = hashlib.sha256(self.salt + ip.encode()).hexdigest()
        times = self.seen.setdefault(key, deque())
        while times and times[0] <= now - self.window:
            times.popleft()
        return times

    def wait(self, ip: str, n: int = 1, now: float | None = None) -> float:
        """Seconds until n more uses fit, 0 when they fit now."""
        now = time.monotonic() if now is None else now
        times = self._times(ip, now)
        over = len(times) + n - self.per
        if over <= 0:
            return 0
        if n > self.per:
            return self.window
        return times[over - 1] + self.window - now

    def allow(self, ip: str, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        times = self._times(ip, now)
        if len(times) >= self.per:
            return False
        times.append(now)
        return True


# --- the public MCP endpoints ----------------------------------------------------------------

MAX_MCP_BODY = 1_000_000
MCP_REQUEST_HEADERS = (
    "content-type",
    "accept",
    "mcp-session-id",
    "mcp-protocol-version",
    "last-event-id",
)
MCP_RESPONSE_HEADERS = ("content-type", "mcp-session-id", "cache-control")
OVER_LIMIT = {
    "error": "rate_limited",
    "message": "The public Govbot endpoints are for individual use. To build Govbot into a "
    "product or service, host the servers yourself.",
    "self_hosting": "/developers/self-hosting",
}


def tool_calls(body: bytes) -> int:
    """The tools/call messages in a JSON-RPC body, a single message or a batch; the only
    messages the public limit counts."""
    try:
        data = json.loads(body)
    except ValueError:
        return 0
    messages = data if isinstance(data, list) else [data]
    return sum(
        isinstance(m, dict) and m.get("method") == "tools/call" for m in messages
    )


# --- the conversation ------------------------------------------------------------------------


def safe_url(url: object) -> str:
    return url if isinstance(url, str) and re.match(r"https?://", url) else ""


def clean_sources(sources: object) -> list[dict]:
    if not isinstance(sources, list):
        return []
    out = []
    for s in sources:
        if isinstance(s, dict) and isinstance(s.get("n"), int):
            out.append(
                {
                    "n": s["n"],
                    "title": str(s.get("title") or ""),
                    "publisher": str(s.get("publisher") or ""),
                    "date": str(s.get("date") or ""),
                    "url": safe_url(s.get("url")),
                }
            )
    return out


MAX_CHARTS = 3
POSITIONS = ("for", "against", "abstain", "not_participating")


def count(value: object) -> int:
    return value if isinstance(value, int) and 0 <= value <= 1000 else 0


def clean_group(g: dict, seats: bool) -> dict:
    party = {"party": str(g.get("party") or "")}
    if seats:
        return party | {p: count(g.get(p)) for p in POSITIONS}
    return party | {"position": g.get("position")}


def clean_votes(votes: object) -> list[dict]:
    """The votes to chart, from the agent, a fact or the visitor's history. A vote without
    seats per group (`seats` false) keeps only each group's position."""
    if not isinstance(votes, list):
        return []
    out = []
    for v in votes[:MAX_CHARTS]:
        if not isinstance(v, dict) or not isinstance(v.get("parties", []), list):
            continue
        seats = v.get("seats") is not False
        groups = [
            clean_group(g, seats)
            for g in v.get("parties", [])[:50]
            if isinstance(g, dict) and (seats or g.get("position") in POSITIONS)
        ]
        out.append(
            {
                "title": str(v.get("title") or ""),
                "date": str(v.get("date") or ""),
                "outcome": str(v.get("outcome") or ""),
                "seats": seats,
                **{p: count(v.get(p)) for p in POSITIONS},
                "parties": groups,
            }
        )
    return out


def chart(vote: dict) -> dict:
    """A vote's bars: the groups for, against and, where the chamber records them, abstaining,
    largest first, each width a percentage of the largest group, and the totals bar as
    percentages of all votes, with the majority line at half of the votes for and against.
    Without seats, only the groups on each side, by name."""
    if not vote["seats"]:
        by_name = sorted(vote["parties"], key=lambda g: g["party"])
        return {
            side: [g for g in by_name if g["position"] == side]
            for side in ("for", "against")
        } | {"table": sorted(by_name, key=lambda g: POSITIONS.index(g["position"]))}
    sides = ("for", "against", "abstain")
    top = max([g.get(p, 0) for g in vote["parties"] for p in sides] + [1])
    all_votes = max(sum(vote.get(p, 0) for p in POSITIONS), 1)
    cast = vote["for"] + vote["against"]
    return {
        side: [
            {"party": g["party"], "n": g[side], "width": round(100 * g[side] / top, 1)}
            for g in sorted(
                vote["parties"], key=lambda g: (-g.get(side, 0), g["party"])
            )
            if g.get(side)
        ]
        for side in sides
    } | {
        "for_width": round(100 * vote["for"] / all_votes, 1),
        "against_width": round(100 * vote["against"] / all_votes, 1),
        "abstain_width": round(100 * vote.get("abstain", 0) / all_votes, 1),
        # a majority is more than half of the votes cast; for whole votes, more than n // 2
        "majority": cast // 2,
        "majority_at": round(50 * cast / all_votes, 1),
        "absent": any(g["not_participating"] for g in vote["parties"]),
        "abstained": any(g.get("abstain") for g in vote["parties"]),
        "table": sorted(
            vote["parties"],
            key=lambda g: (-sum(g.get(p, 0) for p in POSITIONS), g["party"]),
        ),
    }


MAX_STEPS = 20


def clean_steps(steps: object) -> list[dict]:
    """The steps of an answer, each its label and outcome, from the agent or the history."""
    if not isinstance(steps, list):
        return []
    return [
        {
            "label": str(s.get("label") or "")[:200],
            "outcome": str(s.get("outcome") or "")[:100],
        }
        for s in steps
        if isinstance(s, dict) and s.get("label")
    ][:MAX_STEPS]


def parse_history(raw: str) -> list[dict]:
    """The conversation from the hidden field: user and assistant in turn, else empty."""
    if not raw or len(raw) > MAX_HISTORY_BYTES:
        return []
    try:
        items = json.loads(raw)
    except ValueError:
        return []
    if not isinstance(items, list) or len(items) > MAX_HISTORY_MESSAGES:
        return []
    history = []
    for i, item in enumerate(items):
        role = "user" if i % 2 == 0 else "assistant"
        if not (
            isinstance(item, dict)
            and item.get("role") == role
            and isinstance(item.get("content"), str)
        ):
            return []
        entry = {"role": role, "content": item["content"]}
        if role == "assistant":
            entry["sources"] = clean_sources(item.get("sources"))
            entry["votes"] = clean_votes(item.get("votes"))
            entry["counts"] = clean_counts(item.get("counts"), votes=False)
            entry["steps"] = clean_steps(item.get("steps"))
        history.append(entry)
    return history if len(history) % 2 == 0 else []


def turns_of(history: list[dict]) -> list[dict]:
    return [
        {
            "question": history[i]["content"],
            "text": history[i + 1]["content"],
            "sources": history[i + 1]["sources"],
            "votes": history[i + 1]["votes"],
            "counts": history[i + 1]["counts"],
            "steps": history[i + 1]["steps"],
            "error": None,
        }
        for i in range(0, len(history), 2)
    ]


# Markdown from the model, a safe subset: its HTML is escaped, and links, images and link
# definitions stay plain text, so the only links in an answer are its footnotes
MARKDOWN = (
    MarkdownIt("commonmark", {"html": False})
    .enable(["table", "strikethrough"])
    .disable(["link", "image", "autolink", "reference"])
)


def footnoted(text: str, sources: list[dict], turn: int | str, lang: str) -> Markup:
    """The answer's Markdown as HTML, with each [n] marker a link to its footnote."""
    numbers = {s["n"] for s in sources}
    label = TEXT[lang]["source"]

    def marker(m: re.Match) -> str:
        n = int(m.group(1))
        if n not in numbers:
            return ""
        return f'<sup><a href="#s{turn}-{n}" aria-label="{label} {n}">{n}</a></sup>'

    def prose(tokens, idx, options, env) -> str:
        return re.sub(r"\s*\[(\d+)\]", marker, str(escape(tokens[idx].content)))

    def th_open(tokens, idx, options, env) -> str:
        tokens[idx].attrSet("scope", "col")
        return renderer.renderToken(tokens, idx, options, env)

    # the turn's own headings come first, so the model's headings are bold paragraphs
    renderer = MARKDOWN.renderer.__class__()
    renderer.rules["text"] = prose
    renderer.rules["th_open"] = th_open
    renderer.rules["heading_open"] = lambda *_: "<p><strong>"
    renderer.rules["heading_close"] = lambda *_: "</strong></p>\n"
    renderer.rules["table_open"] = lambda *_: (
        f'<div class="table" role="region" tabindex="0" aria-label="{TEXT[lang]["table"]}">'
        "<table>\n"
    )
    renderer.rules["table_close"] = lambda *_: "</table></div>\n"
    tokens = MARKDOWN.parse(text)
    return Markup(renderer.render(tokens, MARKDOWN.options, {}))


def complete_blocks(text: str) -> str:
    """The text up to its last blank line, so a half table or list is never shown."""
    cut = text.rfind("\n\n")
    return text[:cut] if cut >= 0 else ""


def plain(text: str) -> str:
    """The answer as words for a screen reader's live region: no Markdown, no markers."""
    words = []
    for token in MARKDOWN.parse(text):
        if token.type == "inline":
            words.append(
                "".join(
                    " " if c.type in ("softbreak", "hardbreak") else c.content
                    for c in token.children
                    if c.type in ("text", "code_inline", "softbreak", "hardbreak")
                )
            )
    return re.sub(r"\s*\[\d+\]", "", " ".join(w for w in words if w)).strip()


def nice_date(value: str) -> str:
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2}).*", value)
    return f"{m[3]}-{m[2]}-{m[1]}" if m else value


DAYS = {
    "nl": [
        "maandag",
        "dinsdag",
        "woensdag",
        "donderdag",
        "vrijdag",
        "zaterdag",
        "zondag",
    ],
    "en": [
        "Monday",
        "Tuesday",
        "Wednesday",
        "Thursday",
        "Friday",
        "Saturday",
        "Sunday",
    ],
}


def long_date(value: str, lang: str) -> str:
    """2026-12-08 as "dinsdag 8 december 2026" or "Tuesday 8 December 2026"."""
    try:
        day = date.fromisoformat(value)
    except ValueError:
        return value
    return (
        f"{DAYS[lang][day.weekday()]} {day.day} {MONTHS[lang][day.month - 1]} "
        f"{day.year}"
    )


# --- what's new -----------------------------------------------------------------------------

NEWS_DAYS = 14
NEWS_KINDS = ("new", "improved", "fixed")


def load_news(path: Path = HERE / "news.yaml") -> list[dict]:
    """The entries of news.yaml, newest first; a missing language or date raises ConfigError."""
    entries = yaml.safe_load(path.read_text(encoding="utf-8")) or []
    for i, e in enumerate(entries):
        if not isinstance(e, dict) or not isinstance(e.get("date"), date):
            raise country_config.ConfigError(
                f"news.yaml entry {i + 1}: no valid date (YYYY-MM-DD)"
            )
        for lang in LANGUAGES:
            if not isinstance(e.get(lang), str) or not e[lang].strip():
                raise country_config.ConfigError(
                    f"news.yaml entry {i + 1}: no {lang} text"
                )
        if e.get("kind") not in NEWS_KINDS:
            raise country_config.ConfigError(
                f"news.yaml entry {i + 1}: kind is not one of {', '.join(NEWS_KINDS)}"
            )
        pr = e.get("pr")
        if pr is not None and (type(pr) is not int or pr < 1):
            raise country_config.ConfigError(
                f"news.yaml entry {i + 1}: pr is no positive whole number"
            )
    return sorted(entries, key=lambda e: e["date"], reverse=True)


def fresh_news(news: list[dict], today: date) -> dict | None:
    """The newest entry while it is at most NEWS_DAYS old, for the home page."""
    if news and today - news[0]["date"] <= timedelta(days=NEWS_DAYS):
        return news[0]
    return None


# --- councils --------------------------------------------------------------------------------

COUNCIL_KINDS = ("municipality", "province", "water_board")
# the page's blocks: a former municipality, merged into another, in an archive block of its own
COUNCIL_BLOCKS = (*COUNCIL_KINDS, "former")
# as the prompt: a newest meeting older than this is named
OLD_MEETING = timedelta(days=31)


def council_page(bodies, query: str = "") -> dict:
    """The bodies of the councils page by kind, a stadsdeel under its city and the former
    municipalities in a block of their own; the totals per kind over all current bodies; and only the bodies whose name holds the query (a city shows with a
    matching stadsdeel). Each row holds the body, whether its newest meeting is old, and its
    stadsdelen."""

    def plain(name: str) -> str:  # "Súdwest-Fryslân" matches "sudwest fryslan"
        name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
        return " ".join(re.sub(r"[-_'’]", " ", name.casefold()).split())

    today = date.fromisoformat(bodies.date)
    wanted = plain(query)
    everyone = sorted(bodies.bodies.values(), key=lambda b: plain(b.name))
    parts: dict[str, list] = {}
    for b in everyone:
        if b.kind == "district" and (city := bodies.by_code.get(b.part_of)):
            parts.setdefault(city, []).append(b)

    def row(b, districts):
        old = (
            not b.merged_into  # an archive is old by nature
            and bool(b.newest_meeting)
            and today - date.fromisoformat(b.newest_meeting) > OLD_MEETING
        )
        # as council_coverage: Notubiz publishes no member votes, the others only with
        # iBabs' voting module, so None is "only where the council votes digitally"
        votes = False if b.supplier == "notubiz" else None
        return {"body": b, "old": old, "votes": votes, "districts": districts}

    groups = {block: [] for block in COUNCIL_BLOCKS}
    for b in everyone:
        if b.kind not in COUNCIL_KINDS:
            continue
        districts = parts.get(b.key, [])
        if wanted not in plain(b.name):
            districts = [d for d in districts if wanted in plain(d.name)]
            if not districts:
                continue
        block = "former" if b.merged_into else b.kind
        groups[block].append(row(b, [row(d, []) for d in districts]))
    current = [b for b in everyone if not b.merged_into]
    totals = {
        kind: (
            sum(b.covered for b in current if b.kind == kind),
            sum(b.kind == kind for b in current),
        )
        for kind in COUNCIL_KINDS
    }
    return {"groups": groups, "totals": totals, "date": bodies.date}


# --- answering -------------------------------------------------------------------------------


# what each server of default_servers() serves; a server missing here fails the developers page
SERVES = {
    "laws": {
        "nl": "Nederlandse wetten zoeken en artikelen lezen",
        "en": "search Dutch laws and read articles",
    },
    "parliament": {
        "nl": "Kamerstukken, debatten, besluiten en stemmingen",
        "en": "parliamentary papers, debates, decisions and votes",
    },
    "eu-laws": {
        "nl": "EU-wetgeving zoeken en lezen, en zien hoe Nederland die omzet",
        "en": "search and read EU legislation, and see how the Netherlands transposes it",
    },
    "eu-parliament": {
        "nl": "stemmingen en besluiten van het Europees Parlement",
        "en": "votes and decisions of the European Parliament",
    },
    # listed only when GOVBOT_COUNCIL_URL is set, as default_servers() has it
    "council": {
        "nl": "vergaderingen, stukken, moties en stemmingen van gemeenten, provincies en waterschappen",
        "en": "meetings, documents, motions and votes of municipalities, provinces and water boards",
    },
}


def public_servers() -> dict[str, str]:
    """The country's own servers, public at /mcp/<name>: laws, parliament and council when
    GOVBOT_COUNCIL_URL is set (govbot-backend --web sets it with GOVBOT_COUNCIL=1)."""
    return {name: url for name, url in default_servers().items() if not pack_of(name)}


def server_tools(kind: str, config) -> list[tuple[str, str]]:
    """A server's tools as its make_server registers them, each with the first sentence of its
    description (without a pack's own wording, which needs the adapter)."""
    module = importlib.import_module(f"govbot.servers.{kind}")
    extra = getattr(module, "EXTRA_DESCRIPTIONS", {})
    texts = module.DESCRIPTIONS | {t: extra[t] for t in config.extra_tools(kind)}
    return [
        (tool, re.split(r"(?<=\.)\s", text)[0])
        for tool, text in texts.items()
        if tool not in config.skip_tools(kind)
    ]


@functools.cache
def mcp_servers() -> list[dict]:
    """The MCP servers the agent uses, as the developers page lists them, with the default ports
    of default_servers() (from 8001, in its order) and never this deployment's own URLs. Only the
    country's own servers have a public path; `index` names the index program when the pack
    configures one. Fixed while the process runs."""
    country = os.environ.get("GOVBOT_COUNTRY", "nl")
    servers = []
    for port, name in enumerate(default_servers(), 8001):
        kind, code = name.rpartition("-")[2], pack_of(name) or country
        config = country_config.load(code)
        servers.append(
            {
                "name": name,
                "program": f"govbot-{kind}",
                "country": code,
                "port": port,
                "public": name in public_servers(),
                "serves": SERVES[name],
                "index": f"govbot-{kind}-index"
                if config.data[kind].get("index")
                else None,
                "tools": server_tools(kind, config),
            }
        )
    return servers


def load_agent() -> Callable[..., AsyncIterator[dict]]:
    module, _, attr = os.environ.get("GOVBOT_AGENT", "govbot.agent:answer").partition(
        ":"
    )
    try:
        return getattr(importlib.import_module(module), attr)
    except (ImportError, AttributeError) as exc:
        raise SystemExit(
            f"govbot-web: cannot load the agent GOVBOT_AGENT={module}:{attr} (set "
            "GOVBOT_AGENT=govbot.web.fake_agent:answer to run without a language "
            f"model): {exc}"
        ) from None


def error_event(code: str, lang: str, key: str) -> dict:
    return {
        "type": "error",
        "code": code,
        "message": TEXT[lang][key],
        "request_id": uuid.uuid4().hex[:12],
    }


async def answer_events(
    agent, messages: list[dict], lang: str, transport: str
) -> AsyncIterator[dict]:
    """The agent's events, with a crash or a stream without an end turned into an error."""
    started = time.monotonic()
    last = None
    try:
        async for event in agent(messages, lang):
            last = event
            yield event
            if event.get("type") in ("done", "error"):
                break
    except Exception as exc:  # noqa: BLE001 - the visitor gets a reference, not a crash
        last = error_event("internal", lang, "err_internal")
        log(
            "error",
            "agent_failed",
            request_id=last["request_id"],
            exception=type(exc).__name__,
        )
        yield last
    if not last or last.get("type") not in ("done", "error"):
        last = error_event("internal", lang, "err_internal")
        log("error", "agent_no_end", request_id=last["request_id"])
        yield last
    log(
        "info",
        "answer",
        request_id=last.get("request_id"),
        language=lang,
        transport=transport,
        outcome=last.get("code", "done"),
        duration_ms=round((time.monotonic() - started) * 1000),
    )


def new_turn(question: str) -> dict:
    return {
        "question": question,
        "text": "",
        "sources": [],
        "votes": [],
        "counts": [],
        "steps": [],
        "error": None,
    }


def apply(turn: dict, event: dict) -> None:
    kind = event.get("type")
    if kind == "text":
        turn["text"] += str(event.get("text", ""))
    elif kind == "sources":
        turn["sources"] = clean_sources(event.get("sources"))
        turn["votes"] = clean_votes(event.get("votes"))
        turn["counts"] = clean_counts(event.get("counts"))
    elif kind == "step" and len(turn["steps"]) < MAX_STEPS:
        turn["steps"].append(
            {
                "id": event.get("id"),
                "label": str(event.get("label") or ""),
                "outcome": "",
            }
        )
    elif kind == "step_done":
        for step in turn["steps"]:
            if step["id"] == event.get("id"):
                step["outcome"] = str(event.get("outcome") or "")
    elif kind == "error":
        turn["error"] = {
            "message": str(event.get("message", "")),
            "request_id": str(event.get("request_id", "")),
        }


def extended(history: list[dict], turn: dict) -> list[dict]:
    """The conversation with this turn added, its oldest turns dropped past the cap; a failed
    turn stays out of it. Past the size cap, which parse_history enforces by dropping the whole
    history, the oldest answers lose their charts first and then the oldest turns go."""
    if turn["error"]:
        return history
    result = (
        history
        + [
            {"role": "user", "content": turn["question"]},
            {
                "role": "assistant",
                "content": turn["text"],
                "sources": turn["sources"],
                "votes": turn["votes"],
                # the figures only: the vote list comes with the newest answer
                "counts": [c | {"votes": []} for c in turn["counts"]],
                "steps": clean_steps(turn["steps"]),
            },
        ]
    )[-MAX_HISTORY_MESSAGES:]
    for i in range(1, len(result) - 2, 2):
        if len(json.dumps(result)) <= MAX_HISTORY_BYTES:
            break
        result[i] = result[i] | {"votes": [], "counts": [], "steps": []}
    while len(json.dumps(result)) > MAX_HISTORY_BYTES and len(result) > 2:
        result = result[2:]
    return result


def sse(kind: str, data: dict) -> str:
    return f"event: {kind}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


# --- the application -------------------------------------------------------------------------


def pick_language(request: Request) -> str:
    accept = request.headers.get("accept-language", "").lower()
    return "en" if accept.startswith("en") else "nl"


def make_app(
    agent=None,
    limit_per_hour: int | None = None,
    mcp_transport: httpx.AsyncBaseTransport | None = None,
    council=None,
) -> Starlette:
    """council: the council adapter whose daily bodies the councils page shows; govbot-backend
    --web passes its server's, so both share one daily fetch. Without it web makes its own."""
    agent = agent or load_agent()
    trusted = trusted_proxies()
    limit = Limit(limit_per_hour or int(os.environ.get("GOVBOT_WEB_LIMIT_HOUR", "20")))
    news = load_news()
    # each with its own hour and day limit
    upstreams = public_servers()
    # the councils page and its links exist only while council is on
    if "council" not in upstreams:
        council = None
    elif council is None:
        council = council_server.make_adapter(os.environ.get("GOVBOT_COUNTRY", "nl"))
    per_hour = int(os.environ.get("GOVBOT_PUBLIC_LIMIT_HOUR", "60"))
    per_day = int(os.environ.get("GOVBOT_PUBLIC_LIMIT_DAY", "300"))
    mcp_limits = {name: (Limit(per_hour), Limit(per_day, 86400)) for name in upstreams}
    mcp_http = httpx.AsyncClient(
        transport=mcp_transport, timeout=httpx.Timeout(10, read=120)
    )
    env = Environment(
        loader=FileSystemLoader(HERE / "templates"),
        autoescape=select_autoescape(),
        trim_blocks=True,
        lstrip_blocks=True,
    )
    # the header's megaphone counts the entries added since the visitor's last visit to /new (news.js)
    env.globals["news_dates"] = [e["date"].isoformat() for e in news]
    env.globals["news_days"] = NEWS_DAYS
    env.globals["councils"] = council is not None
    env.filters["footnoted"] = footnoted
    env.filters["nice_date"] = nice_date
    env.filters["chart"] = chart
    env.filters["clean_votes"] = clean_votes
    env.filters["count_figure"] = figure
    env.filters["long_date"] = long_date
    env.filters["safe_url"] = safe_url
    # unset in local runs, CI and other deployments, so only the live site counts visits
    env.globals["plausible_script"] = os.environ.get("GOVBOT_PLAUSIBLE_SCRIPT", "")
    env.globals["plausible_dashboard"] = os.environ.get(
        "GOVBOT_PLAUSIBLE_DASHBOARD", ""
    )
    # what the About page says about the language model, from the settings that choose it
    env.globals["llm"] = {
        "model": os.environ.get("GOVBOT_AGENT_LLM_MODEL")
        or os.environ.get("GOVBOT_LLM_MODEL")
        or "gpt-oss-120b",
        "provider": os.environ.get("GOVBOT_LLM_PROVIDER_NAME") or "Scaleway",
        "region": {
            "nl": os.environ.get("GOVBOT_LLM_PROVIDER_REGION_NL")
            or "Parijs, Frankrijk",
            "en": os.environ.get("GOVBOT_LLM_PROVIDER_REGION_EN") or "Paris, France",
        },
    }
    # the hero artwork comes straight from the approved design, so the two never drift
    # the avatar inline, so its eyes can blink while Govbot works; the span around it is aria-hidden
    env.globals["avatar_svg"] = Markup(
        re.sub(
            r"\s*<title>.*?</title>",
            "",
            (design_dir() / "favicon.svg").read_text(encoding="utf-8"),
        )
    )
    # the asset URLs carry a hash of their content, so after a deploy no browser keeps a stale copy
    env.globals["v"] = hashlib.sha256(
        b"".join(
            p.read_bytes()
            for p in (
                design_dir() / "style.css",
                design_dir() / "tokens.css",
                HERE / "static" / "web.css",
                HERE / "static" / "chat.js",
                HERE / "static" / "news.js",
            )
        )
    ).hexdigest()[:10]
    design_home = (design_dir() / "nl" / "home.html").read_text(encoding="utf-8")
    env.globals["artwork"] = Markup(
        re.search(r"<svg.*?</svg>", design_home, re.DOTALL)[0]
    )

    def page(name: str, lang: str, status: int = 200, **context) -> HTMLResponse:
        html = env.get_template(f"{name}.html").render(
            lang=lang,
            t=TEXT[lang],
            page=name,
            **context,
        )
        return HTMLResponse(html, status_code=status)

    def not_found(request: Request) -> HTMLResponse:
        lang = request.path_params.get("lang")
        return page("not_found", lang if lang in LANGUAGES else "nl", status=404)

    async def root(request: Request):
        return RedirectResponse(f"/{pick_language(request)}/", status_code=302)

    async def self_hosting(request: Request):
        return RedirectResponse(
            f"/{pick_language(request)}/developers#self-hosting", status_code=302
        )

    async def home(request: Request):
        lang = request.path_params["lang"]
        if lang not in LANGUAGES:
            return not_found(request)
        return page(
            "home",
            lang,
            facts=store.latest(5),
            news=fresh_news(news, date.today()),
        )

    async def static_page(request: Request):
        lang, name = request.path_params["lang"], request.path_params["page"]
        if lang in LANGUAGES and name == "councils" and council is not None:
            query = request.query_params.get("q", "").strip()[:MAX_QUERY]
            try:
                bodies = await council.bodies()
            except GovbotError as e:
                log("error", "councils_unavailable", exception=type(e).__name__)
                return page(name, lang, status=503, failed=True, q=query)
            # a failed fetch since: the page shows the last good copy and says so
            behind = council.failed_at is not None
            return page(
                name, lang, q=query, behind=behind, **council_page(bodies, query)
            )
        if lang not in LANGUAGES or name not in PAGES:
            return not_found(request)
        if name == "facts":
            before = request.query_params.get("before", "")
            before = before if re.fullmatch(r"\d{4}-\d{2}-\d{2}", before) else None
            days = store.by_day(before)
            earlier = days[-1][0] if days and store.by_day(days[-1][0], 1) else None
            return page(name, lang, days=days, earlier=earlier)
        if name == "developers":
            return page(
                name,
                lang,
                servers=mcp_servers(),
                origin=public_origin(request, trusted),
                limits=(per_hour, per_day),
            )
        if name == "new":
            return page(name, lang, news=news)
        return page(name, lang)

    async def chat_get(request: Request):
        lang = request.path_params["lang"]
        if lang not in LANGUAGES:
            return not_found(request)
        # a link with ?q= only fills in the question; the visitor sends it
        question = request.query_params.get("q", "")[:MAX_QUESTION]
        return page("chat", lang, turns=[], history_json="[]", question=question)

    async def chat_post(request: Request):
        lang = request.path_params["lang"]
        if lang not in LANGUAGES:
            return not_found(request)
        form = await request.form()
        # a "try" button carries its example question; otherwise the typed one
        question = str(form.get("try") or form.get("q") or "").strip()
        history = parse_history(str(form.get("history") or ""))
        streaming = "text/event-stream" in request.headers.get("accept", "")
        if not question:
            if streaming:
                return HTMLResponse("", status_code=400)
            return page(
                "chat", lang, turns=turns_of(history), history_json=json.dumps(history)
            )

        if len(question) > MAX_QUESTION:
            events = _single(error_event("invalid_input", lang, "err_long"))
        elif not limit.allow(client_ip(request, trusted)):
            event = error_event("rate_limited", lang, "err_limit")
            log("info", "rate_limited", request_id=event["request_id"])
            events = _single(event)
        else:
            messages = [{"role": m["role"], "content": m["content"]} for m in history]
            messages.append({"role": "user", "content": question})
            events = answer_events(
                agent, messages, lang, "sse" if streaming else "form"
            )

        turn = new_turn(question)

        if not streaming:
            async for event in events:
                apply(turn, event)
            return page(
                "chat",
                lang,
                turns=turns_of(history) + [turn],
                history_json=json.dumps(extended(history, turn)),
            )

        async def stream():
            shown = ""
            async for event in events:
                apply(turn, event)
                if event.get("type") in ("step", "step_done", "error"):
                    yield sse(event["type"], event)
                elif event.get("type") == "text":
                    ready = complete_blocks(turn["text"])
                    if ready != shown:
                        shown = ready
                        html = footnoted(ready, turn["sources"], "pending", lang)
                        yield sse("text", {"html": str(html)})
            html = env.get_template("_turn.html").render(
                # the page may hold turns the history left out, so a streamed turn's ids
                # (q<id>, s<id>-<n>) come from a value that cannot repeat
                lang=lang,
                t=TEXT[lang],
                turn=turn,
                number=uuid.uuid4().hex[:8],
            )
            spoken = turn["error"]["message"] if turn["error"] else plain(turn["text"])
            yield sse(
                "html",
                {
                    "html": html,
                    "history": json.dumps(extended(history, turn)),
                    "plain": spoken,
                },
            )

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    async def mcp_proxy(request: Request):
        name = request.path_params["server"]
        if name not in upstreams:
            return not_found(request)
        body = bytearray()
        async for (
            chunk
        ) in request.stream():  # stop at the cap, before it is all in memory
            body += chunk
            if len(body) > MAX_MCP_BODY:
                return JSONResponse({"error": "invalid_input"}, status_code=413)
        body = bytes(body)
        calls = tool_calls(body)
        if calls:
            ip = client_ip(request, trusted)
            wait = max(lim.wait(ip, calls) for lim in mcp_limits[name])
            if wait:
                log("info", "mcp_rate_limited", server=name)
                return JSONResponse(
                    OVER_LIMIT,
                    status_code=429,
                    headers={"Retry-After": str(math.ceil(wait))},
                )
            for _ in range(calls):
                for lim in mcp_limits[name]:
                    lim.allow(ip)
        headers = {k: v for k, v in request.headers.items() if k in MCP_REQUEST_HEADERS}
        try:
            upstream = await mcp_http.send(
                mcp_http.build_request(
                    request.method, upstreams[name], content=body, headers=headers
                ),
                stream=True,
            )
        except httpx.HTTPError as exc:
            log(
                "error",
                "mcp_upstream_failed",
                server=name,
                exception=type(exc).__name__,
            )
            return JSONResponse({"error": "source_unavailable"}, status_code=502)

        async def relay():
            # finally also runs when the visitor hangs up, so the pooled connection comes back
            try:
                async for chunk in upstream.aiter_bytes():
                    yield chunk
            finally:
                await upstream.aclose()

        return StreamingResponse(
            relay(),
            status_code=upstream.status_code,
            headers={
                k: v for k, v in upstream.headers.items() if k in MCP_RESPONSE_HEADERS
            }
            | {"X-Accel-Buffering": "no"},
        )

    routes = [
        Route("/", root),
        Route("/mcp/{server}", mcp_proxy, methods=["GET", "POST", "DELETE"]),
        Route("/developers/self-hosting", self_hosting),
        # a relative redirect, so the browser keeps https behind the proxy
        Route(
            "/{lang}",
            lambda request: RedirectResponse(
                f"/{request.path_params['lang']}/", status_code=302
            ),
        ),
        Mount("/static", StaticFiles(directory=design_dir()), name="design"),
        Mount("/assets", StaticFiles(directory=HERE / "static"), name="assets"),
        Route("/{lang}/", home),
        Route("/{lang}/chat", chat_get, methods=["GET"]),
        Route("/{lang}/chat", chat_post, methods=["POST"]),
        Route("/{lang}/{page}", static_page),
    ]

    async def on_404(request: Request, exc) -> HTMLResponse:
        return not_found(request)

    return Starlette(routes=routes, exception_handlers={404: on_404})


async def _single(event: dict) -> AsyncIterator[dict]:
    yield event


def main() -> None:
    parser = argparse.ArgumentParser(prog="govbot-web", description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()
    object_store.follow([(store.path(), FACTS_KEY)])
    # no access log: it would hold visitors' IPs; proxy headers follow GOVBOT_TRUSTED_PROXIES
    uvicorn.run(
        make_app(),
        host=args.host,
        port=args.port,
        access_log=False,
        proxy_headers=False,
    )
