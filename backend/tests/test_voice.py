"""Voice transcription endpoint, with Groq Whisper mocked (no network, no quota)."""

from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient

from app.api import routes_voice
from app.main import create_app


@pytest.fixture
def client(engine):
    with TestClient(create_app()) as c:
        c.post("/api/auth/register", json={
            "email": "voice@example.com", "password": "password123", "display_name": "V", "city": "Pune",
            "diet": "veg", "allergens": [], "default_budget": 500})
        yield c
    routes_voice.transport_override = None


def test_voice_not_configured_without_key(client):
    r = client.post("/api/voice/transcribe", files={"file": ("a.webm", b"x" * 2000, "audio/webm")})
    assert r.status_code == 503 and r.json()["error"]["code"] == "VOICE_NOT_CONFIGURED"


def test_transcription_returns_editable_text(client):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["body"] = request.content
        return httpx.Response(200, json={"text": " Chicken biryani for two "})

    routes_voice.transport_override = httpx.MockTransport(handler)
    r = client.post("/api/voice/transcribe", files={"file": ("a.webm", b"x" * 2000, "audio/webm")})
    assert r.status_code == 200 and r.json()["text"] == "Chicken biryani for two"
    assert seen["path"].endswith("/audio/transcriptions") and b"whisper-large-v3-turbo" in seen["body"]


def test_voice_rejects_bad_audio(client):
    routes_voice.transport_override = httpx.MockTransport(lambda r: httpx.Response(200, json={"text": "hi"}))
    assert client.post("/api/voice/transcribe", files={"file": ("a.txt", b"x" * 2000, "text/plain")}).status_code == 415
    assert client.post("/api/voice/transcribe", files={"file": ("a.webm", b"x" * 10, "audio/webm")}).status_code == 400


def test_transcription_failure_is_reported_not_guessed(client):
    routes_voice.transport_override = httpx.MockTransport(lambda r: httpx.Response(500, json={}))
    r = client.post("/api/voice/transcribe", files={"file": ("a.webm", b"x" * 2000, "audio/webm")})
    assert r.status_code == 502 and r.json()["error"]["code"] == "TRANSCRIPTION_FAILED"
