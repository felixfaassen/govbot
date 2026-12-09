"""Client for an OpenAI-compatible chat completions API, with the GOVBOT_LLM_* settings."""

import os
from typing import Any

import httpx

DEFAULTS = {"BASE_URL": None, "MODEL": None, "API_KEY": None, "TIMEOUT": "60"}


class ModelError(Exception):
    """The model call failed: no answer, a timeout, or an answer we cannot read."""


def settings(component: str) -> dict[str, str]:
    """GOVBOT_<component>_LLM_<name>, falling back per setting to GOVBOT_LLM_<name>."""
    found = {}
    for name, default in DEFAULTS.items():
        value = (
            os.environ.get(f"GOVBOT_{component}_LLM_{name}")
            or os.environ.get(f"GOVBOT_LLM_{name}")
            or default
        )
        if value is None:
            raise ModelError(f"GOVBOT_LLM_{name} is not set")
        found[name.lower()] = value
    return found


async def chat(
    config: dict[str, str],
    messages: list[dict],
    tools: list[dict] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[dict[str, Any], dict[str, int]]:
    """One chat completion; returns the assistant message and the token usage."""
    body: dict[str, Any] = {"model": config["model"], "messages": messages}
    if tools:
        body["tools"] = tools
    try:
        async with httpx.AsyncClient(
            timeout=float(config["timeout"]), transport=transport
        ) as client:
            response = await client.post(
                config["base_url"].rstrip("/") + "/chat/completions",
                json=body,
                headers={"Authorization": f"Bearer {config['api_key']}"},
            )
    except httpx.HTTPError as e:
        raise ModelError(f"{type(e).__name__}: {e}") from e
    if response.status_code != 200:
        raise ModelError(f"model answered HTTP {response.status_code}")
    try:
        data = response.json()
        message = data["choices"][0]["message"]
    except (ValueError, KeyError, IndexError) as e:
        raise ModelError(f"unreadable model answer: {e}") from e
    usage = data.get("usage") or {}
    return message, {
        "prompt_tokens": usage.get("prompt_tokens", 0),
        "completion_tokens": usage.get("completion_tokens", 0),
    }
