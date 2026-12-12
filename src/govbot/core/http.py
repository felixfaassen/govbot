"""Outbound requests: one at a time per host (plus one file download), 10 s timeout, one retry, a TTL cache per host.

See "Server conventions" in docs/architecture.md.
"""

import asyncio
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime

import httpx
from cachetools import TTLCache

from govbot.core.errors import SourceError, SourceUnavailable

TIMEOUT = 10.0
RETRY_DELAY = 1.0
CACHE_ENTRIES = 500  # per process, shared out over the hosts


@dataclass(frozen=True)
class Response:
    url: str
    status: int
    content: bytes
    retrieved_at: datetime
    headers: dict[str, str] = field(default_factory=dict)  # names in lower case


def _retryable(status: int) -> bool:
    return status == 429 or status >= 500


async def _capped(r: httpx.Response, max_bytes: int) -> bytes:
    """A streamed body, read up to the first chunk that takes it past max_bytes: a body
    longer than max_bytes tells the caller it was cut off."""
    chunks, size = [], 0
    async for chunk in r.aiter_bytes():
        chunks.append(chunk)
        size += len(chunk)
        if size > max_bytes:
            break
    return b"".join(chunks)


class SourceClient:
    def __init__(
        self,
        cache_ttl: dict[str, int],
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        size = max(1, CACHE_ENTRIES // max(1, len(cache_ttl)))
        self._caches = {
            host: TTLCache(maxsize=size, ttl=ttl) for host, ttl in cache_ttl.items()
        }
        self._locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._client = httpx.AsyncClient(
            transport=transport,
            timeout=TIMEOUT,
            follow_redirects=True,
            headers={"User-Agent": "Govbot (https://gov-bot.org; info@gov-bot.org)"},
        )

    async def get(
        self,
        url: str,
        params: dict[str, str] | None = None,
        *,
        cache: bool = True,
        file: bool = False,
        max_bytes: int | None = None,
    ) -> Response:
        """GET a URL. 2xx and 4xx come back as a Response; the adapter decides what a 404
        means. A connection error, timeout, 429 or 5xx after the retry raises
        SourceUnavailable. A file download (file=True) waits only for other files on the
        host, so a slow file holds up no API call: at most one of each per host.
        With max_bytes the body is streamed and cut off at the first chunk past max_bytes,
        whatever the server announced, so a caller tells a body over the cap by its
        length."""
        # params=None would drop a query already in url, such as a next-page link
        full = httpx.URL(url, params=params) if params else httpx.URL(url)
        host = full.host
        store = self._caches.get(host) if cache else None
        key = str(full)
        if store is not None and key in store:
            return store[key]
        async with self._locks[f"{host} files" if file else host]:
            if store is not None and key in store:
                return store[key]
            response = await self._fetch(full, max_bytes)
        if store is not None and response.status == 200:
            store[key] = response
        return response

    async def _fetch(self, url: httpx.URL, max_bytes: int | None) -> Response:
        status = None
        for attempt in range(2):
            if attempt:
                await asyncio.sleep(RETRY_DELAY)
            try:
                if max_bytes is None:
                    r = await self._client.get(url)
                    content = r.content
                else:
                    async with self._client.stream("GET", url) as r:
                        content = await _capped(r, max_bytes)
            except httpx.TooManyRedirects as e:  # a fixed fault at the source: no retry
                raise SourceError(str(e), url=str(url)) from e
            except httpx.TransportError as e:
                status, error = None, e
                continue
            if not _retryable(r.status_code):
                return Response(
                    str(r.url),
                    r.status_code,
                    content,
                    datetime.now(UTC),
                    {k.lower(): v for k, v in r.headers.items()},
                )
            status, error = r.status_code, None
        detail = f"{type(error).__name__}: {error}" if error else f"HTTP {status}"
        raise SourceUnavailable(
            f"{url.host} did not answer ({detail})", url=str(url), status=status
        )
