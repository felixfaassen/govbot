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


def one_system(messages: list[dict]) -> list[dict]:
    """The leading system messages joined into one; a later one becomes a user message,
    because strict chat templates take a single system message, at the start."""
    lead = 0
    while lead < len(messages) and messages[lead].get("role") == "system":
        lead += 1
    joined = "\n\n".join(m["content"] for m in messages[:lead])
    return ([{"role": "system", "content": joined}] if lead else []) + [
        {"role": "user", "content": m["content"]} if m.get("role") == "system" else m
        for m in messages[lead:]
    ]


async def chat(
    config: dict[str, str],
    messages: list[dict],
    tools: list[dict] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[dict[str, Any], dict[str, int]]:
    """One chat completion; returns the assistant message and the token usage."""
    body: dict[str, Any] = {"model": config["model"], "messages": one_system(messages)}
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
        # the provider's reason only, never the request
        raise ModelError(
            f"model answered HTTP {response.status_code}: {response.text[:300]}"
        )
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
