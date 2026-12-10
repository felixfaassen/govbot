"""ParliamentAdapter for the European Union. Votes, decisions, documents and debates of the
European Parliament are not served yet: searches return no results with the Parliament's open
data portal as the searched source, and an id is not found. See docs/sources-eu.md.
"""

from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from typing import Any

from govbot.core.adapters import Change
from govbot.core.config import CountryConfig
from govbot.core.errors import NotFound
from govbot.core.http import SourceClient
from govbot.core.sources import make_source

PORTAL = "https://data.europarl.europa.eu/en/developer-corner/opendata-api"


class Adapter:
    def __init__(self, config: CountryConfig, http: SourceClient):
        self.config = config
        self.http = http
        self.parliament = config.section("parliament")

    def _collection(self) -> list[dict[str, Any]]:
        now = datetime.now(UTC)
        return [
            make_source(
                title="Europees Parlement: open data",
                publisher=self.parliament["publisher"],
                url=PORTAL,
                identifier="EP open data",
                date=now.date(),
                retrieved_at=now,
                licence=self.parliament["licence"],
            )
        ]

    def _empty(self, **extra: Any) -> dict[str, Any]:
        return {
            "results": [],
            "total": 0,
            "next_offset": None,
            **extra,
            "sources": self._collection(),
        }

    async def search_documents(self, args: dict[str, Any]) -> dict[str, Any]:
        return self._empty()

    async def search_debates(self, args: dict[str, Any]) -> dict[str, Any]:
        return self._empty()

    async def search_speeches(self, args: dict[str, Any]) -> dict[str, Any]:
        today = self.config.today()
        return self._empty(
            searched={
                "date_from": args.get("date_from")
                or (today - timedelta(days=365)).isoformat(),
                "date_to": args.get("date_to") or today.isoformat(),
            }
        )

    async def search_decisions(self, args: dict[str, Any]) -> dict[str, Any]:
        return self._empty()

    async def search_votes(self, args: dict[str, Any]) -> dict[str, Any]:
        return self._empty()

    async def get_document(self, args: dict[str, Any]) -> dict[str, Any]:
        raise NotFound(
            f"There is no European Parliament document {args['document_id']}."
        )

    async def get_report(self, args: dict[str, Any]) -> dict[str, Any]:
        raise NotFound(f"There is no European Parliament report {args['report_id']}.")

    async def get_vote(self, args: dict[str, Any]) -> dict[str, Any]:
        raise NotFound(f"There is no European Parliament vote {args['vote_id']}.")

    async def list_parties(self, args: dict[str, Any]) -> dict[str, Any]:
        return {"parties": [], "sources": self._collection()}

    async def count_votes(self, args: dict[str, Any]) -> dict[str, Any]:
        today = self.config.today()
        selection = {
            "view": args.get("view", "parties"),
            "date_from": args.get("date_from")
            or date(today.year - 1, today.month, min(today.day, 28)).isoformat(),
            "date_to": args.get("date_to") or today.isoformat(),
        }
        return {
            "view": selection["view"],
            "selection": selection
            | {k: args[k] for k in ("query", "area", "type", "party") if k in args},
            "counted": 0,
            "by_member": 0,
            "data_until": today.isoformat(),
            "parties": [],
            "agreement": [],
            "periods": [],
            "areas": [],
            "changes": [],
            "source": 0,
            "votes": [],
            "sources": self._collection(),
        }

    async def changes(self, cursor: str | None) -> AsyncIterator[Change]:
        return
        yield  # makes this an async generator
