"""REST API tests: auth, profile, tokens, eval contract, chat (JSON and SSE), isolation."""

from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.main import _mount_frontend, create_app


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


def test_an_old_password_hash_still_works_and_is_replaced(client):
    """Hashes made before the cost settings were stored: "scrypt$salt$digest"."""
    import base64
    import hashlib

    from app.db import session_scope
    from app.models import User

    def stored(new: str | None = None) -> str:
        with session_scope() as session:
            user = session.query(User).filter(User.email == "asha@example.com").one()
            user.password_hash = new or user.password_hash
            return user.password_hash

    _register(client)
    assert stored().startswith("scrypt$16384$8$5$")
    salt = b"0123456789abcdef"
    digest = hashlib.scrypt(b"correct-horse", salt=salt, n=2**14, r=8, p=1, dklen=32)
    stored("scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(digest).decode())
    login = {"email": "asha@example.com", "password": "correct-horse"}
    assert client.post("/api/auth/login", json=login | {"password": "wrong-horse"}).status_code == 401
    assert client.post("/api/auth/login", json=login).status_code == 200
    assert stored().startswith("scrypt$16384$8$5$")
    assert client.post("/api/auth/login", json=login).status_code == 200


def test_health_does_not_need_the_database(client, monkeypatch):
    def broken():
        raise RuntimeError("the database is asleep")

    assert client.get("/api/health/database").json() == {"status": "ok", "restaurants": 120, "dishes": 3000}
    monkeypatch.setattr("app.db.session_factory", broken)
    assert client.get("/api/health").json()["status"] == "ok"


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
    assert history["pending"] is None and history["pending_id"] is None


def test_chat_returns_the_waiting_question_and_what_is_remembered(client):
    _register(client)
    turn = client.post("/api/chat", json={"message": "masala dosa, keep the total under 400"}).json()
    assert turn["context"]["saved"]["allergens"] == ["peanut"] and turn["context"]["order"] == ["total under ₹400"]
    conversation = turn["conversation_id"]

    saved = client.get(f"/api/conversations/{conversation}").json()  # the same after reloading the page
    assert saved["pending_id"] == turn["pending_id"] and saved["context"]["order"] == turn["context"]["order"]

    assert turn["quick_replies"] == saved["quick_replies"] == []  # the preview card has the buttons
    asked = client.post("/api/chat", json={"message": "how long will it take?", "conversation_id": conversation}).json()
    again = client.get(f"/api/conversations/{conversation}").json()
    assert asked["pending_id"] == turn["pending_id"]  # still the same question, now without a card
    assert asked["quick_replies"] == again["quick_replies"] == ["Yes", "No"]

    body = {"conversation_id": conversation, "action": "confirm", "pending_id": "from-an-old-card"}
    assert client.post("/api/chat", json=body).json()["pending_id"] == turn["pending_id"]
    assert client.get("/api/orders").json()["orders"] == []
    client.post("/api/chat", json=body | {"pending_id": turn["pending_id"]})
    assert len(client.get("/api/orders").json()["orders"]) == 1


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


# --------------------------------------------------------------------------- the web app's files


def test_the_web_app_serves_only_its_own_files(tmp_path):
    dist = tmp_path / "frontend" / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("the web app", encoding="utf-8")
    (dist / "icon.svg").write_text("<svg/>", encoding="utf-8")
    (dist / "assets" / "index-abc123.js").write_text("code", encoding="utf-8")
    (tmp_path / ".env").write_text("GROQ_API_KEY=secret", encoding="utf-8")
    web = FastAPI()
    _mount_frontend(web, str(dist))
    client = TestClient(web)
    for path in ("..%2f..%2f.env", "..%5c..%5c.env", "assets/..%2f..%2f..%2f.env", "%2e%2e/%2e%2e/.env", str(tmp_path / ".env"), "%00"):
        assert "secret" not in client.get(f"/{path}").text, path
    assert client.get("/icon.svg").text == "<svg/>"
    page = client.get("/orders")  # a page of the web app: the browser must ask again after a new version is deployed
    assert page.text == "the web app" and page.headers["cache-control"] == "no-cache"
    script = client.get("/assets/index-abc123.js")  # the name changes with the content, so it can be kept
    assert script.text == "code" and "immutable" in script.headers["cache-control"]
