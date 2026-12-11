"""govbot-backend: the laws and parliament servers of every pack, and optionally the facts
loop, in one process on one port. Each server answers at /<pack>/<server>/mcp, as
govbot-laws --http or govbot-parliament --http does at /mcp; /healthz answers 200."""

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
from govbot.core.config import countries_dir
from govbot.core.server import ToolServer
from govbot.servers import laws, parliament

KINDS = {"laws": laws, "parliament": parliament}


def all_packs() -> list[str]:
    return sorted(
        p.name
        for p in countries_dir().iterdir()
        if not p.name.startswith("_") and (p / "country.yaml").is_file()
    )


def make_servers(packs: list[str]) -> dict[str, ToolServer]:
    """The servers by their path, such as "nl/laws"."""
    return {
        f"{pack}/{kind}": module.make_server(module.make_adapter(pack))
        for pack in packs
        for kind, module in KINDS.items()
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

    async def healthz(request):
        return PlainTextResponse("ok")

    return Starlette(
        routes=[Route("/healthz", healthz)]
        + [Mount(f"/{path}", app=sub) for path, sub in apps.items()],
        lifespan=lifespan,
    )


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
    args = parser.parse_args()
    packs = args.packs.split(",") if args.packs else all_packs()
    app = make_app(make_servers(packs), args.host)

    if args.facts_every:
        country = os.environ.get("GOVBOT_COUNTRY", "nl")
        if country not in packs:
            raise SystemExit(f"govbot-backend: facts needs pack {country} in --packs")
        base = f"http://127.0.0.1:{args.port}/{country}"
        servers = {kind: f"{base}/{kind}/mcp" for kind in KINDS}
        try:
            once = facts.runner(country, servers=servers)
        except llm.ModelError as e:
            raise SystemExit(f"govbot-backend: {e}") from None
        # its own thread and loop, so a slow run never holds up a tool call; a failed run,
        # such as the first one before the port listens, is tried again by facts.repeat
        threading.Thread(
            target=asyncio.run,
            args=(facts.forever(once, args.facts_every),),
            daemon=True,
        ).start()

    import uvicorn

    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
