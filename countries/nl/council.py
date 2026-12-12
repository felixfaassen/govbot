"""CouncilAdapter for the Dutch municipalities, provinces and water boards. See "Tool contract:
`council`" in docs/architecture.md and "The `body` argument" in docs/design-local.md.

shortcut: every tool but council_coverage raises NotFound until Open Raadsinformatie is
connected, step by step in the build split of docs/design-local.md (issue #15)."""

import asyncio
import difflib
import json
import re
import time
import unicodedata
from dataclasses import dataclass
from typing import Any

from govbot.core.config import CountryConfig
from govbot.core.errors import InvalidInput, NotFound, SourceError
from govbot.core.http import SourceClient
from govbot.core.log import log
from govbot.core.sources import make_source

NOT_YET = "Council information is not available yet."
ORI = "https://openbesluitvorming.nl"
BODIES_TTL = 24 * 3600  # ORI reads the councils once a day
KINDS = {
    "gemeente": "municipality",
    "provincie": "province",
    "waterschap": "water_board",
}
# words a visitor may leave off a body's name: "Delfland" for Hoogheemraadschap van Delfland
PREFIX = re.compile(
    r"^(gemeente|provincie|waterschap|wetterskip|hoogheemraadschap)( van)? "
)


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
    def _label(body: Body) -> str:
        kind = body.kind.replace("_", " ")
        return f"{body.name} ({kind}{', ' + body.code if body.code else ''})"


def _description(dataset: dict[str, Any]) -> str:
    return (dataset.get("dct:description") or {}).get("@value", "")


class Adapter:
    def __init__(self, config: CountryConfig, http: SourceClient):
        self.config = config
        self.http = http
        section = config.section("council")
        self.publisher = section["publisher"]
        self.licence = section["licence"]
        self._bodies: Bodies | None = None
        self._loaded_at = 0.0
        self._lock = asyncio.Lock()

    async def _json(self, path: str):
        response = await self.http.get(f"{ORI}{path}")
        if response.status != 200:
            raise SourceError(
                f"HTTP {response.status}", url=response.url, status=response.status
            )
        try:
            return json.loads(response.content), response
        except ValueError as e:
            raise SourceError(f"unreadable JSON: {e}", url=response.url) from e

    async def bodies(self) -> Bodies:
        """The bodies, read from /api/dcat and /api/status at most once a day."""
        async with self._lock:
            if self._bodies is None or time.monotonic() - self._loaded_at > BODIES_TTL:
                dcat, _ = await self._json("/api/dcat")
                status, response = await self._json("/api/status")
                try:
                    self._bodies = Bodies(dcat, status, response.retrieved_at)
                except (KeyError, TypeError, ValueError) as e:
                    raise SourceError(f"unexpected catalogue: {e!r}") from e
                self._loaded_at = time.monotonic()
            return self._bodies

    async def body(self, wanted: str) -> Body:
        return (await self.bodies()).resolve(wanted)

    async def search_council_documents(self, args: dict[str, Any]) -> dict[str, Any]:
        raise NotFound(NOT_YET)

    async def get_council_document(self, args: dict[str, Any]) -> dict[str, Any]:
        raise NotFound(NOT_YET)

    async def get_council_meeting(self, args: dict[str, Any]) -> dict[str, Any]:
        raise NotFound(NOT_YET)

    async def search_council_motions(self, args: dict[str, Any]) -> dict[str, Any]:
        raise NotFound(NOT_YET)

    async def get_council_motion(self, args: dict[str, Any]) -> dict[str, Any]:
        raise NotFound(NOT_YET)

    async def search_council_speeches(self, args: dict[str, Any]) -> dict[str, Any]:
        raise NotFound(NOT_YET)

    async def count_council_votes(self, args: dict[str, Any]) -> dict[str, Any]:
        raise NotFound(NOT_YET)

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
            # Notubiz publishes no member votes; the others only with iBabs' voting module
            "votes": False if body.supplier == "notubiz" else None,
            "recordings": None,  # not in /api/status or /api/dcat
            "source": 0,
            "sources": [source],
        }
