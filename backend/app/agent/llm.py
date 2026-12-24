"""Minimal OpenAI-compatible chat client (Groq by default), with usage, latency and cost tracking.

We call the HTTP API directly with httpx so the provider is replaceable by configuration
(Groq, OpenRouter, a local server...). The model is only ever asked for JSON that Python then validates.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.config import get_settings
from app.db import session_scope
from app.logging_setup import get_logger
from app.models import LlmCallLog

log = get_logger("llm")


@dataclass
class LlmUsage:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: int = 0
    cost_usd: float = 0.0
    failures: int = 0

    def add(self, other: LlmUsage) -> None:
        self.calls += other.calls
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.latency_ms += other.latency_ms
        self.cost_usd += other.cost_usd
        self.failures += other.failures


@dataclass
class LlmResult:
    data: dict[str, Any] | None
    usage: LlmUsage = field(default_factory=LlmUsage)
    error: str | None = None


def _cost(input_tokens: int, output_tokens: int) -> float:
    s = get_settings()
    return input_tokens / 1e6 * s.llm_input_price_per_million + output_tokens / 1e6 * s.llm_output_price_per_million


def _extract_json(text: str) -> dict[str, Any] | None:
    text = (text or "").strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text[text.find("{"):] if "{" in text else text
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        value = json.loads(text[start : end + 1])
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


class LlmClient:
    """`transport` lets tests inject httpx.MockTransport instead of calling the network."""

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None):
        self._transport = transport

    @property
    def enabled(self) -> bool:
        return get_settings().llm_enabled or self._transport is not None

    async def complete_json(
        self,
        system: str,
        user: str,
        *,
        purpose: str,
        user_id: str | None = None,
        conversation_id: str | None = None,
    ) -> LlmResult:
        s = get_settings()
        body: dict[str, Any] = {
            "model": s.llm_model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "temperature": 0,
            "max_tokens": s.llm_max_output_tokens,
            "response_format": {"type": "json_object"},
            "reasoning_effort": "low",
        }
        usage = LlmUsage(calls=1)
        started = time.perf_counter()
        error: str | None = None
        data: dict[str, Any] | None = None
        try:
            async with httpx.AsyncClient(
                base_url=s.llm_base_url, timeout=s.llm_timeout_seconds, transport=self._transport,
                headers={"Authorization": f"Bearer {s.llm_api_key or 'test'}"},
            ) as client:
                response = await client.post("/chat/completions", json=body)
                if response.status_code == 400:
                    # Some models reject optional parameters; retry once with the bare request.
                    body.pop("reasoning_effort", None)
                    body.pop("response_format", None)
                    response = await client.post("/chat/completions", json=body)
                response.raise_for_status()
                payload = response.json()
            message = payload["choices"][0]["message"].get("content") or ""
            data = _extract_json(message)
            u = payload.get("usage") or {}
            usage.input_tokens = int(u.get("prompt_tokens") or 0)
            usage.output_tokens = int(u.get("completion_tokens") or 0)
            if data is None:
                error = "model did not return valid JSON"
        except (httpx.HTTPError, KeyError, IndexError, ValueError) as exc:
            error = f"{type(exc).__name__}: {str(exc)[:200]}"
        usage.latency_ms = int((time.perf_counter() - started) * 1000)
        usage.cost_usd = _cost(usage.input_tokens, usage.output_tokens)
        if error:
            usage.failures = 1
            log.warning("llm_call_failed purpose=%s error=%s", purpose, error)
        self._record(purpose, usage, error, user_id, conversation_id)
        return LlmResult(data=data, usage=usage, error=error)

    @staticmethod
    def _record(purpose: str, usage: LlmUsage, error: str | None, user_id: str | None, conversation_id: str | None):
        try:
            with session_scope() as session:
                session.add(
                    LlmCallLog(
                        user_id=user_id, conversation_id=conversation_id, purpose=purpose,
                        model=get_settings().llm_model, input_tokens=usage.input_tokens,
                        output_tokens=usage.output_tokens, latency_ms=usage.latency_ms, cost_usd=usage.cost_usd,
                        ok=error is None, error=(error or None) and error[:255],
                    )
                )
        except Exception:  # never let logging break a turn
            log.exception("llm_log_failed")
