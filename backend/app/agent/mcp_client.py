"""Genie's authenticated MCP client (official Python SDK client).

Genie does not call the commerce engine directly. It talks MCP to /mcp with a short-lived agent token,
exactly like Claude Desktop or the graders would, so every guardrail and log applies.

Two transports, chosen by MCP_CLIENT_MODE:
- "asgi": the HTTP requests are handed straight to our own ASGI app in-process. Same MCP protocol,
  same auth middleware, same tools, but no network hop (good for serverless and tests).
- "http": a real network call to PUBLIC_BASE_URL/mcp.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any

import httpx2
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client

from app.config import get_settings
from app.logging_setup import get_logger

log = get_logger("mcp_client")
_INTERNAL_BASE = "http://twiggy.internal"


@dataclass
class ToolOutcome:
    name: str
    arguments: dict[str, Any]
    ok: bool
    data: dict[str, Any] = field(default_factory=dict)
    error_code: str | None = None
    error_message: str | None = None
    latency_ms: int = 0


class TwiggyMCPClient:
    def __init__(self, token: str, *, asgi_app: Any | None = None, base_url: str | None = None, mode: str | None = None,
                 check_results: bool = False):
        """`check_results` compares every result with the tool's published schema.

        The library does this by default. It fetches the tool list and compiles the schemas again in every session, and
        Genie opens one session per chat message: that was half of the time of a message. Genie talks to our own server,
        which builds its results from validated models, so only the tests switch the check on.
        """
        settings = get_settings()
        self.mode = mode or settings.mcp_client_mode
        if self.mode == "asgi" and asgi_app is None:
            raise ValueError("asgi mode needs the ASGI app")
        self._token = token
        self._check_results = check_results
        self._asgi_app = asgi_app
        self._base_url = (base_url or settings.public_base_url).rstrip("/")
        self._http: httpx2.AsyncClient | None = None
        self._client: Client | None = None
        self.calls: list[ToolOutcome] = []

    async def __aenter__(self) -> TwiggyMCPClient:
        headers = {"Authorization": f"Bearer {self._token}"}
        if self.mode == "asgi":
            self._http = httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=self._asgi_app), base_url=_INTERNAL_BASE, headers=headers,
                timeout=60.0,
            )
            url = f"{_INTERNAL_BASE}/mcp"
        else:
            self._http = httpx2.AsyncClient(headers=headers, timeout=60.0)
            url = f"{self._base_url}/mcp"
        self._client = Client(streamable_http_client(url, http_client=self._http), mode="legacy",
                              validate_tool_results=self._check_results)
        await self._client.__aenter__()
        return self

    async def __aexit__(self, *exc_info) -> None:
        try:
            if self._client is not None:
                await self._client.__aexit__(*exc_info)
        finally:
            if self._http is not None:
                await self._http.aclose()

    async def list_tool_names(self) -> list[str]:
        assert self._client is not None
        result = await self._client.list_tools()
        return [tool.name for tool in result.tools]

    async def call(self, name: str, arguments: dict[str, Any] | None = None) -> ToolOutcome:
        assert self._client is not None
        args = {k: v for k, v in (arguments or {}).items() if v is not None}
        started = time.perf_counter()
        try:
            result = await self._client.call_tool(name, args)
        except Exception as exc:  # transport or protocol failure: report, never raise into the workflow
            log.warning("mcp_call_failed tool=%s %s: %s", name, type(exc).__name__, str(exc)[:300])
            outcome = ToolOutcome(name, args, False, error_code="MCP_CALL_FAILED",
                                  error_message="something went wrong on our side. Please try again in a moment.")
        else:
            outcome = _to_outcome(name, args, result)
        outcome.latency_ms = int((time.perf_counter() - started) * 1000)
        self.calls.append(outcome)
        return outcome


def _to_outcome(name: str, args: dict[str, Any], result: Any) -> ToolOutcome:
    text = "".join(getattr(block, "text", "") for block in (result.content or []))
    if result.is_error:
        try:
            err = json.loads(text).get("error", {})
        except (ValueError, AttributeError):
            err = {"code": "TOOL_ERROR", "message": text[:300]}
        return ToolOutcome(name, args, False, data={"details": err.get("details", {})},
                           error_code=err.get("code", "TOOL_ERROR"), error_message=err.get("message", ""))
    data = result.structured_content
    if data is None:
        try:
            data = json.loads(text)
        except ValueError:
            data = {"text": text}
    if isinstance(data, dict) and set(data) == {"result"}:  # legacy wrapper for non-object outputs
        data = data["result"]
    return ToolOutcome(name, args, True, data=data if isinstance(data, dict) else {"value": data})
