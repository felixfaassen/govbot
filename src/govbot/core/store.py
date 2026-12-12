"""Sync the SQLite files through one S3-compatible bucket, so stateless containers share them.

Off unless GOVBOT_STORE_URL is set; then the servers and the website download what they read
and check for a newer copy every GOVBOT_STORE_EVERY minutes, and the refresh commands download,
run, and upload their file only after a run that succeeded. See "Object storage" in
docs/architecture.md.
"""

import hashlib
import hmac
import os
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx

from govbot.core.log import log

EVERY_MINUTES = 10
UNSIGNED = "UNSIGNED-PAYLOAD"  # the body is streamed, so it is not hashed up front
ENDPOINT = "https://s3.fr-par.scw.cloud"  # Scaleway Object Storage, Paris


class StoreError(Exception):
    pass


def region(endpoint: str) -> str:
    """The signing region: GOVBOT_STORE_REGION, else the part after s3. in a Scaleway or AWS
    host (s3.fr-par.scw.cloud), else us-east-1, which MinIO accepts."""
    if os.environ.get("GOVBOT_STORE_REGION"):
        return os.environ["GOVBOT_STORE_REGION"]
    host = urlsplit(endpoint).hostname or ""
    labels = host.split(".")
    if labels[0] == "s3" and len(labels) > 3:
        return labels[1]
    return "us-east-1"


def sign(
    method: str,
    url: str,
    headers: dict[str, str],
    payload_hash: str,
    key_id: str,
    secret: str,
    region: str,
    now: datetime,
) -> dict[str, str]:
    """AWS Signature Version 4 for S3: `headers` plus the date, payload hash and
    Authorization. The URL's path is used as given, so it must already be encoded."""
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    day = stamp[:8]
    parts = urlsplit(url)
    signed = {k.lower(): v.strip() for k, v in headers.items()}
    signed |= {
        "host": parts.netloc,
        "x-amz-content-sha256": payload_hash,
        "x-amz-date": stamp,
    }
    names = sorted(signed)
    query = "&".join(sorted(parts.query.split("&"))) if parts.query else ""
    request = "\n".join(
        [method, parts.path or "/", query]
        + [f"{n}:{signed[n]}" for n in names]
        + ["", ";".join(names), payload_hash]
    )
    scope = f"{day}/{region}/s3/aws4_request"
    to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            stamp,
            scope,
            hashlib.sha256(request.encode()).hexdigest(),
        ]
    )
    key = f"AWS4{secret}".encode()
    for part in (day, region, "s3", "aws4_request"):
        key = hmac.new(key, part.encode(), hashlib.sha256).digest()
    signature = hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()
    signed["authorization"] = (
        f"AWS4-HMAC-SHA256 Credential={key_id}/{scope}, "
        f"SignedHeaders={';'.join(names)}, Signature={signature}"
    )
    return signed


class Store:
    def __init__(
        self,
        url: str,
        endpoint: str,
        region: str,
        key_id: str,
        secret: str,
        transport: httpx.BaseTransport | None = None,
    ):
        parts = urlsplit(url)
        if parts.scheme != "s3" or not parts.netloc:
            raise StoreError(
                f"GOVBOT_STORE_URL {url!r} is not s3://<bucket>[/<prefix>]"
            )
        self.bucket = parts.netloc
        self.prefix = parts.path.strip("/")
        self.endpoint = endpoint.rstrip("/")
        self.region, self.key_id, self.secret = region, key_id, secret
        # read: the longest wait for the next chunk, not for the whole file
        self.http = httpx.Client(transport=transport, timeout=60)

    @classmethod
    def from_env(cls) -> "Store | None":
        url = os.environ.get("GOVBOT_STORE_URL")
        if not url:
            return None
        names = ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY")
        missing = [n for n in names if not os.environ.get(n)]
        if missing:
            raise StoreError(f"GOVBOT_STORE_URL is set, but not {', '.join(missing)}")
        endpoint = os.environ.get("GOVBOT_STORE_ENDPOINT") or ENDPOINT
        return cls(url, endpoint, region(endpoint), *(os.environ[n] for n in names))

    def _url(self, key: str) -> str:
        full = f"{self.prefix}/{key}" if self.prefix else key
        return f"{self.endpoint}/{self.bucket}/{quote(full)}"

    def _headers(self, method: str, url: str, extra: dict[str, str]) -> dict[str, str]:
        return sign(
            method,
            url,
            extra,
            UNSIGNED,
            self.key_id,
            self.secret,
            self.region,
            datetime.now(UTC),
        )

    def download(self, local: Path, key: str) -> bool:
        """Fetch the object when it differs from the local copy, and swap it in with a
        rename. False when nothing changed or the object does not exist yet."""
        local = Path(local)
        etag_file = local.with_name(local.name + ".etag")
        known = etag_file.read_text().strip() if etag_file.is_file() else None
        extra = {"if-none-match": known} if known and local.is_file() else {}
        url = self._url(key)
        started = time.monotonic()
        local.parent.mkdir(parents=True, exist_ok=True)
        part = local.with_name(local.name + ".download")
        with self.http.stream(
            "GET", url, headers=self._headers("GET", url, extra)
        ) as response:
            if response.status_code in (304, 404):
                return False
            if response.status_code != 200:
                response.read()
                raise StoreError(
                    f"GET {key}: {response.status_code} {response.text[:200]}"
                )
            with part.open("wb") as out:
                for chunk in response.iter_bytes(
                    1 << 20
                ):  # to disk, never all in memory
                    out.write(chunk)
            etag = response.headers.get("etag", "")
        os.replace(part, local)
        # the old file's WAL files would be applied to the new file; readers that still
        # have the old file open keep their own handles
        for suffix in ("-wal", "-shm"):
            local.with_name(local.name + suffix).unlink(missing_ok=True)
        etag_file.write_text(etag)
        log(
            "info",
            "store_download",
            key=key,
            bytes=local.stat().st_size,
            seconds=round(time.monotonic() - started, 1),
        )
        return True

    def upload(self, local: Path, key: str) -> None:
        local = Path(local)
        # the WAL holds the last writes until a checkpoint; fold them into the file first
        with closing(sqlite3.connect(local)) as db:
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        size = local.stat().st_size
        url = self._url(key)
        started = time.monotonic()
        with local.open("rb") as body:
            headers = self._headers("PUT", url, {"content-length": str(size)})
            response = self.http.put(url, headers=headers, content=body)
        if response.status_code != 200:
            raise StoreError(f"PUT {key}: {response.status_code} {response.text[:200]}")
        local.with_name(local.name + ".etag").write_text(
            response.headers.get("etag", "")
        )
        log(
            "info",
            "store_upload",
            key=key,
            bytes=size,
            seconds=round(time.monotonic() - started, 1),
        )


Files = list[tuple[Path, str]]  # the local path and the object key of each file


def index_files(config, server: str) -> Files:
    """A pack's index for `server` (laws, parliament or council) as <code>/<file name>, such as
    nl/laws.sqlite; none when the pack has no index there."""
    path = (config.section(server).get("index") or {}).get("path")
    return [(Path(path), f"{config.code}/{Path(path).name}")] if path else []


def follow(files: Files, store: Store | None = None) -> None:
    """For a reader: download the files now, then look for newer copies in the background.
    A store that is down leaves the local copy in use, or none: then the tools say the
    index is not built."""
    store = store or Store.from_env()
    if not store or not files:
        return
    every = 60 * float(os.environ.get("GOVBOT_STORE_EVERY") or EVERY_MINUTES)

    def fetch() -> None:
        for local, key in files:
            try:
                store.download(local, key)
            except (httpx.HTTPError, StoreError, OSError) as e:
                log("warning", "store_unreachable", key=key, detail=str(e))

    def loop() -> None:
        while True:
            time.sleep(every)
            fetch()

    fetch()
    threading.Thread(target=loop, name="store-follow", daemon=True).start()


@contextmanager
def synced(
    files: Files, store: Store | None = None, build: bool = False
) -> Iterator[None]:
    """For a writer: download `files`, run the body, and upload them when it succeeded and
    changed them. A download that fails stops the run, so no run builds on a
    missing copy and uploads a worse file. Only a `build` makes a file from nothing: any
    other run on a missing file exits 0 without running, so an hourly refresh never
    races the first build of the same file."""
    store = store or Store.from_env()
    if not store:
        yield
        return
    for local, key in files:
        store.download(local, key)
    missing = [key for local, key in files if not local.is_file()]
    if missing and not build:
        log("info", "store_not_built", keys=missing)
        raise SystemExit(0)
    before = {key: _stamp(local) for local, key in files}
    yield
    # Lost update: two writers on one object would lose the update of the one that uploads
    # first. Each object has exactly one writer job, and the schedule keeps them apart.
    for local, key in files:
        if local.is_file() and _stamp(local) != before[key]:
            store.upload(local, key)


def _stamp(local: Path) -> tuple[int, int] | None:
    if not local.is_file():
        return None
    stat = local.stat()
    return stat.st_mtime_ns, stat.st_size
