"""Charts of count_votes results under an answer: the figures cleaned like the rest of the
conversation, and what _count.html draws from them, with a text alternative in each language.

A chart's vote list comes with the newest answer only; the hidden history keeps the figures,
so a reload redraws earlier charts within the history's size cap.
"""

import re

from govbot.facts import MONTHS

VIEWS = ("parties", "agreement", "over_time", "areas")
MAX_COUNTS = 3
MAX_ROWS = 40
MAX_VOTES = 500
SELECTION = ("view", "date_from", "date_to", "query", "area", "type", "party")
OUTCOMES = ("adopted", "rejected")


def number(value: object, top: int = 1_000_000) -> int:
    return value if isinstance(value, int) and 0 <= value <= top else 0


def share(value: object) -> int | None:
    return value if isinstance(value, int) and 0 <= value <= 100 else None


def text(value: object, size: int = 200) -> str:
    return str(value or "")[:size] if isinstance(value, (str, int)) else ""


def clean_row(view: str, row: dict) -> dict:
    if view == "parties":
        return (
            {"party": text(row.get("party"), 80)}
            | {
                k: number(row.get(k))
                for k in ("took_part", "for", "against", "split", "not_participating")
            }
            | {k: share(row.get(k)) for k in ("for_pct", "against_pct")}
        )
    if view == "agreement":
        return {
            "party": text(row.get("party"), 80),
            "same": number(row.get("same")),
            "both": number(row.get("both")),
            "pct": share(row.get("pct")),
        }
    if view == "over_time":
        return {
            "period": text(row.get("period"), 10),
            "counted": number(row.get("counted")),
            "adopted": number(row.get("adopted")),
            "adopted_pct": share(row.get("adopted_pct")),
            "for": number(row.get("for")) if row.get("for") is not None else None,
            "for_pct": share(row.get("for_pct")),
        }
    return {
        "area": text(row.get("area"), 20) or None,
        "name": text(row.get("name"), 120),
        "counted": number(row.get("counted")),
        "adopted": number(row.get("adopted")),
        "rejected": number(row.get("rejected")),
    }


def clean_counts(counts: object, votes: bool = True) -> list[dict]:
    """The counts to chart, from the agent or the visitor's history; `votes` false leaves the
    vote list out, as the history keeps it."""
    if not isinstance(counts, list):
        return []
    out = []
    for c in counts[:MAX_COUNTS]:
        if not isinstance(c, dict) or c.get("view") not in VIEWS:
            continue
        view = c["view"]
        rows = c.get("rows")
        selection = c.get("selection") if isinstance(c.get("selection"), dict) else {}
        found = {
            "view": view,
            "selection": {
                k: text(selection.get(k), 100) for k in SELECTION if selection.get(k)
            },
            "counted": number(c.get("counted")),
            "by_member": number(c.get("by_member")),
            "data_until": text(c.get("data_until"), 10),
            "rows": [
                clean_row(view, r)
                for r in (rows if isinstance(rows, list) else [])[:MAX_ROWS]
                if isinstance(r, dict)
            ],
            "changes": [
                {
                    "date": text(ch.get("date"), 10),
                    "party": text(ch.get("party"), 80),
                    "previous": [text(p, 80) for p in ch.get("previous", [])[:5]]
                    if isinstance(ch.get("previous"), list)
                    else [],
                }
                for ch in (
                    c.get("changes") if isinstance(c.get("changes"), list) else []
                )[:10]
                # a change without a real date would break the period it marks
                if isinstance(ch, dict)
                and re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(ch.get("date")))
            ],
            "votes": [],
        }
        if votes and isinstance(c.get("votes"), list):
            from govbot.web.app import safe_url  # one url rule for the whole site

            found["votes"] = [
                {
                    "date": text(v.get("date"), 10),
                    "case_number": text(v.get("case_number"), 30),
                    "title": text(v.get("title"), 300),
                    "outcome": v.get("outcome") if v.get("outcome") in OUTCOMES else "",
                    "for": number(v.get("for"), 150),
                    "against": number(v.get("against"), 150),
                    "url": safe_url(v.get("url")),
                }
                for v in c["votes"][:MAX_VOTES]
                if isinstance(v, dict)
            ]
        if found["counted"] and found["rows"]:
            out.append(found)
    return out


WORDS = {
    "nl": {
        "title": {
            "parties": "Hoe de partijen stemden",
            "agreement": "Hoe vaak partijen hetzelfde stemden als {party}",
            "over_time_party": "Hoe vaak {party} voor stemde, per {unit}",
            "over_time": "Hoe vaak een stemming werd aangenomen, per {unit}",
            "areas": "Aangenomen en verworpen per beleidsterrein",
        },
        "unit": {"month": "maand", "quarter": "kwartaal", "year": "jaar"},
        "types": {
            "motion": "moties",
            "amendment": "amendementen",
            "bill": "wetsvoorstellen",
        },
        "votes": ("stemming", "stemmingen"),
        "about": " over “{query}”",
        "area": " in {area}",
        "type": ", alleen {type}",
        "span": ", {start} t/m {end}.",
        "by_member": " {n} daarvan hoofdelijk.",
        "until": "Stand van {date}.",
        "parties": "{first} stemde het vaakst voor ({p}%), {last} het minst vaak ({q}%).",
        "parties_one": "{first} stemde in {p}% van de stemmingen voor.",
        "agreement": "{first} stemde het vaakst hetzelfde als {party} ({p}%), {last} het minst "
        "vaak ({q}%), gerekend over de stemmingen waarin beide een kant kozen.",
        "agreement_one": "{first} stemde in {p}% van de stemmingen hetzelfde als {party}.",
        "over_time_party": "{party} stemde voor in {p}% van de stemmingen in {first} en in "
        "{q}% in {last}.",
        "over_time": "In {first} werd {p}% van de stemmingen aangenomen, in {last} {q}%.",
        "over_time_one": "{p}% in {first}.",
        "areas": "De meeste stemmingen vielen onder {name}: {n}, waarvan {a} aangenomen en {r} "
        "verworpen.",
        "change": "{party} volgt {previous} op sinds {date}; hun stemmingen tellen als één lijn, "
        "onder de nieuwste naam.",
        "change_short": "{party} volgt {previous} op",
        "and": " en ",
    },
    "en": {
        "title": {
            "parties": "How the parties voted",
            "agreement": "How often parties voted the same as {party}",
            "over_time_party": "How often {party} voted for, by {unit}",
            "over_time": "How often a vote was adopted, by {unit}",
            "areas": "Adopted and rejected by policy area",
        },
        "unit": {"month": "month", "quarter": "quarter", "year": "year"},
        "types": {"motion": "motions", "amendment": "amendments", "bill": "bills"},
        "votes": ("vote", "votes"),
        "about": " on “{query}”",
        "area": " in {area}",
        "type": ", {type} only",
        "span": ", {start} to {end}.",
        "by_member": " {n} of them by roll call.",
        "until": "Data up to {date}.",
        "parties": "{first} voted for most often ({p}%), {last} least often ({q}%).",
        "parties_one": "{first} voted for in {p}% of the votes.",
        "agreement": "{first} voted the same as {party} most often ({p}%), {last} least often "
        "({q}%), counted over the votes in which both took a side.",
        "agreement_one": "{first} voted the same as {party} in {p}% of the votes.",
        "over_time_party": "{party} voted for in {p}% of the votes in {first} and in {q}% in "
        "{last}.",
        "over_time": "{p}% of the votes were adopted in {first}, {q}% in {last}.",
        "over_time_one": "{p}% in {first}.",
        "areas": "Most votes fell under {name}: {n}, of which {a} adopted and {r} rejected.",
        "change": "{party} succeeds {previous} since {date}; their votes count as one line, "
        "under the newest name.",
        "change_short": "{party} succeeds {previous}",
        "and": " and ",
    },
}


def day(value: str, lang: str) -> str:
    """2026-06-10 as "10 juni 2026" or "10 June 2026"."""
    try:
        year, month, d = (int(p) for p in value.split("-"))
        return f"{d} {MONTHS[lang][month - 1]} {year}"
    except (ValueError, IndexError):
        return value


SHORT = {
    "nl": ["jan", "feb", "mrt", "apr", "mei", "jun", "jul", "aug", "sep", "okt", "nov", "dec"],
    "en": ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"],
}  # fmt: skip


def split_period(period: str) -> tuple[str, int, int]:
    """2026-06 as ("month", 2026, 6), 2026-Q2 as ("quarter", 2026, 2), 2026 as ("year", 2026,
    0); anything else as ("", 0, 0)."""
    if m := re.fullmatch(r"(\d{4})-(0[1-9]|1[0-2])", period):
        return "month", int(m[1]), int(m[2])
    if m := re.fullmatch(r"(\d{4})-Q([1-4])", period):
        return "quarter", int(m[1]), int(m[2])
    return ("year", int(period), 0) if re.fullmatch(r"\d{4}", period) else ("", 0, 0)


def period_words(period: str, lang: str) -> str:
    """2026-06 as "juni 2026" or "June 2026", 2026-Q2 as "Q2 2026"."""
    unit, year, n = split_period(period)
    if unit == "month":
        return f"{MONTHS[lang][n - 1]} {year}"
    return f"Q{n} {year}" if unit == "quarter" else period


def unit_of(period: str) -> str:
    return "quarter" if "Q" in period else "month" if len(period) == 7 else "year"


def period_of(date: str, unit: str) -> str:
    if unit == "month":
        return date[:7]
    if unit == "quarter":
        return f"{date[:4]}-Q{(int(date[5:7]) - 1) // 3 + 1}"
    return date[:4]


def joined(names: list[str], w: dict) -> str:
    return (
        ", ".join(names[:-1]) + w["and"] + names[-1]
        if len(names) > 1
        else "".join(names)
    )


def figure(c: dict, lang: str) -> dict:
    """Everything _count.html draws: the title, the selection line, the text alternative, the
    bars or columns with their widths or heights in percent, and the party-line notes."""
    w = WORDS[lang]
    view, rows, sel = c["view"], c["rows"], c["selection"]
    party = sel.get("party", "")
    unit = unit_of(rows[0]["period"]) if view == "over_time" else ""
    key = "over_time_party" if view == "over_time" and party else view
    # a chart of one party notes only the changes in that party's line, back through its
    # earlier names; the other charts show every party
    # (the server matches a party name in any case and counts it under its newest name)
    changes = c["changes"]
    if key == "over_time_party":
        line = {party.casefold()}
        by_date = sorted(changes, key=lambda ch: ch["date"])
        for ch in by_date:
            if line & {p.casefold() for p in ch["previous"]}:
                line.add(ch["party"].casefold())
        for ch in reversed(by_date):
            if ch["party"].casefold() in line:
                line.update(p.casefold() for p in ch["previous"])
        changes = [ch for ch in changes if ch["party"].casefold() in line]
    title = w["title"][key].format(party=party, unit=w["unit"].get(unit, ""))

    n = c["counted"]
    line = f"{n} {w['votes'][n != 1]}"
    if sel.get("query"):
        line += w["about"].format(query=sel["query"])
    if sel.get("area"):
        line += w["area"].format(area=sel["area"])
    if sel.get("type") in w["types"]:
        line += w["type"].format(type=w["types"][sel["type"]])
    line += w["span"].format(
        start=day(sel.get("date_from", ""), lang), end=day(sel.get("date_to", ""), lang)
    )
    if c["by_member"]:
        line += w["by_member"].format(n=c["by_member"])
    until = w["until"].format(date=day(c["data_until"], lang))

    bars, columns = [], []
    if view == "parties":
        shown = [r for r in rows if r["for_pct"] is not None]
        bars = [
            {"label": r["party"], "for": r["for_pct"], "against": r["against_pct"] or 0,
             "value": f"{r['for_pct']}%"}
            for r in shown
        ]  # fmt: skip
        summary = summarise(w, view, [(r["party"], r["for_pct"]) for r in shown], party)
    elif view == "agreement":
        shown = [r for r in rows if r["pct"] is not None]
        bars = [
            {
                "label": r["party"],
                "for": r["pct"],
                "against": 0,
                "value": f"{r['pct']}%",
            }
            for r in shown
        ]
        summary = summarise(w, view, [(r["party"], r["pct"]) for r in shown], party)
    elif view == "over_time":
        field = "for_pct" if party else "adopted_pct"
        marks = {}
        for ch in changes:
            marks.setdefault(period_of(ch["date"], unit), []).append(
                w["change_short"].format(
                    party=ch["party"], previous=joined(ch["previous"], w)
                )
            )
        columns, year_before = [], 0
        for r in rows:
            kind, year, n = split_period(r["period"])
            label = (
                SHORT[lang][n - 1] if kind == "month" else f"Q{n}" if kind == "quarter"
                else r["period"]
            )  # fmt: skip
            # a column names its year at the start and where the year changes
            columns.append(
                {"period": r["period"], "label": label,
                 "year": year if kind in ("month", "quarter") and year != year_before
                 else "",
                 "words": period_words(r["period"], lang),
                 "height": r[field] or 0, "value": r[field],
                 "change": marks.get(r["period"], [])}
            )  # fmt: skip
            year_before = year
        shown = [
            (period_words(r["period"], lang), r[field])
            for r in rows
            if r[field] is not None
        ]
        summary = summarise(w, key, shown, party)
    else:
        top = max([r["adopted"] + r["rejected"] for r in rows] + [1])
        bars = [
            {"label": r["area"] or "?", "for": round(100 * r["adopted"] / top, 1),
             "against": round(100 * r["rejected"] / top, 1),
             "value": f"{r['adopted']}–{r['rejected']}"}
            for r in rows
        ]  # fmt: skip
        first = rows[0]
        summary = w["areas"].format(
            name=first["name"] or first["area"] or "?",
            n=first["counted"],
            a=first["adopted"],
            r=first["rejected"],
        )
    notes = (
        []
        if view == "areas"
        else [
            w["change"].format(
                party=ch["party"],
                previous=joined(ch["previous"], w),
                date=day(ch["date"], lang),
            )
            for ch in changes
        ]
    )
    return {
        "title": title,
        "line": line,
        "until": until,
        "summary": summary,
        "bars": bars,
        "columns": columns,
        "notes": notes,
    }


def summarise(w: dict, key: str, values: list[tuple[str, int]], party: str) -> str:
    """The text alternative from the first and last value: most and least often for, or the
    first and last period."""
    if not values:
        return ""
    (first, p), (last, q) = values[0], values[-1]
    if len(values) == 1:
        one = w.get(f"{key}_one") or w["over_time_one"]
        return one.format(first=first, p=p, party=party)
    return w[key].format(first=first, p=p, last=last, q=q, party=party)
