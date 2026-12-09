"""The source format every result carries; see "Sources" in docs/architecture.md."""

from datetime import UTC, date, datetime
from typing import Any


def utc_timestamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def make_source(
    *,
    title: str,
    publisher: str,
    url: str,
    identifier: str,
    date: date | str,
    retrieved_at: datetime,
    licence: str,
) -> dict[str, Any]:
    return {
        "title": title,
        "publisher": publisher,
        "url": url,
        "identifier": identifier,
        "date": date if isinstance(date, str) else date.isoformat(),
        "retrieved_at": utc_timestamp(retrieved_at),
        "licence": licence,
    }


class Sources(list):
    """The sources array of one result; add() returns the index, reusing an equal entry."""

    def add(self, source: dict[str, Any]) -> int:
        key = (source["url"], source["identifier"])
        for i, existing in enumerate(self):
            if (existing["url"], existing["identifier"]) == key:
                return i
        self.append(source)
        return len(self) - 1


def source_problem(result: dict[str, Any]) -> str | None:
    """Why a result breaks the source rules, or None when it keeps them."""
    sources = result.get("sources")
    if not isinstance(sources, list) or not sources:
        return "the result has no sources"
    refs = [result.get("source")] + [
        item.get("source")
        for item in result.get("results", [])
        if isinstance(item, dict)
    ]
    for ref in refs:
        if ref is not None and not (isinstance(ref, int) and 0 <= ref < len(sources)):
            return f"source index {ref!r} points outside sources"
    return None
