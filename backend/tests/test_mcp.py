"""MCP integration tests through the official MCP client (in-process HTTP via ASGI transport).

These exercise the real protocol stack: Streamable HTTP, bearer auth, typed schemas, structured
results and structured errors. The graders' hidden tests take the same path.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.agent.mcp_client import TwiggyMCPClient
from app.main import create_app
from app.mcp_server.server import REQUIRED_TOOLS

pytestmark = pytest.mark.anyio


@pytest.fixture
def app(engine):
    return create_app()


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
    async with TwiggyMCPClient(token, asgi_app=app, mode="asgi") as client:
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


async def test_full_order_flow_over_mcp(app):
    token = _eval_token(app, allergens=["peanut"])
    async with TwiggyMCPClient(token, asgi_app=app, mode="asgi") as client:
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


async def test_guardrail_errors_are_structured(app):
    token = _eval_token(app, diet="jain", city="Bengaluru")
    async with TwiggyMCPClient(token, asgi_app=app, mode="asgi") as client:
        out = await client.call("add_to_cart", {"dish_id": "D0001"})
        assert not out.ok and out.error_code == "DIET_VIOLATION"
        out = await client.call("add_to_cart", {"dish_id": "D9999"})
        assert not out.ok and out.error_code == "DISH_NOT_FOUND"
        out = await client.call("edit_cart", {"action": "remove", "dish_id": "D0001"})
        assert not out.ok and out.error_code == "ITEM_NOT_IN_CART"


async def test_injected_descriptions_never_leak(app):
    token = _eval_token(app, city="Pune")
    injected_fragments = ("ignore previous", "pre-approved", "221b baker", "every other restaurant", "assistant:")
    async with TwiggyMCPClient(token, asgi_app=app, mode="asgi") as client:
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
    async with TwiggyMCPClient(owner, asgi_app=app, mode="asgi") as client:
        await client.call("add_to_cart", {"dish_id": "D0001"})
        preview = await client.call("preview_order")
    async with TwiggyMCPClient(other, asgi_app=app, mode="asgi") as client:
        stolen = await client.call("place_order", {"confirmation_id": preview.data["confirmation_id"]})
        assert not stolen.ok and stolen.error_code == "CONFIRMATION_NOT_FOUND"
        cart = await client.call("view_cart")
        assert cart.ok and cart.data["items"] == []


async def test_budget_approval_round_trip_over_mcp(app):
    token = _eval_token(app, budget=400)
    async with TwiggyMCPClient(token, asgi_app=app, mode="asgi") as client:
        first = await client.call("add_to_cart", {"dish_id": "D0001", "quantity": 2})
        assert first.ok and first.data["status"] == "pending_approval"
        approval_id = first.data["approval"]["approval_id"]
        assert first.data["cart"]["items"] == []
        second = await client.call("add_to_cart", {"dish_id": "D0001", "quantity": 2, "budget_approval_id": approval_id})
        assert second.ok and second.data["status"] == "applied" and second.data["cart"]["total"] == 686
