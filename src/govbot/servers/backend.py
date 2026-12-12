"""govbot-backend: the laws, parliament and council servers of every pack, and optionally the
facts loop, in one process on one port. Each server answers at /<pack>/<server>/mcp, as
govbot-laws --http or govbot-parliament --http does at /mcp; /healthz answers 200. With
--web the same process serves the website on --host/--port and the servers on
127.0.0.1:--mcp-port only. With the store set (GOVBOT_STORE_URL) it follows every index its
servers read, and the facts loop syncs facts.sqlite as govbot-facts does."""

import argparse
import asyncio
import os
import threading
from contextlib import AsyncExitStack, asynccontextmanager

from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Mount, Route

from govbot import facts
from govbot.agent import llm
from govbot.core import store
from govbot.core.config import countries_dir, load
from govbot.core.log import log
from govbot.core.server import ToolServer
from govbot.servers import council, laws, parliament

KINDS = {"laws": laws, "parliament": parliament, "council": council}


def published(kind: str) -> bool:
    """Whether web and the agent reach this kind: council only with GOVBOT_COUNCIL=1, the
    switch the release turns on; until then a deploy serves council to nobody but itself."""
    return kind != "council" or os.environ.get("GOVBOT_COUNCIL") == "1"


def kinds(pack: str) -> list[str]:
    """The kinds a pack serves: those with a section in its country.yaml."""
    config = load(pack)
    return [kind for kind in KINDS if kind in config.data]


def all_packs() -> list[str]:
    return sorted(
        p.name
        for p in countries_dir().iterdir()
        if not p.name.startswith("_") and (p / "country.yaml").is_file()
    )


async def healthz(request):
    return PlainTextResponse("ok")


def facts_loop(once, every: int, exit=os._exit) -> None:
    """The facts loop, for its own thread. It runs until the process stops, so its end is a
    failure, such as a first download of facts.sqlite that fails: then the whole process
    exits, as govbot-facts would, and the platform restarts it. Carrying on would start from
    an empty facts.sqlite and upload it over the good copy."""
    try:
        asyncio.run(facts.forever(once, every))
        log("error", "facts_loop_ended")
    except BaseException as e:  # noqa: BLE001 - any end takes the process down
        log("error", "facts_loop_ended", exception=type(e).__name__, detail=str(e))
    finally:
        exit(1)


def followed(packs: list[str], web: bool, facts_every: int | None) -> store.Files:
    """What one follower thread downloads: every index the servers read, and facts.sqlite
    for web unless the facts loop runs here. The loop writes facts.sqlite itself, and a
    follower's swap would leave it writing into an unlinked file. Each file has one
    downloader in the process: the loop downloads only facts.sqlite (fetch_index=False)."""
    files = [
        f
        for pack in packs
        for kind in kinds(pack)
        for f in store.index_files(load(pack), kind)
    ]
    if web and not facts_every:
        files.append((facts.store.path(), facts.FACTS_KEY))
    return files


def make_servers(packs: list[str]) -> dict[str, ToolServer]:
    """The servers by their path, such as "nl/laws"."""
    return {
        f"{pack}/{kind}": KINDS[kind].make_server(KINDS[kind].make_adapter(pack))
        for pack in packs
        for kind in kinds(pack)
    }


def make_app(servers: dict[str, ToolServer], host: str = "127.0.0.1") -> Starlette:
    apps = {
        path: server.server.streamable_http_app(stateless_http=True, host=host)
        for path, server in servers.items()
    }

    @asynccontextmanager
    async def lifespan(app):
        # a mounted app's lifespan does not run by itself: each starts its session manager
        async with AsyncExitStack() as stack:
            for sub in apps.values():
                await stack.enter_async_context(sub.router.lifespan_context(sub))
            yield

    return Starlette(
        routes=[Route("/healthz", healthz)]
        + [Mount(f"/{path}", app=sub) for path, sub in apps.items()],
        lifespan=lifespan,
    )


def public_app(web: Starlette) -> Starlette:
    """Web with /healthz, for --web: the MCP routes stay on the internal port, so web's
    rate-limited /mcp/{server} proxy is the only public way to the servers."""
    return Starlette(routes=[Route("/healthz", healthz), Mount("/", app=web)])


def server_urls(packs: list[str], base: str) -> dict[str, str]:
    """The GOVBOT_*_URL settings that point web and the agent at `base`: the country's own
    servers as GOVBOT_LAWS_URL, another pack's as GOVBOT_<PACK>_LAWS_URL."""
    country = os.environ.get("GOVBOT_COUNTRY", "nl")
    return {
        f"GOVBOT_{'' if pack == country else pack.upper() + '_'}{kind.upper()}_URL": (
            f"{base}/{pack}/{kind}/mcp"
        )
        for pack in packs
        for kind in kinds(pack)
        if published(kind)
    }


def main() -> None:
    parser = argparse.ArgumentParser(prog="govbot-backend", description=__doc__)
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--host", default="127.0.0.1", help="address to bind")
    parser.add_argument(
        "--packs", help="comma-separated packs, such as nl,eu (default: all)"
    )
    parser.add_argument(
        "--facts-every",
        type=int,
        help="run the facts loop for GOVBOT_COUNTRY (default nl) every this many seconds",
    )
    parser.add_argument(
        "--web",
        action="store_true",
        help="serve the website on --host/--port; the MCP servers move to 127.0.0.1:--mcp-port",
    )
    parser.add_argument("--mcp-port", type=int, default=8081)
    args = parser.parse_args()
    packs = args.packs.split(",") if args.packs else all_packs()
    store.follow(followed(packs, args.web, args.facts_every))
    mcp_host, mcp_port = (
        ("127.0.0.1", args.mcp_port) if args.web else (args.host, args.port)
    )
    base = f"http://127.0.0.1:{mcp_port}"
    servers = make_servers(packs)
    configs = [(make_app(servers, mcp_host), mcp_host, mcp_port, {})]
    if args.web:
        os.environ.update(server_urls(packs, base))  # before make_app reads them
        from govbot.web.app import make_app as make_web

        # the councils page reads the council server's own adapter: one daily fetch for both
        country = os.environ.get("GOVBOT_COUNTRY", "nl")
        council = servers.get(f"{country}/council")
        council = council.handlers["council_coverage"].__self__ if council else None

        # as govbot-web: no access log, which would hold visitors' IPs
        configs.append(
            (
                public_app(make_web(council=council)),
                args.host,
                args.port,
                {"access_log": False, "proxy_headers": False},
            )
        )

    if args.facts_every:
        country = os.environ.get("GOVBOT_COUNTRY", "nl")
        if country not in packs:
            raise SystemExit(f"govbot-backend: facts needs pack {country} in --packs")
        servers = {
            kind: f"{base}/{country}/{kind}/mcp" for kind in ("laws", "parliament")
        }
        try:
            once = facts.runner(country, servers=servers, fetch_index=False)
        except llm.ModelError as e:
            raise SystemExit(f"govbot-backend: {e}") from None
        # its own thread and loop, so a slow run never holds up a tool call; a failed run,
        # such as the first one before the port listens, is tried again by facts.repeat
        threading.Thread(
            target=facts_loop, args=(once, args.facts_every), daemon=True
        ).start()

    import uvicorn

    async def serve() -> None:
        # one event loop for both servers; uvicorn stops each on SIGTERM
        await asyncio.gather(
            *(
                uvicorn.Server(
                    uvicorn.Config(
                        app, host=host, port=port, log_level="warning", **extra
                    )
                ).serve()
                for app, host, port, extra in configs
            )
        )

    asyncio.run(serve())
