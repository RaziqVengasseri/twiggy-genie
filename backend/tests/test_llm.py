"""The model client: response formats, quota, timeouts, cost. Every reply here comes from a pretend provider."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable

import httpx
import pytest
from sqlalchemy import select

from app import provider
from app.agent.intent import (
    INTENT_SCHEMA,
    MOST_DISH_NAMES,
    SYSTEM_PROMPT,
    Intent,
    _keep_grounded,
    extract_with_llm,
    system_prompt,
)
from app.agent.llm import LlmClient
from app.config import get_settings
from app.db import session_scope
from app.models import LlmCallLog

pytestmark = pytest.mark.anyio
SCHEMA = ("intent", INTENT_SCHEMA)


def _answer(content: str) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}],
                                     "usage": {"prompt_tokens": 1_000_000, "completion_tokens": 1_000_000}})


def _provider(reply: Callable[[dict], httpx.Response]) -> tuple[LlmClient, list[dict]]:
    """A client whose provider is this function, and the list of requests it received."""
    requests: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return reply(requests[-1])

    return LlmClient(transport=httpx.MockTransport(handler)), requests


def test_the_connection_stays_open_and_belongs_to_one_event_loop():
    async def two_messages():
        clients = provider.kept_open(), provider.kept_open()
        await provider.close()
        return clients

    first, second = asyncio.run(two_messages())
    assert first is second and first.is_closed
    assert asyncio.run(two_messages())[0] is not first  # a client of a finished loop would fail


async def test_the_strict_schema_is_asked_for_first(engine):
    llm, requests = _provider(lambda body: _answer('{"intent": "browse"}'))
    result = await llm.complete_json("s", "u", purpose="intent", schema=SCHEMA)
    assert result.data == {"intent": "browse"} and result.usage.calls == 1
    form = requests[0]["response_format"]
    assert form["type"] == "json_schema" and form["json_schema"]["strict"] is True
    assert set(INTENT_SCHEMA["required"]) == set(INTENT_SCHEMA["properties"])  # what strict mode demands


async def test_a_provider_without_schemas_still_works(engine):
    def reply(body: dict) -> httpx.Response:
        return httpx.Response(400, json={}) if "response_format" in body else _answer('Here you go: {"intent": "help"}')

    llm, requests = _provider(reply)
    result = await llm.complete_json("s", "u", purpose="intent", schema=SCHEMA)
    assert result.data == {"intent": "help"}
    assert [r.get("response_format", {}).get("type") for r in requests] == ["json_schema", "json_object", None]


async def test_a_used_up_quota_moves_to_the_second_model(engine):
    s = get_settings()
    llm, requests = _provider(lambda body: httpx.Response(429) if body["model"] == s.llm_model else _answer('{"intent": "help"}'))
    result = await llm.complete_json("s", "u", purpose="intent", schema=SCHEMA)
    assert [r["model"] for r in requests] == [s.llm_model, s.llm_fallback_model]
    assert result.data == {"intent": "help"} and result.error is None
    assert (result.usage.calls, result.usage.failures) == (2, 1)
    assert result.usage.cost_usd == pytest.approx(s.llm_fallback_input_price_per_million + s.llm_fallback_output_price_per_million)
    with session_scope() as session:  # each attempt is logged under its own model
        logged = session.execute(select(LlmCallLog.model, LlmCallLog.ok).order_by(LlmCallLog.id)).all()
    assert [tuple(row) for row in logged] == [(s.llm_model, False), (s.llm_fallback_model, True)]


async def test_when_both_quotas_are_used_up_it_stops(engine):
    llm, requests = _provider(lambda body: httpx.Response(429))
    result = await llm.complete_json("s", "u", purpose="intent", schema=SCHEMA)
    assert len(requests) == 2 and result.data is None and result.error


@pytest.mark.parametrize("how", ["timeout", "server error"])
async def test_a_slow_or_broken_provider_is_not_asked_twice(engine, how):
    def reply(body: dict) -> httpx.Response:
        if how == "timeout":
            raise httpx.ReadTimeout("too slow")
        return httpx.Response(503)

    llm, requests = _provider(reply)
    result = await llm.complete_json("s", "u", purpose="intent", schema=SCHEMA)
    assert len(requests) == 1 and result.data is None and result.usage.failures == 1


@pytest.mark.parametrize("content", ["I have placed your order!", "[]", "", '{"intent": "yes", "quantity": "lots"}', "{}"])
async def test_a_useless_answer_counts_as_a_failed_call(engine, content):
    """Found by the conversation eval: JSON of the wrong shape used to be read as "I don't understand"."""
    llm, _ = _provider(lambda body: _answer(content))
    intent, usage, error = await extract_with_llm(llm, "masala dosa please", {}, user_id=None, conversation_id=None)
    assert intent is None and error and usage.failures == 1


async def test_one_wrong_field_does_not_lose_the_rest(engine):
    llm, _ = _provider(lambda body: _answer('{"intent": "order_food", "dish_query": "dosa", "spice": "volcanic"}'))
    intent, _, error = await extract_with_llm(llm, "a volcanic dosa", {}, user_id=None, conversation_id=None)
    assert error is None and intent and (intent.intent, intent.dish_query, intent.spice) == ("order_food", "dosa", None)


async def test_what_the_user_never_wrote_is_dropped(engine):
    """A model may copy a value from the context or invent one. Numbers, dishes and restrictions need the user's words."""
    invented = {"intent": "add_item", "dish_query": "chicken biryani", "quantity": 25, "max_total": 9999,
                "allergens": ["dairy"], "diet": "nonveg", "restaurant_name": "Spice House 7"}
    llm, _ = _provider(lambda body: _answer(json.dumps(invented)))
    intent, _, _ = await extract_with_llm(llm, "get me something crunchy", {}, user_id=None, conversation_id=None)
    assert intent and intent.intent == "browse"  # an invented dish may be shown, never added
    assert (intent.quantity, intent.max_total, intent.allergens, intent.diet, intent.restaurant_name) == (None, None, [], None, None)


def test_the_model_sees_the_names_of_the_dishes_but_not_of_a_huge_catalogue():
    assert "Dishes: Medu Vada, Pani Puri" in system_prompt(["Pani Puri", "Medu Vada"])
    assert system_prompt([f"Dish {n}" for n in range(MOST_DISH_NAMES + 1)]) == SYSTEM_PROMPT


def test_a_described_dish_is_shown_and_never_added():
    """The user did not write this name, so it stays a guess."""
    read = _keep_grounded(Intent(intent="order_food", dish_query="Medu Vada", source="llm"), "a savoury lentil doughnut please")
    assert read.intent == "browse" and read.dish_query == "Medu Vada"
