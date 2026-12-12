"""CouncilAdapter for the Dutch municipalities, provinces and water boards. See "Tool contract:
`council`" in docs/architecture.md.

shortcut: every tool raises NotFound until Open Raadsinformatie is connected, step by step in
the build split of docs/design-local.md (issue #15)."""

from typing import Any

from govbot.core.config import CountryConfig
from govbot.core.errors import NotFound
from govbot.core.http import SourceClient

NOT_YET = "Council information is not available yet."


class Adapter:
    def __init__(self, config: CountryConfig, http: SourceClient):
        self.config = config
        self.http = http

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
        raise NotFound(NOT_YET)
