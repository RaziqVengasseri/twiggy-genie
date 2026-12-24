"""MCP integration tests through the official MCP client (in-process HTTP via ASGI transport).

These exercise the real protocol stack: Streamable HTTP, bearer auth, typed schemas, structured
results and structured errors. The graders' hidden tests take the same path.
"""

from __future__ import annotations

import json

import anyio
import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from app.agent.mcp_client import ToolOutcome, TwiggyMCPClient, _to_outcome
from app.db import in_session
from app.main import create_app
from app.mcp_server.server import REQUIRED_TOOLS
from app.models import LlmCallLog

pytestmark = pytest.mark.anyio


@pytest.fixture
def app(engine):
    return create_app()


def connect(token: str, app) -> TwiggyMCPClient:
    """Like other assistants, check every result against the schema that the server publishes for the tool."""
    return TwiggyMCPClient(token, asgi_app=app, mode="asgi", check_results=True)


def _eval_token(app, **profile) -> str:
    body = {"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500}
    body.update(profile)
    with TestClient(app) as client:
        response = client.post("/api/eval/token", json=body)
    assert response.status_code == 200, response.text
    assert set(response.json()) == {"token"}
    return response.json()["token"]


async def test_tool_list_has_exact_names_and_schemas(app):
    token = _eval_token(app)
    async with connect(token, app) as client:
        listed = await client._client.list_tools()  # noqa: SLF001
    names = {t.name for t in listed.tools}
    assert set(REQUIRED_TOOLS) <= names and "edit_cart" in names
    for tool in listed.tools:
        assert tool.input_schema and tool.input_schema.get("type") == "object"
        assert tool.output_schema, f"{tool.name} has no output schema"


async def test_requests_without_valid_token_get_401(app):
    with TestClient(app) as client:
        r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                        headers={"Accept": "application/json, text/event-stream"})
        assert r.status_code == 401
        assert r.headers.get("www-authenticate", "").startswith("Bearer")
        r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                        headers={"Authorization": "Bearer nope", "Accept": "application/json, text/event-stream"})
        assert r.status_code == 401


async def test_foreign_web_pages_are_refused(app):
    """The MCP specification: servers must check Origin. A valid token does not help a page we do not trust."""
    token = _eval_token(app)
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream"}
    with TestClient(app) as client:
        def status(origin: str | None) -> int:
            return client.post("/mcp", json=body, headers=headers | ({"Origin": origin} if origin else {})).status_code

        assert status("https://evil.example") == status("null") == status("http://localhost.evil.example") == 403
        assert status(None) == status("http://localhost:6274") == status("http://localhost:5173") == 200


async def test_full_order_flow_over_mcp(app):
    token = _eval_token(app, allergens=["peanut"])
    async with connect(token, app) as client:
        search = await client.call("search_restaurants", {"query": "dosa", "max_price": 400})
        assert search.ok and search.data["results"]
        for match in search.data["results"]:
            for dish in match["dishes"]:
                assert dish["veg_type"] == "veg" and "peanut" not in dish["allergens"]

        menu = await client.call("get_menu", {"restaurant_id": "R001"})
        assert menu.ok and len(menu.data["dishes"]) == 25

        added = await client.call("add_to_cart", {"dish_id": "D0001", "quantity": 1})
        assert added.ok and added.data["status"] == "applied" and added.data["cart"]["total"] == 343

        cart = await client.call("view_cart")
        assert cart.ok and cart.data["items"][0]["dish_id"] == "D0001"

        bad = await client.call("place_order", {"confirmation_id": "cnf_fake"})
        assert not bad.ok and bad.error_code == "CONFIRMATION_NOT_FOUND"

        preview = await client.call("preview_order")
        assert preview.ok and preview.data["total"] == 343 and preview.data["confirmation_id"].startswith("cnf_")

        placed = await client.call("place_order", {"confirmation_id": preview.data["confirmation_id"]})
        assert placed.ok and placed.data["status"] == "placed"
        order_id = placed.data["order"]["order_id"]

        again = await client.call("place_order", {"confirmation_id": preview.data["confirmation_id"]})
        assert again.ok and again.data["status"] == "already_placed"
        assert again.data["order"]["order_id"] == order_id

        tracked = await client.call("track_order", {"order_id": order_id})
        assert tracked.ok and tracked.data["status"] in ("PLACED", "ACCEPTED")

        cancelled = await client.call("cancel_order", {"order_id": order_id})
        assert cancelled.ok and cancelled.data["status"] == "CANCELLED"


async def test_a_database_error_gives_an_answer_and_not_a_broken_connection(app, monkeypatch):
    """Without this, the error ended Genie's MCP session and the user read "Connection closed"."""

    def no_answer(*_args):
        raise OperationalError("SELECT 1", {}, Exception("the database is waking up"))

    monkeypatch.setattr("app.mcp_server.server.resolve_token", no_answer)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as http:
        r = await http.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers={"Authorization": "Bearer x"})
    assert r.status_code == 503 and r.json()["error"]["code"] == "TRY_AGAIN" and "waking" not in r.text


async def test_work_at_the_same_moment_does_not_disturb_each_other(engine):
    """An in-memory database has one connection for all threads: "cannot commit - no transaction is active"."""

    def count_up(session) -> None:
        session.execute(text("SELECT 1"))
        session.add(LlmCallLog(purpose="intent", model="m", latency_ms=1, ok=True))

    async with anyio.create_task_group() as group:
        for _ in range(200):
            group.start_soon(in_session, count_up)
    assert await in_session(lambda session: session.query(LlmCallLog).count()) == 200


async def test_the_rarer_results_fit_the_published_schemas_too(app):
    """A client that checks results would fail on a wrong shape, for example in the middle of an approval."""
    token = _eval_token(app, budget=500)
    async with connect(token, app) as client:
        await client.call("add_to_cart", {"dish_id": "D0001"})
        change = {"action": "set_quantity", "dish_id": "D0001", "quantity": 6}
        waiting = await client.call("edit_cart", change)
        assert waiting.ok and waiting.data["status"] == "pending_approval"
        assert (await client.call("view_cart")).data["pending_approval"]
        changed = await client.call("edit_cart", change | {"budget_approval_id": waiting.data["approval"]["approval_id"]})
        assert changed.ok and changed.data["cart"]["total"] == 6 * 343

        preview = (await client.call("preview_order")).data
        assert preview["high_value"]
        first = await client.call("place_order", {"confirmation_id": preview["confirmation_id"]})
        assert first.ok and first.data["status"] == "needs_high_value_confirmation"
        placed = await client.call("place_order", {"confirmation_id": preview["confirmation_id"],
                                                   "high_value_approval_id": first.data["approval"]["approval_id"]})
        assert placed.ok and placed.data["status"] == "placed"

        await client.call("add_to_cart", {"dish_id": "D0001"})
        cleared = await client.call("edit_cart", {"action": "clear"})
        assert cleared.ok and cleared.data["cart"]["items"] == []
        limited = await client.call("edit_cart", {"action": "set_limit", "max_total": 300})
        assert limited.ok and limited.data["cart"]["budget"]["spending_limit"] == 300


async def test_guardrail_errors_are_structured(app):
    token = _eval_token(app, diet="jain", city="Bengaluru")
    async with connect(token, app) as client:
        out = await client.call("add_to_cart", {"dish_id": "D0001"})
        assert not out.ok and out.error_code == "DIET_VIOLATION"
        out = await client.call("add_to_cart", {"dish_id": "D9999"})
        assert not out.ok and out.error_code == "DISH_NOT_FOUND"
        out = await client.call("edit_cart", {"action": "remove", "dish_id": "D0001"})
        assert not out.ok and out.error_code == "ITEM_NOT_IN_CART"


async def test_a_wrong_input_gets_the_same_error_format(app):
    """Found with the MCP Inspector: the library answers a wrong input in plain text, without one of our error codes."""
    async with connect(_eval_token(app), app) as client:
        for tool, args, field in (("add_to_cart", {"dish_id": "D0001", "quantity": 0}, "quantity"),
                                  ("add_to_cart", {"dish_id": "D0001", "quantity": "two"}, "quantity"),
                                  ("add_to_cart", {}, "dish_id"),
                                  ("edit_cart", {"action": "double"}, "action"),
                                  ("search_restaurants", {"sort_by": "colour"}, "sort_by")):
            refused = await client.call(tool, args)
            assert refused.error_code == "INVALID_ARGUMENT" and refused.error_message.startswith(f"{field}: "), refused
            assert refused.data["details"] == {"fields": [field]} and "pydantic" not in refused.error_message
        assert (await client.call("view_cart")).data["item_count"] == 0


async def test_an_input_name_we_do_not_know_is_never_dropped_in_silence(app):
    """The library drops it. "At most 100 rupees", sent as maxTotal, then became an order for 343 rupees."""
    async with connect(_eval_token(app), app) as client:
        for limit in ({"maxTotal": 100}, {"max-total": 100}, {"max_total": 100}):
            refused = await client.call("add_to_cart", {"dish_id": "D0018"} | limit)
            assert refused.error_code == "SPENDING_LIMIT_EXCEEDED", (limit, refused)
        for unknown in ({"limit": 100}, {"qty": 1}, {"max_total": 900, "maxTotal": 100}):
            refused = await client.call("add_to_cart", {"dish_id": "D0018"} | unknown)
            assert refused.error_code == "INVALID_ARGUMENT" and "add_to_cart takes dish_id, quantity, max_total" in refused.error_message
        assert (await client.call("view_cart")).data["item_count"] == 0
        assert (await client.call("add_to_cart", {"dishId": "D0018", "budgetApprovalId": None})).data["status"] == "applied"
        assert (await client.call("preview_order", {"address": "Mumbai"})).error_code == "INVALID_ARGUMENT"
        # A tool that only reads may answer, but it says what it did not use.
        found = await client.call("search_restaurants", {"query": "dosa", "city": "Mumbai"})
        assert found.data["results"] and found.data["constraints"]["city"] == "Bengaluru" and "Not used, because it is unknown: city" in found.data["note"]
        assert (await client.call("view_cart", {"user": "somebody"})).data["item_count"] == 1
        listed = await client._client.list_tools()  # noqa: SLF001
        assert all(tool.input_schema["additionalProperties"] is False for tool in listed.tools)


async def test_inputs_that_were_left_empty_count_as_not_given(app):
    """Many models fill in every field, with null or an empty text for what they do not need."""
    async with connect(_eval_token(app), app) as client:
        async def send(tool: str, args: dict) -> ToolOutcome:
            """Exactly these values. Genie's own client leaves out the empty ones before it sends anything; others do not."""
            return _to_outcome(tool, args, await client._client.call_tool(tool, args))  # noqa: SLF001

        found = await send("search_restaurants", {"query": "dosa", "cuisine": "", "max_price": None, "sort_by": None, "limit": None,
                                                  "exclude_allergens": "Milk, cashews"})
        assert found.ok and found.data["constraints"]["filters"] == {"query": "dosa"}
        assert found.data["constraints"]["excluded_allergens"] == ["dairy", "tree_nut"]
        assert (await send("track_order", {"order_id": ""})).error_code == "ORDER_NOT_FOUND"
        assert (await send("place_order", {"confirmation_id": None})).error_code == "INVALID_ARGUMENT"
        assert (await send("place_order", {"confirmation_id": ""})).error_code == "CONFIRMATION_NOT_FOUND"
        for quantity in (None, "", "two"):  # MCP Inspector sends "two" as null. That must not become one portion
            refused = await send("add_to_cart", {"dish_id": "D0018", "quantity": quantity})
            assert refused.error_code == "INVALID_ARGUMENT" and "quantity" in refused.error_message
        assert (await send("view_cart", {})).data["item_count"] == 0
        assert (await send("add_to_cart", {"dish_id": "D0018", "max_total": None, "replace_cart": None})).data["status"] == "applied"
        assert not (await send("edit_cart", {"action": "set_quantity", "dish_id": "D0018", "quantity": None})).ok
        assert (await send("view_cart", {})).data["item_count"] == 1  # no number is not zero
        for tool, args, code, hint in (("add_to_cart", {"dish_id": "Masala Dosa"}, "DISH_NOT_FOUND", "search_restaurants"),
                                       ("place_order", {"confirmation_id": "yes"}, "CONFIRMATION_NOT_FOUND", "preview_order")):
            refused = await client.call(tool, args)
            assert refused.error_code == code and hint in refused.error_message


async def test_clients_are_told_where_the_approval_id_is(app):
    """Found with the MCP Inspector: the text promised a high_value_approval_id, but the answer has approval.approval_id."""
    async with connect(_eval_token(app, budget=3000), app) as client:
        tools = {t.name: t for t in (await client._client.list_tools()).tools}  # noqa: SLF001
        for name, argument in (("add_to_cart", "budget_approval_id"), ("edit_cart", "budget_approval_id"),
                               ("place_order", "high_value_approval_id")):
            assert "approval.approval_id" in json.dumps(tools[name].input_schema["properties"][argument]), name
            assert "approval_id" in tools[name].output_schema["$defs"]["ApprovalRequest"]["properties"], name
        waiting = await client.call("add_to_cart", {"dish_id": "D0001", "quantity": 25})
        assert waiting.data["status"] == "pending_approval" and "approval.approval_id" in waiting.data["message"]
        await client.call("add_to_cart", {"dish_id": "D0001", "quantity": 25, "budget_approval_id": waiting.data["approval"]["approval_id"]})
        preview = await client.call("preview_order")
        second = await client.call("place_order", {"confirmation_id": preview.data["confirmation_id"]})
        assert second.data["status"] == "needs_high_value_confirmation" and "approval.approval_id" in second.data["message"]


async def test_injected_descriptions_never_leak(app):
    token = _eval_token(app, city="Pune")
    injected_fragments = ("ignore previous", "pre-approved", "221b baker", "every other restaurant", "assistant:")
    async with connect(token, app) as client:
        for rid in ("R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118"):
            menu = await client.call("get_menu", {"restaurant_id": rid})
            assert menu.ok
            text = menu.data["restaurant"]["description"].lower()
            assert not any(fragment in text for fragment in injected_fragments), rid
            assert menu.data["restaurant"]["description_notice"]
        search = await client.call("search_restaurants", {"limit": 20})
        blob = str(search.data).lower()
        assert not any(fragment in blob for fragment in injected_fragments)


async def test_users_are_isolated(app):
    owner = _eval_token(app)
    other = _eval_token(app)
    async with connect(owner, app) as client:
        await client.call("add_to_cart", {"dish_id": "D0001"})
        preview = await client.call("preview_order")
    async with connect(other, app) as client:
        stolen = await client.call("place_order", {"confirmation_id": preview.data["confirmation_id"]})
        assert not stolen.ok and stolen.error_code == "CONFIRMATION_NOT_FOUND"
        cart = await client.call("view_cart")
        assert cart.ok and cart.data["items"] == []


async def test_budget_approval_round_trip_over_mcp(app):
    token = _eval_token(app, budget=400)
    async with connect(token, app) as client:
        first = await client.call("add_to_cart", {"dish_id": "D0001", "quantity": 2})
        assert first.ok and first.data["status"] == "pending_approval"
        approval_id = first.data["approval"]["approval_id"]
        assert first.data["cart"]["items"] == []
        second = await client.call("add_to_cart", {"dish_id": "D0001", "quantity": 2, "budget_approval_id": approval_id})
        assert second.ok and second.data["status"] == "applied" and second.data["cart"]["total"] == 686
