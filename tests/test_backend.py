"""govbot-backend: every pack's servers on one port, reached by path URLs as web and the agent
reach them. No network: the requests go to the app in-process."""

import asyncio

import httpx
import httpx2
import pytest
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client
from starlette.testclient import TestClient

from govbot.servers import backend
from govbot.web import fake_agent
from govbot.web.app import make_app as make_web

PATHS = ["nl/laws", "nl/parliament", "nl/council", "eu/laws", "eu/parliament"]


@pytest.fixture
def servers(tmp_path):
    """The servers of nl and eu, each with an empty index of its own; council has none."""
    return {
        f"{pack}/{kind}": backend.KINDS[kind].make_server(
            backend.KINDS[kind].make_adapter(pack)
            if kind == "council"
            else backend.KINDS[kind].make_adapter(
                pack, index_path=tmp_path / f"{pack}-{kind}.sqlite"
            )
        )
        for pack in ("nl", "eu")
        for kind in backend.kinds(pack)
    }


def test_a_pack_serves_council_only_with_its_section():
    assert backend.kinds("nl") == ["laws", "parliament", "council"]
    assert backend.kinds("eu") == ["laws", "parliament"]


def test_all_packs_holds_nl_and_eu():
    assert {"nl", "eu"} <= set(backend.all_packs())
    assert "_template" not in backend.all_packs()


def test_healthz(servers):
    with TestClient(backend.make_app(servers)) as client:
        response = client.get("/healthz")
    assert response.status_code == 200


def test_each_route_lists_the_tools_of_its_server(servers):
    app = backend.make_app(servers)

    async def tools(path: str) -> list[str]:
        http = httpx2.AsyncClient(transport=httpx2.ASGITransport(app))
        url = f"http://127.0.0.1:8080/{path}/mcp"
        async with http, Client(streamable_http_client(url, http_client=http)) as c:
            return [t.name for t in (await c.list_tools()).tools]

    async def all_routes():
        async with app.router.lifespan_context(app):
            return {path: await tools(path) for path in PATHS}

    found = asyncio.run(all_routes())
    assert found == {p: [t.name for t in servers[p].tools] for p in PATHS}
    assert "count_votes" in found["nl/parliament"]
    assert "search_laws" in found["eu/laws"]
    assert "council_coverage" in found["nl/council"]


def test_web_reaches_a_route_by_its_path_url(servers, monkeypatch):
    monkeypatch.setenv("GOVBOT_LAWS_URL", "http://127.0.0.1:8080/nl/laws/mcp")
    app = backend.make_app(servers)
    web = make_web(agent=fake_agent.answer, mcp_transport=httpx.ASGITransport(app))

    async def list_tools() -> httpx.Response:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(web), base_url="http://web"
            ) as client,
        ):
            return await client.post(
                "/mcp/laws",
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                headers={"accept": "application/json, text/event-stream"},
            )

    response = asyncio.run(list_tools())
    assert response.status_code == 200, response.text
    assert '"search_laws"' in response.text


def test_with_web_the_public_port_serves_web_and_healthz_only(servers):
    public = backend.public_app(make_web(agent=fake_agent.answer))
    with TestClient(public) as client:
        assert client.get("/healthz").status_code == 200
        assert client.get("/nl/").status_code == 200
        for path in PATHS:
            response = client.post(
                f"/{path}/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                headers={"accept": "application/json, text/event-stream"},
            )
            assert response.status_code in (404, 405), path


def test_server_urls_name_the_country_and_the_other_packs(monkeypatch):
    monkeypatch.delenv("GOVBOT_COUNTRY", raising=False)
    monkeypatch.delenv("GOVBOT_COUNCIL", raising=False)
    assert backend.server_urls(["nl", "eu"], "http://127.0.0.1:8081") == {
        "GOVBOT_LAWS_URL": "http://127.0.0.1:8081/nl/laws/mcp",
        "GOVBOT_PARLIAMENT_URL": "http://127.0.0.1:8081/nl/parliament/mcp",
        "GOVBOT_EU_LAWS_URL": "http://127.0.0.1:8081/eu/laws/mcp",
        "GOVBOT_EU_PARLIAMENT_URL": "http://127.0.0.1:8081/eu/parliament/mcp",
    }


def test_council_reaches_web_and_the_agent_only_with_its_switch(monkeypatch):
    monkeypatch.delenv("GOVBOT_COUNTRY", raising=False)
    base = "http://127.0.0.1:8081"
    monkeypatch.setenv("GOVBOT_COUNCIL", "0")
    assert "GOVBOT_COUNCIL_URL" not in backend.server_urls(["nl", "eu"], base)
    monkeypatch.setenv("GOVBOT_COUNCIL", "1")
    urls = backend.server_urls(["nl", "eu"], base)
    assert urls["GOVBOT_COUNCIL_URL"] == f"{base}/nl/council/mcp"
    assert "GOVBOT_EU_COUNCIL_URL" not in urls  # eu has no council section


def test_facts_in_the_backend_syncs_facts_but_leaves_the_index_to_follow(
    monkeypatch, tmp_path
):
    from test_store import FakeS3

    from govbot import facts

    s3 = FakeS3()
    monkeypatch.setattr(facts.object_store.Store, "from_env", lambda: s3.store())
    monkeypatch.setattr(facts.llm, "settings", lambda component: {})
    monkeypatch.setenv("GOVBOT_FACTS_DB", str(tmp_path / "facts.sqlite"))

    class NoTools:
        def __init__(self, servers):
            self.call = None

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

    async def no_run(*args):
        pass

    monkeypatch.setattr(facts, "Tools", NoTools)
    monkeypatch.setattr(facts, "run", no_run)
    once = facts.runner("nl", servers={}, fetch_index=False)
    asyncio.run(facts.forever(once, None))
    assert s3.calls == [("GET", "facts.sqlite"), ("PUT", "facts.sqlite")]


def test_the_process_exits_when_the_first_facts_download_fails(monkeypatch, tmp_path):
    from govbot import facts
    from govbot.core.store import StoreError

    class Broken:
        def download(self, local, key):
            raise StoreError("GET facts.sqlite: 500")

    monkeypatch.setattr(facts.object_store.Store, "from_env", lambda: Broken())
    monkeypatch.setenv("GOVBOT_FACTS_DB", str(tmp_path / "facts.sqlite"))
    exits = []

    async def never(db):
        raise AssertionError("no run before facts.sqlite is downloaded")

    backend.facts_loop(never, 3600, exit=exits.append)
    assert exits == [1]
    assert not (tmp_path / "facts.sqlite").exists()


@pytest.mark.parametrize(
    ("web", "facts_every", "follows_facts"),
    [
        (True, None, True),
        (True, 3600, False),
        (False, 3600, False),
        (False, None, False),
    ],
)
def test_facts_sqlite_has_one_downloader(web, facts_every, follows_facts):
    from govbot import facts

    keys = [key for _, key in backend.followed(["nl", "eu"], web, facts_every)]
    assert len(keys) == len(set(keys))
    assert {"nl/laws.sqlite", "nl/votes.sqlite", "eu/laws.sqlite"} <= set(keys)
    assert (facts.FACTS_KEY in keys) is follows_facts
