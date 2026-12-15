"""ParliamentAdapter for the Netherlands: Tweede Kamer open data (OData and SyncFeed) and the
officiële bekendmakingen SRU for the text of published papers.

Endpoints as verified in docs/sources-nl.md; the value mappings are under "nl mapping" in
docs/architecture.md.
"""

import asyncio
import html
import json
import os
import re
import time as clock
import xml.etree.ElementTree as ET
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlsplit

from cachetools import LRUCache

from countries.nl import senate
from countries.nl import votes_index as counting
from countries.nl.laws_index import match_expression
from countries.nl.parliament_files import MAX_BYTES, file_text
from countries.nl.parliament_xml import (
    VLOS,
    activity_turns,
    handelingen_turns,
    matching,
    paginate,
    paper_text,
    report,
    terms,
    text_pages,
    xml_root,
)
from govbot.core.adapters import Change
from govbot.core.config import CountryConfig
from govbot.core.errors import (
    GovbotError,
    InvalidInput,
    NotFound,
    SourceError,
    SourceUnavailable,
)
from govbot.core.http import Response, SourceClient
from govbot.core.log import log
from govbot.core.sources import Sources, make_source

ODATA = "https://gegevensmagazijn.tweedekamer.nl/OData/v4/2.0"
HOUSE = "tweede-kamer"  # the chamber code of results from the Tweede Kamer open data
FEED = "https://gegevensmagazijn.tweedekamer.nl/SyncFeed/2.0/Feed"
SRU = "https://repository.overheid.nl/sru"
READER = "https://zoek.officielebekendmakingen.nl"
# Pages on tweedekamer.nl for people; the OData record stays the identifier.
TK = "https://www.tweedekamer.nl"
PARTIES_PAGE = f"{TK}/kamerleden_en_commissies/fracties"
COLLECTION_PAGES = {
    "Document": f"{TK}/kamerstukken",
    "Zaak": f"{TK}/kamerstukken",
    "Besluit": f"{TK}/kamerstukken/stemmingsuitslagen",
    "Activiteit": f"{TK}/debat_en_vergadering",
    "Verslag": f"{TK}/debat_en_vergadering",
    "Fractie": PARTIES_PAGE,
}
PAPER_KINDS = ("Motie", "Amendement", "Voorstel van wet")
# DocumentNummer, such as 2026D55799
DOCUMENT_NUMBER = re.compile(r"^\d{4}D\d{5}$", re.IGNORECASE)
GUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
ATOM = "{http://www.w3.org/2005/Atom}"
TKDATA = "{http://www.tweedekamer.nl/xsd/tkData/v1-0}"
GZD = "{http://standaarden.overheid.nl/sru}"
FILE_SECONDS = 20  # budget for downloading and reading the file behind a document
FILE_FORMATS = {
    "application/pdf": "pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
}
DCTERMS = "{http://purl.org/dc/terms/}"

# (start of Soort, document_type); the first match wins. Covers Document and Zaak.
DOCUMENT_TYPES = [
    ("Wetsvoorstel", "bill"),
    ("Voorstel van wet", "bill"),
    ("Wetgeving", "bill"),
    ("Amendement", "amendment"),
    ("Motie", "motion"),
    ("Brief regering", "letter"),
    ("Brief Kamer", "letter"),
    ("Brief commissie", "letter"),
    ("Schriftelijke vragen", "written_questions"),
    ("Antwoord schriftelijke vragen", "answers"),
    ("Verslag", "report"),
]
POSITIONS = {"Voor": "for", "Tegen": "against", "Niet deelgenomen": "not_participating"}
METHODS = {"Met handopsteken": "by_party", "Hoofdelijk": "by_member"}
PLENARY = ["Plenair debat", "Vragenuur"]  # starts of Activiteit.Soort
COMMITTEE = ["Commissiedebat", "Wetgevingsoverleg", "Notaoverleg"]
FEED_KINDS = {
    "Document": "document",
    "Besluit": "decision",
    "Stemming": "vote",
    "Activiteit": "debate",
}
FEED_END = 2**31 - 1  # largest skiptoken the SyncFeed accepts
# shortcut: the Handelingen reach the SRU 52 to 61 days after a meeting (measured 2026-12-09),
# so the uncorrected reports are searched for 10 weeks back; widen it if the delay grows.
DRAFT_WINDOW = timedelta(weeks=10)
CHAIN = 6  # day spans per OData filter: 7 passed and 8 got HTTP 400 (2026-12-09)
SPEECH_DAYS = timedelta(
    days=6
)  # without date_from: a week up to date_to, about 2 s cold
SPEECH_BUDGET = (
    20.0  # seconds per search_speeches call; then it reports the days it covered
)
HANDELINGEN = (
    'w.publicatienaam==Handelingen AND dt.creator="Tweede Kamer der Staten-Generaal"'
)


def document_type(soort: str | None) -> str:
    return next(
        (t for start, t in DOCUMENT_TYPES if (soort or "").startswith(start)), "other"
    )


def outcome(besluit_soort: str | None) -> str:
    text = (besluit_soort or "").lower()
    if text in ("stemmen - aangenomen", "stemmen - zonder stemming aannemen"):
        return "adopted"
    if text == "stemmen - verworpen":
        return "rejected"
    if "ingetrokken" in text:
        return "withdrawn"
    if "aangehouden" in text or "uitgesteld" in text:
        return "postponed"
    return "other"


# Kabinetsappreciatie values that carry no appreciation
NO_APPRECIATION = {
    "Nog niet bekend",
    "Niet beschikbaar bij gewijzigde moties en/of amendementen",
    "Geen (expliciete) appreciatie",
}


def appreciation(zaak: dict) -> str | None:
    """The cabinet's appreciation of a motion or amendment, such as "Ontraden"."""
    value = (zaak.get("Kabinetsappreciatie") or "").strip()
    return value if value and value not in NO_APPRECIATION else None


def vote_totals(
    method: str, parties: list[dict], members: list[dict]
) -> dict[str, int]:
    """Totals counted from the positions: seats per party, or one per member."""
    totals = dict.fromkeys(POSITIONS.values(), 0)
    if method == "by_member":
        for m in members:
            totals[m["position"]] += 1
    else:
        for p in parties:
            totals[p["position"]] += p["seats"]
    return totals


def seat_counts(seats: list[dict]) -> dict[str, int]:
    """Seats per Fractie_Id, counting each FractieZetel once: on the day one member leaves and
    the next arrives, both hold the same seat."""
    found: dict[str, set[str]] = {}
    for s in seats:
        fractie = (s.get("FractieZetel") or {}).get("Fractie_Id")
        if fractie:
            found.setdefault(fractie, set()).add(s["FractieZetel_Id"])
    return {fractie: len(zetels) for fractie, zetels in found.items()}


def quote(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


# Words that match nearly every case title; each query word costs the source a full scan.
STOPWORDS = {
    "de",
    "het",
    "een",
    "en",
    "of",
    "van",
    "in",
    "op",
    "over",
    "voor",
    "met",
    "door",
    "aan",
    "te",
    "bij",
    "om",
    "als",
    "dat",
    "die",
    "is",
    "niet",
    "naar",
    "uit",
    "tot",
    "zijn",
    "ook",
    "dan",
    "nog",
    "wel",
    "lid",
    "leden",
    "motie",
    "the",
    "a",
    "an",
    "and",
    "or",
    "to",
    "on",
    "for",
    "with",
    "by",
    "about",
    "be",
    "that",
    "this",
    "from",
    "at",
    "as",
    "motion",
}
# seconds to wait before asking for a smallest votes page again, so a short outage at the
# source does not end a build of an hour
INDEX_WAITS = (60, 120, 240, 480, 900)
CASE_LIMIT = 100  # an Id in (...) list of 100 stays within the source's limits
# more words exceed the source's 100-node filter limit (HTTP 400); six fit with type and
# date_from (2026-12-10)
MAX_WORDS = 6


def words(query: str | None) -> list[str]:
    """The distinctive words of a query: stopwords out, at most MAX_WORDS; the query as typed
    when it holds nothing else. The source matches each word as a substring of the title, so a
    word of more than eight letters loses its last three: `intrekking` then also finds `intrekken`.
    A word with a digit stays whole."""
    found = (query or "").replace('"', " ").split()
    kept = ([w for w in found if w.lower() not in STOPWORDS] or found)[:MAX_WORDS]
    # numbers such as 2026Z26127 stay whole: a shortened one matches a thousand cases
    return [
        w[:-3] if len(w) > 8 and not any(c.isdigit() for c in w) else w for w in kept
    ]


def any_of(starts: list[str], field: str = "Soort") -> str:
    return "(" + " or ".join(f"startswith({field},{quote(s)})" for s in starts) + ")"


def document_page(number: str | None) -> str | None:
    return f"{TK}/kamerstukken/detail?id={number}&did={number}" if number else None


def case_page(zaken: list[dict]) -> str | None:
    """The case page, which shows the vote result; it needs a document of the case."""
    zaak = zaken[0] if zaken else {}
    documents = sorted(
        (d for d in zaak.get("Document") or [] if d.get("DocumentNummer")),
        key=lambda d: (d.get("Datum") or "", d.get("Volgnummer") or 0),
    )
    if not zaak.get("Nummer") or not documents:
        return None
    return f"{TK}/kamerstukken/detail?id={zaak['Nummer']}&did={documents[-1]['DocumentNummer']}"


def activity_page(plenary: bool, number: str | None) -> str | None:
    if not number:
        return None
    if plenary:
        return f"{TK}/debat_en_vergadering/plenaire_vergaderingen/details/activiteit?id={number}"
    return f"{TK}/debat_en_vergadering/commissievergaderingen/details?id={number}"


def party_pages(page: bytes) -> dict[str, str]:
    """Party page per full name, from the links on the parties page."""
    found = {}
    for path, text in re.findall(
        r'<a[^>]+href="(/kamerleden_en_commissies/fracties/[^"]+)"[^>]*>(.*?)</a>',
        page.decode("utf-8", "replace"),
        re.DOTALL,
    ):
        name = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", text)).split())
        found[name] = TK + path
    return found


def dossier_match(value: str) -> str:
    """The filter on a Kamerstukdossier k for a dossier such as 36200 or 36200-VII."""
    number, _, extra = value.replace(" ", "").partition("-")
    if not number.isdigit():
        raise InvalidInput("A dossier is a number such as 36200 or 36200-VII.")
    match = f"k/Nummer eq {int(number)}"
    return f"{match} and k/Toevoeging eq {quote(extra)}" if extra else match


def dossier_label(dossier: dict | None) -> str | None:
    if not dossier or dossier.get("Nummer") is None:
        return None
    extra = dossier.get("Toevoeging")
    return f"{dossier['Nummer']}-{extra}" if extra else str(dossier["Nummer"])


def paper_id(document: dict) -> str | None:
    """The kst-id of a parliamentary paper (Kamerstuk), from its dossier and number."""
    dossiers = document.get("Kamerstukdossier") or []
    label = dossier_label(dossiers[0] if dossiers else None)
    number = document.get("Volgnummer")
    if not label or number is None or document.get("Soort") == "Bijlage":
        return None
    return f"kst-{label}-{number}"


VERSLAGEN = (
    "Verslag($filter=Verwijderd eq false and Soort ne 'Voorpublicatie';"
    "$select=Id,Soort,GewijzigdOp)"
)


def _report_title(title: str | None, status: str) -> str | None:
    """A draft report's source says so in its footnote, whatever the answer says."""
    return f"{title} (ongecorrigeerd verslag)" if title and status == "draft" else title


def _newest(verslagen: list[dict]) -> dict:
    """The final report, else the newest draft; each draft holds the meeting so far."""
    return max(
        verslagen, key=lambda v: (v["Soort"] == "Eindpublicatie", v["GewijzigdOp"])
    )


def _party(stemming: dict) -> str | None:
    """The abbreviation as list_parties gives it; ActorFractie can differ ("Keijzer")."""
    return (stemming.get("Fractie") or {}).get("Afkorting") or stemming.get(
        "ActorFractie"
    )


def _day(value: str | None) -> str | None:
    return value[:10] if value else None


def terms_of(args: dict[str, Any]) -> list[str]:
    """Words and phrases for the SRU full-text search: the query, the party and the speaker,
    which the Handelingen print in each speaker's label."""
    found = (
        terms(args.get("query")) + terms(args.get("party")) + terms(args.get("speaker"))
    )
    cleaned = (" ".join(re.sub(r'[()=<>/\\"*?^]', " ", t).split()) for t in found)
    return [t for t in cleaned if t]


def _subject(text: str) -> str:
    """A debate subject without its kind and remarks in brackets, lower case."""
    text = re.sub(r"\([^)]*\)", " ", text.lower())
    text = re.sub(
        r"^(tweeminutendebat|dertigledendebat|debat over|debat)\s+", "", text.strip()
    )
    return " ".join(text.split())


def same_debate(item: dict, onderwerp: str) -> bool:
    """Whether an activity's subject names the debate of a Handelingen item: the same
    subject, or a dossier the item treats ("Begroting Defensie (37020-X)").
    shortcut: subjects are matched on text; an item without a match gets the whole meeting's
    report_id and no debate_id."""
    title, subject = _subject(item["title"]), _subject(onderwerp)
    if title and subject and (title.startswith(subject) or subject.startswith(title)):
        return True
    return any(f"({d.lower()})" in onderwerp.lower() for d in item.get("dossiers", []))


def handelingen_records(root: ET.Element) -> list[dict]:
    """Id, title, meeting day, Vergaderjaar, meeting number and XML url of Handelingen items
    in an SRU response."""
    items = []
    for record in root.iter(f"{GZD}gzd"):
        meta = {
            el.tag.rsplit("}", 1)[-1]: (el.text or "").strip() for el in record.iter()
        }
        # the publication name also covers attachments (blg-…, as PDF): keep the items
        if meta.get("identifier", "").startswith("h-tk-") and meta.get(
            "url", ""
        ).endswith(".xml"):
            items.append(
                {
                    "id": meta["identifier"],
                    "title": meta.get("title") or meta["identifier"],
                    "date": (meta.get("datumVergadering") or meta.get("date") or "")[
                        :10
                    ],
                    "year": meta.get("vergaderjaar"),
                    "meeting": meta.get("publicatienummer"),
                    "dossiers": [
                        el.text.strip()
                        for el in record.iter()
                        if el.tag.endswith("behandeldDossier") and el.text
                    ],
                    "xml": meta["url"],
                }
            )
    return items


class Adapter:
    def __init__(self, config: CountryConfig, http: SourceClient):
        self.config = config
        self.http = http
        section = config.section("parliament")
        self.publisher = section["publisher"]
        self.licence = section["licence"]
        names = {c["code"]: c["name"] for c in section["chambers"]}
        self.senate = senate.Senate(config, http, names.get(senate.CODE, ""))
        self.file_hosts = set((section.get("files") or {}).get("hosts") or [])
        # downloading files slows answers down, so it is off unless the server turns it on
        self.read_files = os.environ.get("GOVBOT_READ_FILES", "").lower() in {
            "1",
            "true",
            "yes",
            "on",
        }
        index = section.get("index") or {}
        self.index = counting.VotesIndex(Path(index["path"])) if index else None
        self._index_open = False
        self.lines = counting.load_lines(config.root / config.code / "party_lines.yaml")
        # turns of a report by (Verslag Id, GewijzigdOp): a report changes rarely once final
        self._turns: LRUCache = LRUCache(maxsize=400)
        # text read from files by (Document Id, GewijzigdOp), so later pages need no
        # second download; at most 20 million characters
        self._files: LRUCache = LRUCache(
            maxsize=20_000_000, getsizeof=lambda found: len(found[0]["text"] or "") + 1
        )
        # one file extraction at a time: a parse holds it until done, also after the reply
        # that started it timed out, so large files never pile up in memory
        self._extracting = asyncio.Lock()

    # requests

    def _start(self, day: str | date) -> str:
        """Midnight of a day in the country's time zone, as an OData literal."""
        day = date.fromisoformat(day) if isinstance(day, str) else day
        return datetime.combine(day, time(), self.config.tz).isoformat()

    def _dates(self, field: str, args: dict[str, Any]) -> list[str]:
        found = []
        if args.get("date_from"):
            found.append(f"{field} ge {self._start(args['date_from'])}")
        if args.get("date_to"):
            end = date.fromisoformat(args["date_to"]) + timedelta(days=1)
            found.append(f"{field} lt {self._start(end)}")
        return found

    async def _odata(self, path: str, params: dict[str, str] | None = None):
        """GET an OData path, or a full URL such as a next-page link, as JSON."""
        url = path if path.startswith("https://") else f"{ODATA}/{path}"
        response = await self.http.get(url, params)
        if response.status == 404:
            raise NotFound(f"{path} does not exist.", url=response.url, status=404)
        if response.status == 400:  # the filter is too large for the source
            raise InvalidInput(
                "The source could not run this search. Search with fewer words.",
                url=response.url,
                status=400,
            )
        if response.status != 200:
            raise SourceError(
                f"HTTP {response.status}", url=response.url, status=response.status
            )
        try:
            return json.loads(response.content), response
        except ValueError as e:
            raise SourceError(f"unreadable JSON: {e}", url=response.url) from e

    async def _search(
        self,
        entity: str,
        filters: list[str],
        args: dict[str, Any],
        orderby: str,
        **detail: str,
    ) -> tuple[list[dict], bool, Response]:
        """One page of rows, and whether more follow. A contains() search is slow at the
        source, so it selects ids only and a second request by id fetches the rows with
        detail ($select, $expand). $count is slower still: total stays null and one extra
        row tells whether a next page exists."""
        limit, offset = args.get("limit", 10), args.get("offset", 0)
        data, response = await self._odata(
            entity,
            {
                "$filter": " and ".join(["Verwijderd eq false", *filters]),
                "$top": str(limit + 1),
                "$skip": str(offset),
                "$orderby": orderby,
                "$select": "Id",
            },
        )
        ids = [r["Id"] for r in data["value"][:limit]]
        rows = {}
        if ids:
            match = f"Id in ({','.join(ids)})"  # an or-chain exceeds the 100-node limit
            rows = {
                r["Id"]: r
                for r in await self._all(entity, {"$filter": match, **detail})
            }
        found = [rows[i] for i in ids if i in rows]
        return found, len(data["value"]) > limit, response

    def _span(self, day: str) -> str:
        return (
            f"(Datum ge {self._start(day)} and Datum lt "
            f"{self._start(date.fromisoformat(day) + timedelta(days=1))})"
        )

    async def _any_of(
        self, entity: str, where: str, clauses: list[str], params: dict[str, str]
    ) -> list[dict]:
        """Rows that meet where and any of the clauses, CHAIN clauses per request: a longer
        or-chain exceeds the source's 100-node filter limit (HTTP 400)."""
        rows = []
        for i in range(0, len(clauses), CHAIN):
            chain = " or ".join(clauses[i : i + CHAIN])
            rows += await self._all(
                entity, {"$filter": f"{where} and ({chain})", **params}
            )
        return rows

    async def _all(self, entity: str, params: dict[str, str]) -> list[dict]:
        data, _ = await self._odata(entity, params)
        rows = data["value"]
        while data.get("@odata.nextLink"):  # the source returns at most 250 per page
            data, _ = await self._odata(data["@odata.nextLink"])
            rows += data["value"]
        return rows

    async def _published_or_none(self, ids: list[str]) -> dict[str, dict[str, str]]:
        """_published for results that fall back to the OData record as their source: an
        outage of the publications source then costs the link to the paper, not the answer."""
        try:
            return await self._published(ids)
        except (SourceUnavailable, SourceError) as e:
            log("warning", "published_unavailable", detail=str(e))
            return {}

    async def _party_pages(self) -> dict[str, str]:
        """Party pages by full name; without them each party links to the parties page."""
        try:
            response = await self.http.get(PARTIES_PAGE)
        except SourceUnavailable as e:
            log("warning", "party_pages_unavailable", detail=str(e))
            return {}
        return party_pages(response.content) if response.status == 200 else {}

    async def _published(self, ids: list[str]) -> dict[str, dict[str, str]]:
        """Of these kst-ids, those published on officiële bekendmakingen, with the url of
        their XML and their date."""
        ids = sorted(set(filter(None, ids)))
        if not ids:
            return {}
        query = " OR ".join(f"dt.identifier=={i}" for i in ids)
        response = await self.http.get(
            SRU,
            {
                "query": f"c.product-area==officielepublicaties AND ({query})",
                "maximumRecords": str(len(ids)),
            },
        )
        if response.status != 200:
            raise SourceError(
                f"HTTP {response.status}", url=response.url, status=response.status
            )
        found = {}
        for record in xml_root(response.content, response.url).iter(f"{GZD}gzd"):
            identifier = record.findtext(f".//{DCTERMS}identifier")
            if identifier in ids:
                found[identifier] = {
                    "xml": record.findtext(f".//{GZD}url") or "",
                    "date": record.findtext(f".//{DCTERMS}date") or "",
                    "title": record.findtext(f".//{DCTERMS}title") or identifier,
                    "retrieved_at": response.retrieved_at,
                }
        return found

    # sources

    def _source(self, *, title, url, identifier, day, retrieved_at) -> dict[str, Any]:
        return make_source(
            title=title or identifier,
            publisher=self.publisher,
            url=url,
            identifier=identifier,
            date=day or self.config.today(),
            retrieved_at=retrieved_at,
            licence=self.licence,
        )

    def _record(
        self, entity: str, key: str, title, day, response, query: str = "", url=None
    ):
        """A source for an OData record, linked to the page for people when there is one."""
        return self._source(
            title=title,
            url=url or f"{ODATA}/{entity}({key}){query}",
            identifier=f"{entity}({key})",
            day=day,
            retrieved_at=response.retrieved_at,
        )

    def _paper(self, kst: str, published: dict) -> dict[str, Any]:
        paper = published[kst]
        return self._source(
            title=paper["title"],
            url=f"{READER}/{kst}.html",
            identifier=kst,
            day=paper["date"] or None,
            retrieved_at=paper["retrieved_at"],
        )

    def _collection(self, entity: str, response: Response | None) -> dict[str, Any]:
        """The collection searched; response is None when no request was needed."""
        return self._source(
            title=f"Tweede Kamer open data: {entity}",
            url=COLLECTION_PAGES.get(entity) or response.url,
            identifier=entity,
            day=None,
            retrieved_at=response.retrieved_at if response else datetime.now(UTC),
        )

    def _page(self, results, more, args, sources, entity, response):
        if not results:
            sources.add(self._collection(entity, response))
        return {
            "results": results,
            "total": None,
            "next_offset": args.get("offset", 0) + len(results) if more else None,
            "sources": sources,
        }

    # cases and votes

    def _case(self, zaken: list[dict]) -> dict[str, Any]:
        zaak = zaken[0] if zaken else {}
        return {
            "case_id": zaak.get("Id", ""),
            "number": zaak.get("Nummer"),
            "title": zaak.get("Onderwerp")
            or zaak.get("Titel")
            or zaak.get("Nummer")
            or "",
            "type": document_type(zaak.get("Soort")),
        } | ({"appreciation": a} if (a := appreciation(zaak)) else {})

    @staticmethod
    def _case_paper(zaken: list[dict]) -> str | None:
        """The kst-id of the motion, amendment or bill a decision was on: its latest version."""
        documents = [
            d
            for z in zaken
            for d in z.get("Document") or []
            if (d.get("Soort") or "").startswith(PAPER_KINDS)
        ]
        documents.sort(key=lambda d: (d.get("Datum") or "", d.get("Volgnummer") or 0))
        ids = [paper_id(d) for d in documents]
        return next((i for i in reversed(ids) if i), None)

    _ZAAK = (
        "Zaak($select=Id,Nummer,Soort,Titel,Onderwerp;$expand=Document("
        "$filter=Verwijderd eq false;$select=Id,Soort,DocumentNummer,Volgnummer,Datum;"
        "$expand=Kamerstukdossier($select=Nummer,Toevoeging)))"
    )
    _AGENDA = "Agendapunt($select=Id;$expand=Activiteit($select=Datum))"
    # the case with its decisions per agenda item: one of them sits in the debate in which
    # the motion or amendment was submitted ("Moties ingediend tijdens het debat")
    _ZAAK_DEBATE = (
        _ZAAK[:-1].replace("Onderwerp;", "Onderwerp,Kabinetsappreciatie;", 1)
        + ",Besluit($filter=Verwijderd eq false;$select=Id;$expand=Agendapunt("
        "$select=Id;$expand=Activiteit($select=Id,Nummer,Soort,Onderwerp,Datum))))"
    )

    @staticmethod
    def _submitted_in(zaken: list[dict]) -> dict | None:
        """The earliest debate among the activities the case's decisions sit in."""
        debates = [
            activity
            for z in zaken
            for b in z.get("Besluit") or []
            if (activity := (b.get("Agendapunt") or {}).get("Activiteit"))
            and activity["Soort"].startswith((*PLENARY, *COMMITTEE))
        ]
        return min(debates, key=lambda a: a["Datum"], default=None)

    async def _debates(self, besluiten: list[dict]) -> dict[str, dict | None]:
        """Per vote: the debate in which its motion or amendment was submitted."""
        activities = {
            b["Id"]: self._submitted_in(b.get("Zaak") or []) for b in besluiten
        }
        known = list({a["Id"]: a for a in activities.values() if a}.values())
        reports = await self._reports(known) if known else {}
        return {
            key: {
                "debate_id": a["Id"],
                "report_id": reports.get(a["Id"]),
                "title": a.get("Onderwerp") or a["Soort"],
                "date": _day(a["Datum"]),
            }
            if a
            else None
            for key, a in activities.items()
        }

    @staticmethod
    def _case_type(args: dict[str, Any], field: str) -> list[str]:
        """The filter on the start of a Zaak's Soort for args["type"], as in document_type."""
        if not args.get("type"):
            return []
        return [any_of([s for s, t in DOCUMENT_TYPES if t == args["type"]], field)]

    async def _case_ids(self, args: dict[str, Any]) -> tuple[list[str], Response]:
        """Ids of the cases whose title or subject holds every query word, newest first; with
        date_from, only cases changed on or after that day; with type, only of that type.

        A word search on Besluit takes 15 to 30 s at the source for two words or more; on Zaak
        it takes a few seconds, and Besluit filtered by these ids answers at once. Most of
        those seconds go to sorting every match by GewijzigdOp: a date bound cuts the matches
        to sort (5.1 s to 0.6 s, 2026-12-10). A case's GewijzigdOp is never before its
        decisions (200 of 200 checked), so the bound loses no decision. The type keeps a
        bill among the CASE_LIMIT when motions on the subject outnumber it."""
        # shortcut: only the CASE_LIMIT most recently changed cases count; page through Zaak
        # when a search needs older ones
        data, response = await self._odata(
            "Zaak",
            {
                "$filter": " and ".join(
                    ["Verwijderd eq false"]
                    + self._dates("GewijzigdOp", {"date_from": args.get("date_from")})
                    + self._case_type(args, "Soort")
                    + [
                        f"(contains(Titel,{quote(w)}) or contains(Onderwerp,{quote(w)}))"
                        for w in words(args["query"])
                    ]
                ),
                "$top": str(CASE_LIMIT),
                "$orderby": "GewijzigdOp desc",
                "$select": "Id",
            },
        )
        return [r["Id"] for r in data["value"]], response

    async def _query_filter(self, args: dict[str, Any]):
        """The filter for args["query"] on Besluit, or the Zaak response when no case matches."""
        ids, response = await self._case_ids(args)
        if not ids:
            return None, response
        return f"Zaak/any(z:z/Id in ({','.join(ids)}))", response

    @staticmethod
    def _paper_number(number: str, dossier: str) -> InvalidInput:
        return InvalidInput(
            f"{number} is a paper number; in the Tweede Kamer case_number is a case "
            "number such as 2026Z26415 or a dossier such as 37020-XV. Call "
            f"get_document with document_id kst-{dossier} and use its case number."
        )

    def _no_paper(self, args: dict[str, Any], rows: list) -> None:
        """Raise the paper hint when a dossier with a numeric suffix found nothing: 28498-12 is
        paper 12 of dossier 28498 as often as it is a dossier such as 21501-20."""
        number = args.get("case_number")
        if rows or args.get("offset") or not senate.is_dossier(number):
            return
        dossier = senate.case_number(number)
        if dossier.count("-") == 1 and dossier.rsplit("-", 1)[1].isdigit():
            raise self._paper_number(number, dossier)

    def _decision_filters(self, args: dict[str, Any]) -> list[str]:
        filters = ["Status eq 'Besluit'", "BesluitSoort ne null"]
        number = args.get("case_number")
        if senate.is_dossier(number):
            # the model often passes a dossier where the House wants a Zaak number (#56)
            dossier = senate.case_number(number)
            if dossier.count("-") > 1:
                # a paper needs Zaak/Document/Kamerstukdossier: past the source's any() depth of 2
                raise self._paper_number(number, dossier)
            filters.append(
                f"Zaak/any(z:z/Kamerstukdossier/any(k:{dossier_match(dossier)}))"
            )
        elif number:
            filters.append(f"Zaak/any(z:z/Nummer eq {quote(number)})")
        wanted = args.get("outcome")
        if wanted:
            adopted, rejected = (
                # a bill passed as hamerstuk is adopted without a vote
                (
                    "(BesluitSoort eq 'Stemmen - aangenomen' or "
                    "BesluitSoort eq 'Stemmen - zonder stemming aannemen')"
                ),
                "BesluitSoort eq 'Stemmen - verworpen'",
            )
            withdrawn = "contains(BesluitSoort,'ingetrokken')"
            postponed = "(contains(BesluitSoort,'aangehouden') or contains(BesluitSoort,'uitgesteld'))"
            filters.append(
                {
                    "adopted": adopted,
                    "rejected": rejected,
                    "withdrawn": withdrawn,
                    "postponed": postponed,
                    "other": f"not ({adopted} or {rejected} or {withdrawn} or {postponed})",
                }[wanted]
            )
        filters += [f"Zaak/any(z:{f})" for f in self._case_type(args, "z/Soort")]
        return filters + self._dates("Agendapunt/Activiteit/Datum", args)

    @staticmethod
    def _decision_date(besluit: dict) -> str:
        activity = (besluit.get("Agendapunt") or {}).get("Activiteit") or {}
        return _day(activity.get("Datum")) or _day(besluit["GewijzigdOp"])

    @staticmethod
    def _positions(besluit: dict) -> tuple[str, list[dict], list[dict]]:
        method = METHODS.get(besluit.get("StemmingsSoort"), "by_party")
        rows = [s for s in besluit.get("Stemming") or [] if s.get("Soort") in POSITIONS]
        if method == "by_party":
            parties = [
                {
                    "party": _party(s) or s.get("ActorNaam") or "",
                    "seats": s.get("FractieGrootte") or 0,
                    "position": POSITIONS[s["Soort"]],
                }
                for s in rows
            ]
            return method, parties, []
        members = [
            {
                "name": s.get("ActorNaam") or "",
                "party": _party(s) or "",
                "position": POSITIONS[s["Soort"]],
            }
            for s in rows
        ]
        grouped: dict[str, list[str]] = {}
        for m in members:
            grouped.setdefault(m["party"], []).append(m["position"])
        parties = [
            {
                "party": party,
                "seats": len(positions),
                "position": positions[0] if len(set(positions)) == 1 else "split",
            }
            for party, positions in grouped.items()
        ]
        return method, parties, members

    async def _party_ids(self, party: str) -> list[str]:
        if GUID.match(party.lower()):
            match = f"Id eq {party.lower()}"
        else:
            match = f"tolower(Afkorting) eq {quote(party.lower())}"
        rows = await self._all(
            "Fractie", {"$filter": f"Verwijderd eq false and {match}", "$select": "Id"}
        )
        if not rows:
            raise InvalidInput(
                f"The party {party!r} is unknown; use a party_id or abbreviation from list_parties."
            )
        return [r["Id"] for r in rows]

    # tools

    async def search_documents(self, args: dict[str, Any]) -> dict[str, Any]:
        if args.get("chamber") == senate.CODE:
            return await self.senate.search_documents(args)
        filters = [
            f"(contains(Titel,{quote(w)}) or contains(Onderwerp,{quote(w)}))"
            for w in words(args.get("query"))
        ]
        if args.get("dossier"):
            filters.append(f"Kamerstukdossier/any(k:{dossier_match(args['dossier'])})")
        if args.get("type"):
            wanted = args["type"]
            starts = [s for s, t in DOCUMENT_TYPES if t == wanted]
            if wanted == "other":
                filters.append("not " + any_of([s for s, _ in DOCUMENT_TYPES]))
            else:
                filters.append(any_of(starts))
        filters += self._dates("Datum", args)
        rows, more, response = await self._search(
            "Document",
            filters,
            args,
            "Datum desc,Volgnummer desc,Id",
            **{
                "$select": "Id,Soort,DocumentNummer,Titel,Onderwerp,Datum,Volgnummer,"
                "ContentType,ContentLength",
                "$expand": "Kamerstukdossier($select=Nummer,Toevoeging)",
            },
        )
        published = await self._published_or_none([paper_id(r) for r in rows])
        sources = Sources()
        results = []
        for r in rows:
            kst = paper_id(r)
            title = r.get("Onderwerp") or r.get("Titel") or r["Id"]
            source = (
                self._paper(kst, published)
                if kst in published
                else self._record(
                    "Document",
                    r["Id"],
                    title,
                    _day(r["Datum"]),
                    response,
                    url=document_page(r.get("DocumentNummer")),
                )
            )
            dossiers = r.get("Kamerstukdossier") or []
            results.append(
                {
                    "document_id": r["Id"],
                    "title": title,
                    "type": document_type(r.get("Soort")),
                    "date": _day(r["Datum"]),
                    "dossier": dossier_label(dossiers[0] if dossiers else None),
                    "number": str(r["Volgnummer"])
                    if dossiers and r.get("Volgnummer") is not None
                    else None,
                    **self._file_status(r, kst in published),
                    "source": sources.add(source),
                }
            )
        return self._page(results, more, args, sources, "Document", response)

    def _file_status(self, r: dict, published: bool) -> dict[str, Any]:
        """What get_document without read_file would say of a document's text, from its
        OData fields alone: its published text, or else its file, which nothing downloads."""
        size = r.get("ContentLength") or None
        fmt = "xml" if published else FILE_FORMATS.get(r.get("ContentType"))
        if published:
            status = "ok"
        elif not size:
            status = "no_file"
        elif size > MAX_BYTES:
            status = "too_large"
        elif fmt is None:
            status = "unsupported_format"
        else:
            status = "not_read" if self.read_files else "reading_off"
        return {"text_status": status, "format": fmt, "size": size}

    async def _house_paper(self, meta: dict) -> str:
        """The Document id of a House paper from its SRU record: dossier, suffix and number."""
        number, _, extra = (meta.get("dossiernummer") or "").partition("-")
        volgnummer = meta.get("ondernummer") or ""
        if not number.isdigit() or not volgnummer.isdigit():
            raise NotFound(f"There is no document {meta['identifier']}.")
        dossier = f"k/Nummer eq {int(number)} and k/Toevoeging eq " + (
            quote(extra) if extra else "null"
        )
        found, _ = await self._odata(
            "Document",
            {
                "$filter": f"Verwijderd eq false and Soort ne 'Bijlage' and "
                f"Volgnummer eq {int(volgnummer)} and Kamerstukdossier/any(k:{dossier})",
                "$select": "Id",
                "$top": "1",
            },
        )
        if not found["value"]:
            raise NotFound(f"There is no document {meta['identifier']}.")
        return found["value"][0]["Id"]

    async def get_document(self, args: dict[str, Any]) -> dict[str, Any]:
        key = args["document_id"].strip()
        if key.lower().startswith("kst-"):
            # the SRU matches ids exactly: kst-36947-K, kst-36800-XVII-G, a reprint kst-33519-A-n1
            key = re.sub(r"-N(\d+)$", r"-n\1", "kst-" + key[4:].upper())
            args = {**args, "document_id": key}
            # a published paper: the Senate's is read from its record, the House's is the
            # House document with the same dossier and number
            meta, response = await self.senate.paper(args["document_id"])
            if meta.get("creator") == senate.PUBLISHER:
                return await self.senate.get_document(args, meta, response)
            args = {**args, "document_id": await self._house_paper(meta)}
        key = args["document_id"].lower()
        if DOCUMENT_NUMBER.match(args["document_id"]):
            found, _ = await self._odata(
                "Document",
                {
                    "$filter": f"DocumentNummer eq {quote(args['document_id'].upper())} "
                    "and Verwijderd eq false",
                    "$select": "Id",
                    "$top": "1",
                },
            )
            if found["value"]:
                key = found["value"][0]["Id"]
        if not GUID.match(key):
            raise NotFound(f"There is no document {args['document_id']}.")
        r, response = await self._odata(
            f"Document({key})",
            {
                "$expand": "DocumentActor($filter=Verwijderd eq false),"
                "Kamerstukdossier($select=Nummer,Toevoeging),"
                "Zaak($filter=Verwijderd eq false;$select=Id,Nummer,Soort,Titel,Onderwerp),"
                "BijlageDocument($filter=Verwijderd eq false;"
                "$select=Id,Soort,Titel,Onderwerp,ContentType,ContentLength)"
            },
        )
        if r.get("Verwijderd"):
            raise NotFound(f"There is no document {args['document_id']}.")
        kst = paper_id(r)
        published = await self._published([kst])
        title = r.get("Onderwerp") or r.get("Titel") or key
        pages: list[str] = []
        read: dict[str, Any] = {
            "format": None,
            "text_status": "no_file",
            "pages_with_text": None,
            "pages_total": None,
        }
        if kst in published:
            paper = await self.http.get(published[kst]["xml"])
            if paper.status == 200:
                pages = text_pages(paper_text(xml_root(paper.content, paper.url)))
                read |= {"format": "xml", "text_status": "ok"}
        file_url = f"{ODATA}/Document({key})/resource"
        from_file = not pages and bool(r.get("ContentLength"))
        known = (key, r.get("GewijzigdOp"))
        reading = self.read_files and args.get("read_file", False)
        # a file read before serves every later page, asked with read_file or not
        if (
            from_file
            and known not in self._files
            and not reading
            and r["ContentLength"] <= MAX_BYTES
        ):
            read = {
                "format": FILE_FORMATS.get(r.get("ContentType")),
                "text_status": "not_read" if self.read_files else "reading_off",
                "pages_with_text": None,
                "pages_total": None,
            }
        elif from_file:
            if known not in self._files:
                self._files[known] = await self._file(file_url, r)
            read, file_response = self._files[known]
            response = file_response or response
            read = dict(read)
            text = read.pop("text")
            pages = text_pages(text) if text else []
        page = args.get("page", 1)
        if page > max(1, len(pages)):
            raise InvalidInput(
                f"Page {page} is beyond the {len(pages)} pages of this document."
            )
        sources = Sources()
        main = sources.add(
            self._paper(kst, published)
            if kst in published and not from_file
            else self._record(
                "Document",
                key,
                title,
                _day(r["Datum"]),
                response,
                url=file_url if from_file else document_page(r.get("DocumentNummer")),
            )
        )
        dossiers = r.get("Kamerstukdossier") or []
        zaken = r.get("Zaak") or []
        return {
            "document_id": r["Id"],
            "title": title,
            "type": document_type(r.get("Soort")),
            "date": _day(r["Datum"]),
            "dossier": dossier_label(dossiers[0] if dossiers else None),
            "number": str(r["Volgnummer"])
            if dossiers and r.get("Volgnummer") is not None
            else None,
            "submitters": [
                {"name": a.get("ActorNaam") or "", "party": a.get("ActorFractie")}
                for a in r.get("DocumentActor") or []
            ],
            "case": self._case(zaken) if zaken else None,
            "text": pages[page - 1] if pages else None,
            "page": page,
            "pages": len(pages),
            **read,
            "size": r.get("ContentLength") or None,
            "attachments": [
                {
                    "document_id": a["Id"],
                    "title": a.get("Onderwerp") or a.get("Titel") or a["Id"],
                    "type": document_type(a.get("Soort")),
                    "format": FILE_FORMATS.get(a.get("ContentType")),
                    "size": a.get("ContentLength"),
                }
                for a in r.get("BijlageDocument") or []
            ],
            "source": main,
            "sources": sources,
        }

    async def _file(
        self, url: str, record: dict
    ) -> tuple[dict[str, Any], Response | None]:
        """The text of the file behind a document, within the size and time limits; the
        response is None when the file was too large to fetch."""
        if record["ContentLength"] > MAX_BYTES:
            return {
                "format": FILE_FORMATS.get(record.get("ContentType")),
                "text": None,
                "text_status": "too_large",
                "pages_with_text": None,
                "pages_total": None,
            }, None
        # shortcut: the client follows redirects, so a file from another host is refused
        # after its body (at most MAX_BYTES) is loaded; fine for a trusted source that
        # serves files directly, upgrade to checking each Location if a source redirects
        try:
            async with asyncio.timeout(FILE_SECONDS):
                # not cached: the cache holds whole bodies; streamed, whatever
                # ContentLength said, and cut off past MAX_BYTES, which file_text refuses
                response = await self.http.get(
                    url, cache=False, file=True, max_bytes=MAX_BYTES
                )
                if response.status != 200:
                    raise SourceError(
                        f"HTTP {response.status}", url=url, status=response.status
                    )
                host = urlsplit(response.url).hostname
                if host not in self.file_hosts:
                    raise SourceError(
                        f"the file moved to {host}, which is not a source of this "
                        "country pack",
                        url=response.url,
                    )
                # waiting for the lock ends with the timeout; a parse that started runs on
                # in its thread past the timeout and releases the lock when it ends
                await self._extracting.acquire()
                task = asyncio.ensure_future(
                    asyncio.to_thread(file_text, response.content)
                )
                task.add_done_callback(lambda _: self._extracting.release())
                found = await asyncio.shield(task)
                # the result is cached: keep the text and the retrieval time, not the file
                return found, replace(response, content=b"")
        except TimeoutError as e:
            raise SourceUnavailable(
                f"reading the file took longer than {FILE_SECONDS} s", url=url
            ) from e

    async def search_debates(self, args: dict[str, Any]) -> dict[str, Any]:
        if args.get("chamber") == senate.CODE:
            return await self.senate.search_debates(args)
        kinds = {
            "plenary": any_of(PLENARY),
            "committee": "("
            + " or ".join(f"Soort eq {quote(s)}" for s in COMMITTEE)
            + ")",
        }
        filters = [
            kinds.get(args.get("kind"))
            or f"({kinds['plenary']} or {kinds['committee']})",
            "Status ne 'Geannuleerd'",
            "Status ne 'Verplaatst'",
            *(f"contains(Onderwerp,{quote(w)})" for w in words(args.get("query"))),
            *self._dates("Datum", args),
        ]
        rows, more, response = await self._search(
            "Activiteit",
            filters,
            args,
            "Datum desc,Id",
            **{
                "$select": "Id,Soort,Nummer,Onderwerp,Datum,Voortouwnaam",
            },
        )
        reports = await self._reports(rows)
        sources = Sources()
        results = []
        for r in rows:
            plenary = not r["Soort"].startswith(tuple(COMMITTEE))
            results.append(
                {
                    "debate_id": r["Id"],
                    "title": r.get("Onderwerp") or r["Soort"],
                    "kind": "plenary" if plenary else "committee",
                    "date": _day(r["Datum"]),
                    "committee": None if plenary else r.get("Voortouwnaam"),
                    "report_id": reports.get(r["Id"]),
                    "source": sources.add(
                        self._record(
                            "Activiteit",
                            r["Id"],
                            r.get("Onderwerp"),
                            _day(r["Datum"]),
                            response,
                            url=activity_page(plenary, r.get("Nummer")),
                        )
                    ),
                }
            )
        return self._page(results, more, args, sources, "Activiteit", response)

    async def _reports(self, activities: list[dict]) -> dict[str, str]:
        """report_id per activity: the meeting on its day (plenary, or the committee meeting
        with its subject) and the activity's Nummer. get_report reads the newest report of the
        meeting, which holds the whole day so far; for today the activity must be in it."""
        today = self.config.today().isoformat()
        days = sorted(
            {_day(a["Datum"]) for a in activities if _day(a["Datum"]) <= today}
        )
        if not days:
            return {}
        meetings = await self._any_of(
            "Vergadering",
            "Verwijderd eq false",
            [self._span(d) for d in days],
            {"$select": "Id,Soort,Titel,Datum", "$expand": VERSLAGEN},
        )
        found = {}
        for a in activities:
            committee = a["Soort"].startswith(tuple(COMMITTEE))
            subject = (a.get("Onderwerp") or "").lower()
            candidates = [
                m
                for m in meetings
                if _day(m["Datum"]) == _day(a["Datum"])
                and m.get("Verslag")
                and committee == (m["Soort"] == "Commissie")
                and (
                    not committee
                    or (title := (m.get("Titel") or "").lower())
                    and (subject.startswith(title) or title.startswith(subject))
                )
            ]
            # One past meeting holds the whole debate; today's report may not hold it yet,
            # and a day with two meetings (as on 2020-12-08) needs the one that holds it.
            if len(candidates) == 1 and _day(a["Datum"]) != today:
                found[a["Id"]] = f"{candidates[0]['Id']}:{a['Nummer']}"
                continue
            for m in candidates:
                if a["Nummer"] in await self._held(_newest(m["Verslag"])["Id"]):
                    found[a["Id"]] = f"{m['Id']}:{a['Nummer']}"
                    break
        return found

    async def _report_xml(self, key: str) -> ET.Element:
        content = await self.http.get(f"{ODATA}/Verslag({key})/resource")
        if content.status != 200:
            raise SourceError(
                f"HTTP {content.status}", url=content.url, status=content.status
            )
        return xml_root(content.content, content.url)

    async def _held(self, key: str) -> set[str]:
        """The Nummers of the activities a report holds."""
        root = await self._report_xml(key)
        return {el.text for el in root.iter(f"{VLOS}parlisid") if el.text}

    async def get_report(self, args: dict[str, Any]) -> dict[str, Any]:
        if args["report_id"].strip().lower().startswith("h-ek-"):
            return await self.senate.get_report(args)
        key, _, activity = args["report_id"].lower().partition(":")
        if not GUID.match(key):
            raise NotFound(f"There is no report {args['report_id']}.")
        meeting, response = await self._odata(
            f"Vergadering({key})",
            {
                "$select": "Id,Verwijderd,Soort,Datum,Vergaderjaar,VergaderingNummer",
                "$expand": VERSLAGEN,
            },
        )
        if meeting.get("Verwijderd") or not meeting.get("Verslag"):
            raise NotFound(f"There is no report {args['report_id']}.")
        meta = _newest(meeting["Verslag"])
        key = meta["Id"]
        found = report(await self._report_xml(key), activity.upper() or None)
        if found is None:
            raise NotFound(f"The report {args['report_id']} does not hold this debate.")
        turns = found["turns"]
        pages = paginate([t["text"] for t in turns]) or [[]]
        page = args.get("page", 1)
        if page > len(pages):
            raise InvalidInput(
                f"Page {page} is beyond the {len(pages)} pages of this report."
            )
        status = "final" if meta.get("Soort") == "Eindpublicatie" else "draft"
        sources = Sources()
        main = sources.add(
            self._record(
                "Verslag",
                key,
                _report_title(found["title"], status),
                found["date"] or None,
                response,
                url=self._report_page(meeting, activity.upper()),
            )
        )
        return {
            "report_id": args["report_id"],
            "title": found["title"] or meta["Id"],
            "date": found["date"] or self.config.today().isoformat(),
            "status": status,
            "turns": [turns[i] for i in pages[page - 1]],
            "page": page,
            "pages": len(pages),
            "source": main,
            "sources": sources,
        }

    # speeches

    async def _report_turns(self, verslag: dict) -> list[dict]:
        key = (verslag["Id"], verslag["GewijzigdOp"])
        if key not in self._turns:
            url = f"{ODATA}/Verslag({verslag['Id']})/resource"
            content = await self.http.get(url, cache=False)  # the parsed turns are kept
            if content.status != 200:
                raise SourceError(
                    f"HTTP {content.status}", url=content.url, status=content.status
                )
            self._turns[key] = activity_turns(xml_root(content.content, content.url))
        return self._turns[key]

    def _speech(self, turn, meeting, report_id, status, source) -> dict[str, Any]:
        return {
            "report_id": report_id,
            "debate_id": None,
            "title": turn["title"] or meeting.get("Titel") or "",
            "kind": "plenary" if meeting["Soort"] == "Plenair" else "committee",
            "date": _day(meeting["Datum"]),
            "speaker": turn["speaker"],
            "party": turn["party"],
            "role": turn["role"],
            "passage": turn["passage"],
            "status": status,
            "source": source,
            "activity": turn.get("activity"),
        }

    async def _meeting_speeches(self, meeting, args, sources, response, activity=None):
        """The matching turns of one meeting's newest report."""
        verslag = _newest(meeting["Verslag"])
        turns = await self._report_turns(verslag)
        if activity:
            turns = [t for t in turns if t["activity"] == activity]
        status = "final" if verslag.get("Soort") == "Eindpublicatie" else "draft"
        found = []
        for turn in matching(
            turns, args.get("query"), args.get("party"), args.get("speaker")
        ):
            nummer = turn["activity"]
            report_id = f"{meeting['Id']}:{nummer}" if nummer else meeting["Id"]
            source = sources.add(
                self._record(
                    "Verslag",
                    verslag["Id"],
                    _report_title(turn["title"] or meeting.get("Titel"), status),
                    _day(meeting["Datum"]),
                    response,
                    url=self._report_page(meeting, nummer or ""),
                )
            )
            found.append(self._speech(turn, meeting, report_id, status, source))
        return found

    async def _debate_ids(self, speeches: list[dict]) -> None:
        """Fill in debate_id from the activity Nummer the report gives."""
        numbers = sorted({s["activity"] for s in speeches if s["activity"]})
        ids = {}
        for i in range(0, len(numbers), CASE_LIMIT):
            chunk = ",".join(quote(n) for n in numbers[i : i + CASE_LIMIT])
            rows = await self._all(
                "Activiteit",
                {"$filter": f"Nummer in ({chunk})", "$select": "Id,Nummer"},
            )
            ids |= {r["Nummer"]: r["Id"] for r in rows}
        for s in speeches:
            activity = s.pop("activity")
            s["debate_id"] = s["debate_id"] or ids.get(activity)

    async def search_speeches(self, args: dict[str, Any]) -> dict[str, Any]:
        if not args.get("query") and not args.get("report_id"):
            raise InvalidInput("Give a query, a report_id or both.")
        if args.get("chamber") == senate.CODE or (
            args.get("report_id") or ""
        ).strip().lower().startswith("h-ek-"):
            return await self.senate.search_speeches(args)
        if args.get("report_id"):
            return await self._speeches_in_report(args)
        today = self.config.today()
        until = (
            min(date.fromisoformat(args["date_to"]), today)
            if args.get("date_to")
            else today
        )
        since = (
            date.fromisoformat(args["date_from"])
            if args.get("date_from")
            else until - SPEECH_DAYS
        )
        if since > until:
            raise InvalidInput("date_from is after date_to.")
        limit, offset = args.get("limit", 10), args.get("offset", 0)
        wanted = offset + limit + 1
        deadline = clock.monotonic() + SPEECH_BUDGET
        sources = Sources()
        found: list[dict] = []
        meetings, finals, response = await self._draft_meetings(
            since, until, args.get("kind")
        )
        # the drafts cover the window but for its plenary meetings with a final report
        draft_start = max(since, today - DRAFT_WINDOW)
        if finals:
            draft_start = max(draft_start, max(finals) + timedelta(days=1))
        covered = since  # the oldest day searched in full so far
        for meeting in meetings:
            if len(found) >= wanted:
                break
            if clock.monotonic() > deadline:
                # the days after this meeting are done, but not those left to the Handelingen
                stop = date.fromisoformat(_day(meeting["Datum"])) + timedelta(days=1)
                covered = max(stop, draft_start)
                break
            found += await self._meeting_speeches(meeting, args, sources, response)
        else:
            if args.get("kind") == "committee":
                covered = max(since, today - DRAFT_WINDOW)
            elif len(found) < wanted:
                covered = await self._final_speeches(
                    since, until, args, sources, found, wanted, deadline, draft_start
                )
        page = found[offset : offset + limit]
        await self._debate_ids(page)
        if not page:
            sources.add(self._collection("Verslag", response))
        return {
            "results": page,
            "total": None,
            "next_offset": offset + limit if len(found) > offset + limit else None,
            "searched": {
                "date_from": max(covered, since).isoformat(),
                "date_to": until.isoformat(),
            },
            "sources": sources,
        }

    async def _draft_meetings(self, since: date, until: date, kind: str | None):
        """Meetings newest first whose text is not yet in the Handelingen: in the draft
        window, plenary without a final report, and every committee meeting. Also the days of
        the plenary meetings in the window left to the Handelingen."""
        start = max(since, self.config.today() - DRAFT_WINDOW)
        if start > until:
            return [], [], None
        filters = [
            "Verwijderd eq false",
            f"Datum ge {self._start(start)}",
            f"Datum lt {self._start(until + timedelta(days=1))}",
        ]
        if kind:
            filters.append(
                f"Soort eq {quote('Plenair' if kind == 'plenary' else 'Commissie')}"
            )
        data, response = await self._odata(
            "Vergadering",
            {
                "$filter": " and ".join(filters),
                "$select": "Id,Soort,Titel,Datum,Vergaderjaar,VergaderingNummer",
                "$expand": VERSLAGEN,
                "$orderby": "Datum desc,Id",
            },
        )
        rows = data["value"]
        while data.get("@odata.nextLink"):
            data, _ = await self._odata(data["@odata.nextLink"])
            rows += data["value"]
        final = [
            m
            for m in rows
            if m["Soort"] == "Plenair"
            and any(v["Soort"] == "Eindpublicatie" for v in m.get("Verslag") or [])
        ]
        meetings = [m for m in rows if m.get("Verslag") and m not in final]
        days = [date.fromisoformat(_day(m["Datum"])) for m in final]
        return meetings, days, response

    async def _final_speeches(
        self, since, until, args, sources, found, wanted, deadline, draft_start
    ):
        """Add the matching turns of the Handelingen in the date range, newest first; returns
        the oldest day searched in full. The drafts searched the days from draft_start."""
        cql = [
            HANDELINGEN,
            f"dt.date>={since.isoformat()}",
            f"dt.date<={until.isoformat()}",
        ]
        cql += [f'"{t}"' if " " in t else t for t in terms_of(args)]
        covered, start = min(draft_start, until + timedelta(days=1)), 1
        while True:
            if clock.monotonic() > deadline:
                return covered
            response = await self.http.get(
                SRU,
                {
                    "query": " AND ".join(cql) + " sortBy dt.date/sort.descending",
                    "maximumRecords": "20",
                    "startRecord": str(start),
                },
            )
            if response.status != 200:
                raise SourceError(
                    f"HTTP {response.status}", url=response.url, status=response.status
                )
            root = xml_root(response.content, response.url)
            items = handelingen_records(root)
            debates = await self._plenary_debates(items)
            for item in items:
                if len(found) >= wanted:
                    return since
                if clock.monotonic() > deadline:
                    return covered
                found += await self._item_speeches(
                    item, debates.get(item["id"]), args, sources
                )
                # items of this day may follow; the days after it are done
                covered = min(
                    covered, date.fromisoformat(item["date"]) + timedelta(days=1)
                )
            # count every record: attachments on a full page do not end the results
            if sum(1 for _ in root.iter(f"{GZD}gzd")) < 20:
                return since
            start += 20

    async def _plenary_debates(
        self, items: list[dict]
    ) -> dict[str, tuple[str, str | None]]:
        """Per Handelingen item: the report_id and the debate_id. The meeting comes from its
        Vergaderjaar and number; the debate is the one activity of that day whose subject
        starts like the item's title."""
        keys = {(i["year"], i["meeting"]) for i in items if i["year"] and i["meeting"]}
        if not keys:
            return {}
        meetings = await self._any_of(
            "Vergadering",
            "Verwijderd eq false and Soort eq 'Plenair'",
            [
                f"(Vergaderjaar eq {quote(y)} and VergaderingNummer eq {int(n)})"
                for y, n in sorted(keys)
            ],
            {"$select": "Id,Datum,Vergaderjaar,VergaderingNummer"},
        )
        days = sorted({_day(m["Datum"]) for m in meetings})
        activities = await self._any_of(
            "Activiteit",
            f"Verwijderd eq false and {any_of(PLENARY)}",
            [self._span(d) for d in days],
            {"$select": "Id,Nummer,Onderwerp,Datum"},
        )
        by_key = {(m["Vergaderjaar"], str(m["VergaderingNummer"])): m for m in meetings}
        found = {}
        for item in items:
            meeting = by_key.get((item["year"], item["meeting"]))
            if not meeting:
                continue
            hits = [
                a
                for a in activities
                if _day(a["Datum"]) == _day(meeting["Datum"])
                and same_debate(item, a.get("Onderwerp") or "")
            ]
            # two debates on one subject that day (two tweeminutendebatten): link neither
            debate = hits[0] if len(hits) == 1 else None
            found[item["id"]] = (
                f"{meeting['Id']}:{debate['Nummer']}" if debate else meeting["Id"],
                debate["Id"] if debate else None,
            )
        return found

    async def _item_speeches(self, item, debate, args, sources) -> list[dict]:
        content = await self.http.get(item["xml"])
        if content.status != 200:
            raise SourceError(
                f"HTTP {content.status}", url=content.url, status=content.status
            )
        turns = handelingen_turns(xml_root(content.content, content.url))
        hits = matching(
            turns, args.get("query"), args.get("party"), args.get("speaker")
        )
        if not hits:
            return []
        source = sources.add(
            self._source(
                title=item["title"],
                url=f"{READER}/{item['id']}.html",
                identifier=item["id"],
                day=item["date"],
                retrieved_at=content.retrieved_at,
            )
        )
        report_id, debate_id = debate or (None, None)
        place = {"Soort": "Plenair", "Datum": item["date"]}
        return [
            {
                **self._speech(
                    {**t, "title": item["title"]}, place, report_id, "final", source
                ),
                "debate_id": debate_id,
                "activity": None,
            }
            for t in hits
        ]

    async def _speeches_in_report(self, args: dict[str, Any]) -> dict[str, Any]:
        key, _, activity = args["report_id"].lower().partition(":")
        if not GUID.match(key):
            raise NotFound(f"There is no report {args['report_id']}.")
        meeting, response = await self._odata(
            f"Vergadering({key})",
            {
                "$select": "Id,Verwijderd,Soort,Titel,Datum,Vergaderjaar,VergaderingNummer",
                "$expand": VERSLAGEN,
            },
        )
        if meeting.get("Verwijderd") or not meeting.get("Verslag"):
            raise NotFound(f"There is no report {args['report_id']}.")
        sources = Sources()
        found = await self._meeting_speeches(
            meeting, args, sources, response, activity.upper() or None
        )
        limit, offset = args.get("limit", 10), args.get("offset", 0)
        page = found[offset : offset + limit]
        await self._debate_ids(page)
        if not page:
            sources.add(self._collection("Verslag", response))
        day = _day(meeting["Datum"])
        return {
            "results": page,
            "total": len(found),
            "next_offset": offset + limit if len(found) > offset + limit else None,
            "searched": {"date_from": day, "date_to": day},
            "sources": sources,
        }

    def _report_page(self, meeting: dict, activity: str) -> str | None:
        """A past plenary meeting has a report page; otherwise the debate's page."""
        plenary = meeting.get("Soort") == "Plenair"
        past = (_day(meeting.get("Datum")) or "") < self.config.today().isoformat()
        if plenary and past and meeting.get("VergaderingNummer"):
            return (
                f"{TK}/kamerstukken/plenaire_verslagen/detail/"
                f"{meeting['Vergaderjaar']}/{meeting['VergaderingNummer']}"
            )
        return activity_page(plenary, activity)

    async def search_decisions(self, args: dict[str, Any]) -> dict[str, Any]:
        if senate.wanted(args):
            return await self.senate.search_decisions(args)
        filters = self._decision_filters(args)
        if args.get("query"):
            match, response = await self._query_filter(args)
            if match is None:
                return self._page([], False, args, Sources(), "Zaak", response)
            filters.append(match)
        rows, more, response = await self._search(
            "Besluit",
            filters,
            args,
            "Agendapunt/Activiteit/Datum desc,GewijzigdOp desc,Id",
            **{
                "$select": "Id,BesluitSoort,BesluitTekst,StemmingsSoort,GewijzigdOp",
                "$expand": f"{self._AGENDA},{self._ZAAK}",
            },
        )
        self._no_paper(args, rows)
        papers = {r["Id"]: self._case_paper(r.get("Zaak") or []) for r in rows}
        published = await self._published_or_none(list(papers.values()))
        sources = Sources()
        results = []
        for r in rows:
            day = self._decision_date(r)
            kst = papers[r["Id"]]
            results.append(
                {
                    "decision_id": r["Id"],
                    "chamber": HOUSE,
                    "date": day,
                    "outcome": outcome(r.get("BesluitSoort")),
                    "outcome_text": r.get("BesluitTekst")
                    or r.get("BesluitSoort")
                    or "",
                    "case": self._case(r.get("Zaak") or []),
                    "vote_id": r["Id"] if r.get("StemmingsSoort") else None,
                    "source": sources.add(
                        self._paper(kst, published)
                        if kst in published
                        else self._record(
                            "Besluit",
                            r["Id"],
                            r.get("BesluitSoort"),
                            day,
                            response,
                            url=case_page(r.get("Zaak") or []),
                        )
                    ),
                }
            )
        return self._page(results, more, args, sources, "Besluit", response)

    async def search_votes(self, args: dict[str, Any]) -> dict[str, Any]:
        if senate.wanted(args):
            return await self.senate.search_votes(args)
        filters = self._decision_filters(args) + [
            "StemmingsSoort ne null",
            "Stemming/any(s:s/Verwijderd eq false)",
        ]
        if args.get("query"):
            match, response = await self._query_filter(args)
            if match is None:
                return self._page([], False, args, Sources(), "Zaak", response)
            filters.append(match)
        if args.get("party"):
            ids = await self._party_ids(args["party"])
            match = f"s/Fractie_Id in ({','.join(ids)})"
            if args.get("position"):
                # the chamber records no abstentions: "abstain" matches no vote
                soort = {v: k for k, v in POSITIONS.items()}.get(args["position"], "")
                match = f"({match}) and s/Soort eq {quote(soort)}"
            filters.append(f"Stemming/any(s:s/Verwijderd eq false and ({match}))")
        rows, more, response = await self._search(
            "Besluit",
            filters,
            args,
            "Agendapunt/Activiteit/Datum desc,GewijzigdOp desc,Id",
            **{
                "$select": "Id,BesluitSoort,BesluitTekst,StemmingsSoort,GewijzigdOp",
                "$expand": f"{self._AGENDA},{self._ZAAK_DEBATE},"
                "Stemming($filter=Verwijderd eq false;"
                "$select=Soort,FractieGrootte,ActorNaam,ActorFractie;"
                "$expand=Fractie($select=Afkorting))",
            },
        )
        papers = {r["Id"]: self._case_paper(r.get("Zaak") or []) for r in rows}
        published = await self._published_or_none(list(papers.values()))
        self._no_paper(args, rows)
        debates = await self._debates(rows)
        sources = Sources()
        results = []
        for r in rows:
            day = self._decision_date(r)
            method, parties, members = self._positions(r)
            totals = vote_totals(method, parties, members)
            kst = papers[r["Id"]]
            results.append(
                {
                    "vote_id": r["Id"],
                    "chamber": HOUSE,
                    "date": day,
                    "outcome": outcome(r.get("BesluitSoort")),
                    "method": method,
                    "for": totals["for"],
                    "against": totals["against"],
                    "case": self._case(r.get("Zaak") or []),
                    "debate": debates[r["Id"]],
                    "source": sources.add(
                        self._paper(kst, published)
                        if kst in published
                        else self._vote_record(r, day, response)
                    ),
                }
            )
        return self._page(results, more, args, sources, "Besluit", response)

    def _vote_record(self, besluit, day, response):
        case = self._case(besluit.get("Zaak") or [])
        title = f"Stemming {case['number'] or ''}: {case['title']}".replace(" :", ":")
        return self._record(
            "Besluit",
            besluit["Id"],
            title,
            day,
            response,
            "?$expand=Stemming",
            url=case_page(besluit.get("Zaak") or []),
        )

    async def get_vote(self, args: dict[str, Any]) -> dict[str, Any]:
        if args["vote_id"].strip().lower().startswith("h-ek-"):
            return await self.senate.get_vote(args)
        key = args["vote_id"].lower()
        if not GUID.match(key):
            raise NotFound(f"There is no vote {args['vote_id']}.")
        r, response = await self._odata(
            f"Besluit({key})",
            {
                "$expand": f"{self._AGENDA},{self._ZAAK_DEBATE},"
                "Stemming($filter=Verwijderd eq false;"
                "$expand=Fractie($select=Afkorting))",
            },
        )
        if r.get("Verwijderd") or not r.get("StemmingsSoort"):
            raise NotFound(f"There is no vote {args['vote_id']}.")
        day = self._decision_date(r)
        method, parties, members = self._positions(r)
        kst = self._case_paper(r.get("Zaak") or [])
        published = await self._published_or_none([kst])
        debate = (await self._debates([r]))[r["Id"]]
        sources = Sources()
        main = sources.add(self._vote_record(r, day, response))
        if kst in published:
            sources.add(self._paper(kst, published))
        return {
            "vote_id": r["Id"],
            "chamber": HOUSE,
            "date": day,
            "outcome": outcome(r.get("BesluitSoort")),
            "outcome_text": r.get("BesluitTekst") or r.get("BesluitSoort") or "",
            "method": method,
            "case": self._case(r.get("Zaak") or []),
            "debate": debate,
            "totals": vote_totals(method, parties, members),
            "parties": parties,
            "members": members,
            "source": main,
            "sources": sources,
        }

    async def list_parties(self, args: dict[str, Any]) -> dict[str, Any]:
        if args.get("chamber") == senate.CODE:
            return await self.senate.list_parties(args)
        day = args.get("date") or self.config.today().isoformat()
        start = self._start(day)
        seats = await self._all(
            "FractieZetelPersoon",
            {
                "$filter": f"Verwijderd eq false and Van le {start} "
                f"and (TotEnMet eq null or TotEnMet ge {start})",
                "$select": "FractieZetel_Id",
                "$expand": "FractieZetel($select=Fractie_Id)",
            },
        )
        counts = seat_counts(seats)
        sources = Sources()
        parties = []
        if counts:
            match = f"Id in ({','.join(sorted(counts))})"
            pages = await self._party_pages()
            data, response = await self._odata(
                "Fractie",
                {
                    "$filter": f"Verwijderd eq false and {match}",
                    "$select": "Id,Afkorting,NaamNL,DatumActief,DatumInactief",
                    "$orderby": "NaamNL",
                },
            )
            for f in data["value"]:
                parties.append(
                    {
                        "party_id": f["Id"],
                        "abbreviation": f.get("Afkorting")
                        or f.get("NaamNL")
                        or f["Id"],
                        "name": f.get("NaamNL") or f.get("Afkorting") or f["Id"],
                        "seats": counts[f["Id"]],
                        "seated_from": _day(f.get("DatumActief")) or day,
                        "seated_until": _day(f.get("DatumInactief")),
                        "source": sources.add(
                            self._record(
                                "Fractie",
                                f["Id"],
                                f.get("NaamNL"),
                                day,
                                response,
                                url=pages.get(f.get("NaamNL"), PARTIES_PAGE),
                            )
                        ),
                    }
                )
        if not sources:
            data, response = await self._odata("Fractie", {"$top": "1"})
            sources.add(self._collection("Fractie", response))
        parties.sort(key=lambda p: (-p["seats"], p["abbreviation"]))
        return {"parties": parties, "sources": sources}

    # votes index and count_votes

    # one page of votes with what the index keeps of each, and what its area is found from
    _INDEX_EXPAND = (
        "Agendapunt($select=Id;$expand=Activiteit($select=Datum)),"
        "Stemming($filter=Verwijderd eq false;"
        "$select=Soort,FractieGrootte,ActorNaam,ActorFractie,Fractie_Id;"
        "$expand=Fractie($select=Afkorting)),"
        "Zaak($select=Id,Nummer,Soort,Titel,Onderwerp;$expand="
        "Document($filter=Verwijderd eq false;$select=DocumentNummer,Datum,Volgnummer),"
        "ZaakActor($filter=Relatie eq 'Voortouwcommissie';$select=Relatie,Commissie_Id),"
        "Besluit($filter=Verwijderd eq false;$select=Id;$expand=Agendapunt($select=Id;"
        "$expand=Activiteit($select=Id,Soort,Datum,Voortouwcommissie_Id;"
        "$expand=ActiviteitActor($filter=Relatie eq 'Voortouwcommissie' or "
        "Relatie eq 'Volgcommissie';$select=Relatie,Commissie_Id)))),"
        "Kamerstukdossier($select=Id;$expand=Zaak($filter=Verwijderd eq false and "
        "(Soort eq 'Wetgeving' or Soort eq 'Begroting');$select=Id;"
        "$expand=ZaakActor($filter=Relatie eq 'Voortouwcommissie';"
        "$select=Relatie,Commissie_Id))))"
    )
    INDEX_PAGE = 250
    IDS_PER_REQUEST = 100  # 250 ids in one filter exceed the URL length (HTTP 414)

    async def _index_rows(self, params: dict[str, str]) -> list[dict]:
        """Besluit rows for the index; not cached, a build reads every page once."""
        response = await self.http.get(f"{ODATA}/Besluit", params, cache=False)
        if response.status != 200:
            raise SourceError(
                f"HTTP {response.status}", url=response.url, status=response.status
            )
        try:
            return json.loads(response.content)["value"]
        except (ValueError, KeyError) as e:
            raise SourceError(f"unreadable JSON: {e}", url=response.url) from e

    async def _committees(self) -> dict[str, tuple[str, str]]:
        rows = await self._all(
            "Commissie",
            {"$filter": "Verwijderd eq false", "$select": "Id,Afkorting,NaamNL"},
        )
        return {
            r["Id"]: (r.get("Afkorting"), (r.get("NaamNL") or "").strip()) for r in rows
        }

    def _index_vote(self, besluit: dict, committees) -> tuple[dict, list[dict]] | None:
        """A vote and its positions as the index keeps them; None for a decision without
        positions."""
        rows = [s for s in besluit.get("Stemming") or [] if s.get("Soort") in POSITIONS]
        if besluit.get("Verwijderd") or not besluit.get("StemmingsSoort") or not rows:
            return None
        zaken = besluit.get("Zaak") or []
        method, parties, members = self._positions(besluit)
        totals = vote_totals(method, parties, members)
        case = self._case(zaken)
        area = counting.area_of(zaken, self._submitted_in(zaken), committees)
        day = self._decision_date(besluit)
        vote = {
            "vote_id": besluit["Id"],
            "day": day,
            "case_number": case["number"],
            "subject": case["title"],
            "type": case["type"],
            "outcome": outcome(besluit.get("BesluitSoort")),
            "method": method,
            "seats_for": totals["for"],
            "seats_against": totals["against"],
            "area": area[0] if area else None,
            "area_name": area[1] if area else None,
            "url": case_page(zaken)
            or f"{ODATA}/Besluit({besluit['Id']})?$expand=Stemming",
            "changed": besluit.get("GewijzigdOp") or day,
        }
        positions = [
            {
                "party_id": s.get("Fractie_Id")
                or _party(s)
                or s.get("ActorNaam")
                or "",
                "party": _party(s) or s.get("ActorNaam") or "",
                "position": POSITIONS[s["Soort"]],
                "seats": 1 if method == "by_member" else s.get("FractieGrootte") or 0,
                "member": s.get("ActorNaam") if method == "by_member" else None,
            }
            for s in rows
        ]
        return vote, positions

    async def _index_pages(self, where: str, committees, after: str = "") -> int:
        """Index every Besluit matching where, in pages ordered by Id; the last Id of each page
        is kept, so an interrupted build continues after it. Returns the number indexed."""
        done, size, waits = 0, self.INDEX_PAGE, 0
        while True:
            try:
                rows = await self._index_rows(
                    {
                        "$filter": where + (f" and Id gt {after}" if after else ""),
                        "$orderby": "Id",
                        "$top": str(size),
                        "$select": "Id,BesluitSoort,StemmingsSoort,GewijzigdOp,Verwijderd",
                        "$expand": self._INDEX_EXPAND,
                    }
                )
            except SourceUnavailable:
                # votes in large dossiers make a page slow: past the timeout, ask for fewer
                if size > 10:
                    size //= 2
                    continue
                if waits == len(INDEX_WAITS):
                    raise
                seconds = INDEX_WAITS[waits]
                waits += 1
                log("warning", "votes_index_wait", seconds=seconds, attempt=waits)
                await asyncio.sleep(seconds)
                continue
            size, waits = min(size + 50, self.INDEX_PAGE), 0
            if not rows:
                return done
            found = [(r["Id"], self._index_vote(r, committees)) for r in rows]
            self.index.put(
                [v for _, v in found if v], gone=[i for i, v in found if v is None]
            )
            after = rows[-1]["Id"]
            self.index.set_meta(build_after=after)
            done += len(rows)
            log("info", "votes_index_progress", rows=done, after=after)

    async def refresh_index(
        self, full: bool = False, days: tuple[str, str] | None = None
    ) -> dict[str, Any]:
        """Build the votes index, or bring it up to date with the votes changed since the
        last run. days limits a build to votes on those days, for the contract tests."""
        if self.index is None:
            raise GovbotError("this country pack has no votes index")
        self.index.create()
        started = datetime.now(UTC)
        committees = await self._committees()
        watermark = self.index.meta("watermark")
        building = full or watermark is None
        if building:
            # an interrupted build keeps the start of its first run, so the first refresh
            # also fetches what changed during the earlier runs
            if self.index.meta("build_started") is None:
                self.index.set_meta(build_started=started.isoformat())
            started_build = datetime.fromisoformat(self.index.meta("build_started"))
            where = "Verwijderd eq false and StemmingsSoort ne null"
            if days:
                where += " and " + " and ".join(
                    self._dates(
                        "Agendapunt/Activiteit/Datum",
                        {"date_from": days[0], "date_to": days[1]},
                    )
                )
            # an interrupted build continues after the last page it stored
            after = "" if watermark else self.index.meta("build_after") or ""
            changed = await self._index_pages(where, committees, after)
        else:
            since = f"GewijzigdOp ge {watermark}"
            changed = await self._index_pages(since, committees)
            # a changed position changes its vote, whose own GewijzigdOp may stay the same
            stemmingen = await self._all(
                "Stemming", {"$filter": since, "$select": "Besluit_Id"}
            )
            ids = sorted({s["Besluit_Id"] for s in stemmingen if s.get("Besluit_Id")})
            for i in range(0, len(ids), self.IDS_PER_REQUEST):
                chunk = ids[i : i + self.IDS_PER_REQUEST]
                rows = await self._index_rows(
                    {
                        "$filter": f"Id in ({','.join(chunk)})",
                        "$select": "Id,BesluitSoort,StemmingsSoort,GewijzigdOp,Verwijderd",
                        "$expand": self._INDEX_EXPAND,
                    }
                )
                found = {r["Id"]: self._index_vote(r, committees) for r in rows}
                self.index.put(
                    [v for v in found.values() if v],
                    gone=[i for i in chunk if not found.get(i)],
                )
                changed += len(chunk)
        # shortcut: a changed case subject or debate committee does not touch its votes'
        # GewijzigdOp and waits for the next build; refresh those too when that matters.
        # Two hours back covers records the source dates before it publishes them.
        mark = (
            (started_build if building else started) - timedelta(hours=2)
        ).astimezone(self.config.tz)
        self.index.set_meta(
            watermark=mark.isoformat(timespec="seconds"),
            refreshed_at=started.isoformat(),
            build_started=None,
        )
        votes, positions = self.index.count()
        return {"changed": changed, "votes": votes, "positions": positions}

    def _count_source(self, selection: dict, data_until: str, refreshed_at: datetime):
        first, last = selection["date_from"], selection["date_to"]
        return self._source(
            title=f"Stemmingsuitslagen Tweede Kamer {first} t/m {last}",
            url=f"{TK}/kamerstukken/stemmingsuitslagen?"
            + urlencode({"fromdate": first, "todate": last}),
            identifier="count_votes?" + urlencode(sorted(selection.items())),
            day=data_until,
            retrieved_at=refreshed_at,
        )

    async def count_votes(self, args: dict[str, Any]) -> dict[str, Any]:
        if args.get("chamber") == senate.CODE:
            raise InvalidInput(
                "count_votes counts Tweede Kamer votes only; for Senate votes use "
                "search_votes with chamber eerste-kamer."
            )
        if self.index is None or not self.index.exists():
            raise GovbotError("the votes index is missing")
        if (
            not self._index_open
        ):  # brings an index built by an earlier version up to date
            await asyncio.to_thread(self.index.create)
            self._index_open = True
        view = args.get("view", "parties")
        date_to = date.fromisoformat(
            args.get("date_to") or self.config.today().isoformat()
        )
        if args.get("date_from"):
            date_from = date.fromisoformat(args["date_from"])
        else:
            try:
                date_from = date_to.replace(year=date_to.year - 1)
            except ValueError:  # 29 February
                date_from = date_to.replace(year=date_to.year - 1, day=28)
        if date_from > date_to:
            raise InvalidInput("date_from lies after date_to.")
        if view == "agreement" and not args.get("party"):
            raise InvalidInput("The view agreement needs a party.")
        selection = {
            "view": view,
            "date_from": date_from.isoformat(),
            "date_to": date_to.isoformat(),
        } | {k: args[k] for k in ("query", "area", "type", "party") if args.get(k)}
        refreshed = self.index.meta("refreshed_at")
        if refreshed is None:
            # a build in progress holds a random part of the votes
            raise SourceUnavailable("the vote index is still being built")
        refreshed_at = datetime.fromisoformat(refreshed)
        areas = None
        if args.get("area"):
            known = await asyncio.to_thread(self.index.areas)
            wanted = args["area"].casefold()
            areas = [
                a
                for a, name in known.items()
                if a.casefold() == wanted or wanted in name.casefold()
            ]
            if not areas:
                listed = "; ".join(f"{a} ({name})" for a, name in known.items())
                raise InvalidInput(
                    f"The area {args['area']!r} is unknown; use one of: {listed}."
                )
        match = None
        if args.get("query"):
            match = match_expression(args["query"], "AND")
            if match is None:
                raise InvalidInput("The query has no words to search for.")
        found = await asyncio.to_thread(
            counting.tally,
            self.index,
            self.lines,
            view,
            date_from,
            date_to,
            match,
            areas,
            args.get("type"),
            args.get("party"),
            self.VOTE_LIST,
        )
        data_until = refreshed_at.astimezone(self.config.tz).date().isoformat()
        sources = Sources()
        sources.add(self._count_source(selection, data_until, refreshed_at))
        changes = [
            {
                "date": str(entry["date"]),
                "party": entry["party"],
                "previous": [e["party"] for e in entry["follows"]],
                "source": sources.add(
                    make_source(
                        **entry["source"],
                        identifier=entry["source"]["url"],
                        date=str(entry["date"]),
                        retrieved_at=refreshed_at,
                    )
                ),
            }
            for entry in counting.changes(self.lines, found["present"])
        ]
        return {
            "view": view,
            "selection": selection,
            "counted": found["counted"],
            "by_member": found["by_member"],
            "data_until": data_until,
            "parties": found["parties"],
            "agreement": found["agreement"],
            "periods": found["periods"],
            "areas": found["areas"],
            "changes": changes,
            "source": 0,
            **(
                {
                    "note": "This selection holds a single vote, "
                    f"vote_id {found['votes'][0]['vote_id']}: its figures are that vote's "
                    "positions, not shares. Name the vote and call get_vote for it."
                }
                if found["counted"] == 1 and found["votes"]
                else {}
            ),
            # last: the agent cuts long results, and the figures above come first
            "votes": [
                {
                    "vote_id": v["vote_id"],
                    "date": v["day"],
                    "case_number": v["case_number"],
                    "title": v["subject"],
                    "type": v["type"],
                    "outcome": v["outcome"],
                    "for": v["seats_for"],
                    "against": v["seats_against"],
                    "area": v["area"],
                    "url": v["url"],
                    "source": 0,
                }
                for v in found["votes"]
            ],
            "sources": sources,
        }

    VOTE_LIST = 500

    # change feed

    async def _feed(
        self, category: str, token: int
    ) -> AsyncIterator[tuple[int, Change]]:
        """The changes in one SyncFeed category after token, with their own tokens."""
        url: str | None = FEED
        params: dict[str, str] | None = {"category": category, "skiptoken": str(token)}
        while url:
            response = await self.http.get(url, params, cache=False)
            if response.status != 200:
                raise SourceError(
                    f"HTTP {response.status}", url=response.url, status=response.status
                )
            root = xml_root(response.content, response.url)
            for entry in root.iter(f"{ATOM}entry"):
                found = re.search(r"skiptoken=(\d+)", _link(entry, "next") or "")
                if not found:
                    continue
                own = int(found.group(1))
                change = _change(category, entry, str(own))
                if change:
                    yield own, change
            url, params = _link(root, "next"), None

    async def _distinct(
        self, category: str, token: int
    ) -> AsyncIterator[tuple[int, Change]]:
        """One change for a run of entries with the same id, such as the Stemming rows of one
        vote, carrying the cursor of the last entry of the run."""
        held: tuple[int, Change] | None = None
        async for own, change in self._feed(category, token):
            if held and held[1].id != change.id:
                yield held
            held = (own, change)
        if held:
            yield held

    async def changes(self, cursor: str | None) -> AsyncIterator[Change]:
        """Changes to documents, decisions, votes and debates after cursor, oldest first. The
        SyncFeed numbers every change across categories, so the number is the cursor. Without a
        cursor the feed starts at its end: the first call only yields what changes after it."""
        token = int(cursor) if cursor else await self._feed_end()
        feeds = [self._distinct(c, token).__aiter__() for c in FEED_KINDS]
        heads: list[tuple[int, Change] | None] = [await anext(f, None) for f in feeds]
        while any(heads):
            i = min((i for i, h in enumerate(heads) if h), key=lambda i: heads[i][0])
            yield heads[i][1]
            heads[i] = await anext(feeds[i], None)

    async def _feed_end(self) -> int:
        """The highest token with a change after it, by bisection over the Besluit feed."""
        low, high = 0, FEED_END
        while high - low > 1:
            middle = (low + high) // 2
            response = await self.http.get(
                FEED, {"category": "Besluit", "skiptoken": str(middle)}, cache=False
            )
            # the source answers 400 to a skiptoken beyond its range: no change after it
            if response.status == 200 and (
                xml_root(response.content, response.url).find(f"{ATOM}entry")
                is not None
            ):
                low = middle
            else:
                high = middle
        return low


def _link(element: ET.Element, rel: str) -> str | None:
    for link in element.findall(f"{ATOM}link"):
        if link.get("rel") == rel:
            return link.get("href")
    return None


def _change(category: str, entry: ET.Element, cursor: str) -> Change | None:
    content = entry.find(f"{ATOM}content")
    record = content[0] if content is not None and len(content) else None
    if record is None:
        return None
    key = record.get("id") or entry.findtext(f"{ATOM}title") or ""
    if category == "Stemming":  # a vote is known by its decision
        besluit = record.find(f"{TKDATA}besluit")
        key = besluit.get("ref") if besluit is not None else None
    if category == "Activiteit":
        soort = record.findtext(f"{TKDATA}soort") or ""
        if not soort.startswith(tuple(PLENARY + COMMITTEE)):
            return None
    if not key:
        return None
    updated = (entry.findtext(f"{ATOM}updated") or "").replace("Z", "+00:00")
    try:
        changed_at = datetime.fromisoformat(updated)
    except ValueError:
        return None
    return Change(
        kind=FEED_KINDS[category], id=key, changed_at=changed_at, cursor=cursor
    )
