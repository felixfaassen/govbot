import asyncio
import hashlib
from datetime import date
from pathlib import Path

import httpx
import pytest
import yaml

from govbot.core import config as country_config

COUNTRIES = Path(__file__).resolve().parents[2] / "countries"
MADE_UP_ID = "govbot-made-up-id"
# Requests --record answered with something it does not keep: they fail the run.
REFUSED: list[str] = []


def recordable(status: int) -> bool:
    """Only a success or a real 404 becomes a fixture; a 5xx or 429 is the source's bad day."""
    return 200 <= status < 300 or status == 404


def _packs(config):
    wanted = config.getoption("--country")
    packs = sorted(
        p for p in COUNTRIES.iterdir() if p.is_dir() and not p.name.startswith("_")
    )
    if wanted:
        packs = [p for p in packs if p.name == wanted]
        if not packs:
            raise pytest.UsageError(f"no country pack countries/{wanted}/")
    return packs


def examples(pack: Path, server: str) -> list[dict]:
    path = pack / "examples.yaml"
    if not path.is_file():
        return []
    skip = country_config.load(pack.name).skip_tools(server)
    return [
        e
        for e in yaml.safe_load(path.read_text(encoding="utf-8")) or []
        if e["server"] == server and e["tool"] not in skip
    ]


def pytest_generate_tests(metafunc):
    packs = _packs(metafunc.config)
    for name, server in (("example", "laws"), ("parliament_example", "parliament")):
        if name in metafunc.fixturenames:
            pairs = [(p, e) for p in packs for e in examples(p, server)]
            ids = [f"{p.name}-{e['tool']}-{i}" for i, (p, e) in enumerate(pairs)]
            metafunc.parametrize(("pack", name), pairs, ids=ids)
            return
    if "pack" in metafunc.fixturenames:
        metafunc.parametrize("pack", packs, ids=lambda p: p.name)


def mode(config) -> str:
    if config.getoption("--record"):
        return "record"
    return "live" if config.getoption("--live") else "offline"


def fixture_path(pack: Path, request: httpx.Request) -> Path:
    key = hashlib.sha1(f"{request.method} {request.url}".encode()).hexdigest()
    return pack / "fixtures" / request.url.host / f"{key}.http"


class FixtureTransport(httpx.AsyncBaseTransport):
    """Replays fixtures/<host>/<sha1 of request>.http; records them in record mode."""

    def __init__(self, pack: Path, mode: str):
        self.pack = pack
        self.mode = mode
        self.misses: list[str] = []
        self.real = httpx.AsyncHTTPTransport() if mode != "offline" else None

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        path = fixture_path(self.pack, request)
        if self.mode == "offline":
            if not path.is_file():
                self.misses.append(str(request.url))
                raise RuntimeError(f"no fixture for {request.url}")
            head, _, body = path.read_bytes().partition(b"\n\n")
            # a 204 has no content type: its head is the status alone
            status, _, content_type = head.decode().partition("\n")
            return httpx.Response(
                int(status), headers={"Content-Type": content_type}, content=body
            )
        try:
            response = await self.real.handle_async_request(request)
        except httpx.TransportError as e:
            if self.mode == "record":
                REFUSED.append(f"{type(e).__name__} for {request.url}")
            raise
        if self.mode == "record":
            if not recordable(response.status_code):
                REFUSED.append(f"HTTP {response.status_code} for {request.url}")
                raise RuntimeError(
                    f"not recorded: HTTP {response.status_code} for {request.url}"
                )
            body = await response.aread()
            path.parent.mkdir(parents=True, exist_ok=True)
            content_type = response.headers.get("Content-Type", "")
            path.write_bytes(
                f"{response.status_code}\n{content_type}\n\n".encode() + body
            )
            # the body is already decoded: keep the headers that describe it
            return httpx.Response(
                response.status_code,
                headers={"Content-Type": content_type},
                content=body,
            )
        return response


class Unavailable(httpx.AsyncBaseTransport):
    """Every request answers 503, as a fixture that answers 503 would."""

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)


def _today_file(pack: Path) -> Path:
    return pack / "fixtures" / "today.txt"


@pytest.fixture(scope="session")
def frozen_today(request):
    """Offline runs see the day the fixtures were recorded as today, so request URLs match."""
    run_mode = mode(request.config)
    from govbot.core.config import CountryConfig

    patch = pytest.MonkeyPatch()
    if run_mode == "offline":
        days = {
            p.name: date.fromisoformat(_today_file(p).read_text().strip())
            for p in _packs(request.config)
            if _today_file(p).is_file()
        }
        original = CountryConfig.today
        patch.setattr(
            CountryConfig, "today", lambda self: days.get(self.code) or original(self)
        )
    elif run_mode == "record":
        for p in _packs(request.config):
            _today_file(p).parent.mkdir(exist_ok=True)
            _today_file(p).write_text(date.today().isoformat() + "\n")
    yield run_mode
    patch.undo()


@pytest.fixture(scope="session")
def sample_index(tmp_path_factory, frozen_today, request):
    """Per pack, a laws index over only the laws the examples name."""
    from govbot.servers.laws import make_adapter

    built = {}

    def build(pack: Path) -> Path:
        if pack.name not in built:
            path = tmp_path_factory.mktemp(f"{pack.name}-index") / "laws.sqlite"
            transport = FixtureTransport(pack, frozen_today)
            adapter = make_adapter(pack.name, transport, path)
            ids = sorted(
                {
                    value
                    for e in examples(pack, "laws")
                    for part in (
                        e.get("args", {}),
                        e.get("expect", {}),
                        e.get("expect_in_results", {}),
                    )
                    for key, value in part.items()
                    if key.endswith("law_id")
                }
            )
            asyncio.run(adapter.refresh_index(full=True, only=ids))
            assert not transport.misses, (
                f"no fixtures for {transport.misses}; run with --record"
            )
            built[pack.name] = path
        return built[pack.name]

    return build


@pytest.fixture
def laws_server(sample_index, frozen_today):
    """make(pack, transport=None, empty_index=False) -> (ToolServer, FixtureTransport)"""
    from govbot.servers.laws import make_adapter, make_server

    def make(pack: Path, transport=None, empty_index=False, tmp=None):
        fixtures = FixtureTransport(pack, frozen_today)
        index_path = (tmp / "none.sqlite") if empty_index else sample_index(pack)
        adapter = make_adapter(pack.name, transport or fixtures, index_path)
        return make_server(adapter), fixtures

    return make


# the days of the votes index the count_votes examples count over
VOTE_DAYS = ("2026-11-12", "2026-11-12")


@pytest.fixture(scope="session")
def sample_votes(tmp_path_factory, frozen_today):
    """Per pack, a votes index over VOTE_DAYS; None for a pack without one."""
    from govbot.servers.parliament import make_adapter

    built = {}

    def build(pack: Path) -> Path | None:
        if pack.name not in built:
            path = tmp_path_factory.mktemp(f"{pack.name}-votes") / "votes.sqlite"
            transport = FixtureTransport(pack, frozen_today)
            adapter = make_adapter(pack.name, transport, path)
            if getattr(adapter, "index", None) is None:
                path = None
            else:
                asyncio.run(adapter.refresh_index(full=True, days=VOTE_DAYS))
                assert not transport.misses, (
                    f"no fixtures for {transport.misses}; run with --record"
                )
            built[pack.name] = path
        return built[pack.name]

    return build


@pytest.fixture
def parliament_server(frozen_today, sample_votes, monkeypatch):
    """make(pack, transport=None) -> (ToolServer, FixtureTransport); the server reads files,
    so examples with read_file read them, and counts over the sample votes index."""
    from govbot.servers.parliament import make_adapter, make_server

    monkeypatch.setenv("GOVBOT_READ_FILES", "1")

    def make(pack: Path, transport=None):
        fixtures = FixtureTransport(pack, frozen_today)
        adapter = make_adapter(pack.name, transport or fixtures, sample_votes(pack))
        return make_server(adapter), fixtures

    return make


def pytest_terminal_summary(terminalreporter):
    if REFUSED:
        terminalreporter.section("not recorded")
        for line in REFUSED:
            terminalreporter.line(line)
        terminalreporter.line("Existing fixtures were kept; record again later.")


def pytest_sessionfinish(session):
    if REFUSED:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
