"""The Senate (Eerste Kamer) for the parliament server: its papers and its Handelingen from the
officiële bekendmakingen SRU, and seats per group from the Kiesraad's election results.

The Senate publishes votes only in the Handelingen, about 36 to 42 days after the meeting: each
result is one sentence of the chair, parsed here. Endpoints and mappings in docs/sources-nl.md.
"""

import re
import time as clock
import xml.etree.ElementTree as ET
from datetime import UTC, date, datetime, timedelta
from functools import cache
from pathlib import Path
from typing import Any

import yaml

from countries.nl.parliament_xml import (
    handelingen_turns,
    matching,
    paginate,
    paper_text,
    text_pages,
    xml_root,
)
from govbot.core.errors import InvalidInput, NotFound, SourceError
from govbot.core.http import Response
from govbot.core.sources import Sources, make_source

CODE = "eerste-kamer"
PUBLISHER = "Eerste Kamer der Staten-Generaal"  # the SRU's dt.creator for Senate papers
SRU = "https://repository.overheid.nl/sru"
READER = "https://zoek.officielebekendmakingen.nl"
GZD = "{http://standaarden.overheid.nl/sru}"
LICENCE = "CC0 1.0"
CREATOR = 'dt.creator="Eerste Kamer der Staten-Generaal"'
HANDELINGEN = f"c.product-area==officielepublicaties AND w.publicatienaam==Handelingen AND {CREATOR}"
DEBATES = f'{HANDELINGEN} AND w.subrubriek=="Plenair debat"'
SPEECH_DAYS = 365  # days a speech search covers without date_from
PAPERS = (
    "c.product-area==officielepublicaties AND w.publicatienaam==Kamerstuk "
    f"AND dt.type==Kamerstuk AND {CREATOR}"
)
SEATS = Path(__file__).with_name("senate_seats.yaml")
# An empty vote search says why a recent vote is missing, so "not found" is the answer
EMPTY_TITLES = {
    "Stemmingen": (
        "Officiële bekendmakingen: Handelingen van de Eerste Kamer. Geen stemming gevonden. "
        "Een stemming van de Eerste Kamer staat hier pas ongeveer zes weken na de vergadering."
    )
}
# The Handelingen are the corrected report; eerstekamer.nl's same-day report is not read
LATE = (
    "Een vergadering van de Eerste Kamer staat hier pas ongeveer zes weken later; het "
    "ongecorrigeerde verslag van de dag zelf leest Govbot niet."
)
EMPTY_TITLES |= {
    "Plenair debat": f"Officiële bekendmakingen: Handelingen van de Eerste Kamer. Geen debat "
    f"gevonden. {LATE}",
    "Handelingen": f"Officiële bekendmakingen: Handelingen van de Eerste Kamer. Geen "
    f"spreekbeurt gevonden. {LATE}",
    "Commissies": "Officiële bekendmakingen: Handelingen van de Eerste Kamer. Van "
    "commissievergaderingen van de Eerste Kamer bestaat geen woordelijk verslag.",
}
DEBATE_UNKNOWN = (
    "The debate could not be looked up just now (the repository did not answer); this does "
    "not mean the vote had no plenary debate."
)
SEATS_UNKNOWN = (
    "Seats unknown: a group in this vote split off after the election, so the Kiesraad's "
    "seats per list do not give the seats per group. The groups for and against are listed."
)
NO_ELECTION = (
    "Seats unknown: no Senate election result is loaded for this date (the seats start at the "
    "term of June 2015). The groups for and against are listed."
)
GROUP_SIZES_UNKNOWN = (
    "Seats unknown: groups split off since the election, so the Kiesraad's seats per list are "
    "no longer the size of each group. The election's seats per list are in the source title."
)
UNREAD = (
    "Seats unknown: the chair's result sentence does not name the groups for and against in a "
    "form the server reads. The outcome is the chair's; see outcome_text."
)
PAGE = 20  # SRU records per request
BUDGET = 20.0  # seconds per search over Handelingen items
# subrubriek of a Senate paper; the rest is "other"
PAPER_TYPES = {
    "Voorstel van wet": "bill",
    "Motie": "motion",
    "Amendement": "amendment",
    "Brief": "letter",
    "Verslag": "report",
}

# A paper as the Handelingen cite it: (36938), (36917, letter H), (36800-XVII, letter G)
REF = re.compile(r"\(\s*(\d{5}(?:-[A-Z0-9]+)?)(?:,\s*(?:letter\s+)?([A-Z]{1,3}))?\s*\)")
BILL = re.compile(
    r"wetsvoorstel\s+(\d{5}(?:-[A-Z0-9]+)?)\b|\(\s*(\d{5}(?:-[A-Z0-9]+)?)\s*\)"
)
VERDICT = re.compile(r"\bis (aanvaard|aangenomen|verworpen)\b")
# "voor dit wetsvoorstel", "voor deze gewijzigde motie"; "Partij voor de Dieren" is a name
BY_PARTY = re.compile(
    r"fracties? van (?P<for>.+?) voor (?:dit|deze|het)\s+\S+(?:\s+\S+)?\s+hebben gestemd"
    r"(?: en de leden van de (?:de )?fracties? van (?P<against>.+?) ertegen)?"
)
UNANIMOUS = re.compile(r"met algemene stemmen")
ABSENT = re.compile(
    r"(?:merk|teken) (?:hierbij|daarbij) (?:op|aan) dat (?:de leden van )?(?:de )?"
    r"(?:fracties? van )?(?P<who>.+?) afwezig (?:is|zijn)"
)
ROLL_CALL = re.compile(r"^(Vóór|Voor|Tegen) stemmen de leden:\s*(?P<who>.+?)\.?$")
HAMMER = re.compile(r"zonder stemming (aangenomen|aanvaard)")


# seats


@cache
def elections() -> list[dict]:
    return yaml.safe_load(SEATS.read_text(encoding="utf-8"))


def election_on(day: str) -> dict | None:
    """The election whose members sat on day: the last one seated on or before it."""
    seated = [e for e in elections() if e["seated_from"] <= day]
    return seated[-1] if seated else None


def _key(name: str) -> str:
    return re.sub(r"^(de|het)\s+", "", name.strip(), flags=re.IGNORECASE).lower()


def group_of(election: dict | None, name: str) -> tuple[str, int]:
    """The abbreviation and seats of a group as the chair names it ("de PvdD", "het CDA",
    "GroenLinks-PvdA"); a group not on the election's lists keeps its name and has 0 seats, which makes the
    vote's seats unknown."""
    key = _key(name)
    for abbreviation, group in (election or {}).get("groups", {}).items():
        names = [abbreviation, *group["lists"], *group.get("names", [])]
        if key in (n.lower() for n in names):
            return abbreviation, group["seats"]
    return re.sub(r"^(de|het)\s+", "", name.strip()), 0


def kiesraad_source(election: dict, lists: bool = False) -> dict[str, Any]:
    """The Kiesraad's result; with lists, its seats per list in the title, for reference once
    groups split off and the seats per group are no longer known."""
    year = election["election"][:4]
    title = f"Kiesraad: verkiezingsuitslag Eerste Kamer {year} (zetels per lijst)"
    if lists:
        seats = ", ".join(f"{a} {g['seats']}" for a, g in election["groups"].items())
        title = (
            f"Kiesraad: zetels per lijst bij de verkiezing van de Eerste Kamer {year}: {seats}; "
            f"sinds {election['first_split']['date']} zijn fracties afgesplitst, dus dit zijn "
            "niet de huidige fractiegroottes"
        )
    return make_source(
        title=title,
        publisher="Kiesraad",
        url=election["url"],
        identifier=f"EK{year}"
        + ("-lijsten" if lists else ""),  # titles differ: keys too
        date=election["election"],
        retrieved_at=datetime.fromisoformat(election["retrieved"]).replace(tzinfo=UTC),
        licence=LICENCE,
    )


# parsing the Handelingen


def paragraphs(root: ET.Element) -> list[str]:
    return [
        " ".join("".join(el.itertext()).split())
        for el in root.iter()
        if el.tag == "al" or el.tag.endswith("}al")
    ]


def refs(text: str) -> list[str]:
    """The papers a paragraph cites, as 36917-H or 36938."""
    return [f"{d}-{letter}" if letter else d for d, letter in REF.findall(text)]


def _names(text: str) -> list[str]:
    return [n.strip() for n in re.split(r",\s*|\s+en\s+", text) if n.strip()]


def _title(paras: list[str], paper: str, fallback: str) -> str:
    """The case title: the first paragraph that cites the paper, without its lead-in and
    the reference itself."""
    for text in paras:
        if paper in refs(text) and not text.startswith("In stemming"):
            cut = next(m for m in REF.finditer(text) if paper in refs(m.group(0)))
            title = text[: cut.start()].strip()
            title = re.sub(r"^-\s*", "", title)
            title = re.sub(
                r"^(Aan de orde (is|zijn)\s+)?(de stemming(en)?\s+)?(in verband met\s+|over\s+)?"
                r"(het wetsvoorstel\s+|de\s+)?",
                "",
                title,
            )
            if title:
                return title[0].upper() + title[1:]
    return re.sub(r"^Stemming(en)?\s+(over\s+)?", "", fallback)


def _paper(subject: str, before: list[str], item_bills: list[str]) -> str | None:
    """The paper a vote is on: cited after "In stemming komt"; for "het wetsvoorstel", the
    only bill the item treats, else the bill named last before it."""
    found = refs(subject)
    if found:
        return found[0]
    if not subject.lower().startswith("het wetsvoorstel"):
        return None  # a proposal on the rules, a letter: no paper to cite
    if len(set(item_bills)) == 1:
        return item_bills[0]
    named = [a or b for text in before for a, b in BILL.findall(text)]
    return named[-1] if named else None


def votes_in(root: ET.Element, item: dict) -> list[dict]:
    """The votes of a Handelingen item: each "In stemming komt …" with the chair's result.
    Per vote: paper, title, kind, outcome, method, the groups for, against and absent (as the
    chair names them), the members for and against in a roll call, and the chair's words."""
    paras = paragraphs(root)
    bills = [d for d in item["dossiers"] if ";" not in d]
    found: list[dict] = []
    since = 0  # paragraphs after the previous vote
    starts = [i for i, t in enumerate(paras) if t.startswith("In stemming kom")]
    for n, start in enumerate(starts):
        end = starts[n + 1] if n + 1 < len(starts) else len(paras)
        subject = paras[start][len("In stemming komt") :].strip(" .")
        paper = _paper(subject, paras[since:start], bills)
        since = start + 1
        if not paper:
            continue
        vote: dict[str, Any] = {
            "paper": paper,
            "title": _title(paras, paper, item["title"]),
            "kind": "motion" if "motie" in subject.lower() else "bill",
            "outcome": None,
            "method": "by_party",
            "for": [],
            "against": [],
            "absent": [],
            "members": [],
            "unanimous": False,
            "text": "",
        }
        for text in paras[start + 1 : end]:
            roll = ROLL_CALL.match(text)
            verdict = VERDICT.search(text)
            if roll:
                vote["method"] = "by_member"
                position = "against" if roll.group(1) == "Tegen" else "for"
                vote["members"] += [
                    {"name": name, "position": position}
                    for name in _names(roll.group("who"))
                ]
            elif verdict and not vote["outcome"] and text.startswith("Ik constateer"):
                vote["outcome"] = (
                    "rejected" if verdict.group(1) == "verworpen" else "adopted"
                )
                vote["text"] = text
                vote["unanimous"] = bool(UNANIMOUS.search(text))
                groups = BY_PARTY.search(text)
                if groups:
                    vote["for"] = _names(groups.group("for"))
                    vote["against"] = _names(groups.group("against") or "")
                absent = ABSENT.search(text)
                vote["absent"] += _names(absent.group("who")) if absent else []
            elif vote["outcome"]:
                absent = ABSENT.search(text)
                vote["absent"] += _names(absent.group("who")) if absent else []
                break  # the chair moves on
        if vote["outcome"]:
            found.append(vote)
    return found


def hammered(root: ET.Element) -> list[dict]:
    """Bills adopted without a vote (hamerstukken): the bills an item lists, when it says
    they pass "zonder stemming"."""
    paras = paragraphs(root)
    verdict = next((t for t in paras if HAMMER.search(t)), None)
    if not verdict:
        return []
    found = {}
    for text in paras:
        bills = [d for d, letter in REF.findall(text) if not letter]
        if re.sub(r"^-\s*", "", text).lower().startswith("het wetsvoorstel") and bills:
            paper = bills[-1]
            found.setdefault(
                paper, {"paper": paper, "title": _title([text], paper, text)}
            )
    return [{**v, "text": verdict} for v in found.values()]


def records(root: ET.Element) -> list[dict]:
    """The metadata of each record in an SRU response, one dict per record; repeated
    elements (behandeldDossier) become lists."""
    found = []
    for record in root.iter(f"{GZD}gzd"):
        meta: dict[str, Any] = {"dossiers": []}
        for el in record.iter():
            name, text = el.tag.rsplit("}", 1)[-1], (el.text or "").strip()
            if name == "behandeldDossier" and text:
                meta["dossiers"].append(text)
            elif text and name not in meta:
                meta[name] = text
        meta["date"] = (meta.get("datumVergadering") or meta.get("date") or "")[:10]
        found.append(meta)
    return found


def base_id(identifier: str) -> str:
    """An item's id without the -n1 of a republication, which holds the same text."""
    return re.sub(r"-n\d+$", "", identifier)


def case_number(value: str) -> str:
    """36917-H from "36917 H", "36917, letter H" or "36917;H"; 36800-XVII stays."""
    text = re.sub(r"[\s,;]+(?:letter\s+)?", "-", value.strip(), flags=re.IGNORECASE)
    return re.sub(r"-+", "-", text).upper()


def dossier_forms(number: str) -> list[str]:
    """The behandeldDossier values a case number can have: 36917-I is motion I (36917;I)
    or a dossier with a suffix, as 36945-I, a budget chapter."""
    head, _, tail = number.rpartition("-")
    return [number, f"{head};{tail}"] if head and tail.isalpha() else [number]


def is_dossier(value: str | None) -> bool:
    """A Senate case number (36938, 36917-H), which the House never uses (2026Z26127)."""
    return bool(value and re.match(r"\s*\d{5}(\b|-)", value))


def wanted(args: dict[str, Any]) -> bool:
    """Whether a vote or decision search is for the Senate: chamber eerste-kamer, or no chamber
    and a case number in dossier form. An explicit tweede-kamer stays with the House."""
    chamber = args.get("chamber")
    return chamber == CODE or (not chamber and is_dossier(args.get("case_number")))


def covers(wanted: str, number: str) -> bool:
    """Whether a case number is the one asked for, or a motion on it: a dossier (36917) also
    gives the votes on its motions (36917-H), so a motion asked for by its dossier is found."""
    return number == wanted or number.startswith(wanted + "-")


class Senate:
    """The Senate's half of the parliament tools; the Adapter hands over calls for it."""

    def __init__(self, config, http, publisher: str):
        self.config = config
        self.http = http
        self.publisher = publisher

    async def _sru(
        self, query: str, start: int = 1, count: int = PAGE
    ) -> tuple[ET.Element, Response]:
        response = await self.http.get(
            SRU,
            {"query": query, "maximumRecords": str(count), "startRecord": str(start)},
        )
        if response.status != 200:
            raise SourceError(
                f"HTTP {response.status}", url=response.url, status=response.status
            )
        return xml_root(response.content, response.url), response

    def _source(self, meta: dict, response: Response, title: str | None = None) -> dict:
        return make_source(
            title=title or meta.get("title") or meta["identifier"],
            publisher=self.publisher,
            url=f"{READER}/{meta['identifier']}.html",
            identifier=meta["identifier"],
            date=meta.get("date") or self.config.today(),
            retrieved_at=response.retrieved_at,
            licence=LICENCE,
        )

    def _searched(self, what: str, response: Response | None) -> dict:
        """The collection searched, for a result without hits."""
        return make_source(
            title=EMPTY_TITLES.get(
                what, f"Officiële bekendmakingen: {what} van de Eerste Kamer"
            ),
            publisher=self.publisher,
            url=READER,
            identifier=f"{what}-ek",
            date=self.config.today(),
            retrieved_at=response.retrieved_at if response else datetime.now(UTC),
            licence=LICENCE,
        )

    @staticmethod
    def _dates(args: dict[str, Any]) -> list[str]:
        found = []
        if args.get("date_from"):
            found.append(f"dt.date>={args['date_from']}")
        if args.get("date_to"):
            found.append(f"dt.date<={args['date_to']}")
        return found

    @staticmethod
    def _terms(query: str | None) -> list[str]:
        found = re.findall(r'"([^"]+)"|(\S+)', query or "")
        cleaned = (
            " ".join(re.sub(r"[()=<>/\\*?^]", " ", a or b).split()) for a, b in found
        )
        return [f'"{t}"' if " " in t else t for t in cleaned if t]

    # papers

    async def search_documents(self, args: dict[str, Any]) -> dict[str, Any]:
        cql = [PAPERS, *self._dates(args), *self._terms(args.get("query"))]
        if args.get("dossier"):
            cql.append(f'w.dossiernummer=="{args["dossier"].replace(" ", "")}"')
        wanted, exclude = args.get("type"), ""
        if wanted == "other":
            # CQL's NOT is binary, as AND: "a AND b NOT c NOT d"
            exclude = "".join(f' NOT w.subrubriek=="{s}"' for s in PAPER_TYPES)
        elif wanted:
            kinds = [s for s, t in PAPER_TYPES.items() if t == wanted]
            if not kinds:
                return self._empty_documents()
            cql.append("(" + " OR ".join(f'w.subrubriek=="{s}"' for s in kinds) + ")")
        limit, offset = args.get("limit", 10), args.get("offset", 0)
        root, response = await self._sru(
            " AND ".join(cql) + exclude + " sortBy dt.date/sort.descending",
            offset + 1,
            limit,
        )
        total = int(root.findtext(".//{*}numberOfRecords") or 0)
        sources = Sources()
        results = [
            {
                "document_id": m["identifier"],
                "title": m.get("documenttitel") or m.get("title") or m["identifier"],
                "type": PAPER_TYPES.get(m.get("subrubriek"), "other"),
                "date": m["date"],
                "dossier": m.get("dossiernummer"),
                "number": m.get("ondernummer"),
                "text_status": "ok",  # a paper in the SRU has its published text
                "format": "xml",
                "source": sources.add(self._source(m, response)),
            }
            for m in records(root)
        ]
        if not results:
            sources.add(self._searched("Kamerstukken", response))
        return {
            "results": results,
            "total": total,
            "next_offset": offset + limit if total > offset + limit else None,
            "sources": sources,
        }

    def _empty_documents(self):
        return {
            "results": [],
            "total": 0,
            "next_offset": None,
            "sources": [self._searched("Kamerstukken", None)],
        }

    async def paper(self, key: str) -> tuple[dict, Response]:
        """The SRU record of a published paper (kst-…), of either chamber."""
        root, response = await self._sru(
            f'c.product-area==officielepublicaties AND dt.identifier=="{key}"', count=1
        )
        found = [m for m in records(root) if m.get("identifier") == key]
        if not found:
            raise NotFound(f"There is no document {key}.")
        return found[0], response

    async def get_document(
        self, args: dict[str, Any], meta: dict, response: Response
    ) -> dict[str, Any]:
        """A Senate paper, from its SRU record (see paper) and its XML."""
        key = meta["identifier"]
        paper = await self.http.get(meta["url"])
        if paper.status != 200:
            raise SourceError(
                f"HTTP {paper.status}", url=paper.url, status=paper.status
            )
        pages = text_pages(paper_text(xml_root(paper.content, paper.url)))
        page = args.get("page", 1)
        if page > max(1, len(pages)):
            raise InvalidInput(
                f"Page {page} is beyond the {len(pages)} pages of this document."
            )
        kind = PAPER_TYPES.get(meta.get("subrubriek"), "other")
        dossier, letter = meta.get("dossiernummer"), meta.get("ondernummer")
        title = meta.get("documenttitel") or meta.get("title") or key
        case = None
        if dossier and kind in ("motion", "amendment") and letter:
            case = {
                "case_id": f"{dossier}-{letter}",
                "number": f"{dossier}-{letter}",
                "title": title,
                "type": kind,
            }
        elif dossier:
            case = {
                "case_id": dossier,
                "number": dossier,
                "title": meta.get("dossiertitel") or dossier,
                "type": "bill",
            }
        sources = Sources()
        main = sources.add(self._source(meta, response, title))
        return {
            "document_id": key,
            "title": title,
            "type": kind,
            "date": meta["date"],
            "dossier": dossier,
            "number": letter,
            "submitters": [
                {"name": n.strip(), "party": None}
                for n in re.split(r",|;", meta.get("indiener") or "")
                if n.strip()
            ],
            "case": case,
            "text": pages[page - 1] if pages else None,
            "page": page,
            "pages": len(pages),
            "format": "xml" if pages else None,
            "text_status": "ok" if pages else "no_file",
            "pages_with_text": None,
            "pages_total": None,
            "size": None,
            # shortcut: attachments (blg-…, mostly PDF) are left out; add them when asked for
            "attachments": [],
            "source": main,
            "sources": sources,
        }

    # votes and decisions

    async def _item(self, meta: dict) -> ET.Element:
        content = await self.http.get(meta["url"])
        if content.status != 200:
            raise SourceError(
                f"HTTP {content.status}", url=content.url, status=content.status
            )
        return xml_root(content.content, content.url)

    async def _scan(self, args: dict[str, Any], rubrics: list[str], keep, wanted: int):
        """Handelingen items of these rubrics newest first, each turned into results by keep,
        until wanted results are found, the items run out or the time budget is spent."""
        cql = [
            HANDELINGEN,
            "(" + " OR ".join(f"w.subrubriek=={r}" for r in rubrics) + ")",
        ]
        if args.get("case_number"):
            number = case_number(args["case_number"])
            # == is the exact value; = matches its words, so 36917 also finds 36917;H
            exact = [f'w.behandeldDossier=="{f}"' for f in dossier_forms(number)]
            cql.append(
                "(" + " OR ".join([*exact, f'w.behandeldDossier="{number}"']) + ")"
            )
        cql += self._dates(args) + self._terms(args.get("query"))
        query = " AND ".join(cql) + " sortBy dt.date/sort.descending"
        words = [w.strip('"').lower() for w in self._terms(args.get("query"))]
        deadline = clock.monotonic() + BUDGET
        found: list[dict] = []
        seen: set[tuple[str, str]] = set()
        start, response = 1, None
        while len(found) < wanted and clock.monotonic() < deadline:
            root, response = await self._sru(query, start)
            metas = [
                m
                for m in records(root)
                if m.get("identifier", "").startswith("h-ek-")
                and m.get("url", "").endswith(".xml")
            ]
            for meta in metas:
                if len(found) >= wanted or clock.monotonic() > deadline:
                    break
                results = keep(meta, await self._item(meta), response)
                if (
                    words
                ):  # the item matched on its full text: prefer its votes on the words
                    named = [
                        r
                        for r in results
                        if all(
                            w in f"{r['case']['title']} {meta.get('title')}".lower()
                            for w in words
                        )
                    ]
                    results = named or results
                for result in results:
                    # an item republished as …-n1 holds the same votes
                    if (result["date"], result["case"]["number"]) not in seen:
                        seen.add((result["date"], result["case"]["number"]))
                        found.append(result)
            if sum(1 for _ in root.iter(f"{GZD}gzd")) < PAGE:
                break
            start += PAGE
        return found, response

    def _vote(self, meta: dict, vote: dict) -> dict[str, Any]:
        """A parsed vote with seats: the groups' seats at the election their members sat from."""
        election = election_on(meta["date"])
        parties = {}
        lists = {
            "for": vote["for"],
            "against": vote["against"],
            "not_participating": vote["absent"],
        }
        if vote["unanimous"] and not vote["for"]:
            absent = {group_of(election, g)[0] for g in vote["absent"]}
            lists["for"] = [
                g for g in (election or {}).get("groups", {}) if g not in absent
            ]
        for position, names in lists.items():
            for name in names:
                party, seats = group_of(election, name)
                parties.setdefault(
                    party, {"party": party, "seats": seats, "position": position}
                )
        members = [
            {"name": m["name"], "party": "", "position": m["position"]}
            for m in vote["members"]
        ]
        if vote["method"] == "by_member":
            parties = {}  # the roll call names members without their group
        totals: dict[str, int | None] = dict.fromkeys(
            ("for", "against", "not_participating"), 0
        )
        # seats only when every group is on the election's lists: a group formed later, no
        # election or an unread sentence make every seat count wrong
        note = None
        if vote["method"] == "by_member":
            for m in members:
                totals[m["position"]] += 1
        elif not election:
            note = NO_ELECTION
        elif not vote["unanimous"] and not (vote["for"] and vote["against"]):
            note = UNREAD  # "Ik constateer dat de motie is aangenomen.": no groups to count
        elif meta["date"] >= election.get("first_split", {}).get("date", "9999"):
            note = SEATS_UNKNOWN  # the split group's seats left its list, even when unnamed
        elif not all(p["seats"] for p in parties.values()):
            note = SEATS_UNKNOWN
        else:
            for p in parties.values():
                totals[p["position"]] += p["seats"]
        if note:
            totals = dict.fromkeys(totals)
            parties = {k: {**p, "seats": None} for k, p in parties.items()}
        number = vote["paper"]
        return {
            "vote_id": f"{meta['identifier']}:{number}",
            "date": meta["date"],
            "outcome": vote["outcome"],
            "outcome_text": vote["text"],
            "method": vote["method"],
            "case": {
                "case_id": number,
                "number": number,
                "title": vote["title"],
                "type": vote["kind"],
            },
            "debate": None,
            "totals": totals,
            "seats_note": note,
            "parties": list(parties.values()),
            "members": members,
            "election": None
            if note
            else election,  # cited only when its seats are used
        }

    def _matches(self, args: dict[str, Any], vote: dict) -> bool:
        if args.get("case_number") and not covers(
            case_number(args["case_number"]), vote["case"]["number"]
        ):
            return False
        if args.get("outcome") and vote["outcome"] != args["outcome"]:
            return False
        if args.get("type") and vote["case"]["type"] != args["type"]:
            return False
        if args.get("party"):
            party = args["party"].lower()
            positions = [
                p["position"]
                for p in vote.get("parties", [])
                if p["party"].lower() == party
            ]
            if not positions or (
                args.get("position") and args["position"] not in positions
            ):
                return False
        return True

    async def search_votes(self, args: dict[str, Any]) -> dict[str, Any]:
        limit, offset = args.get("limit", 10), args.get("offset", 0)
        sources = Sources()

        def keep(meta, root, response):
            found = []
            for parsed in votes_in(root, meta):
                vote = self._vote(meta, parsed)
                if not self._matches(args, vote):
                    continue
                source = sources.add(self._source(meta, response))
                if vote["election"]:
                    sources.add(kiesraad_source(vote["election"]))
                found.append(
                    {
                        "vote_id": vote["vote_id"],
                        "date": vote["date"],
                        "outcome": vote["outcome"],
                        "method": vote["method"],
                        "for": vote["totals"]["for"],
                        "against": vote["totals"]["against"],
                        "seats_note": vote["seats_note"],
                        "chamber": CODE,
                        "case": vote["case"],
                        "debate": None,
                        "source": source,
                    }
                )
            return found

        found, response = await self._scan(
            args, ["Stemmingen"], keep, offset + limit + 1
        )
        return self._page(found, args, sources, response, "Stemmingen")

    def _page(self, found, args, sources, response, what):
        limit, offset = args.get("limit", 10), args.get("offset", 0)
        page = found[offset : offset + limit]
        if not page:
            sources.add(self._searched(what, response))
        return {
            "results": page,
            "total": None,
            "next_offset": offset + limit if len(found) > offset + limit else None,
            "sources": sources,
        }

    async def search_decisions(self, args: dict[str, Any]) -> dict[str, Any]:
        limit, offset = args.get("limit", 10), args.get("offset", 0)
        sources = Sources()
        wanted_number = (
            case_number(args["case_number"]) if args.get("case_number") else None
        )

        def keep(meta, root, response):
            found = []
            decisions = [
                {
                    **self._vote(meta, v),
                    "decision_id": f"{meta['identifier']}:{v['paper']}",
                }
                for v in votes_in(root, meta)
            ] + [
                {
                    "decision_id": f"{meta['identifier']}:{h['paper']}",
                    "vote_id": None,
                    "date": meta["date"],
                    "outcome": "adopted",
                    "outcome_text": h["text"],
                    "case": {
                        "case_id": h["paper"],
                        "number": h["paper"],
                        "title": h["title"],
                        "type": "bill",
                    },
                }
                for h in hammered(root)
            ]
            for d in decisions:
                if wanted_number and not covers(wanted_number, d["case"]["number"]):
                    continue
                if args.get("outcome") and d["outcome"] != args["outcome"]:
                    continue
                if args.get("type") and d["case"]["type"] != args["type"]:
                    continue
                found.append(
                    {
                        "decision_id": d["decision_id"],
                        "date": d["date"],
                        "outcome": d["outcome"],
                        "outcome_text": d["outcome_text"],
                        "case": d["case"],
                        "vote_id": d.get("vote_id", d["decision_id"]),
                        "chamber": CODE,
                        "source": sources.add(self._source(meta, response)),
                    }
                )
            return found

        found, response = await self._scan(
            args, ["Stemmingen", "Hamerstukken"], keep, offset + limit + 1
        )
        return self._page(found, args, sources, response, "Stemmingen")

    async def get_vote(self, args: dict[str, Any]) -> dict[str, Any]:
        item, _, number = args["vote_id"].strip().lower().partition(":")
        root, response = await self._sru(
            f'c.product-area==officielepublicaties AND dt.identifier=="{item}"', count=1
        )
        metas = [
            m
            for m in records(root)
            if m.get("identifier") == item and m.get("url", "").endswith(".xml")
        ]
        if not metas or not number:
            raise NotFound(f"There is no vote {args['vote_id']}.")
        meta = metas[0]
        votes = [
            v
            for v in votes_in(await self._item(meta), meta)
            if v["paper"] == case_number(number)
        ]
        if not votes:
            raise NotFound(f"There is no vote {args['vote_id']}.")
        vote = self._vote(meta, votes[0])
        try:
            vote["debate"] = await self.debate_of(meta["date"], vote["case"])
        except (
            SourceError
        ):  # the vote was read: keep it, and say why its debate is missing
            vote["debate"], vote["debate_note"] = None, DEBATE_UNKNOWN
        sources = Sources()
        main = sources.add(self._source(meta, response))
        election = vote.pop("election")
        if election:
            sources.add(kiesraad_source(election))
        return {**vote, "chamber": CODE, "source": main, "sources": sources}

    # parties

    async def list_parties(self, args: dict[str, Any]) -> dict[str, Any]:
        day = args.get("date") or self.config.today().isoformat()
        election = election_on(day)
        sources = Sources()
        parties, note = [], None
        if election:
            later = [e["seated_from"] for e in elections() if e["seated_from"] > day]
            split = day >= election.get("first_split", {}).get("date", "9999")
            note = GROUP_SIZES_UNKNOWN if split else None
            source = sources.add(kiesraad_source(election, lists=split))
            # in the order of the election's seats, which stay in the source title
            ranked = sorted(
                election["groups"].items(), key=lambda g: (-g[1]["seats"], g[0])
            )
            for abbreviation, group in ranked:
                parties.append(
                    {
                        "party_id": abbreviation,
                        "abbreviation": abbreviation,
                        "name": " / ".join(group["lists"]),
                        "seats": None if split else group["seats"],
                        "seated_from": election["seated_from"],
                        "seated_until": later[0] if later else None,
                        "source": source,
                    }
                )
        else:
            sources.add(kiesraad_source(elections()[0]))
        return {"parties": parties, "seats_note": note, "sources": sources}

    # debates, reports and speeches: plenary meetings, from the Handelingen

    async def _handelingen_item(self, report_id: str) -> tuple[dict, Response]:
        key = report_id.strip().lower()
        try:
            meta, response = await self.paper(key)
        except NotFound:
            meta = {}
        if not key.startswith("h-ek-") or not meta.get("url", "").endswith(".xml"):
            raise NotFound(f"There is no report {report_id}.")
        return meta, response

    def _debate(self, meta: dict, sources: Sources, response: Response) -> dict:
        return {
            "debate_id": meta["identifier"],
            "title": meta.get("title") or meta["identifier"],
            "kind": "plenary",
            "date": meta["date"],
            "committee": None,
            "report_id": meta["identifier"],
            "source": sources.add(self._source(meta, response)),
        }

    async def search_debates(self, args: dict[str, Any]) -> dict[str, Any]:
        sources = Sources()
        limit, offset = args.get("limit", 10), args.get("offset", 0)
        if args.get("kind") == "committee":
            sources.add(self._searched("Commissies", None))
            return {"results": [], "total": 0, "next_offset": None, "sources": sources}
        titles = [f"dt.title={t}" for t in self._terms(args.get("query"))]
        root, response = await self._sru(
            " AND ".join([DEBATES, *self._dates(args), *titles])
            + " sortBy dt.date/sort.descending",
            offset + 1,
            limit,
        )
        total = int(root.findtext(".//{*}numberOfRecords") or 0)
        results, seen = [], set()
        for m in records(root):
            key = base_id(m.get("identifier", ""))
            # shortcut: a republished copy on another page is not caught
            xml = m.get("url", "").endswith(".xml")
            if key.startswith("h-ek-") and xml and key not in seen:
                seen.add(key)
                results.append(self._debate(m, sources, response))
        if not results:
            sources.add(self._searched("Plenair debat", response))
        return {
            "results": results,
            "total": total,
            "next_offset": offset + limit if offset + limit < total else None,
            "sources": sources,
        }

    async def debate_of(self, day: str, case: dict) -> dict | None:
        """The last plenary debate on a vote's dossier, on or before the vote: where its
        motions were submitted and its groups spoke."""
        number = case["number"]
        if case.get("type") == "motion":
            number = number.rpartition("-")[0] or number
        root, _ = await self._sru(
            f'{DEBATES} AND w.behandeldDossier="{number.replace("-", " ")}" '
            f"AND dt.date<={day} sortBy dt.date/sort.descending",
            count=1,
        )
        found = [m for m in records(root) if m.get("url", "").endswith(".xml")]
        if not found:
            return None
        meta = found[0]
        return {
            "debate_id": meta["identifier"],
            "report_id": meta["identifier"],
            "title": meta.get("title") or meta["identifier"],
            "date": meta["date"],
        }

    async def get_report(self, args: dict[str, Any]) -> dict[str, Any]:
        meta, response = await self._handelingen_item(args["report_id"])
        turns = handelingen_turns(await self._item(meta))
        pages = paginate([t["text"] for t in turns]) or [[]]
        page = args.get("page", 1)
        if page > len(pages):
            raise InvalidInput(
                f"Page {page} is beyond the {len(pages)} pages of this report."
            )
        sources = Sources()
        main = sources.add(self._source(meta, response))
        return {
            "report_id": meta["identifier"],
            "title": meta.get("title") or meta["identifier"],
            "date": meta["date"],
            "status": "final",
            "turns": [
                {k: turns[i][k] for k in ("speaker", "party", "role", "text")}
                for i in pages[page - 1]
            ],
            "page": page,
            "pages": len(pages),
            "source": main,
            "sources": sources,
        }

    def _speeches(self, meta, root, args, sources, response) -> list[dict]:
        hits = matching(
            handelingen_turns(root),
            args.get("query"),
            args.get("party"),
            args.get("speaker"),
        )
        if not hits:
            return []
        source = sources.add(self._source(meta, response))
        debate = meta.get("subrubriek") == "Plenair debat"
        return [
            {
                "report_id": meta["identifier"],
                "debate_id": meta["identifier"] if debate else None,
                "title": meta.get("title") or meta["identifier"],
                "kind": "plenary",
                "date": meta["date"],
                "speaker": t["speaker"],
                "party": t["party"],
                "role": t["role"],
                "passage": t["passage"],
                "status": "final",
                "source": source,
            }
            for t in hits
        ]

    async def search_speeches(self, args: dict[str, Any]) -> dict[str, Any]:
        limit, offset = args.get("limit", 10), args.get("offset", 0)
        today = self.config.today()
        until = min(date.fromisoformat(args.get("date_to") or today.isoformat()), today)
        since = (
            date.fromisoformat(args["date_from"])
            if args.get("date_from")
            else until - timedelta(days=SPEECH_DAYS)
        )
        if since > until:
            raise InvalidInput("date_from is after date_to.")
        sources = Sources()
        found: list[dict] = []
        response = None
        covered = since  # the oldest day searched in full
        if args.get("report_id"):
            meta, response = await self._handelingen_item(args["report_id"])
            found = self._speeches(
                meta, await self._item(meta), args, sources, response
            )
            since = until = covered = date.fromisoformat(meta["date"])
        elif args.get("kind") != "committee":
            covered = await self._speech_scan(args, since, until, sources, found)
        page = found[offset : offset + limit]
        if not page:
            what = "Commissies" if args.get("kind") == "committee" else "Handelingen"
            sources.add(self._searched(what, response))
        return {
            "results": page,
            "total": len(found) if args.get("report_id") else None,
            "next_offset": offset + limit if len(found) > offset + limit else None,
            "searched": {
                "date_from": max(covered, since).isoformat(),
                "date_to": until.isoformat(),
            },
            "sources": sources,
        }

    async def _speech_scan(self, args, since, until, sources, found) -> date:
        """Matching turns of the Handelingen items in the range, newest first, until enough
        are found or the time is spent; returns the oldest day searched in full."""
        wanted = args.get("offset", 0) + args.get("limit", 10) + 1
        deadline = clock.monotonic() + BUDGET
        words = [args.get(k) for k in ("query", "party", "speaker")]
        cql = [
            HANDELINGEN,
            f"dt.date>={since.isoformat()}",
            f"dt.date<={until.isoformat()}",
            *self._terms(" ".join(w for w in words if w)),
        ]
        query = " AND ".join(cql) + " sortBy dt.date/sort.descending"
        start, covered, seen = 1, until + timedelta(days=1), set()
        while True:
            if clock.monotonic() > deadline:
                return covered
            root, response = await self._sru(query, start)
            metas = records(root)
            for meta in metas:
                if len(found) >= wanted:
                    return since
                if clock.monotonic() > deadline:
                    return covered
                key = base_id(meta.get("identifier", ""))
                if (
                    not (
                        key.startswith("h-ek-") and meta.get("url", "").endswith(".xml")
                    )
                    or key in seen
                ):
                    continue
                seen.add(key)
                root_item = await self._item(meta)
                found += self._speeches(meta, root_item, args, sources, response)
                # items of this day may follow; the days after it are done
                covered = min(
                    covered, date.fromisoformat(meta["date"]) + timedelta(days=1)
                )
            if len(metas) < PAGE:
                return since
            start += PAGE
