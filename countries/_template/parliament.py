"""ParliamentAdapter for TODO. See "Adapter interface" in docs/architecture.md and
countries/nl/parliament.py."""

from collections.abc import AsyncIterator
from typing import Any

from govbot.core.adapters import Change
from govbot.core.config import CountryConfig
from govbot.core.http import SourceClient


class Adapter:
    def __init__(self, config: CountryConfig, http: SourceClient):
        self.config = config
        self.http = http

    async def search_documents(self, args: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError("TODO")

    async def get_document(self, args: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError("TODO")

    async def search_debates(self, args: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError("TODO")

    async def search_speeches(self, args: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError("TODO")

    async def get_report(self, args: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError("TODO")

    async def search_decisions(self, args: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError("TODO")

    async def search_votes(self, args: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError("TODO")

    async def get_vote(self, args: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError("TODO")

    async def list_parties(self, args: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError("TODO")

    async def count_votes(self, args: dict[str, Any]) -> dict[str, Any]:
        # TODO: without a source for votes over time, return counted 0, every list empty,
        # and the votes collection as the source
        raise NotImplementedError("TODO")

    async def changes(self, cursor: str | None) -> AsyncIterator[Change]:
        raise NotImplementedError("TODO")
        yield  # makes this an async generator
