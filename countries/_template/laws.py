"""LawsAdapter for TODO. See "Adapter interface" in docs/architecture.md and countries/nl/laws.py."""

from typing import Any

from govbot.core.adapters import IndexReport
from govbot.core.config import CountryConfig
from govbot.core.http import SourceClient


class Adapter:
    def __init__(self, config: CountryConfig, http: SourceClient):
        self.config = config
        self.http = http

    async def search_laws(self, args: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError("TODO")

    async def get_law(self, args: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError("TODO")

    async def get_article(self, args: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError("TODO")

    async def refresh_index(
        self, full: bool = False, only: list[str] | None = None
    ) -> IndexReport:
        raise NotImplementedError("TODO")
