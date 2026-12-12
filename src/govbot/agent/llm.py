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


def reason(response: httpx.Response) -> str:
    """The provider's error message, at most 300 characters. Only fields that name the
    problem: a reply can echo the request, and a visitor's question never reaches the logs."""
    try:
        data = response.json()
    except ValueError:
        return ""
    if not isinstance(data, dict):
        return ""
    error, detail = data.get("error", data), data.get("detail")  # vLLM: message on top
    if isinstance(error, dict) and isinstance(error.get("message"), str):
        text = error["message"]
    elif isinstance(error, str):
        text = error
    elif isinstance(detail, str):
        text = detail
    elif isinstance(detail, list):  # FastAPI validation errors: never their "input"
        text = "; ".join(
            f"{d.get('loc')}: {d.get('msg')}" for d in detail if isinstance(d, dict)
        )
    else:
        return ""
    return f": {text[:300]}"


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
        raise ModelError(
            f"model answered HTTP {response.status_code}{reason(response)}"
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
        # the prompt tokens the provider served from its prefix cache, billed at a discount
        "cached_tokens": (usage.get("prompt_tokens_details") or {}).get(
            "cached_tokens", 0
        ),
    }
