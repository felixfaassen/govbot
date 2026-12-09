"""LawsAdapter for the Netherlands: BWB SRU, the BWB XML repository and wetten.overheid.nl.

Endpoints as verified in docs/sources-nl.md.
"""

import asyncio
import json
import re
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from countries.nl.laws_index import Index, match_expression
from countries.nl.laws_xml import law_type, parse
from govbot.core.adapters import IndexReport
from govbot.core.config import CountryConfig
from govbot.core.errors import InvalidInput, NotFound, SourceError
from govbot.core.http import SourceClient
from govbot.core.log import log
from govbot.core.sources import Sources, make_source

SRU = "https://zoekservice.overheid.nl/sru/Search"
REPOSITORY = "https://repository.officiele-overheidspublicaties.nl/bwb"
READER = "https://wetten.overheid.nl"
COLLECTION = "https://data.overheid.nl/dataset/basis-wetten-bestand"
LAW_ID = re.compile(r"^BWB[RV]\d{7}$")
PAGE = 1000  # SRU records per request
NO_END = "9999-12-31"
MAX_CONTENTS = 2000
SNIPPET = 300
NS = {
    "srw": "http://www.loc.gov/zing/srw/",
    "dcterms": "http://purl.org/dc/terms/",
    "bwb": "http://standaarden.overheid.nl/bwb/terms/",
}


def _until(end: str | None) -> str | None:
    return None if not end or end == NO_END else end


def _xml(content: bytes, url: str) -> ET.Element:
    try:
        return ET.fromstring(content)
    except ET.ParseError as e:
        raise SourceError(f"unreadable XML: {e}", url=url) from e


class Adapter:
    def __init__(self, config: CountryConfig, http: SourceClient):
        self.config = config
        self.http = http
        laws = config.section("laws")
        self.publisher = laws["publisher"]
        self.licence = laws["licence"]
        self.index = Index(Path(laws["index"]["path"]))

    # helpers

    def _today(self) -> str:
        return self.config.today().isoformat()

    def _source(
        self, *, title, url, identifier, version_date, retrieved_at
    ) -> dict[str, Any]:
        return make_source(
            title=title,
            publisher=self.publisher,
            url=url,
            identifier=identifier,
            date=version_date,
            retrieved_at=retrieved_at,
            licence=self.licence,
        )

    def _reader_url(self, law_id: str, version_date: str, anchor: str = "") -> str:
        return f"{READER}/{law_id}/{version_date}" + (f"#{anchor}" if anchor else "")

    def _check_id(self, law_id: str) -> None:
        if not LAW_ID.match(law_id):
            raise NotFound(f"There is no law with id {law_id}.")

    def _refreshed_at(self) -> datetime:
        value = self.index.meta("refreshed_at")
        return datetime.fromisoformat(value) if value else datetime.now(UTC)

    async def _version(self, law_id: str, on: str) -> dict[str, Any]:
        """The version of a law in force on a date, from the repository manifest."""
        url = f"{REPOSITORY}/{law_id}/manifest.xml"
        response = await self.http.get(url)
        if response.status == 404:
            raise NotFound(f"There is no law with id {law_id}.")
        if response.status != 200:
            raise SourceError(
                f"manifest answered {response.status}", url=url, status=response.status
            )
        found = None
        for expression in _xml(response.content, url).findall("expression"):
            start = expression.findtext("metadata/datum_inwerkingtreding") or ""
            end = expression.findtext("metadata/einddatum") or NO_END
            item = expression.find("manifestation[@label='xml']/item")
            if item is None or item.get("_deleted") == "true":
                continue
            if start <= on <= end:
                label = expression.get("label")
                found = {
                    "version_date": start,
                    "valid_until": _until(end),
                    "xml_url": f"{REPOSITORY}/{law_id}/{label}/xml/{item.get('label')}",
                }
        if found is None:
            raise NotFound(f"Law {law_id} has no version in force on {on}.")
        return found

    async def _law_xml(self, xml_url: str, *, cache: bool = True):
        response = await self.http.get(xml_url, cache=cache)
        if response.status != 200:
            raise SourceError(
                f"law XML answered {response.status}",
                url=xml_url,
                status=response.status,
            )
        try:
            return await asyncio.to_thread(
                parse, response.content
            ), response.retrieved_at
        except ET.ParseError as e:
            raise SourceError(f"unreadable law XML: {e}", url=xml_url) from e

    # tools

    async def search_laws(self, args: dict[str, Any]) -> dict[str, Any]:
        match = match_expression(args["query"])
        if match is None:
            raise InvalidInput(
                "The query has only common words such as de or op; search with words the law uses."
            )
        if not self.index.exists():
            raise RuntimeError(f"the laws index {self.index.path} is missing")
        refreshed_at = self._refreshed_at()
        if datetime.now(UTC) - refreshed_at > timedelta(days=2):
            log("warning", "index_stale", refreshed_at=refreshed_at.isoformat())
        limit, offset = args.get("limit", 10), args.get("offset", 0)
        rows, total = self.index.search(match, args.get("type"), limit, offset)
        if offset == 0:
            # shortcut: the named law's hits lead the first page only; a later page can
            # repeat one of them
            named = self.index.named(args["query"], match, args.get("type"))
            ids = {r["id"] for r in named}
            total += sum(r["id"] not in {x["id"] for x in rows} for r in named)
            rows = (named + [r for r in rows if r["id"] not in ids])[:limit]
        sources = Sources()
        results = []
        for row in rows:
            label = row["label"]
            title = (
                row["title"] if label is None else f"{row['title']}, artikel {label}"
            )
            source = sources.add(
                self._source(
                    title=title,
                    url=self._reader_url(
                        row["law_id"], row["version_date"], row["anchor"]
                    ),
                    identifier=row["juriconnect"],
                    version_date=row["version_date"],
                    retrieved_at=refreshed_at,
                )
            )
            results.append(
                {
                    "law_id": row["law_id"],
                    "law_title": row["title"],
                    "type": row["type"],
                    "article": label,
                    "heading": row["heading"],
                    "snippet": (row["snippet"] or row["title"])[:SNIPPET],
                    "version_date": row["version_date"],
                    "source": source,
                }
            )
        if not results:
            sources.add(
                self._source(
                    title="Basiswettenbestand",
                    url=COLLECTION,
                    identifier="BWB",
                    version_date=refreshed_at.date(),
                    retrieved_at=refreshed_at,
                )
            )
        return {
            "results": results,
            "total": total,
            "next_offset": offset + limit if offset + limit < total else None,
            "sources": sources,
        }

    async def _resolve(self, law_id: str, on: str) -> tuple[dict[str, Any], bool]:
        """Version metadata for a law on a date, and whether the index holds that version."""
        self._check_id(law_id)
        row = self.index.law(law_id) if on == self._today() else None
        if row is not None:
            return dict(row), True
        return await self._version(law_id, on), False

    async def get_law(self, args: dict[str, Any]) -> dict[str, Any]:
        law_id = args["law_id"]
        version, _ = await self._resolve(law_id, args.get("date") or self._today())
        law, retrieved_at = await self._law_xml(version["xml_url"])
        version_date = version["version_date"]
        title = version.get("title") or law.title
        sources = Sources()
        source = sources.add(
            self._source(
                title=title,
                url=self._reader_url(law_id, version_date),
                identifier=f"jci1.3:c:{law_id}&z={version_date}&g={version_date}",
                version_date=version_date,
                retrieved_at=retrieved_at,
            )
        )
        return {
            "law_id": law_id,
            "title": title,
            "short_title": None,
            "type": version.get("type") or law.type,
            "version_date": version_date,
            "valid_until": version["valid_until"],
            "contents": law.contents[:MAX_CONTENTS],
            "source": source,
            "sources": sources,
        }

    async def get_article(self, args: dict[str, Any]) -> dict[str, Any]:
        law_id = args["law_id"]
        label = re.sub(r"^artikel\s+", "", args["article"].strip(), flags=re.IGNORECASE)
        version, indexed = await self._resolve(
            law_id, args.get("date") or self._today()
        )
        version_date = version["version_date"]
        if indexed:
            article = self.index.article(law_id, label)
            if article is None:
                raise NotFound(f"Law {law_id} has no article {label}.")
            title, retrieved_at = version["title"], self._refreshed_at()
            article["path"] = json.loads(article["path"])
        else:
            law, retrieved_at = await self._law_xml(version["xml_url"])
            title = law.title
            found = next((a for a in law.articles if a.label == label), None)
            if found is None:
                raise NotFound(
                    f"Law {law_id} has no article {label} on {version_date}."
                )
            article = vars(found)
        sources = Sources()
        source = sources.add(
            self._source(
                title=f"{title}, artikel {label}",
                url=self._reader_url(law_id, version_date, article["anchor"]),
                identifier=article["juriconnect"],
                version_date=version_date,
                retrieved_at=retrieved_at,
            )
        )
        return {
            "law_id": law_id,
            "law_title": title,
            "article": label,
            "heading": article["heading"],
            "path": article["path"],
            "text": article["text"],
            "version_date": version_date,
            "source": source,
            "sources": sources,
        }

    # index

    async def _records(self, query: str) -> list[dict[str, Any]]:
        """Every BWB SRU record for a CQL query, one version per record."""
        records, start = [], 1
        while start:
            params = {
                "x-connection": "BWB",
                "operation": "searchRetrieve",
                "version": "1.2",
                "query": query,
                "maximumRecords": str(PAGE),
                "startRecord": str(start),
            }
            response = await self.http.get(SRU, params, cache=False)
            if response.status != 200:
                raise SourceError(
                    f"SRU answered {response.status}", url=SRU, status=response.status
                )
            root = _xml(response.content, SRU)
            for record in root.iterfind(".//srw:recordData", NS):

                def text(path: str, record=record) -> str | None:
                    return record.findtext(f".//{path}", namespaces=NS)

                records.append(
                    {
                        "law_id": text("dcterms:identifier"),
                        "title": text("dcterms:title"),
                        "type": law_type(text("dcterms:type")),
                        "modified": text("dcterms:modified") or "",
                        "version_date": text("bwb:geldigheidsperiode_startdatum"),
                        "valid_until": _until(text("bwb:geldigheidsperiode_einddatum")),
                        "xml_url": text("bwb:locatie_toestand"),
                    }
                )
            following = root.findtext("srw:nextRecordPosition", namespaces=NS)
            start = int(following) if following else 0
        return records

    async def _in_force(self, law_ids: list[str] | None) -> dict[str, dict[str, Any]]:
        """The SRU record of the version in force today, per law."""
        today = f"overheidbwb.geldigheidsdatum={self._today()}"
        if law_ids is None:
            records = await self._records(today)
        else:
            records = []
            for law_id in law_ids:
                records += await self._records(
                    f"dcterms.identifier={law_id} and {today}"
                )
        latest: dict[str, dict[str, Any]] = {}
        for record in records:
            if record["xml_url"] and record["law_id"]:
                current = latest.get(record["law_id"])
                if current is None or record["xml_url"] > current["xml_url"]:
                    latest[record["law_id"]] = record
        return latest

    async def _put(self, record: dict[str, Any]) -> bool:
        try:
            law, _ = await self._law_xml(record["xml_url"], cache=False)
            self.index.put(record, law)
            return True
        except Exception as e:  # noqa: BLE001 - one failed law must not stop the run
            log(
                "error",
                "index_law_failed",
                law_id=record["law_id"],
                url=record["xml_url"],
                exception=type(e).__name__,
                detail=str(e),
            )
            return False

    async def refresh_index(
        self, full: bool = False, only: list[str] | None = None
    ) -> IndexReport:
        self.index.create()
        started = datetime.now(UTC)
        if full or self.index.meta("watermark") is None:
            return await self._build(only, started)
        return await self._refresh(started)

    async def _build(self, only: list[str] | None, started: datetime) -> IndexReport:
        report = IndexReport(refreshed_at=started)
        wanted = await self._in_force(only)
        have = self.index.law_ids()
        log("info", "index_build_start", laws=len(wanted))
        for n, record in enumerate(wanted.values(), 1):
            known = have.get(record["law_id"])
            if known is not None and known["xml_url"] == record["xml_url"]:
                continue  # already indexed by an earlier, interrupted build
            if await self._put(record):
                report.laws_added.append(record["law_id"])
            else:  # retried by the next refresh through due()
                self.index.schedule(record["law_id"], self._today(), "")
            if n % 500 == 0:
                log("info", "index_build_progress", done=n, of=len(wanted))
        watermark = max(
            (r["modified"] for r in wanted.values()), default=started.date().isoformat()
        )
        self.index.set_meta(watermark=watermark, refreshed_at=started.isoformat())
        return report

    async def _refresh(self, started: datetime) -> IndexReport:
        report = IndexReport(refreshed_at=started)
        today = self._today()
        watermark = self.index.meta("watermark")
        changed = await self._records(f"dcterms.modified>={watermark}")
        for record in changed:
            if (
                record["version_date"]
                and record["version_date"] > today
                and record["xml_url"]
            ):
                self.index.schedule(
                    record["law_id"], record["version_date"], record["xml_url"]
                )
        due = self.index.due(today)
        # an expired law gets its next version here, or leaves when none is in force
        ids = sorted(
            {r["law_id"] for r in changed if r["law_id"]}
            | {r["law_id"] for r in due}
            | set(self.index.expired(today))
        )
        have = self.index.law_ids()
        failed: set[str] = set()
        for law_id in ids:
            try:
                current = (await self._in_force([law_id])).get(law_id)
            except Exception as e:  # noqa: BLE001 - scheduled again below
                log(
                    "error",
                    "index_law_failed",
                    law_id=law_id,
                    exception=type(e).__name__,
                    detail=str(e),
                )
                failed.add(law_id)
                continue
            known = have.get(law_id)
            if current is None:
                if known is not None:
                    self.index.delete(law_id)
                    report.laws_removed.append(law_id)
                continue
            if known is not None and (known["xml_url"], known["modified"]) == (
                current["xml_url"],
                current["modified"],
            ):
                continue
            if await self._put(current):
                (
                    report.laws_updated if known is not None else report.laws_added
                ).append(law_id)
            else:
                failed.add(law_id)
        for row in due:
            self.index.unschedule(row["law_id"], row["valid_from"])
        for law_id in failed:  # retried on the next run through due()
            self.index.schedule(law_id, today, "")
        new_watermark = max([r["modified"] for r in changed] + [watermark])
        self.index.set_meta(watermark=new_watermark, refreshed_at=started.isoformat())
        self.index.add_report(report.as_json()["refreshed_at"], report.as_json())
        return report
