"""Minimal OpenAI-compatible chat client (Groq by default), with usage, latency and cost tracking.

We call the HTTP API directly with httpx so the provider is replaceable by configuration
(Groq, OpenRouter, a local server...). The model is only ever asked for JSON that Python then validates.

What happens when something goes wrong:
- 400: the provider does not support the strict schema. Ask again with plain JSON mode, then with no format at all.
- 429: this model's quota is used up. Ask the second model once, because quotas are counted per model.
- timeout or server error: give up at once. A person is waiting, and the rule parser can continue alone.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any

import httpx
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import in_session
from app.logging_setup import get_logger
from app.models import LlmCallLog
from app.provider import ask_provider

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
    rate_limited: bool = False


def _cost(model: str, input_tokens: int, output_tokens: int) -> float:
    s = get_settings()
    if model == s.llm_model:
        price_in, price_out = s.llm_input_price_per_million, s.llm_output_price_per_million
    else:
        price_in, price_out = s.llm_fallback_input_price_per_million, s.llm_fallback_output_price_per_million
    return input_tokens / 1e6 * price_in + output_tokens / 1e6 * price_out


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
        schema: tuple[str, dict[str, Any]] | None = None,
        user_id: str | None = None,
        conversation_id: str | None = None,
    ) -> LlmResult:
        """One question to the model. `schema` is (name, JSON schema); the provider then guarantees the shape."""
        s = get_settings()
        models = list(dict.fromkeys(m for m in (s.llm_model, s.llm_fallback_model) if m))
        usage = LlmUsage()
        for model in models:
            result = await self._ask(model, system, user, schema)
            usage.add(result.usage)
            await self._record(model, purpose, result, user_id, conversation_id)
            if not result.rate_limited:
                break
        return LlmResult(data=result.data, usage=usage, error=result.error)

    async def _ask(self, model: str, system: str, user: str, schema: tuple[str, dict[str, Any]] | None) -> LlmResult:
        s = get_settings()
        formats: list[dict[str, Any] | None] = [{"type": "json_object"}, None]
        if schema:
            formats.insert(0, {"type": "json_schema", "json_schema": {"name": schema[0], "strict": True, "schema": schema[1]}})
        result, usage = LlmResult(data=None), LlmUsage(calls=1)
        started = time.perf_counter()
        try:
            for response_format in formats:
                body: dict[str, Any] = {
                    "model": model, "temperature": 0, "max_tokens": s.llm_max_output_tokens,
                    "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                }
                if response_format:
                    body |= {"response_format": response_format, "reasoning_effort": "low"}
                response = await ask_provider("/chat/completions", json=body, timeout=s.llm_timeout_seconds, transport=self._transport)
                if response.status_code != 400:
                    break
            result.rate_limited = response.status_code == 429
            response.raise_for_status()
            payload = response.json()
            result.data = _extract_json(payload["choices"][0]["message"].get("content") or "")
            tokens = payload.get("usage") or {}
            usage.input_tokens = int(tokens.get("prompt_tokens") or 0)
            usage.output_tokens = int(tokens.get("completion_tokens") or 0)
            if result.data is None:
                result.error = "model did not return valid JSON"
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
            result.error = f"{type(exc).__name__}: {str(exc)[:200]}"
        usage.latency_ms = int((time.perf_counter() - started) * 1000)
        usage.cost_usd = _cost(model, usage.input_tokens, usage.output_tokens)
        usage.failures = 1 if result.error else 0
        result.usage = usage
        return result

    @staticmethod
    async def _record(model: str, purpose: str, result: LlmResult, user_id: str | None, conversation_id: str | None) -> None:
        usage, error = result.usage, result.error
        if error:
            log.warning("llm_call_failed model=%s purpose=%s error=%s", model, purpose, error)
        try:
            await in_session(Session.add, LlmCallLog(
                user_id=user_id, conversation_id=conversation_id, purpose=purpose, model=model,
                input_tokens=usage.input_tokens, output_tokens=usage.output_tokens, latency_ms=usage.latency_ms,
                cost_usd=usage.cost_usd, ok=error is None, error=(error or None) and error[:255],
            ))
        except Exception:  # never let logging break a turn
            log.exception("llm_log_failed")
