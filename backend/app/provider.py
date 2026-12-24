"""The connection to the model provider (Groq, or any OpenAI-compatible API), shared by chat and voice."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

from app.config import get_settings

_kept: tuple[asyncio.AbstractEventLoop, httpx.AsyncClient] | None = None


def kept_open() -> httpx.AsyncClient:
    """One client that stays open between messages.

    Creating a client loads all certificates. That takes about 0.3 s, and the server can do nothing else meanwhile. A client
    belongs to one event loop, so another loop (a test, a restarted serverless function) gets its own.
    """
    global _kept
    loop = asyncio.get_running_loop()
    if _kept is None or _kept[0] is not loop:
        _kept = (loop, httpx.AsyncClient())
    return _kept[1]


async def close() -> None:
    global _kept
    if _kept is not None and _kept[0] is asyncio.get_running_loop():
        await _kept[1].aclose()
        _kept = None


async def ask_provider(path: str, *, timeout: float, transport: httpx.AsyncBaseTransport | None = None, **content: Any) -> httpx.Response:
    """POST to the provider with our key. `transport` lets tests answer instead of the network."""
    s = get_settings()
    request = {"url": s.llm_base_url.rstrip("/") + path, "timeout": timeout,
               "headers": {"Authorization": f"Bearer {s.llm_api_key or 'test'}"}, **content}
    if transport is None:
        return await kept_open().post(**request)
    async with httpx.AsyncClient(transport=transport) as client:
        return await client.post(**request)
