"""The interface a country pack implements; see "Adapter interface" in docs/architecture.md."""

from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, Protocol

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
