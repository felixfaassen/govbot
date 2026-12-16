"""Official announcements (officiële bekendmakingen) of municipalities, provinces and water boards:
permits, traffic decisions, bylaws. See "Announcements" in docs/sources-nl.md."""

import re
from typing import Any

from countries.nl.parliament import terms_of
from countries.nl.parliament_xml import paper_text, text_pages, xml_root
from countries.nl.senate import LICENCE, READER, SRU, records
from govbot.core.errors import InvalidInput, NotFound, SourceError
from govbot.core.http import Response, SourceClient
from govbot.core.sources import Sources, make_source

PUBLISHER = "Officiële bekendmakingen"
GAZETTES = {
    "municipality": "Gemeenteblad",
    "province": "Provinciaal blad",
    "water_board": "Waterschapsblad",
}
KINDS = {gazette: kind for kind, gazette in GAZETTES.items()}
ID = re.compile(r"(gmb|prb|wsb)-\d{4}-\d+(-n\d+)?")
AREA = "c.product-area==officielepublicaties"


def _any(*values: str, index: str = "") -> str:
    return "(" + " OR ".join(f'{index}"{value}"' for value in values) + ")"


# Left out of every query: notices that deregister a private person, with their name and date of
# birth. Over a third carry another type and many a title with only a name, so the words of the
# text decide; bylaws, policy rules and plans stay, and so do permits that merely mention the
# register.
# shortcut: a notice in other words or filed as a bylaw, policy rule or plan still comes through,
# and so do other notices that name a person, such as an appointment; add to this when one turns up
REGISTER = _any(
    "basisregistratie", "basisregistatie", "basisadministratie", "brp", "gba"
)
RULES = _any(
    "beleidsregel",
    "Beleidsregels",
    "Verordeningen",
    "algemeen verbindend voorschrift (verordening)",
    "delegatie- of mandaatbesluit",
    "ruimtelijk plan of omgevingsdocument",
    index="dt.type==",
)
PERMITS = 'dt.type=="omgevingsvergunning"'
DEREGISTERED = _any(
    "onbekende bestemming",
    "onbekend waarheen",
    "ambtshalve uitschrijving",
    "ambtshalve uitschrijvingen",
    "voornemen tot uitschrijving",
    "besluit tot uitschrijving",
)
STRUCK = _any("uitschrijving", "uitschrijvingen", "uitgeschreven", "uitschrijven")
MOVED = _any("ambtshalve", "vertrokken", "vertrek")
# the register of addresses, in decisions on house numbers and lists of mandates
ADDRESSES = '"basisregistratie adressen en gebouwen"'
# a title that says it decides alone: some carry a bylaw's type, others miss the words above
TITLED = _any(
    "onbekende bestemming",
    "onbekend waarheen",
    "naar onbekend adres",  # a permit can be for an "onbekend adres"
    "naar een onbekend adres",
    "ambtshalve uitschrijving",
    index="dt.title=",
)
PRIVATE = (
    f'(dt.type=="uitschrijving basisregistratie personen" OR {TITLED} OR '
    f"(({DEREGISTERED} OR ({STRUCK} AND {REGISTER}) "
    f"OR (({MOVED} AND {REGISTER}) NOT ({PERMITS} OR {ADDRESSES}))) NOT {RULES}))"
)


def _located(names: list[str]) -> str:
    """What provinces and water boards announce within a municipality: the record's location,
    which under half of them carry, or the name in the title. The bare name makes the match
    case-sensitive, so Houten is no "houten brug"; the text alone would match the address of
    a water board's office. Utrecht and Groningen are provinces too: what their boards decide
    for the whole province stays out.
    shortcut: a title that names only the village, without a location, is missed; a list of the
    villages per municipality would find it"""
    found = (
        f'w.ligtInGemeente=="{n}" OR '
        f'((dt.title="{n}" AND "{n}") '
        f'NOT (dt.title="provincie {n}" OR dt.title="staten van {n}"))'
        for n in names
    )
    others = _any(
        GAZETTES["province"], GAZETTES["water_board"], index="w.publicatienaam=="
    )
    return f"({others} AND ({' OR '.join(found)}))"


class Announcements:
    def __init__(self, http: SourceClient):
        self.http = http

    async def _sru(self, query: str, **params: str):
        response = await self.http.get(SRU, {"query": query, **params})
        if response.status != 200:
            raise SourceError(
                f"HTTP {response.status}", url=response.url, status=response.status
            )
        return xml_root(response.content, response.url), response

    async def publishers(self, kind: str) -> list[str]:
        """Every name in a gazette. A search matches a name exactly, capitals, accents and
        hyphens included, and Open Besluitvorming writes many names differently."""
        root, _ = await self._sru(
            f'{AREA} AND w.publicatienaam=="{GAZETTES[kind]}"',
            maximumRecords="1",
            facetLimit="1000:dt.creator",
        )
        names = [el.text for el in root.iterfind(".//{*}actualTerm") if el.text]
        if not names:
            raise SourceError("no publisher names in the answer", url=SRU)
        return names

    @staticmethod
    def _source(meta: dict[str, Any], response: Response) -> dict[str, Any]:
        return make_source(
            title=meta.get("title") or meta["identifier"],
            publisher=PUBLISHER,
            url=f"{READER}/{meta['identifier']}.html",
            identifier=meta["identifier"],
            date=meta["date"],
            retrieved_at=response.retrieved_at,
            licence=LICENCE,
        )

    async def search(
        self, kind: str, names: list[str], args: dict[str, Any], place: list[str] = ()
    ) -> dict[str, Any]:
        """The announcements of a body under its names in the gazette, and with the names of a
        place those of the province and the water boards there."""
        limit, offset = args.get("limit", 10), args.get("offset", 0)
        own = _any(*names, index="dt.creator==")
        where = f'(w.publicatienaam=="{GAZETTES[kind]}" AND {own})'
        cql = [AREA, f"({where} OR {_located(place)})" if place else where]
        if args.get("type"):
            cql.append(f'dt.type=="{args["type"]}"')
        if args.get("date_from"):
            cql.append(f"dt.date>={args['date_from']}")
        if args.get("date_to"):
            cql.append(f"dt.date<={args['date_to']}")
        # quoted, so the words "and", "or" and "not" are no operators
        cql += [f'"{term}"' for term in terms_of({"query": args.get("query")})]
        root, response = await self._sru(
            " AND ".join(cql) + f" NOT {PRIVATE} sortBy dt.date/sort.descending",
            maximumRecords=str(limit),
            startRecord=str(offset + 1),
        )
        total = int(root.findtext(".//{*}numberOfRecords") or 0)
        sources = Sources()
        results = [
            {
                "document_id": m["identifier"],
                "title": m.get("title") or m["identifier"],
                "type": m.get("type"),
                "date": m["date"],
                "body": m["creator"],
                "kind": KINDS[m["publicatienaam"]],
                "source": sources.add(self._source(m, response)),
            }
            for m in records(root)
        ]
        if not results:  # the searched collection is the source
            sources.add(
                make_source(
                    title=f"{GAZETTES[kind]}: {names[0]}",
                    publisher=PUBLISHER,
                    url=READER,
                    identifier=f"{GAZETTES[kind]}:{names[0]}",
                    date=response.retrieved_at.date(),
                    retrieved_at=response.retrieved_at,
                    licence=LICENCE,
                )
            )
        return {
            "results": results,
            "total": total,
            "next_offset": offset + limit if total > offset + limit else None,
            "sources": sources,
        }

    async def document(self, key: str, page: int) -> dict[str, Any]:
        """One announcement, in the form of get_council_document."""
        root, response = await self._sru(
            f'{AREA} AND dt.identifier=="{key}" NOT {PRIVATE}',
            maximumRecords="1",
        )
        meta = next((m for m in records(root) if m["identifier"] == key), None)
        if meta is None:
            raise NotFound(f"There is no announcement {key}.")
        pages = []
        url = meta.get("url") or ""
        if url.endswith(".xml"):  # else published as a PDF only
            text = await self.http.get(url)
            if text.status != 200:
                raise SourceError(f"HTTP {text.status}", url=url, status=text.status)
            pages = text_pages(paper_text(xml_root(text.content, url)))
        if page > max(1, len(pages)):
            raise InvalidInput(
                f"Page {page} is beyond the {len(pages)} pages of this announcement."
            )
        return {
            "document_id": key,
            "title": meta.get("title") or key,
            "date": meta["date"],
            "body": meta["creator"],
            "meeting": None,
            "file_url": f"{READER}/{key}.pdf",
            "page": page,
            "pages": len(pages),
            "text": pages[page - 1] if pages else None,
            "source": 0,
            "sources": [self._source(meta, response)],
        }
