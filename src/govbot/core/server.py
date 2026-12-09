"""Tool registration shared by the servers: schemas, validation, error results, transports.

See "Server conventions" and "Errors" in docs/architecture.md.
"""

import asyncio
import json
import os
import time
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import mcp_types as types
from jsonschema import Draft202012Validator
from mcp.server import Server

from govbot.core.errors import GovbotError, InvalidInput, error_object, instruction
from govbot.core.log import log
from govbot.core.sources import source_problem

INSTRUCTIONS = (
    "Every fact you state from these tools must cite the url of a source in the result's "
    "`sources`. When a result has `isError` set, tell the user the information could not be "
    "retrieved and do not guess."
)
CALL_TIMEOUT = 30.0

Handler = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]


def schemas_dir() -> Path:
    # shortcut: schemas/ sits next to src/ and is not in the wheel; GOVBOT_SCHEMAS overrides
    return Path(
        os.environ.get("GOVBOT_SCHEMAS")
        or Path(__file__).resolve().parents[3] / "schemas"
    )


def load_schema(server: str, tool: str, direction: str) -> dict[str, Any]:
    path = schemas_dir() / f"{server}.{tool}.{direction}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _validator(schema: dict[str, Any]) -> Draft202012Validator:
    return Draft202012Validator(
        schema, format_checker=Draft202012Validator.FORMAT_CHECKER
    )


def _sentence(error) -> str:
    where = "/".join(str(p) for p in error.absolute_path)
    text = error.message.rstrip(".")
    return f"Argument {where}: {text}." if where else f"{text}."


def _text_result(data: dict[str, Any], is_error: bool = False) -> types.CallToolResult:
    text = json.dumps(data, ensure_ascii=False)
    return types.CallToolResult(
        content=[types.TextContent(text=text)],
        structured_content=data,
        is_error=is_error,
    )


class ToolServer:
    """An MCP server whose tools are the schemas in schemas/ and the given handlers."""

    def __init__(self, name: str, tools: dict[str, tuple[str, Handler]]):
        self.name = name
        self.handlers = {tool: handler for tool, (_, handler) in tools.items()}
        self.tools = []
        self.inputs: dict[str, Draft202012Validator] = {}
        self.outputs: dict[str, Draft202012Validator] = {}
        for tool, (description, _) in tools.items():
            input_schema = load_schema(name, tool, "input")
            output_schema = load_schema(name, tool, "output")
            self.inputs[tool] = _validator(input_schema)
            self.outputs[tool] = _validator(output_schema)
            self.tools.append(
                types.Tool(
                    name=tool,
                    description=description,
                    input_schema=input_schema,
                    output_schema=output_schema,
                )
            )
        self.server = Server(
            f"govbot-{name}",
            instructions=INSTRUCTIONS,
            on_list_tools=self._list_tools,
            on_call_tool=self._call_tool,
        )

    async def _list_tools(self, ctx, params) -> types.ListToolsResult:
        return types.ListToolsResult(tools=self.tools)

    async def _call_tool(self, ctx, params) -> types.CallToolResult:
        return await self.call(params.name, params.arguments or {})

    async def call(self, tool: str, args: dict[str, Any]) -> types.CallToolResult:
        request_id = uuid.uuid4().hex[:16]
        started = time.monotonic()
        try:
            if tool not in self.handlers:
                raise InvalidInput(f"There is no tool named {tool}.")
            errors = sorted(
                self.inputs[tool].iter_errors(args), key=lambda e: list(e.path)
            )
            if errors:
                raise InvalidInput(_sentence(errors[0]))
            result = await asyncio.wait_for(self.handlers[tool](args), CALL_TIMEOUT)
            problem = source_problem(result)
            if problem is None:
                bad = next(iter(self.outputs[tool].iter_errors(result)), None)
                problem = bad and f"output does not match the schema: {_sentence(bad)}"
            if problem:
                raise RuntimeError(problem)
            return _text_result(result)
        except Exception as e:  # noqa: BLE001 - every failure becomes an error result
            code = e.code if isinstance(e, GovbotError) else "internal"
            if isinstance(e, TimeoutError):
                code = "source_unavailable"
            message = (
                e.message
                if isinstance(e, GovbotError) and code in ("invalid_input", "not_found")
                else {
                    "source_unavailable": "The source could not be reached.",
                    "source_error": "The source returned data that could not be read.",
                }.get(code, "An internal error occurred.")
            )
            log(
                "error",
                "tool_failed",
                request_id=request_id,
                tool=tool,
                code=code,
                upstream_url=getattr(e, "url", None),
                upstream_status=getattr(e, "status", None),
                exception=type(e).__name__,
                detail=str(e),
                duration_ms=round((time.monotonic() - started) * 1000),
            )
            result = _text_result(
                error_object(code, message, request_id), is_error=True
            )
            result.content = [
                types.TextContent(text=instruction(tool, code, message, request_id))
            ]
            return result

    def run_stdio(self) -> None:
        from mcp.server.stdio import stdio_server

        async def main():
            async with stdio_server() as (read, write):
                await self.server.run(
                    read, write, self.server.create_initialization_options()
                )

        asyncio.run(main())

    def run_http(self, host: str, port: int) -> None:
        import uvicorn

        app = self.server.streamable_http_app(stateless_http=True, host=host)
        uvicorn.run(app, host=host, port=port, log_level="warning")
