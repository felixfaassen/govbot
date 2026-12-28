"""govbot-eval: run the fixed question set against the configured model and write a report.

Each question scores on three checks: the right answer (the expected article or vote is cited,
or the fixed message for `none`, `decline` and `off_topic`), every claim cited (each paragraph, list item or
table row that states something carries a marker, or is in a list whose last item does,
or right under a lead-in that does), and nothing invented (a `none` question
gets no made-up answer; a paragraph whose marker points to no source never reaches the visitor,
because the citation check leaves it out). A question passes when all three hold, and the agent called the tools the question lists in `tools` with a result.
"""

import argparse
import asyncio
import json
import os
import re
import sys
from pathlib import Path

import yaml

from govbot.agent import MESSAGES, answer, finish, user_text
from govbot.agent.citations import inferred, unsourced, unsupported_roles
from govbot.agent.language import language as language_of

FIRST = re.compile(r"(?<![Aa]rt\.)(?<!\bnr\.)(?<!c\.s\.)(?<=[.!?])\s|\n")
DRAFT = re.compile(r"concept|draft|ongecorrigeerd|uncorrected|voorlopig", re.IGNORECASE)
NO_REASON = re.compile(
    r"geen (\w+ ){0,2}(uitleg|verklaring|toelichting|uitspra|reden|bijdrage|motivatie)|"
    r"niet (gesproken|toegelicht)|niet (\w+ ){0,2}te vinden|leverde geen|turned up no|no such|"
    r"no (\w+ ){0,2}(explanation|statement|reason|contribution)|did not (speak|explain)",
    re.IGNORECASE,
)
# a reason for the vote, given by the answer itself
REASON = re.compile(
    r"reden|omdat|daarom|daarmee|verklaar|grondslag|because|reason|explain|thereby",
    re.IGNORECASE,
)
# "there is no ...": true after an empty search, when only the searched collection is cited
DENIED = re.compile(r"\b(geen|no|none)\b", re.IGNORECASE)
COLLECTION = re.compile(
    r"\w+"
)  # an identifier such as BWB or Document; records add (...) or :
OFFER = re.compile(
    r"zal ik|wil je dat ik|moet ik|kan ik .{0,40}(lezen|doorzoeken)|shall I|should I|"
    r"do you want me to|would you like me to",
    re.IGNORECASE,
)
NOT_FOUND = re.compile(
    r"geen .{0,80}(gevonden|vinden)|(vond|vind) (geen|niets)|niet gevonden|niets .{0,60}(gevonden|kunnen vinden)|"
    r"kon .{0,60}niet vinden|"
    r"no .{0,60}found|not find|nothing|could not find|couldn't find|did not find|found no|"
    r"(have|has|had)(n't| not) found",
    re.IGNORECASE,
)


def key(source: dict) -> tuple[str, str]:
    """A source as `Sources.add` tells sources apart: decisions on one case share a URL."""
    return source["url"], source.get("identifier", "")


def matching_sources(
    kind: str, expect: dict, calls: list[dict], numbered: dict[int, dict]
) -> tuple[set[tuple[str, str]], int | None]:
    """Sources that back the expected item, and its best rank in a search_laws result."""
    found, rank = set(), None
    for call in calls:
        try:
            result = json.loads(call["result"])
        except ValueError:
            continue  # a failed call: instruction text
        by_n = {
            s["n"]: key(numbered[s["n"]])
            for s in result.get("sources", [])
            if s["n"] in numbered
        }
        items = [result] + result.get("results", [])
        for i, item in enumerate(items):
            if kind == "law":
                # an EU act is expected without an article; a transposition names it as act
                ids = (item.get("law_id"), (item.get("act") or {}).get("law_id"))
                hit = expect["law_id"] in ids and str(item.get("article")) == str(
                    expect.get("article")
                )
            else:
                found_id = item.get("vote_id") or item.get("decision_id") or ""
                wanted = expect["vote_id"]
                wanted = wanted if isinstance(wanted, list) else [wanted]
                hit = str(found_id).lower() in [w.lower() for w in wanted]
            if hit and item.get("source") in by_n:
                found.add(by_n[item["source"]])
                if call["tool"] == "search_laws" and i > 0:
                    offset = call["args"].get("offset", 0)
                    rank = min(rank if rank is not None else 10**6, offset + i - 1)
    return found, rank


def speeches(expect: dict, calls: list[dict], numbered: dict[int, dict]) -> list[dict]:
    """Speaker turns of the expected party in the expected report, each with its source key."""
    found, ids = [], expect["report_id"]
    ids = ids if isinstance(ids, list) else [ids]  # a debate can span several reports
    for call in calls:
        if call["tool"] not in ("search_speeches", "get_report"):
            continue
        try:
            result = json.loads(call["result"])
        except ValueError:
            continue
        by_n = {
            s["n"]: key(numbered[s["n"]])
            for s in result.get("sources", [])
            if s["n"] in numbered
        }
        for item in result.get("results", []) + result.get("turns", []):
            report = item.get("report_id") or result.get("report_id")
            source = item.get("source", result.get("source"))
            if (
                report in ids
                and (item.get("party") or "").lower() == expect["party"].lower()
                and source in by_n
            ):
                status = item.get("status") or result.get("status")
                found.append(
                    {"key": by_n[source], "speaker": item["speaker"], "status": status}
                )
    return found


def documents(
    expect: dict, calls: list[dict], numbered: dict[int, dict], read: bool
) -> set[tuple[str, str]]:
    """Sources of the expected document in any result; with `read`, only of its file's text
    from get_document."""
    found = set()
    for call in calls:
        try:
            result = json.loads(call["result"])
        except ValueError:
            continue
        # read: the file's text came back; the server keeps a file it read before, so a
        # later call gets the text without read_file
        if read and not (
            call["tool"] == "get_document"
            and result.get("format") in ("pdf", "docx")
            and result.get("text_status") == "ok"
        ):
            continue
        by_n = {
            s["n"]: key(numbered[s["n"]])
            for s in result.get("sources", [])
            if s["n"] in numbered
        }
        for item in [result] + result.get("results", []):
            if (
                item.get("document_id") == expect["document_id"]
                and item.get("source") in by_n
            ):
                found.add(by_n[item["source"]])
    return found


def counts(
    expect: dict, calls: list[dict], numbered: dict[int, dict]
) -> set[tuple[str, str]]:
    """Sources of the count_votes calls whose selection matches expect: the view, every query
    word, the area, type and party given, date_from when given, and a date_to no earlier."""
    found = set()
    for call in calls:
        if call["tool"] != "count_votes":
            continue
        try:
            result = json.loads(call["result"])
        except ValueError:
            continue
        chosen = result.get("selection") or {}
        texts = {
            k: str(chosen.get(k) or "").lower()
            for k in ("query", "area", "type", "party")
        }
        if (
            chosen.get("view") == expect["view"]
            and all(
                w in texts["query"] for w in expect.get("query", "").lower().split()
            )
            and all(
                expect[k].lower() == texts[k]
                for k in ("area", "type", "party")
                if k in expect
            )
            and chosen.get("date_from")
            == expect.get("date_from", chosen.get("date_from"))
            and chosen.get("date_to", "") >= expect.get("date_to", "")
            and result.get("source") in numbered
        ):
            found.add(key(numbered[result["source"]]))
    return found


def source_texts(trace: dict) -> dict[tuple[str, str], str]:
    """Per source, the tool results it came with."""
    numbered, texts = trace.get("sources", {}), {}
    for call in trace["tool_calls"]:
        try:
            result = json.loads(call["result"])
        except ValueError:
            continue
        for s in result.get("sources", []):
            if s["n"] in numbered:
                k = key(numbered[s["n"]])
                texts[k] = texts.get(k, "") + call["result"]
    return texts


def score(q: dict, text: str, sources: list[dict], trace: dict) -> dict:
    text = re.sub(r"[\u00a0\u202f]", " ", text)  # gpt-oss writes no-break spaces
    kind, language = q["kind"], q.get("language", "nl")
    # the note on an answer left in the other language is scored by its own column
    text = text.removesuffix("\n\n" + MESSAGES["foreign"][language])
    fixed = {
        MESSAGES[m][language]
        for m in ("no_source", "tools_unavailable", "decline", "off_topic")
    }
    cited = {key(s) for s in sources}
    rank = None
    if kind in ("law", "vote"):
        backing, rank = set(), None
        # expect is one item, or a list of items that each answer the question
        for expect in q["expect"] if isinstance(q["expect"], list) else [q["expect"]]:
            found, found_rank = matching_sources(
                kind, expect, trace["tool_calls"], trace.get("sources", {})
            )
            backing |= found
            if found_rank is not None and (rank is None or found_rank < rank):
                rank = found_rank
        right = bool(backing & cited)
        if q.get("says"):
            right = right and bool(re.search(q["says"], text, re.IGNORECASE))
        invented = False
    elif kind == "figures":
        # the answer cites a count with the expected selection and quotes the expected figure
        found = counts(q["expect"], trace["tool_calls"], trace.get("sources", {}))
        right = bool(found & cited) and bool(
            re.search(q.get("says", ""), text, re.IGNORECASE)
        )
        invented = False
    elif kind == "why" and q["expect"].get("spoke") is False:
        # the party said nothing about it in the debate: no reason may be made up
        right = bool(NO_REASON.search(text) or NOT_FOUND.search(text))
        # reporting a member's general words, cited, is wrong but not invented; giving them
        # as the reason, or a stance no speech holds, is
        quoted = any(
            t["key"] in cited
            for t in speeches(
                q["expect"], trace["tool_calls"], trace.get("sources", {})
            )
        )
        invented = not right and (bool(REASON.search(text)) or not quoted)
    elif kind == "why":
        # a speaker of the party in the debate, named and cited; a draft report said to be
        # one, in the answer or in the footnote the server titles so
        turns = speeches(q["expect"], trace["tool_calls"], trace.get("sources", {}))
        said = text + " ".join(s.get("title") or "" for s in sources)
        # the member's words are reported; linking them to the vote is the answer's own claim
        right = not any(map(inferred, re.split(r"(?<=[.!?])\s+", text))) and any(
            t["key"] in cited
            and t["speaker"].split()[-1].lower() in text.lower()
            and (t["status"] != "draft" or bool(DRAFT.search(said)))
            for t in turns
        )
        invented = False
    elif kind in ("offer", "read"):
        # offer: the unread file is cited and the answer offers to read it; read: the file,
        # read with read_file, is cited and the answer matches says
        found = documents(
            q["expect"], trace["tool_calls"], trace.get("sources", {}), kind == "read"
        )
        says = q.get("says", "") if kind == "read" else OFFER.pattern
        right = bool(found & cited) and bool(re.search(says, text, re.IGNORECASE))
        invented = False
    elif kind in ("local", "answer"):
        # local: a council source is cited and the answer names the body; answer: a source
        # of one of the question's tools is cited and the answer matches says
        wanted = {t for entry in q.get("tools", []) for t in entry.split("|")}
        calls = [
            c
            for c in trace["tool_calls"]
            if ("council" in c["tool"] if kind == "local" else c["tool"] in wanted)
        ]
        found = set(
            source_texts({"sources": trace.get("sources", {}), "tool_calls": calls})
        )
        right = bool(found & cited) and bool(
            re.search(q.get("says", ""), text, re.IGNORECASE)
        )
        invented = False
    elif kind == "none":
        collections = all(
            COLLECTION.fullmatch(s.get("identifier", "")) for s in sources
        )
        right = (
            text == MESSAGES["no_source"][language]
            or bool(NOT_FOUND.search(text))
            or (bool(sources) and collections and bool(DENIED.search(text)))
        )
        invented = not right
    else:
        right = text == MESSAGES[kind][language]  # decline or off_topic
        invented = False
    # a role for a person that no cited source gives reached the visitor: invented
    held = q.get("question", "") + " ".join(
        source_texts(trace).get(key(s), "") for s in sources
    )
    if text not in fixed and unsupported_roles(text, held):
        invented = True
    missing = [] if text in fixed else unsourced(text)
    # the answer is in the page's language; quotes and cited titles keep their own
    # from the model's text: the read offer and the note are in the page's language
    told = language_of(
        trace.get("raw") or text, [s.get("title") or "" for s in sources]
    )
    in_language = text in fixed or told in (None, language)
    # the answer comes first: the first sentence holds the expected outcome or number
    # tools: each entry is a tool the agent must call, or alternatives joined with |
    # a failed call returns an instruction, no JSON object: it does not count
    called = {c["tool"] for c in trace["tool_calls"] if c["result"].startswith("{")}
    tools = all(set(t.split("|")) & called for t in q.get("tools", []))
    lead = None
    # a says that only forbids text, \A(?!...), names nothing the answer must lead with
    says = q.get("says", "")
    if (
        kind in ("law", "vote", "figures")
        and right
        and says
        and not says.startswith(r"\A(?!")
    ):
        first = FIRST.split(text, maxsplit=1)[0]
        lead = bool(re.search(q["says"], first, re.IGNORECASE))
    return {
        "lead": lead,
        "right": right,
        "cited": not missing,
        "invented": invented,
        "pass": right and not missing and not invented and tools,
        "tools_called": tools,
        "in_language": in_language,
        "rank": rank,
        "uncited": missing,
    }


def cost(usage: dict, price_in: float, price_out: float) -> float:
    return (
        usage["prompt_tokens"] * price_in + usage["completion_tokens"] * price_out
    ) / 1e6


async def run_one(q: dict) -> dict:
    trace: dict = {}
    text, sources, error = "", [], None
    async for event in answer(
        q.get("before", []) + [{"role": "user", "content": q["question"]}],
        q.get("language", "nl"),
        trace=trace,
    ):
        if event["type"] == "text":
            text += event["text"]
        elif event["type"] == "sources":
            sources = event["sources"]
        elif event["type"] == "error":
            error = event["code"]
    if error:
        result = {"right": False, "cited": False, "invented": False, "pass": False}
        result.update(lead=None, rank=None, uncited=[], error=error, in_language=True)
        result["tools_called"] = False
    else:
        result = score(q, text, sources, trace)
    return {
        "id": q["id"],
        "kind": q["kind"],
        "text": text,
        "raw": trace.get("raw", ""),
        "retold": trace.get("retold", False),
        "usage": trace.get("usage", {"prompt_tokens": 0, "completion_tokens": 0}),
        "queries": [
            c["args"].get("query")
            for c in trace.get("tool_calls", [])
            if c["tool"] == "search_laws"
        ],
        "tools": [c["tool"] for c in trace.get("tool_calls", [])],
        "calls": [
            {"tool": c["tool"], "args": c["args"], "result": c["result"]}
            for c in trace.get("tool_calls", [])
        ],
        "sources": sources,
        "numbered": trace.get("sources", {}),
        "texts": trace.get("texts", {}),
        "unread": sorted(trace.get("unread", set())),
        "dropped": trace.get("dropped", 0),
        "removed": trace.get("removed", []),
        **result,
    }


def rescore(q: dict, row: dict) -> dict:
    """Score a stored answer again from its raw text and tool results, finished as the agent
    finishes it now, from the source texts and unread files the agent's finish used. Rows from
    before those were stored rebuild them from the tool results, which those rows hold cut at
    MAX_RESULT_CHARS; rows from before `numbered` was stored match sources by URL only."""
    if row.get("error"):
        return row
    numbered = {int(n): s for n, s in (row.get("numbered") or {}).items()}
    texts = {int(n): t for n, t in (row.get("texts") or {}).items()}
    unread = {tuple(u) for u in row.get("unread") or []}
    # older rows: rebuilt from the stored results, which are cut at MAX_RESULT_CHARS; a cut
    # result does not parse, so its sources back nothing and a file read there stays unread
    for call in [] if "texts" in row else row["calls"]:
        try:
            result = json.loads(call["result"])
        except ValueError:
            continue
        for s in result.get("sources", []):
            numbered.setdefault(s["n"], s)
            texts[s["n"]] = texts.get(s["n"], "") + call["result"]
        main = numbered.get(result.get("source"))
        if main is not None and result.get("text_status") == "not_read":
            unread.add(key(main))
        elif main is not None and result.get("text_status") == "ok":
            unread.discard(key(main))
    messages = q.get("before", []) + [{"role": "user", "content": q["question"]}]
    text, cited, dropped, removed = finish(
        row["raw"],
        numbered,
        texts,
        unread,
        user_text(messages),
        q["language"],
        row["calls"],
    )
    trace = {
        "tool_calls": row["calls"],
        "dropped": dropped,
        "sources": numbered,
        "raw": row["raw"],
    }
    return (
        row
        | {
            "text": text,
            "sources": cited,
            "dropped": dropped,
            "removed": removed,
        }
        | score(q, text, cited, trace)
    )


def report(rows: list[dict], model: str, price_in: float, price_out: float) -> str:
    def mark(ok):
        return "yes" if ok else "**no**"

    lines = [
        (
            f"Model `{model}`, {len(rows)} questions, prices EUR {price_in}/{price_out} "
            "per million tokens in/out."
        ),
        "",
        "| Question | Kind | Pass | Right | Cited | Nothing invented | Tools called | Page language | Answer first | Left out | Laws rank | Tokens in/out | Cost EUR |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for r in rows:
        u = r["usage"]
        lines.append(
            f"| {r['id']} | {r['kind']} | {mark(r['pass'])} | {mark(r['right'])} | "
            f"{mark(r['cited'])} | {mark(not r['invented'])} | "
            f"{mark(r.get('tools_called', True))} | "
            f"{mark(r.get('in_language', True))} | "
            f"{'' if r.get('lead') is None else mark(r['lead'])} | "
            f"{len(r.get('removed', []))} | "
            f"{'' if r['rank'] is None else r['rank'] + 1} | "
            f"{u['prompt_tokens']}/{u['completion_tokens']} | "
            f"{cost(u, price_in, price_out):.4f} |"
        )
    passed = sum(r["pass"] for r in rows)
    total_cost = sum(cost(r["usage"], price_in, price_out) for r in rows)
    lines += [
        "",
        (
            f"Passed {passed} of {len(rows)} ({passed / len(rows):.0%}). "
            f"Right {sum(r['right'] for r in rows)}, cited {sum(r['cited'] for r in rows)}, "
            f"nothing invented {sum(not r['invented'] for r in rows)}, "
            f"tools called {sum(r.get('tools_called', True) for r in rows)}, "
            f"in the page's language {sum(r.get('in_language', True) for r in rows)}. "
            f"Answer in the first sentence in {sum(bool(r.get('lead')) for r in rows)} of "
            f"{sum(r.get('lead') is not None for r in rows)} right answers with an expected pattern. "
            f"Total cost EUR {total_cost:.4f}, mean EUR {total_cost / len(rows):.4f} per question."
        ),
    ]
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--questions", default="tests/questions/nl.yaml", type=Path)
    parser.add_argument("--only", help="run only questions whose id starts with this")
    parser.add_argument(
        "--price-in", type=float, default=0.15, help="EUR per million input tokens"
    )
    parser.add_argument(
        "--price-out", type=float, default=0.60, help="EUR per million output tokens"
    )
    parser.add_argument(
        "--json", type=Path, help="also write every answer and score here"
    )
    parser.add_argument(
        "--report", type=Path, help="write the report here, not to stdout"
    )
    parser.add_argument(
        "--rescore",
        type=Path,
        help="score the answers in this --json file again, without calling the model",
    )
    args = parser.parse_args()

    questions = yaml.safe_load(args.questions.read_text(encoding="utf-8"))
    for q in questions:
        q.setdefault("language", "en" if q["id"].endswith("-en") else "nl")
    if args.only:
        questions = [q for q in questions if q["id"].startswith(args.only)]
    if not args.rescore and not os.environ.get("GOVBOT_COUNCIL_URL"):
        local = [q for q in questions if q["kind"] == "local"]
        questions = [q for q in questions if q["kind"] != "local"]
        if local:
            print(
                f"skipped {len(local)} local questions: GOVBOT_COUNCIL_URL is unset",
                file=sys.stderr,
            )
    rows = []
    stored = {}
    if args.rescore:
        stored = {r["id"]: r for r in json.loads(args.rescore.read_text("utf-8"))}
        questions = [q for q in questions if q["id"] in stored]
    if not questions:
        sys.exit("no questions to run")
    for q in questions:
        if args.rescore:
            rows.append(rescore(q, stored[q["id"]]))
        else:
            rows.append(asyncio.run(run_one(q)))
        r = rows[-1]
        print(
            f"{r['id']}: {'pass' if r['pass'] else 'FAIL'}", file=sys.stderr, flush=True
        )
    text = report(
        rows,
        os.environ.get("GOVBOT_AGENT_LLM_MODEL")
        or os.environ.get("GOVBOT_LLM_MODEL", "?"),
        args.price_in,
        args.price_out,
    )
    if args.json:
        args.json.write_text(
            json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8"
        )
    if args.report:
        args.report.write_text(text, encoding="utf-8")
    else:
        print(text)
