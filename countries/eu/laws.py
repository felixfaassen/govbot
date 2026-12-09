"""LawsAdapter for the European Union: CELLAR (the Publications Office's SPARQL endpoint and
XHTML texts), EUR-Lex reader links, and the national transposition measures.

Endpoints as verified in docs/sources-eu.md.
"""

import asyncio
import importlib
import json
import os
import re
import sqlite3
import xml.etree.ElementTree as ET
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar

from countries.nl.laws_index import match_expression
from govbot.core import config as country_config
from govbot.core.adapters import IndexReport
from govbot.core.config import CountryConfig
from govbot.core.errors import InvalidInput, NotFound, SourceError, SourceUnavailable
from govbot.core.http import SourceClient
from govbot.core.log import log
from govbot.core.sources import Sources, make_source

SPARQL = "https://publications.europa.eu/webapi/rdf/sparql"
READER = "https://eur-lex.europa.eu/legal-content"
COLLECTION = "https://eur-lex.europa.eu/homepage.html"
AUTHORITY = "http://publications.europa.eu/resource/authority"
LANGUAGES = {"nl": "NLD", "en": "ENG"}
# sector digit, year, type letters, number, optional suffix: 32016R0679, 31953D0210(06)
CELEX = re.compile(r"^[0-9][0-9]{4}[A-Z]{1,2}[0-9]{1,4}(\([0-9]+\))?$")
TYPES = {"R": "regulation", "L": "directive", "D": "decision"}
# the HTML item of a manifestation; its name (DOC_1, DOC_2) differs per manifestation
DOC = (
    ". ?doc cdm:item_belongs_to_manifestation ?item ; "
    '<http://publications.europa.eu/ontology/tdm#stream_name> ?name . FILTER(REGEX(?name, "html$"))'
)
OJ_LICENCE = "© European Union, Decision 2011/833/EU"
CONSOLIDATED_LICENCE = "CC BY 4.0"
METADATA_LICENCE = "CC0 1.0"
# SPARQL rows per request: a page answers in about 3 s, under the 10 s timeout
TITLES_PAGE = 2000
MEASURES_PAGE = 2000
UNRESOLVED_SHARE = 0.02  # failed lookups above this share keep the old index
MAX_CONTENTS = 2000
XHTML = "{http://www.w3.org/1999/xhtml}"
BLOCKS = {f"{XHTML}{tag}" for tag in ("p", "tr", "li")}
LABEL = re.compile(r"^(\(?\w{1,4}[.)]|[-–•])$")
DIVISIONS = {
    "prt": "part",
    "tit": "part",
    "cpt": "chapter",
    "sct": "section",
    "art": "article",
    "anx": "annex",
}
SCHEMA = """
PRAGMA journal_mode = WAL;
CREATE VIRTUAL TABLE titles USING fts5(
  law_id UNINDEXED, title, type UNINDEXED, date UNINDEXED,
  tokenize = 'unicode61 remove_diacritics 2'
);
CREATE TABLE measures (
  country           TEXT NOT NULL,
  measure_id        TEXT NOT NULL,
  act               TEXT NOT NULL,
  act_title         TEXT NOT NULL,
  title             TEXT NOT NULL,
  date              TEXT,
  publication       TEXT,
  publication_title TEXT,
  publication_url   TEXT,
  publisher         TEXT,
  law_id            TEXT,
  law_title         TEXT
);
CREATE INDEX measures_act ON measures(country, act);
CREATE INDEX measures_law ON measures(country, law_id);
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""
SEARCH = """
SELECT law_id, title, type, date,
       rank * CASE WHEN type IN ('regulation', 'directive') THEN 2.0 ELSE 1.0 END AS score
FROM titles WHERE titles MATCH :query AND (:type IS NULL OR type = :type)
"""


def law_type(celex: str) -> str:
    if celex.startswith("1"):
        return "treaty"
    letters = re.match(r"^[0-9]{5}([A-Z]+)", celex)
    return TYPES.get(letters[1] if letters else "", "other")


def numbered(query: str) -> list[str]:
    """CELEX ids an act number in the query can stand for: "2016/679" or "(EU) 2019/1937"
    (year first) and "nr. 45/2001" or "95/46/EG" (either order)."""
    found = []
    for a, b in re.findall(r"\b(\d{1,4})/(\d{1,4})\b", query):
        for year, number in ((a, b), (b, a)):
            if len(year) == 2:
                year = ("19" if int(year) >= 50 else "20") + year
            if len(year) == 4 and 1950 <= int(year) <= 2100:
                found += [f"3{year}{t}{int(number):04d}" for t in TYPES]
    return found


def named(laws: list[dict], title: str) -> list[dict]:
    """The laws a measure's title names ("Wetboek van Strafrecht, artikel 262"), when it names
    any; otherwise every law its publication made or amended."""

    def words(text: str) -> str:
        return " " + " ".join(re.findall(r"\w+", text.casefold())) + " "

    hits = [law for law in laws if words(law["title"]) in words(title)]
    return hits or laws


def _text(element: ET.Element) -> str:
    return " ".join("".join(element.itertext()).split())


def _division(element: ET.Element) -> tuple[str, str] | None:
    """(kind, label) for an element that opens a part, chapter, section, article or annex."""
    if element.get("class") in ("eli-main-title", "eli-title"):
        return None
    last = (element.get("id") or "").rsplit(".", 1)[-1]
    prefix, _, label = last.partition("_")
    if prefix not in DIVISIONS or not label:
        return None
    return DIVISIONS[prefix], label


def _heading(element: ET.Element) -> tuple[str, str | None]:
    """The name line ("HOOFDSTUK III", "Artikel 17") and the heading of a division."""
    lines = [
        _text(c)
        for c in element
        if c.tag == f"{XHTML}p" or (c.get("class") or "").startswith("eli-title")
    ]
    lines = [line for line in lines if line]
    name = lines[0] if lines else ""
    heading = next(
        (
            _text(c)
            for c in element
            if (c.get("id") or "").endswith(".tit_1") or c.get("class") == "eli-title"
        ),
        None,
    )
    if heading is None and len(lines) > 1:
        heading = lines[1]
    return name, heading or None


def _name(line: str) -> str:
    """ "HOOFDSTUK III" as "Hoofdstuk III"."""
    first, _, rest = line.partition(" ")
    return f"{first.capitalize()} {rest}".strip()


def _lines(element: ET.Element, skip: set[ET.Element]) -> list[str]:
    """The text of an article, one line per paragraph or table row; a number or point
    ("1.", "(a)") the markup sets apart stays on the line of the text it numbers."""
    out: list[str] = []
    pending: list[str] = []

    def flush(force: bool) -> None:
        line = " ".join(" ".join(pending).split())
        if line and (force or not LABEL.match(line)):
            out.append(line)
            pending.clear()

    def walk(e: ET.Element) -> None:
        if e in skip:
            return
        block = e.tag in BLOCKS
        if block:
            flush(force=False)
        pending.append(e.text or "")
        for c in e:
            walk(c)
            pending.append(c.tail or "")
        if (
            block
        ):  # a paragraph that holds only a label waits for its text in the next cell
            flush(force=e.tag != f"{XHTML}p")

    walk(element)
    flush(force=True)
    return out


def parse(content: bytes) -> tuple[list[dict], dict[str, dict]]:
    """The contents and the articles of an act's XHTML, split on its ELI subdivision ids."""
    root = ET.fromstring(content)
    contents: list[dict] = []
    articles: dict[str, dict] = {}

    def walk(element: ET.Element, path: list[str], depth: int) -> None:
        for child in element:
            division = _division(child)
            if division is None:
                walk(child, path, depth)
                continue
            kind, label = division
            name, heading = _heading(child)
            if kind == "article":
                skip = {
                    c
                    for c in child
                    if c.get("class") == "eli-title"
                    or (c.tag == f"{XHTML}p" and _text(c) == name)
                }
                articles[label] = {
                    "heading": heading,
                    "path": list(path),
                    "text": "\n".join(_lines(child, skip)),
                    "anchor": child.get("id"),
                }
                contents.append(
                    {"kind": kind, "label": label, "heading": heading, "depth": depth}
                )
                continue
            contents.append(
                {
                    "kind": kind,
                    "label": _name(name) if name else label,
                    "heading": heading,
                    "depth": depth,
                }
            )
            walk(child, path + [_name(name) if name else label], depth + 1)

    walk(root, [], 0)
    return contents, articles


class Titles:
    """The titles index: every act in force with its Dutch title, and the national measures
    that transpose acts in the member states."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def exists(self) -> bool:
        return self.path.is_file()

    def connect(self, path: Path | None = None) -> sqlite3.Connection:
        db = sqlite3.connect(path or self.path)
        db.row_factory = sqlite3.Row
        return db

    def meta(self, key: str) -> str | None:
        with closing(self.connect()) as db:
            row = db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def law_ids(self) -> set[str]:
        if not self.exists():
            return set()
        with closing(self.connect()) as db:
            return {r[0] for r in db.execute("SELECT law_id FROM titles")}

    def write(
        self, titles: list[tuple], measures: list[tuple], refreshed_at: datetime
    ) -> None:
        """Replace the whole index at once: readers see the old file until the new one is
        complete."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        new = self.path.with_suffix(".new")
        new.unlink(missing_ok=True)
        with closing(self.connect(new)) as db, db:
            db.executescript(SCHEMA)
            db.executemany("INSERT INTO titles VALUES (?, ?, ?, ?)", titles)
            db.executemany(
                "INSERT INTO measures VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                measures,
            )
            db.execute(
                "INSERT INTO meta VALUES ('refreshed_at', ?)",
                (refreshed_at.isoformat(),),
            )
        os.replace(new, self.path)

    def search(
        self, match: str, ids: list[str], law_type: str | None, limit: int, offset: int
    ) -> tuple[list[sqlite3.Row], int]:
        params = {"query": match, "type": law_type}
        with closing(self.connect()) as db:
            named = (
                db.execute(
                    "SELECT law_id, title, type, date FROM titles WHERE law_id IN "
                    f"({','.join('?' * len(ids))}) AND (? IS NULL OR type = ?)",
                    [*ids, law_type, law_type],
                ).fetchall()
                if ids
                else []
            )
            total = db.execute(f"SELECT count(*) FROM ({SEARCH})", params).fetchone()[0]
            skip = {r["law_id"] for r in named}
            rows = db.execute(
                f"{SEARCH} ORDER BY score LIMIT :limit OFFSET :offset",
                params | {"limit": limit + len(skip), "offset": offset},
            ).fetchall()
        # shortcut: the acts the query names by number lead the first page only
        ranked = (named if offset == 0 else []) + [
            r for r in rows if r["law_id"] not in skip
        ]
        return ranked[:limit], total + (len(named) if offset == 0 else 0)

    def measures(
        self, country: str, act: str | None, law_id: str | None, limit: int, offset: int
    ) -> tuple[list[sqlite3.Row], int, bool]:
        """Matching rows, their total, and whether the index knows the country at all."""
        where = "country = :country AND (:act IS NULL OR act = :act) AND " + (
            "(:law IS NULL OR law_id = :law)"
        )
        params = {"country": country, "act": act, "law": law_id}
        with closing(self.connect()) as db:
            known = db.execute(
                "SELECT 1 FROM measures WHERE country = ? LIMIT 1", (country,)
            ).fetchone()
            total = db.execute(
                f"SELECT count(*) FROM measures WHERE {where}", params
            ).fetchone()[0]
            rows = db.execute(
                f"SELECT * FROM measures WHERE {where} "
                "ORDER BY date DESC, measure_id, law_id LIMIT :limit OFFSET :offset",
                params | {"limit": limit, "offset": offset},
            ).fetchall()
        return rows, total, known is not None

    def counts(self) -> tuple[int, int]:
        with closing(self.connect()) as db:
            return (
                db.execute("SELECT count(*) FROM titles").fetchone()[0],
                db.execute("SELECT count(*) FROM measures").fetchone()[0],
            )


class Adapter:
    # The index holds Dutch titles only; the shared description would ask for the source language.
    descriptions: ClassVar[dict[str, str]] = {
        "search_laws": (
            "Search the EU acts in force (regulations, directives, decisions) by words in their "
            "Dutch title, or by number such as 2016/679. The index holds Dutch titles only: "
            "search in Dutch, also for a question in English. A hit is the act itself, with "
            "article null; get_law and get_article give its text in Dutch or English."
        ),
        "search_transpositions": (
            "The national measures that implement an EU directive in a member state, or the EU "
            "acts a member state's law implements: give the act (a CELEX id such as "
            "32019L1937), or the law_id as that country's laws server gives it (such as "
            "BWBR0037852). law_id is the national law in force that the measure made or "
            "amended; it is null when the measure leads to no law in force today (repealed "
            "since, or not traceable), and publication_source then still links the "
            "publication. A measure that amended a law implements the act through that "
            "amendment."
        ),
    }

    def __init__(self, config: CountryConfig, http: SourceClient):
        self.config = config
        self.http = http
        laws = config.section("laws")
        self.publisher = laws["publisher"]
        self.store = Titles(Path(laws["index"]["path"]))

    # helpers

    def _today(self) -> str:
        return self.config.today().isoformat()

    def _language(self, args: dict[str, Any]) -> str:
        return args.get("language") or self.config.data["languages"][0]

    def _check_id(self, law_id: str) -> None:
        if not CELEX.match(law_id):
            raise NotFound(f"There is no EU act with id {law_id}.")

    def _refreshed_at(self) -> datetime:
        value = self.store.meta("refreshed_at") if self.store.exists() else None
        return datetime.fromisoformat(value) if value else datetime.now(UTC)

    def _reader_url(self, celex: str, language: str, page: str = "TXT") -> str:
        return f"{READER}/{language.upper()}/{page}/?uri=CELEX:{celex}"

    def _source(self, **fields: Any) -> dict[str, Any]:
        return make_source(publisher=self.publisher, **fields)

    async def _sparql(self, query: str, cache: bool = True) -> list[dict[str, str]]:
        params = {"query": query, "format": "application/sparql-results+json"}
        response = await self.http.get(SPARQL, params, cache=cache)
        if response.status != 200:
            raise SourceError(
                f"SPARQL answered {response.status}",
                url=SPARQL,
                status=response.status,
            )
        try:
            rows = json.loads(response.content)["results"]["bindings"]
        except (ValueError, KeyError) as e:
            raise SourceError(f"unreadable SPARQL result: {e}", url=SPARQL) from e
        return [{k: v["value"] for k, v in row.items()} for row in rows]

    async def _version(self, celex: str, on: str, language: str) -> dict[str, Any]:
        """The text in force on a date: the newest consolidated version on or before it, else
        the text as published in the Official Journal."""
        lang = f"<{AUTHORITY}/language/{LANGUAGES[language]}>"
        work = await self._sparql(
            f"""PREFIX cdm: <http://publications.europa.eu/ontology/cdm#>
SELECT ?date ?end ?title ?doc WHERE {{
  ?w cdm:resource_legal_id_celex "{celex}"^^<http://www.w3.org/2001/XMLSchema#string> ;
     cdm:work_date_document ?date .
  OPTIONAL {{ ?w cdm:resource_legal_date_end-of-validity ?end }}
  ?e cdm:expression_belongs_to_work ?w ; cdm:expression_uses_language {lang} ;
     cdm:expression_title ?title .
  OPTIONAL {{ ?item cdm:manifestation_manifests_expression ?e ; cdm:manifestation_type ?t .
             FILTER(STR(?t) = "xhtml") {DOC} }}
}} ORDER BY ?doc"""
        )
        if not work:
            raise NotFound(f"There is no EU act with id {celex} in this language.")
        first = work[0]
        end = (first.get("end") or "")[:10]
        if end.startswith("9999"):
            end = ""
        if on < first["date"][:10] or (end and on > end):
            raise NotFound(f"EU act {celex} is not in force on {on}.")
        consolidated = await self._sparql(
            f"""PREFIX cdm: <http://publications.europa.eu/ontology/cdm#>
SELECT DISTINCT ?celex ?date ?doc WHERE {{
  ?b cdm:resource_legal_id_celex "{celex}"^^<http://www.w3.org/2001/XMLSchema#string> .
  ?c cdm:act_consolidated_based_on_resource_legal ?b ; cdm:resource_legal_id_celex ?celex ;
     cdm:act_consolidated_date ?date .
  ?e cdm:expression_belongs_to_work ?c ; cdm:expression_uses_language {lang} .
  ?item cdm:manifestation_manifests_expression ?e ; cdm:manifestation_type ?t .
  FILTER(STR(?t) = "xhtml") {DOC}
}} ORDER BY ?date ?doc"""
        )
        # one row per HTML item; the first of a version is its text
        consolidated = list({c["celex"]: c for c in reversed(consolidated)}.values())[
            ::-1
        ]
        consolidated.sort(key=lambda c: c["date"])
        dates = sorted({c["date"][:10] for c in consolidated})
        earlier = [c for c in consolidated if c["date"][:10] <= on]
        if earlier:
            chosen = earlier[-1]
            start = chosen["date"][:10]
            text_celex, item, licence = (
                chosen["celex"],
                chosen["doc"],
                CONSOLIDATED_LICENCE,
            )
        else:
            start = first["date"][:10]
            item = next((r["doc"] for r in work if r.get("doc")), None)
            text_celex, licence = celex, OJ_LICENCE
        later = [d for d in dates if d > start]
        until = (
            (date.fromisoformat(later[0]) - timedelta(days=1)).isoformat()
            if later
            else end or None
        )
        return {
            "title": first["title"],
            "version_date": start,
            "valid_until": until,
            "text_celex": text_celex,
            "xhtml": item,
            "licence": licence,
        }

    async def _text(self, version: dict[str, Any], celex: str):
        if not version["xhtml"]:
            return [], {}, datetime.now(UTC)
        response = await self.http.get(version["xhtml"])
        if response.status != 200:
            raise SourceError(
                f"text answered {response.status}",
                url=version["xhtml"],
                status=response.status,
            )
        try:
            contents, articles = await asyncio.to_thread(parse, response.content)
        except ET.ParseError as e:
            raise SourceError(
                f"unreadable XHTML of {celex}: {e}", url=version["xhtml"]
            ) from e
        return contents, articles, response.retrieved_at

    # tools

    async def search_laws(self, args: dict[str, Any]) -> dict[str, Any]:
        match = match_expression(args["query"])
        if match is None:
            raise InvalidInput(
                "The query has only common words such as de or op; search with words the "
                "title uses."
            )
        if not self.store.exists():
            raise RuntimeError(f"the EU laws index {self.store.path} is missing")
        refreshed_at = self._refreshed_at()
        if datetime.now(UTC) - refreshed_at > timedelta(days=2):
            log("warning", "index_stale", refreshed_at=refreshed_at.isoformat())
        limit, offset = args.get("limit", 10), args.get("offset", 0)
        rows, total = self.store.search(
            match, numbered(args["query"]), args.get("type"), limit, offset
        )
        sources = Sources()
        results = [
            {
                "law_id": r["law_id"],
                "law_title": r["title"],
                "type": r["type"],
                "article": None,
                "heading": None,
                "snippet": r["title"][:300],
                "version_date": r["date"],
                "source": sources.add(
                    self._source(
                        title=r["title"],
                        url=self._reader_url(r["law_id"], "nl"),
                        identifier=r["law_id"],
                        date=r["date"],
                        retrieved_at=refreshed_at,
                        licence=METADATA_LICENCE,
                    )
                ),
            }
            for r in rows
        ]
        if not results:
            sources.add(
                self._source(
                    title="EUR-Lex: EU-wetgeving",
                    url=COLLECTION,
                    identifier="EUR-Lex",
                    date=refreshed_at.date(),
                    retrieved_at=refreshed_at,
                    licence=METADATA_LICENCE,
                )
            )
        return {
            "results": results,
            "total": total,
            "next_offset": offset + limit if offset + limit < total else None,
            "sources": sources,
        }

    async def get_law(self, args: dict[str, Any]) -> dict[str, Any]:
        celex, language = args["law_id"], self._language(args)
        self._check_id(celex)
        version = await self._version(
            celex, args.get("date") or self._today(), language
        )
        contents, _, retrieved_at = await self._text(version, celex)
        sources = Sources()
        source = sources.add(
            self._source(
                title=version["title"],
                url=self._reader_url(version["text_celex"], language),
                identifier=version["text_celex"],
                date=version["version_date"],
                retrieved_at=retrieved_at,
                licence=version["licence"],
            )
        )
        return {
            "law_id": celex,
            "title": version["title"],
            "short_title": None,
            "type": law_type(celex),
            "version_date": version["version_date"],
            "valid_until": version["valid_until"],
            "contents": contents[:MAX_CONTENTS],
            "source": source,
            "sources": sources,
        }

    async def get_article(self, args: dict[str, Any]) -> dict[str, Any]:
        celex, language = args["law_id"], self._language(args)
        label = re.sub(
            r"^(artikel|article|art\.?)\s*",
            "",
            args["article"].strip(),
            flags=re.IGNORECASE,
        )
        self._check_id(celex)
        version = await self._version(
            celex, args.get("date") or self._today(), language
        )
        _, articles, retrieved_at = await self._text(version, celex)
        article = articles.get(label)
        if article is None and not version["xhtml"]:
            raise NotFound(
                f"EU act {celex} has no structured text for the version of "
                f"{version['version_date']}; its source page has the text."
            )
        if article is None:
            raise NotFound(
                f"EU act {celex} has no article {label} on {version['version_date']}."
            )
        word = "artikel" if language == "nl" else "Article"
        sources = Sources()
        source = sources.add(
            self._source(
                title=f"{version['title']}, {word} {label}",
                url=self._reader_url(version["text_celex"], language)
                + f"#{article['anchor']}",
                identifier=version["text_celex"],
                date=version["version_date"],
                retrieved_at=retrieved_at,
                licence=version["licence"],
            )
        )
        return {
            "law_id": celex,
            "law_title": version["title"],
            "article": label,
            "heading": article["heading"],
            "path": article["path"],
            "text": article["text"],
            "version_date": version["version_date"],
            "source": source,
            "sources": sources,
        }

    async def search_transpositions(self, args: dict[str, Any]) -> dict[str, Any]:
        if not self.store.exists():
            raise RuntimeError(f"the EU laws index {self.store.path} is missing")
        country, act, law_id = args["country"], args.get("act"), args.get("law_id")
        limit, offset = args.get("limit", 10), args.get("offset", 0)
        rows, total, known = self.store.measures(country, act, law_id, limit, offset)
        if not known:
            raise InvalidInput(
                f"There are no transposition measures for country {country!r}; use a "
                f"member state pack code, such as nl."
            )
        refreshed_at = self._refreshed_at()
        sources = Sources()
        results = []
        for r in rows:
            day = r["date"] or refreshed_at.date().isoformat()
            publication = None
            if r["publication_url"]:
                publication = sources.add(
                    make_source(
                        title=r["publication_title"],
                        publisher=r["publisher"],
                        url=r["publication_url"],
                        identifier=r["publication"],
                        date=day,
                        retrieved_at=refreshed_at,
                        licence=METADATA_LICENCE,
                    )
                )
            results.append(
                {
                    "act": {"law_id": r["act"], "title": r["act_title"]},
                    "measure_id": r["measure_id"],
                    "title": r["title"],
                    "publication": r["publication"],
                    "date": r["date"],
                    "law_id": r["law_id"],
                    "law_title": r["law_title"],
                    "source": sources.add(
                        self._source(
                            title=r["title"],
                            url=self._reader_url(r["act"], "nl", "NIM"),
                            identifier=r["measure_id"],
                            date=day,
                            retrieved_at=refreshed_at,
                            licence=METADATA_LICENCE,
                        )
                    ),
                    "publication_source": publication,
                }
            )
        if not results:
            sources.add(
                self._source(
                    title=f"EUR-Lex: nationale omzetting {act}"
                    if act
                    else "EUR-Lex: nationale omzettingsmaatregelen",
                    url=self._reader_url(act, "nl", "NIM") if act else COLLECTION,
                    identifier=act or "EUR-Lex NIM",
                    date=refreshed_at.date(),
                    retrieved_at=refreshed_at,
                    licence=METADATA_LICENCE,
                )
            )
        return {
            "results": results,
            "total": total,
            "next_offset": offset + limit if offset + limit < total else None,
            "sources": sources,
        }

    # index

    async def _titles(self, only: list[str] | None) -> dict[str, tuple]:
        """Every act in force with a Dutch title, or only the given acts in force or not."""
        if only is not None:
            ids = [i for i in only if CELEX.match(i)]
            if len(ids) > 50:  # keeps the GET request under the server's URL limit
                found = {}
                for start in range(0, len(ids), 50):
                    found |= await self._titles(ids[start : start + 50])
                return found
            if not ids:
                return {}
            values = " ".join(
                f'"{i}"^^<http://www.w3.org/2001/XMLSchema#string>' for i in ids
            )
            scope = f"VALUES ?celex {{ {values} }}"
        else:
            scope = (
                '?w cdm:resource_legal_in-force "true"^^<http://www.w3.org/2001/XMLSchema#boolean> ;'
                ' cdm:resource_legal_id_sector "3"^^<http://www.w3.org/2001/XMLSchema#string> .'
            )
        # Virtuoso refuses an OFFSET past 10,000 rows: each page starts at the last key seen
        found: dict[str, tuple] = {}
        after = ""
        while True:
            rows = await self._sparql(
                f"""PREFIX cdm: <http://publications.europa.eu/ontology/cdm#>
SELECT ?celex ?date ?title WHERE {{
  {scope}
  ?w cdm:resource_legal_id_celex ?celex ; cdm:work_date_document ?date .
  ?e cdm:expression_belongs_to_work ?w ;
     cdm:expression_uses_language <{AUTHORITY}/language/NLD> ; cdm:expression_title ?title .
  FILTER(STR(?celex) >= "{after}")
}} ORDER BY ?celex LIMIT {TITLES_PAGE}""",
                cache=False,
            )
            for r in rows:
                if r["celex"] not in found:
                    found[r["celex"]] = (
                        r["celex"],
                        r["title"],
                        law_type(r["celex"]),
                        r["date"][:10],
                    )
            if len(rows) < TITLES_PAGE:
                return found
            after = rows[-1]["celex"]

    async def _measures(self, authority: str, only: list[str] | None) -> list[dict]:
        acts = ""
        if only is not None:
            ids = [i for i in only if CELEX.match(i)]
            if not ids:
                return []
            acts = "FILTER(STR(?act) IN (" + ", ".join(f'"{i}"' for i in ids) + "))"
        rows: list[dict] = []
        after = ""
        while True:
            page = await self._sparql(
                f"""PREFIX cdm: <http://publications.europa.eu/ontology/cdm#>
SELECT ?measure ?act ?title ?journal ?number ?jdate ?wdate ?kind WHERE {{
  ?m cdm:measure_national_implementing_implemented_by_country <{AUTHORITY}/country/{authority}> ;
     cdm:work_title ?title ; cdm:work_date_document ?wdate ; cdm:resource_legal_id_celex ?measure .
  FILTER(STRSTARTS(?measure, "7"))
  {{ ?m cdm:measure_national_implementing_implements_resource_legal ?d }}
  UNION {{ ?m cdm:measure_national_implementing_implements_directive ?d }}
  ?d cdm:resource_legal_id_celex ?act . FILTER(STRSTARTS(?act, "3"))
  {acts}
  OPTIONAL {{ ?m cdm:measure_national_implementing_name_official_journal ?journal }}
  OPTIONAL {{ ?m cdm:measure_national_implementing_number_official_journal ?number }}
  OPTIONAL {{ ?m cdm:measure_national_implementing_date_official_journal ?jdate }}
  OPTIONAL {{ ?m cdm:measure_national_implementing_type_act ?kind }}
  FILTER(STR(?measure) >= "{after}")
}} ORDER BY ?measure ?act LIMIT {MEASURES_PAGE}""",
                cache=False,
            )
            rows += page
            if len(page) < MEASURES_PAGE:
                break
            after = page[-1]["measure"]
        unique = {(r["measure"], r["act"]): r for r in rows}
        return list(unique.values())

    async def _member_measures(
        self, titles: dict[str, tuple], only: list[str] | None
    ) -> list[tuple]:
        """The measures of every pack that is a member of this one, each with the national
        laws its publication made or amended, as that pack's eu module resolves them."""
        out: list[tuple] = []
        root = country_config.countries_dir()
        for folder in sorted(root.iterdir()):
            if folder.name.startswith("_") or not (folder / "eu.py").is_file():
                continue
            member = country_config.load(folder.name)
            if self.config.code not in member.member_of:
                continue
            resolver = importlib.import_module(f"countries.{member.code}.eu")
            today = self._today()
            measures = await self._measures(resolver.AUTHORITY, only)
            missing = sorted({m["act"] for m in measures} - set(titles))
            if missing:  # acts no longer in force keep their title in the measures
                titles = titles | await self._titles(missing)
            for m in measures:
                m["publication"] = resolver.publication(
                    m.get("journal"),
                    m.get("number"),
                    m.get("jdate") or m.get("wdate"),
                    m["title"],
                    m.get("kind"),
                )
            publications = sorted({m["publication"] for m in measures} - {None})
            # a source outage would write every measure without its law: keep the old index
            allowed = (
                UNRESOLVED_SHARE * len(publications) if self.store.exists() else None
            )
            resolved: dict[str, list[dict]] = {}
            failed = 0
            for pub in publications:
                try:
                    resolved[pub] = await resolver.laws(self.http, pub, today)
                except (SourceUnavailable, SourceError) as e:
                    failed += 1
                    log(
                        "warning",
                        "transposition_unresolved",
                        publication=pub,
                        detail=str(e),
                    )
                    if allowed is not None and failed > allowed:
                        raise SourceUnavailable(
                            f"{failed} of {len(publications)} {member.code} publications "
                            "unresolved, over the limit; index kept"
                        ) from e
                    resolved[pub] = []
            if failed:
                log(
                    "warning",
                    "transpositions_unresolved",
                    country=member.code,
                    count=failed,
                )
            for m in measures:
                pub = m["publication"]
                act_title = titles.get(m["act"], (None, m["act"]))[1]
                day = m.get("jdate") or (
                    m["wdate"] if not m["wdate"].startswith("1001") else None
                )
                common = (
                    member.code,
                    m["measure"],
                    m["act"],
                    act_title,
                    m["title"],
                    day[:10] if day else None,
                    pub,
                    resolver.publication_title(pub) if pub else None,
                    resolver.publication_url(pub) if pub else None,
                    resolver.PUBLISHER if pub else None,
                )
                laws = named(resolved.get(pub) or [], m["title"]) or [
                    {"law_id": None, "title": None}
                ]
                out += [common + (law["law_id"], law["title"]) for law in laws]
        return out

    async def refresh_index(
        self, full: bool = False, only: list[str] | None = None
    ) -> IndexReport:
        """Rebuild the titles and the measures in one go: a few SPARQL pages and one lookup
        per national publication, so a refresh and a build are the same run."""
        refreshed_at = datetime.now(UTC)
        before = self.store.law_ids()
        titles = await self._titles(only)
        measures = await self._member_measures(titles, only)
        self.store.write(list(titles.values()), measures, refreshed_at)
        report = IndexReport(refreshed_at)
        report.laws_added = sorted(set(titles) - before)
        report.laws_removed = sorted(before - set(titles))
        return report
