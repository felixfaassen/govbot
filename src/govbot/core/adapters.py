"""The interface a country pack implements; see "Adapter interface" in docs/architecture.md."""

from collections.abc import AsyncIterator
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, Literal, Protocol

from govbot.core.config import CountryConfig
from govbot.core.http import SourceClient
from govbot.core.sources import utc_timestamp


@dataclass
class IndexReport:
    refreshed_at: datetime
    laws_added: list[str] = field(default_factory=list)
    laws_updated: list[str] = field(default_factory=list)
    laws_removed: list[str] = field(default_factory=list)

    def as_json(self) -> dict[str, Any]:
        return asdict(self) | {"refreshed_at": utc_timestamp(self.refreshed_at)}


class LawsAdapter(Protocol):
    def __init__(self, config: CountryConfig, http: SourceClient) -> None: ...

    async def search_laws(self, args: dict[str, Any]) -> dict[str, Any]: ...
    async def get_law(self, args: dict[str, Any]) -> dict[str, Any]: ...
    async def get_article(self, args: dict[str, Any]) -> dict[str, Any]: ...

    # only: index just these law ids, for the contract tests' sample index
    async def refresh_index(
        self, full: bool = False, only: list[str] | None = None
    ) -> IndexReport: ...


@dataclass(frozen=True)
class Change:
    kind: Literal["document", "decision", "vote", "debate"]
    id: str
    changed_at: datetime
    cursor: str  # pass to changes() to continue after this change


class ParliamentAdapter(Protocol):
    def __init__(self, config: CountryConfig, http: SourceClient) -> None: ...

    async def search_documents(self, args: dict[str, Any]) -> dict[str, Any]: ...
    async def get_document(self, args: dict[str, Any]) -> dict[str, Any]: ...
    async def search_debates(self, args: dict[str, Any]) -> dict[str, Any]: ...
    async def search_speeches(self, args: dict[str, Any]) -> dict[str, Any]: ...
    async def get_report(self, args: dict[str, Any]) -> dict[str, Any]: ...
    async def search_decisions(self, args: dict[str, Any]) -> dict[str, Any]: ...
    async def search_votes(self, args: dict[str, Any]) -> dict[str, Any]: ...
    async def get_vote(self, args: dict[str, Any]) -> dict[str, Any]: ...
    async def list_parties(self, args: dict[str, Any]) -> dict[str, Any]: ...
    async def count_votes(self, args: dict[str, Any]) -> dict[str, Any]: ...

    # what changed at the source since cursor, oldest first
    def changes(self, cursor: str | None) -> AsyncIterator[Change]: ...
