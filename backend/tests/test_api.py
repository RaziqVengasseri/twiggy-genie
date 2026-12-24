"""REST API tests: auth, profile, tokens, eval contract, chat (JSON and SSE), isolation."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.fixture
def client(engine):
    with TestClient(create_app()) as c:
        yield c


def _register(client, email="asha@example.com", **overrides):
    body = {"email": email, "password": "correct-horse", "display_name": "Asha", "city": "bengaluru",
            "address_line": "12 MG Road", "diet": "vegetarian", "allergens": ["Peanuts"], "default_budget": 500}
    body.update(overrides)
    return client.post("/api/auth/register", json=body)


def test_register_login_logout_and_profile(client):
    r = _register(client)
    assert r.status_code == 201, r.text
    me = r.json()
    assert me["profile"]["city"] == "Bengaluru" and me["profile"]["diet"] == "veg"
    assert me["profile"]["allergens"] == ["peanut"] and me["profile"]["location_is_approximate"] is True
    assert "twiggy_session" in client.cookies

    assert client.get("/api/auth/me").status_code == 200
    r = client.put("/api/profile", json={"city": "Bengaluru", "diet": "jain", "allergens": ["gluten", "sesame"],
                                         "default_budget": 800, "address_line": "Flat 4"})
    assert r.status_code == 200
    assert r.json()["profile"]["unverifiable_allergens"] == ["sesame"]

    assert client.post("/api/auth/logout").status_code == 204
    assert client.get("/api/auth/me").status_code == 401
    r = client.post("/api/auth/login", json={"email": "asha@example.com", "password": "wrong-password"})
    assert r.status_code == 401 and r.json()["error"]["code"] == "INVALID_CREDENTIALS"
    r = client.post("/api/auth/login", json={"email": "ASHA@example.com", "password": "correct-horse"})
    assert r.status_code == 200


def test_register_validation(client):
    assert _register(client).status_code == 201
    assert _register(client).status_code == 409  # same email
    r = _register(client, email="b@example.com", city="Kolkata")
    assert r.status_code == 400 and r.json()["error"]["code"] == "INVALID_PROFILE"
    r = _register(client, email="c@example.com", password="short")
    assert r.status_code == 422


def test_eval_token_contract(client):
    r = client.post("/api/eval/token", json={"diet": "eggetarian", "allergens": ["peanut"], "city": "Mumbai", "budget": 500})
    assert r.status_code == 200 and list(r.json()) == ["token"]
    token = r.json()["token"]
    assert client.get("/api/cart", headers={"Authorization": f"Bearer {token}"}).status_code == 200
    assert client.post("/api/eval/token", json={"diet": "keto", "allergens": [], "city": "Mumbai"}).status_code == 422
    r2 = client.post("/api/eval/token", json={"diet": "veg", "allergens": [], "city": "Mumbai"})
    assert r2.json()["token"] != token  # a fresh user each time


def test_personal_tokens_create_use_and_revoke(client):
    _register(client)
    created = client.post("/api/tokens", json={"label": "Claude Desktop"})
    assert created.status_code == 201
    token = created.json()["token"]
    assert token.startswith("twg_pat_")
    listed = client.get("/api/tokens").json()
    assert listed[0]["label"] == "Claude Desktop" and listed[0].get("token") is None
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream"}
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}
    assert client.post("/mcp", json=init, headers=headers).status_code == 200
    assert client.delete(f"/api/tokens/{created.json()['id']}").status_code == 204
    assert client.post("/mcp", json=init, headers=headers).status_code == 401


def test_chat_json_and_sse_stream(client):
    _register(client)
    r = client.post("/api/chat", json={"message": "masala dosa please"})
    assert r.status_code == 200, r.text
    turn = r.json()
    assert turn["pending"] == "purchase_confirmation" and turn["trace"]

    events = []
    with client.stream("POST", "/api/chat/stream", json={"message": "yes", "conversation_id": turn["conversation_id"]}) as s:
        assert s.headers["content-type"].startswith("text/event-stream")
        for line in s.iter_lines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
    types = [e["type"] for e in events]
    assert "tool_call" in types and "tool_result" in types and "delta" in types and types[-1] == "done"
    final = next(e for e in events if e["type"] == "message")
    assert "Order placed" in final["text"]
    assert client.get("/api/orders").json()["orders"]

    history = client.get(f"/api/conversations/{turn['conversation_id']}").json()
    assert [m["role"] for m in history["messages"]] == ["user", "assistant", "user", "assistant"]


def test_users_cannot_read_each_others_data(client):
    _register(client)
    turn = client.post("/api/chat", json={"message": "masala dosa please"}).json()
    client.post("/api/chat", json={"message": "yes", "conversation_id": turn["conversation_id"]})
    order_id = client.get("/api/orders").json()["orders"][0]["order_id"]
    client.post("/api/auth/logout")
    _register(client, email="other@example.com")
    assert client.get(f"/api/orders/{order_id}").status_code == 404
    assert client.get(f"/api/conversations/{turn['conversation_id']}").status_code == 404
    assert client.get("/api/orders").json()["orders"] == []
