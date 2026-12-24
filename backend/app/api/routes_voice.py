"""Voice ordering, step 1: push-to-talk audio -> text with Groq Whisper (whisper-large-v3-turbo).

The transcript goes back to the browser, where the user can correct it before sending it through the normal
text workflow. Voice therefore reuses every guardrail and confirmation; a misheard word can't place an order.
"""

from __future__ import annotations

import time

import httpx
from fastapi import APIRouter, Depends, File, UploadFile

from app.api.deps import require_auth
from app.auth.service import AuthContext
from app.commerce.errors import CommerceError
from app.config import get_settings
from app.db import session_scope
from app.logging_setup import get_logger
from app.models import LlmCallLog
from app.ratelimit import check_rate_limit

router = APIRouter()
log = get_logger("voice")
_ALLOWED_TYPES = ("audio/webm", "audio/ogg", "audio/mpeg", "audio/mp4", "audio/wav", "audio/x-wav", "audio/m4a")

# Tests replace this with httpx.MockTransport so no real API is called.
transport_override: httpx.AsyncBaseTransport | None = None


@router.post("/api/voice/transcribe")
async def transcribe(file: UploadFile = File(...), ctx: AuthContext = Depends(require_auth)) -> dict:
    settings = get_settings()
    if not settings.llm_api_key and transport_override is None:
        raise CommerceError(
            "VOICE_NOT_CONFIGURED", "Voice input needs GROQ_API_KEY on the server. You can still type.", http_status=503
        )
    with session_scope() as session:
        check_rate_limit(session, "voice", ctx.user_id, settings.rate_limit_voice_per_minute)
    content_type = (file.content_type or "").split(";")[0].strip().lower()
    if content_type and content_type not in _ALLOWED_TYPES:
        raise CommerceError("UNSUPPORTED_AUDIO", f"Unsupported audio type {content_type}.", http_status=415)
    audio = await file.read(settings.stt_max_upload_bytes + 1)
    if len(audio) > settings.stt_max_upload_bytes:
        raise CommerceError("AUDIO_TOO_LARGE", "Please keep voice messages short (under about a minute).", http_status=413)
    if len(audio) < 500:
        raise CommerceError("AUDIO_TOO_SHORT", "That recording was too short.", http_status=400)

    started = time.perf_counter()
    error = None
    text = ""
    try:
        async with httpx.AsyncClient(
            base_url=settings.llm_base_url, timeout=30.0, transport=transport_override,
            headers={"Authorization": f"Bearer {settings.llm_api_key or 'test'}"},
        ) as client:
            response = await client.post(
                "/audio/transcriptions",
                files={"file": (file.filename or "speech.webm", audio, content_type or "audio/webm")},
                data={"model": settings.stt_model, "response_format": "json", "temperature": "0"},
            )
            response.raise_for_status()
            text = (response.json().get("text") or "").strip()
    except (httpx.HTTPError, ValueError) as exc:
        error = f"{type(exc).__name__}: {str(exc)[:150]}"
        log.warning("transcription_failed %s", error)
    latency = int((time.perf_counter() - started) * 1000)
    with session_scope() as session:
        session.add(LlmCallLog(user_id=ctx.user_id, purpose="transcription", model=settings.stt_model,
                               latency_ms=latency, ok=error is None, error=error))
    if error:
        raise CommerceError("TRANSCRIPTION_FAILED", "I couldn't transcribe that. Please try again or type.", http_status=502)
    return {"text": text, "duration_ms": latency}
