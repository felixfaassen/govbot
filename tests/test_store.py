"""The object-store sync (govbot.core.store) against an in-process fake S3."""

import hashlib
import sqlite3
from contextlib import closing
from datetime import UTC, datetime

import httpx
import pytest

from govbot.core import store


class FakeS3:
    """One bucket in memory; GET honours If-None-Match like S3 does."""

    def __init__(self):
        self.objects: dict[str, bytes] = {}
        self.calls: list[tuple[str, str]] = []
        self.down = False

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("store down", request=request)
        assert request.headers["authorization"].startswith("AWS4-HMAC-SHA256 ")
        key = request.url.path.removeprefix("/bucket/")
        self.calls.append((request.method, key))
        if request.method == "PUT":
            self.objects[key] = request.read()
            return httpx.Response(200, headers={"etag": self.etag(key)})
        if key not in self.objects:
            return httpx.Response(404)
        if request.headers.get("if-none-match") == self.etag(key):
            return httpx.Response(304)
        return httpx.Response(
            200, content=self.objects[key], headers={"etag": self.etag(key)}
        )

    def etag(self, key: str) -> str:
        return '"' + hashlib.md5(self.objects[key]).hexdigest() + '"'

    def store(self) -> store.Store:
        return store.Store(
            "s3://bucket",
            "http://s3.test",
            "us-east-1",
            "key",
            "secret",
            transport=httpx.MockTransport(self.handler),
        )


def database(value: str) -> bytes:
    """The bytes of a small SQLite file holding `value`."""
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE t (v TEXT)")
    db.execute("INSERT INTO t VALUES (?)", (value,))
    db.commit()
    return db.serialize()


def value(path) -> str:
    with closing(sqlite3.connect(path)) as db:
        return db.execute("SELECT v FROM t").fetchone()[0]


@pytest.fixture
def s3() -> FakeS3:
    return FakeS3()


def test_sign_matches_the_aws_example():
    # "Example: GET Object" in the AWS Signature Version 4 documentation for S3
    headers = store.sign(
        "GET",
        "https://examplebucket.s3.amazonaws.com/test.txt",
        {"Range": "bytes=0-9"},
        "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        "AKIAIOSFODNN7EXAMPLE",
        "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        "us-east-1",
        datetime(2013, 5, 24, tzinfo=UTC),
    )
    assert headers["authorization"].endswith(
        "Signature=f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41"
    )


def test_region_comes_from_the_endpoint(monkeypatch):
    monkeypatch.delenv("GOVBOT_STORE_REGION", raising=False)
    assert store.region("https://s3.fr-par.scw.cloud") == "fr-par"
    assert store.region("http://localhost:9100") == "us-east-1"
    monkeypatch.setenv("GOVBOT_STORE_REGION", "nl-ams")
    assert store.region("https://s3.fr-par.scw.cloud") == "nl-ams"


def test_first_download(s3, tmp_path):
    s3.objects["nl/laws.sqlite"] = database("one")
    local = tmp_path / "nl" / "laws.sqlite"
    assert s3.store().download(local, "nl/laws.sqlite")
    assert value(local) == "one"
    assert not (tmp_path / "nl" / "laws.sqlite.download").exists()


def test_no_download_when_the_etag_is_unchanged(s3, tmp_path):
    s3.objects["k"] = database("one")
    local, remote = tmp_path / "f.sqlite", s3.store()
    remote.download(local, "k")
    before = local.stat().st_mtime_ns
    assert not remote.download(local, "k")
    assert local.stat().st_mtime_ns == before


def test_a_newer_object_is_swapped_in_and_read(s3, tmp_path):
    s3.objects["k"] = database("one")
    local, remote = tmp_path / "f.sqlite", s3.store()
    remote.download(local, "k")
    (tmp_path / "f.sqlite-wal").write_bytes(b"stale")  # the old file's WAL
    s3.objects["k"] = database("two")
    assert remote.download(local, "k")
    assert value(local) == "two"  # a new connection sees the new file
    assert not (tmp_path / "f.sqlite-wal").exists()


def test_a_missing_object_leaves_nothing(s3, tmp_path):
    assert not s3.store().download(tmp_path / "f.sqlite", "k")
    assert not (tmp_path / "f.sqlite").exists()


def test_upload_only_after_a_run_that_succeeded_and_changed_the_file(s3, tmp_path):
    local = tmp_path / "f.sqlite"
    local.write_bytes(database("one"))
    remote = s3.store()

    with pytest.raises(RuntimeError), store.synced([(local, "k")], store=remote):
        local.write_bytes(database("worse"))
        raise RuntimeError("the refresh failed")
    assert "k" not in s3.objects

    with store.synced([(local, "k")], store=remote):
        local.write_bytes(database("two"))
    assert s3.objects["k"] == local.read_bytes()

    s3.calls.clear()
    with store.synced([(local, "k")], store=remote):
        pass  # a run that kept the file, such as the EU refresh after failed lookups
    assert ("PUT", "k") not in s3.calls


def test_only_a_build_makes_a_file_from_nothing(s3, tmp_path):
    files = [(tmp_path / "f.sqlite", "k")]
    with pytest.raises(SystemExit) as stopped, store.synced(files, store=s3.store()):
        pytest.fail("a refresh must not build the missing file")
    assert stopped.value.code == 0
    assert "k" not in s3.objects

    with store.synced(files, store=s3.store(), build=True):
        files[0][0].write_bytes(database("built"))
    assert s3.objects["k"] == files[0][0].read_bytes()


def test_a_writer_stops_when_the_store_is_down(s3, tmp_path):
    s3.down = True
    files = [(tmp_path / "f.sqlite", "k")]
    with pytest.raises(httpx.ConnectError), store.synced(files, store=s3.store()):
        pytest.fail("the run must not start")


def test_a_reader_keeps_its_local_copy_when_the_store_is_down(s3, tmp_path):
    local = tmp_path / "f.sqlite"
    local.write_bytes(database("one"))
    s3.down = True
    store.follow([(local, "k")], store=s3.store())  # logs, does not raise
    assert value(local) == "one"


def test_unset_store_changes_nothing(monkeypatch, tmp_path):
    monkeypatch.delenv("GOVBOT_STORE_URL", raising=False)
    assert store.Store.from_env() is None
    local = tmp_path / "f.sqlite"
    store.follow([(local, "k")])
    with store.synced([(local, "k")]):
        local.write_bytes(database("one"))
    assert value(local) == "one"


def test_settings_default_to_scaleway_paris(monkeypatch):
    monkeypatch.setenv("GOVBOT_STORE_URL", "s3://govbot-data/prod")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "id")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "secret")
    monkeypatch.delenv("GOVBOT_STORE_ENDPOINT", raising=False)
    monkeypatch.delenv("GOVBOT_STORE_REGION", raising=False)
    remote = store.Store.from_env()
    assert remote.region == "fr-par"
    assert remote._url("nl/laws.sqlite") == (
        "https://s3.fr-par.scw.cloud/govbot-data/prod/nl/laws.sqlite"
    )
    monkeypatch.delenv("AWS_SECRET_ACCESS_KEY")
    with pytest.raises(store.StoreError, match="AWS_SECRET_ACCESS_KEY"):
        store.Store.from_env()
