"""CouncilAdapter for the Dutch municipalities, provinces and water boards. See "Tool contract:
`council`" in docs/architecture.md and "The `body` argument" in docs/design-local.md."""

import asyncio
import difflib
import json
import os
import re
import sqlite3
import time
import unicodedata
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

from countries.nl import announcements, council_index
from countries.nl.council_index import OUTCOMES, POSITIONS
from countries.nl.laws_index import match_expression
from countries.nl.parliament_xml import text_pages
from govbot.core.config import CountryConfig
from govbot.core.errors import (
    GovbotError,
    InvalidInput,
    NotFound,
    SourceError,
    SourceUnavailable,
)
from govbot.core.http import SourceClient
from govbot.core.log import log
from govbot.core.sources import Sources, make_source

SITE = os.environ.get("GOVBOT_PUBLIC_URL", "https://gov-bot.org").rstrip("/")
ORI = "https://openbesluitvorming.nl"
BODIES_TTL = 24 * 3600  # ORI reads the councils once a day
BODIES_RETRY = 300  # seconds after a failed fetch of the bodies without a new try
KINDS = {
    "gemeente": "municipality",
    "provincie": "province",
    "waterschap": "water_board",
}
SEARCH_UNIT = 24  # the most hits one unit of the rate limit buys
TYPES = {"document": "Document", "meeting": "Meeting"}
EXPORT_PAGE = 1000  # export records per request
EXPORT_PAUSE = 2.0  # seconds between export requests, well under the 60 units a minute
FAILED_SHARE = 0.5  # more sources failing than this fails the run: the API is broken
STALE_DAYS = 3  # a source refreshed longer ago says how old its data is
MOTIONS_LISTED = 500
TRANSCRIPT = "machine transcript without speakers"
AMSTERDAM = ZoneInfo("Europe/Amsterdam")
# words a visitor may leave off a body's name: "Delfland" for Hoogheemraadschap van Delfland
PREFIX = re.compile(
    r"^(gemeente|provincie|waterschap|wetterskip|hoogheemraadschap)( van)? "
)


# Source key to official name (TOOI register), for the bodies ORI names differently: "Capelle Ad
# Ijssel". Names that differ only in capitals, accents or hyphens already match.
# shortcut: checked by hand against TOOI on 2026-12-15 (docs/sources-nl.md), check again when
# municipalities merge
OFFICIAL_NAMES = {
    "bergen": "Bergen (LI)",
    "bergen_nh": "Bergen (NH)",
    "bodegravenreeuwijk": "Bodegraven-Reeuwijk",
    "capelle_ad_ijssel": "Capelle aan den IJssel",
    "den_bosch": "'s-Hertogenbosch",
    "den_haag": "'s-Gravenhage",
    "hofvantwente": "Hof van Twente",
    "kaag_en_brasssem": "Kaag en Braassem",
    "krimpen_ad_ijssel": "Krimpen aan den IJssel",
    "mill_en_st_hubert": "Mill en Sint Hubert",
    "nuenen": "Nuenen, Gerwen en Nederwetten",
    "stichtse_rijnlanden": "Hoogheemraadschap De Stichtse Rijnlanden",
}

# The names in the official gazettes that a body's own names do not match, by source key.
# Utrecht and Groningen used theirs until 2016, Fryslân until 2014.
GAZETTE_NAMES = {
    "bergen": "Bergen (L)",
    "fryslan": "Friesland",
    "groningen": "Groningen (Gr)",
    "utrecht": "Utrecht (Utr)",
}


@dataclass(frozen=True)
class Body:
    key: str  # ORI's source key, the `organization` of a search
    name: str
    kind: str
    code: str | None  # TOOI code, such as gm0321
    covered: bool
    reason: str | None
    first_year: int | None
    newest_meeting: str | None
    supplier: str
    url: str
    part_of: str | None = None  # a stadsdeel's municipality, by its TOOI code
    merged_into: str | None = None  # a former municipality's successor
    merged_year: int | None = None


def _plain(text: str) -> str:
    """A name in the form names are compared in: lower case, no accents, single spaces."""
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return " ".join(re.sub(r"[-_'’]", " ", text.casefold()).split())


def _names(*names: str) -> set[str]:
    plain = {_plain(n) for n in names if n}
    return plain | {PREFIX.sub("", n) for n in plain}


class Bodies:
    """The bodies of /api/status, with their codes and periods from /api/dcat."""

    def __init__(self, dcat: dict[str, Any], status: dict[str, Any], retrieved_at):
        self.retrieved_at = retrieved_at
        self.date = status["generatedAt"][:10]
        # the sources with member votes in the votes index
        self.voting: set[str] = set()
        graph = {node["@id"]: node for node in dcat["@graph"]}
        datasets = {
            node["@id"].split("#", 1)[1]: node
            for node in graph.values()
            if "dcat:Dataset" in node["@type"]
        }
        self.bodies: dict[str, Body] = {}
        self.by_name: dict[str, set[str]] = {}
        self.by_code: dict[str, str] = {}
        for source in status["sources"]:
            key = source["sourceKey"]
            dataset = datasets.get(key)
            part = dataset is not None and "onderdeel van" in _description(dataset)
            kind = "district" if part else KINDS.get(source.get("organizationType"))
            publisher = (dataset or {}).get("dct:publisher", {}).get("@id")
            if kind is None or (dataset is not None and not publisher):
                # one source the server cannot place must not take down every other body
                log(
                    "warning",
                    "council_source_skipped",
                    source=key,
                    label=source.get("label"),
                )
                continue
            code = None
            # "Provincie Utrecht" also for a province ORI has not imported
            names = [source["label"], f"{source['organizationType']} {source['label']}"]
            names.append(OFFICIAL_NAMES.get(key))
            first_year = None
            if dataset is not None:
                code = publisher.rsplit("/", 1)[1]
                if not part:  # a stadsdeel's publisher is its municipality
                    names.append(
                        graph.get(publisher, {}).get("foaf:name", {}).get("@value")
                    )
                period = graph.get(dataset.get("dct:temporal", {}).get("@id"), {})
                start = period.get("dcat:startDate", {}).get("@value")
                first_year = int(start[:4]) if start else None
            elif source.get("cbsId"):  # a municipality's CBS code is its TOOI code
                code = source["cbsId"].lower()
            newest = source.get("latestPastContentDate")
            ended = source.get("state") == "discontinued" and source.get("succeededBy")
            body = Body(
                key=key,
                name=source["label"],
                kind=kind,
                code=None if part else code,  # a stadsdeel has no code of its own
                covered=dataset is not None,
                reason=None if dataset is not None else source.get("lastErrorMessage"),
                first_year=first_year,
                newest_meeting=newest[:10] if newest else None,
                supplier=source["supplier"],
                url=f"{ORI}/?organization={key}"
                if dataset is not None
                else f"{ORI}/api/status",
                part_of=code if part else None,
                # a former municipality, its archive kept up to the merger (as CBS lists it)
                merged_into=ended.get("label") if ended else None,
                merged_year=int(source["discontinuedAt"][:4])
                if ended and source.get("discontinuedAt")
                else None,
            )
            self.bodies[key] = body
            for name in _names(*names):
                self.by_name.setdefault(name, set()).add(key)
            if body.code:
                if body.code in self.by_code:
                    # shortcut: two main sources for one code do not occur (2026-12-12);
                    # the first stays until the source shows such a pair
                    continue
                self.by_code[body.code] = key

    def votes(self, body: Body) -> bool | None:
        """Whether the body publishes member votes: true where the votes index holds them,
        false for Notubiz, which publishes none, else not known (iBabs only with its voting
        module)."""
        if body.key in self.voting:
            return True
        return False if body.supplier == "notubiz" else None

    def resolve(self, wanted: str) -> Body:
        plain = _plain(wanted)
        if plain.replace(" ", "") in self.by_code:
            return self.bodies[self.by_code[plain.replace(" ", "")]]
        keys = self.by_name.get(plain) or self.by_name.get(PREFIX.sub("", plain), set())
        if len(keys) == 1:
            return self.bodies[next(iter(keys))]
        if keys:
            listed = "; ".join(self._label(self.bodies[k]) for k in sorted(keys))
            raise InvalidInput(
                f"{wanted!r} names more than one body: {listed}. Ask which one is meant "
                "and give its name with the kind, such as Provincie Limburg, or its code."
            )
        close = difflib.get_close_matches(plain, self.by_name, n=5, cutoff=0.75)
        found = sorted({k for name in close for k in self.by_name[name]})
        hint = (
            " Close matches: "
            + "; ".join(self._label(self.bodies[k]) for k in found)
            + "."
            if found
            else ""
        )
        raise InvalidInput(
            f"No municipality, province or water board is called {wanted!r}.{hint} Give a "
            "name or a TOOI code such as gm0321, pv31 or ws0372."
        )

    @staticmethod
    def plain(text: str) -> str:
        """A name in the form names are sorted in: as _plain, without a kind word in front,
        so Hoogheemraadschap van Delfland sorts under D."""
        return PREFIX.sub("", _plain(text))

    @staticmethod
    def matches(query: str, name: str) -> bool:
        """Whether a search finds a name: the query without a kind word in front, within the
        full name, so "gemeente Houten" finds Houten and "hoogheemraadschap" finds
        Hoogheemraadschap van Delfland."""
        return PREFIX.sub("", _plain(query)) in _plain(name)

    @staticmethod
    def _label(body: Body) -> str:
        kind = body.kind.replace("_", " ")
        return f"{body.name} ({kind}{', ' + body.code if body.code else ''})"


def _description(dataset: dict[str, Any]) -> str:
    return (dataset.get("dct:description") or {}).get("@value", "")


def _day(entity: dict[str, Any]) -> str | None:
    """The day of a meeting or document in the Netherlands; sortDate is UTC."""
    moment = entity.get("sortDate")
    if not moment:
        return None
    return datetime.fromisoformat(moment).astimezone(AMSTERDAM).date().isoformat()


def _kind(label: str | None) -> str:
    return "amendment" if "amendement" in (label or "").lower() else "motion"


def _link(url: str | None) -> str | None:
    """A URL from the source as a valid URI: a file name's spaces encoded, what is already
    encoded and every reserved character kept."""
    return quote(url, safe=":/?#[]@!$&'()*+,;=%") if url else None


def view_url(entity_id: str, key: str | None = None) -> str:
    """The reader's page at Open Besluitvorming of a meeting, document or motion. The page
    first searches its URL's filters, and a search without organization is refused, so the
    link carries the source key: the searched body's, else the one in the id
    (<type>:<supplier>:<kind>:<source key>:<id>)."""
    key = key or entity_id.split(":")[3]
    return f"{ORI}/?organization={quote(key, safe='')}&view={quote(entity_id, safe='')}"


class Adapter:
    def __init__(self, config: CountryConfig, http: SourceClient):
        self.config = config
        self.http = http
        section = config.section("council")
        self.publisher = section["publisher"]
        self.licence = section["licence"]
        index = section.get("index") or {}
        self.index = council_index.CouncilIndex(Path(index["path"])) if index else None
        self.announcements = announcements.Announcements(http)
        self._bodies: Bodies | None = None
        self._loaded_at = 0.0
        self.failed_at: float | None = (
            None  # the last failed fetch, None after a good one
        )
        self._lock = asyncio.Lock()
        # the stat of the index file when read, and its sources with member votes
        self._voting: tuple[Any, set[str]] = (None, set())

    async def _json(
        self, path: str, params: dict[str, str] | None = None, missing: str = ""
    ):
        response = await self.http.get(f"{ORI}{path}", params)
        if response.status == 404 and missing:
            raise NotFound(missing)
        if response.status != 200:
            raise SourceError(
                f"HTTP {response.status}", url=response.url, status=response.status
            )
        try:
            return json.loads(response.content), response
        except ValueError as e:
            raise SourceError(f"unreadable JSON: {e}", url=response.url) from e

    async def bodies(self) -> Bodies:
        """The bodies, with the sources that have member votes in the votes index."""
        bodies = await self._catalogue()
        bodies.voting = await self._voting_sources()
        return bodies

    async def _voting_sources(self) -> set[str]:
        """The sources with member votes, read again only when the index file changed; none
        without the index."""
        if self.index is None or not self.index.exists():
            return set()
        stat = self.index.path.stat()
        key = (stat.st_mtime_ns, stat.st_size)
        if self._voting[0] != key:
            try:
                sources = await asyncio.to_thread(self.index.voting_sources)
            except sqlite3.Error as e:
                log("warning", "council_voting_failed", exception=type(e).__name__)
                return set()
            self._voting = (key, sources)
        return self._voting[1]

    async def _catalogue(self) -> Bodies:
        """The bodies, read from /api/dcat and /api/status at most once a day. After a failed
        fetch no new one for BODIES_RETRY seconds, so an outage brings no request per question
        or page view: meanwhile the last good copy serves, its date telling its age, or
        without one source_unavailable."""
        async with self._lock:
            now = time.monotonic()
            if self._bodies is not None and now - self._loaded_at <= BODIES_TTL:
                return self._bodies
            if self.failed_at is not None and now - self.failed_at < BODIES_RETRY:
                if self._bodies is not None:
                    return self._bodies
                raise SourceUnavailable(
                    "Open Besluitvorming could not be reached a moment ago.",
                    url=f"{ORI}/api/status",
                )
            try:
                dcat, _ = await self._json("/api/dcat")
                status, response = await self._json("/api/status")
                try:
                    bodies = Bodies(dcat, status, response.retrieved_at)
                except (KeyError, TypeError, ValueError) as e:
                    raise SourceError(f"unexpected catalogue: {e!r}") from e
            except asyncio.CancelledError:
                # a hanging source outlasts the tool's time limit: pause all the same
                self.failed_at = now
                log("warning", "council_bodies_failed", code="cancelled")
                raise
            except GovbotError as e:
                self.failed_at = now
                log("warning", "council_bodies_failed", code=e.code)
                if self._bodies is not None:
                    return self._bodies
                raise
            self._bodies, self._loaded_at, self.failed_at = bodies, now, None
            return self._bodies

    async def body(self, wanted: str) -> Body:
        return (await self.bodies()).resolve(wanted)

    async def _entity(self, entity_id: str, kind: str) -> tuple[dict[str, Any], Any]:
        missing = f"There is no council {kind} {entity_id}."
        if not entity_id.startswith(f"{kind}:"):
            raise NotFound(missing)
        return await self._json(
            f"/api/entities/{quote(entity_id, safe='')}", missing=missing
        )

    def _source(
        self, entity: dict[str, Any], retrieved_at, key: str | None = None
    ) -> dict[str, Any]:
        return make_source(
            title=entity.get("title") or entity["entityId"],
            publisher=self.publisher,
            url=view_url(entity["entityId"], key),
            identifier=entity["entityId"],
            date=_day(entity) or retrieved_at.date(),
            retrieved_at=retrieved_at,
            licence=self.licence,
        )

    async def _search(self, args, entity_type, row) -> dict[str, Any]:
        """One search on one source key: Amsterdam's key covers Weesp, not the stadsdelen.
        row turns a hit into a result, or None to drop it."""
        body = await self.body(args["body"])
        limit, offset = args.get("limit", 10), args.get("offset", 0)
        params = {
            "organization": body.key,
            # by date, the newest items that merely hold the words; without words the
            # engine has nothing to rank by, so the newest come first
            "sort": "relevance" if args.get("query") else "date_desc",
            # a search up to 24 costs one unit: the spare hits fill what is dropped below
            "limit": str(max(limit, SEARCH_UNIT)),
            "offset": str(offset),
        }
        if args.get("query"):
            params["query"] = args["query"]
        if entity_type:
            params["entityType"] = entity_type
        if args.get("date_from"):
            params["dateFrom"] = args["date_from"]
        if args.get("date_to"):
            params["dateTo"] = args["date_to"]
        found, response = await self._json("/api/search", params)
        sources, results = Sources(), []
        hits = found.get("results", [])
        used = len(hits)  # source hits read, so next_offset resumes after the last one
        for i, hit in enumerate(hits):
            if len(results) == limit:
                used = i
                break
            result = row(hit, body)
            if result is None:
                continue
            result["source"] = sources.add(
                self._source(hit, response.retrieved_at, body.key)
            )
            results.append(result)
        if not sources:  # no hits: the searched collection is the source
            sources.add(
                make_source(
                    title=f"Open Besluitvorming: {body.name}",
                    publisher=self.publisher,
                    url=body.url,
                    identifier=body.key,
                    date=response.retrieved_at.date(),
                    retrieved_at=response.retrieved_at,
                    licence=self.licence,
                )
            )
        reachable = found.get("reachableCount") or 0
        more = (used < len(hits) or found.get("hasMore")) and offset + used < reachable
        return {
            "results": results,
            "total": found.get("totalCount"),
            "next_offset": offset + used if more else None,
            "sources": sources,
        }

    async def search_council_documents(self, args: dict[str, Any]) -> dict[str, Any]:
        def row(hit, body):
            kind = hit.get("entityType", "").lower()
            if kind not in TYPES:  # without a type the source also returns motions
                return None
            return {
                "id": hit["entityId"],
                "type": kind,
                "title": hit.get("title") or hit["entityId"],
                "date": _day(hit),
                "body": hit.get("organization") or body.name,
                "snippet": hit.get("summary") or None,
                "pdf_page": hit.get("matchedPage"),  # no page breaks in the text
            }

        return await self._search(args, TYPES.get(args.get("type")), row)

    async def search_council_announcements(
        self, args: dict[str, Any]
    ) -> dict[str, Any]:
        bodies = await self.bodies()
        body = bodies.resolve(args["body"])
        if body.part_of:  # a stadsdeel has no gazette: its municipality publishes
            body = bodies.bodies[bodies.by_code[body.part_of]]
        wanted = {n for n, keys in bodies.by_name.items() if body.key in keys}
        wanted.add(_plain(GAZETTE_NAMES.get(body.key, body.name)))
        names = [
            name
            for name in await self.announcements.publishers(body.kind)
            if bodies.plain(name) in wanted
        ]
        if not names:
            raise NotFound(f"The official gazettes hold nothing of {body.name}.")
        place = []
        if body.kind == "municipality":  # a visitor need not know who decides on what
            place = list(names)
            # Den Haag beside 's-Gravenhage, but no Bergen beside Bergen (L): there are two
            plain = {bodies.plain(name) for name in names}
            if bodies.plain(body.name) not in plain and not any(
                name.startswith(f"{body.name} (") for name in names
            ):
                place.append(body.name)
        return await self.announcements.search(body.kind, names, args, place)

    async def get_council_document(self, args: dict[str, Any]) -> dict[str, Any]:
        if announcements.ID.fullmatch(args["document_id"]):
            return await self.announcements.document(
                args["document_id"], args.get("page", 1)
            )
        entity, response = await self._entity(args["document_id"], "document")
        pages = text_pages(entity["markdownText"]) if entity.get("markdownText") else []
        page = args.get("page", 1)
        if page > max(1, len(pages)):
            raise InvalidInput(
                f"Page {page} is beyond the {len(pages)} pages of this document's "
                "text (20,000 characters each); a search hit's pdf_page counts the "
                "PDF's pages instead."
            )
        meeting = entity.get("meetingId")
        return {
            "document_id": entity["entityId"],
            "title": entity.get("title") or entity["entityId"],
            "date": _day(entity),
            "body": entity["organization"],
            # a document's date is that of its meeting
            "meeting": {"meeting_id": meeting, "date": _day(entity)}
            if meeting
            else None,
            "file_url": _link(entity.get("sourceUrl") or entity.get("pdfUrl")),
            "page": page,
            "pages": len(pages),
            "text": pages[page - 1] if pages else None,
            "source": 0,
            "sources": [self._source(entity, response.retrieved_at)],
        }

    async def get_council_meeting(self, args: dict[str, Any]) -> dict[str, Any]:
        entity, response = await self._entity(args["meeting_id"], "meeting")
        agenda = [
            {
                "number": item.get("number"),
                "title": item.get("title") or "",
                "documents": [
                    {
                        "document_id": d["id"],
                        "title": d.get("name") or d.get("file_name") or d["id"],
                    }
                    for d in item.get("documents", [])
                ],
            }
            for item in entity.get("agenda", [])
        ]
        motions = [
            {
                "motion_id": m["id"],
                "title": m.get("name") or m["id"],
                "kind": _kind(m.get("motion_type")),
                "outcome": OUTCOMES.get(m.get("result"), "other"),
            }
            for m in entity.get("motions", [])
        ]
        recordings = [
            {"url": _link(url)}
            for r in entity.get("recordings", [])
            if (
                url := next(
                    (
                        u
                        for u in (r.get("player_url"), r.get("media_url"))
                        if u and u.startswith("https://")
                    ),
                    None,
                )
            )
        ]
        return {
            "meeting_id": entity["entityId"],
            "title": entity.get("title") or entity["entityId"],
            "date": _day(entity),
            "body": entity["organization"],
            "agenda": agenda,
            "motions": motions,
            "recordings": recordings,
            "source": 0,
            "sources": [self._source(entity, response.retrieved_at)],
        }

    async def search_council_motions(self, args: dict[str, Any]) -> dict[str, Any]:
        # a hit carries no outcome or submitters: the council votes index gives them, for
        # the motions it held at its last refresh
        outcome, party = args.get("outcome"), args.get("party")
        index_source = None
        if outcome or party:
            body = await self.body(args["body"])
            index_source = self._index_source(body, self._index_ready(body))

        def row(hit, body):
            if hit.get("entityType") != "Motion":
                return None
            held = (
                self.index.lookup([hit["entityId"]]).get(hit["entityId"], {})
                if self.index
                else {}
            )
            if outcome and held.get("outcome") != outcome:
                return None
            if party and party.casefold() not in {
                p.casefold() for p in held.get("submitters") or []
            }:
                return None
            return {
                "motion_id": hit["entityId"],
                "title": hit.get("title") or hit["entityId"],
                # without the index, the kind from the title, as a hit has no motion_type
                "kind": held.get("kind") or _kind(hit.get("title")),
                "date": _day(hit),
                "body": hit.get("organization") or body.name,
                "outcome": held.get("outcome"),
                "submitters": held.get("submitters"),
                "snippet": hit.get("summary") or None,
            }

        # a filter drops hits; next_offset resumes after the hits read, as for a type
        found = await self._search(args, "Motion", row)
        if index_source:  # what the filter read, with its age
            found["sources"].add(index_source)
        return found

    async def get_council_motion(self, args: dict[str, Any]) -> dict[str, Any]:
        entity, response = await self._entity(args["motion_id"], "motion")
        motion = entity.get("motion") or {}
        pages = text_pages(entity["markdownText"]) if entity.get("markdownText") else []
        members = [
            {
                "name": v.get("voter_name") or v.get("voter") or "",
                "group": v.get("group_name"),
                "position": POSITIONS[v["option"]],
            }
            for v in motion.get("votes") or []
            if v.get("option") in POSITIONS
        ]
        groups: dict[str, dict[str, Any]] = {}
        for member in members:
            if member["group"]:
                count = groups.setdefault(
                    member["group"],
                    {"group": member["group"], "for": 0, "against": 0},
                )
                count[member["position"]] += 1
        supplier = entity["entityId"].split(":")[1]
        meeting = entity.get("meetingId")
        return {
            "motion_id": entity["entityId"],
            "title": entity.get("title") or motion.get("name") or entity["entityId"],
            "kind": _kind(motion.get("motion_type")),
            "date": _day(entity),
            "body": entity["organization"],
            "outcome": OUTCOMES.get(motion.get("result"), "other"),
            "submitters": motion.get("parties") or [],
            # a motion's date is that of the meeting where it was last discussed
            "meeting": {"meeting_id": meeting, "date": _day(entity)}
            if meeting
            else None,
            "document_id": entity.get("pdfEntityId") or motion.get("attachment_id"),
            "file_url": _link(entity.get("pdfUrl") or entity.get("downloadUrl")),
            "text": pages[0] if pages else None,
            # as council_coverage: Notubiz publishes no member votes, iBabs only with
            # its voting module, so no votes on an iBabs motion is not known to be none
            "votes": True if members else (False if supplier == "notubiz" else None),
            "vote_summary": motion.get("vote_summary") or None,
            "method": "by_member",
            "members": members,
            "groups": list(groups.values()),
            "source": 0,
            "sources": [self._source(entity, response.retrieved_at)],
        }

    async def search_council_speeches(self, args: dict[str, Any]) -> dict[str, Any]:
        def row(hit, body):
            # a Recording hit comes back as its meeting
            if not hit["entityId"].startswith("meeting:") or not hit.get("summary"):
                return None
            return {
                "meeting_id": hit["entityId"],
                "title": hit.get("title") or hit["entityId"],
                "date": _day(hit),
                "body": hit.get("organization") or body.name,
                "fragment": hit["summary"],
                "transcript": TRANSCRIPT,
                # shortcut: a hit has no time, only the meeting's transcript segments have,
                # at one request per meeting; ask ORI for the time in the hit
                "start_seconds": None,
                "recording_url": view_url(hit["entityId"], body.key),
            }

        return await self._search(args, "Recording", row)

    def _index_ready(self, body: Body) -> datetime:
        """When the index last read this body's source in full; a source that failed or
        was never read has no such moment, and its counts would be wrong, not empty."""
        if self.index is None or not self.index.exists():
            raise GovbotError("the council votes index is missing")
        refreshed = self.index.meta(f"refreshed:{body.key}")
        if refreshed is None:
            raise SourceUnavailable(
                f"{body.name} is not in the council votes index yet."
            )
        return datetime.fromisoformat(refreshed)

    def _index_source(self, body: Body, refreshed_at: datetime) -> dict[str, Any]:
        """The index as source for one body, dated by its last refresh; older than
        STALE_DAYS, its title says how old the data is."""
        data_until = refreshed_at.astimezone(AMSTERDAM).date().isoformat()
        title = f"Open Besluitvorming: {body.name}, motions counted by Govbot"
        age = (datetime.now(UTC) - refreshed_at).days
        if age > STALE_DAYS:
            title += f", data of {data_until}, {age} days old"
        return make_source(
            title=title,
            publisher=self.publisher,
            url=body.url,
            # its own id, so the collection source of an empty search does not replace it
            identifier=f"{body.key}:council-votes",
            date=data_until,
            retrieved_at=refreshed_at,
            licence=self.licence,
        )

    async def count_council_votes(self, args: dict[str, Any]) -> dict[str, Any]:
        body = await self.body(args["body"])
        if body.supplier == "notubiz":
            raise NotFound(
                f"{body.name} publishes no member votes (its system is Notubiz), so there "
                "are no votes to count; get_council_motion gives each motion's outcome."
            )
        refreshed_at = self._index_ready(body)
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
        match = None
        if args.get("query"):
            match = match_expression(args["query"], "AND")
            if match is None:
                raise InvalidInput("The query has no words to search for.")
        # shortcut: counts one source key, so Amsterdam leaves out Weesp's own source;
        # join the sources merged into a key when a body has them
        found = await asyncio.to_thread(
            council_index.tally,
            self.index,
            body.key,
            view,
            date_from,
            date_to,
            match,
            args.get("party"),
            MOTIONS_LISTED,
        )
        data_until = refreshed_at.astimezone(AMSTERDAM).date().isoformat()
        selection = {
            "body": body.name,
            "view": view,
            "date_from": date_from.isoformat(),
            "date_to": date_to.isoformat(),
        } | {k: args[k] for k in ("query", "party") if args.get(k)}
        source = self._index_source(body, refreshed_at)
        return {
            "view": view,
            "selection": selection,
            "counted": found["counted"],
            "data_until": data_until,
            "parties": found["parties"],
            "agreement": found["agreement"],
            "periods": found["periods"],
            "motions": found["motions"],
            "source": 0,
            "sources": [source],
        }

    async def _export(self, path: str, params: dict[str, str]):
        """One export page, not cached: its records and the response, whose headers carry
        the cursors. A page too slow to answer is asked again with fewer records."""
        limit = EXPORT_PAGE
        while True:
            await asyncio.sleep(EXPORT_PAUSE)
            try:
                response = await self.http.get(
                    f"{ORI}{path}", params | {"limit": str(limit)}, cache=False
                )
            except SourceUnavailable:
                if limit <= 50:
                    raise
                limit //= 4
                continue
            if response.status != 200:
                raise SourceError(
                    f"HTTP {response.status}", url=response.url, status=response.status
                )
            try:
                records = [
                    json.loads(line)
                    for line in response.content.splitlines()
                    if line.strip()
                ]
            except ValueError as e:
                raise SourceError(f"unreadable NDJSON: {e}", url=response.url) from e
            return records, response

    async def _snapshot(self, key: str) -> int:
        """Read one source's motions from the export snapshot; the motions come after the
        documents and meetings and before the recordings, as ids sort by type. The changes
        cursor of the first page is kept once the source is done, so an interrupted build
        continues with the next page."""
        done = 0
        cursor = self.index.meta(f"snapshot:{key}") or "motion"
        while True:
            records, response = await self._export(
                "/api/export/snapshot", {"source": key, "cursor": cursor}
            )
            start = self.index.meta(f"start:{key}") or response.headers.get(
                "x-changes-cursor"
            )
            motions = [r for r in records if r.get("entity_type") == "Motion"]
            more = (
                response.headers.get("x-has-more") == "true"
                and len(motions) == len(records)
                and bool(response.headers.get("x-next-cursor"))
            )
            cursor = response.headers.get("x-next-cursor")
            done += len(motions)
            if more:
                self.index.put(
                    motions, **{f"snapshot:{key}": cursor, f"start:{key}": start}
                )
                continue
            if not start:
                raise SourceError(f"no X-Changes-Cursor for {key}", url=response.url)
            self.index.put(
                motions,
                **{
                    f"changes:{key}": start,
                    f"snapshot:{key}": None,
                    f"start:{key}": None,
                },
            )
            return done

    async def _changes(self, key: str, cursor: str) -> int:
        """Apply one source's changes since cursor, page by page until X-Has-More is false;
        the records of documents and other types are skipped."""
        done = 0
        while True:
            records, response = await self._export(
                "/api/export/changes", {"source": key, "cursor": cursor}
            )
            motions = [r for r in records if r.get("entity_type") == "Motion"]
            cursor = response.headers.get("x-next-cursor") or cursor
            self.index.put(motions, **{f"changes:{key}": cursor})
            done += len(motions)
            if response.headers.get("x-has-more") != "true":
                return done

    async def refresh_index(self, sources: list[str] | None = None) -> dict[str, Any]:
        """Bring the council votes index up to date: a source read before gets its changes,
        a source not read yet (the build, or a body imported since) its snapshot. sources
        limits the run to those keys, for the tests."""
        if self.index is None:
            raise GovbotError("this country pack has no council votes index")
        self.index.create()
        started = datetime.now().astimezone()
        bodies = await self.bodies()
        keys = sources or sorted(k for k, b in bodies.bodies.items() if b.covered)
        snapshots = changes = 0
        failed = []
        for key in keys:
            # one source that fails keeps its cursor for the next run and stops no other
            try:
                cursor = self.index.meta(f"changes:{key}")
                if cursor:
                    changes += await self._changes(key, cursor)
                else:
                    snapshots += await self._snapshot(key)
            except (GovbotError, KeyError, TypeError, ValueError) as e:
                failed.append(key)
                log("warning", "council_source_failed", source=key, error=repr(e))
                continue
            self.index.set_meta(**{f"refreshed:{key}": started.isoformat()})
            log("info", "council_index_progress", source=key)
        if len(failed) > FAILED_SHARE * len(keys):
            raise GovbotError(
                f"{len(failed)} of {len(keys)} sources failed, such as {failed[0]}"
            )
        motions, votes = self.index.count()
        return {
            "sources": len(keys),
            "snapshot_motions": snapshots,
            "changed_motions": changes,
            "failed": failed,
            "motions": motions,
            "votes": votes,
        }

    async def council_coverage(self, args: dict[str, Any]) -> dict[str, Any]:
        bodies = await self.bodies()
        body = bodies.resolve(args["body"])
        source = make_source(
            title=f"Open Besluitvorming: {body.name}",
            publisher=self.publisher,
            url=body.url,
            identifier=body.key,
            date=bodies.date,
            retrieved_at=bodies.retrieved_at,
            licence=self.licence,
        )
        return {
            "body": body.name,
            "kind": body.kind,
            "code": body.code,
            "covered": body.covered,
            "reason": body.reason,
            "first_year": body.first_year,
            "newest_meeting": body.newest_meeting,
            "votes": bodies.votes(body),
            "recordings": None,  # not in /api/status or /api/dcat
            "merged_into": body.merged_into,
            "merged_year": body.merged_year,
            # the website's page on what Govbot holds per council, for the visitor to check
            "page": None
            if body.covered
            else f"{SITE}/{args.get('language', 'nl')}/councils#{quote(body.key)}",
            "source": 0,
            "sources": [source],
        }
