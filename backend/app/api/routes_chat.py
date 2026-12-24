"""Genie chat endpoints.

- POST /api/chat/stream : Server-Sent Events. Events: status, tool_call, tool_result, cart, cart_cleared,
                          delta (reply text chunks), message (final text + cards), done (usage), error.
- POST /api/chat        : same turn, one JSON response (used by the eval runner and simple clients).
- GET  /api/conversations[/{id}] : history.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import asdict

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.controller import GenieAgent
from app.api.deps import require_auth
from app.api.schemas import ChatIn
from app.auth.service import AuthContext
from app.commerce.errors import CommerceError
from app.config import get_settings
from app.db import get_db, session_scope
from app.logging_setup import get_logger
from app.models import ChatMessage, Conversation
from app.ratelimit import check_rate_limit
from app.timeutil import iso

router = APIRouter()
log = get_logger("chat")


def _rate_limit(user_id: str) -> None:
    with session_scope() as session:
        check_rate_limit(session, "chat", user_id, get_settings().rate_limit_chat_per_minute)


@router.post("/api/chat")
async def chat(body: ChatIn, request: Request, ctx: AuthContext = Depends(require_auth)) -> dict:
    _rate_limit(ctx.user_id)
    agent = GenieAgent(request.app)
    result = await agent.run_turn(ctx.user_id, body.message, conversation_id=body.conversation_id, action=body.action)
    return asdict(result)


@router.post("/api/chat/stream")
async def chat_stream(body: ChatIn, request: Request, ctx: AuthContext = Depends(require_auth)) -> StreamingResponse:
    _rate_limit(ctx.user_id)
    agent = GenieAgent(request.app)
    queue: asyncio.Queue[dict | None] = asyncio.Queue()

    async def emit(event: dict) -> None:
        await queue.put(event)

    async def run() -> None:
        try:
            await agent.run_turn(
                ctx.user_id, body.message, conversation_id=body.conversation_id, action=body.action, emit=emit
            )
        except CommerceError as exc:
            await queue.put({"type": "error", "code": exc.code, "message": exc.message})
        except Exception:
            log.exception("chat_stream_failed")
            await queue.put({"type": "error", "code": "INTERNAL_ERROR", "message": "Something went wrong."})
        finally:
            await queue.put(None)

    async def stream():
        task = asyncio.create_task(run())
        try:
            while True:
                event = await queue.get()
                if event is None:
                    break
                yield f"event: {event['type']}\ndata: {json.dumps(event, default=str)}\n\n"
        finally:
            await task

    return StreamingResponse(
        stream(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
    )


@router.get("/api/conversations")
def list_conversations(ctx: AuthContext = Depends(require_auth), db: Session = Depends(get_db)) -> list[dict]:
    rows = db.scalars(
        select(Conversation).where(Conversation.user_id == ctx.user_id).order_by(Conversation.updated_at.desc()).limit(30)
    ).all()
    return [{"id": c.id, "title": c.title, "updated_at": iso(c.updated_at)} for c in rows]


@router.get("/api/conversations/{conversation_id}")
def get_conversation(conversation_id: str, ctx: AuthContext = Depends(require_auth), db: Session = Depends(get_db)) -> dict:
    conversation = db.scalar(
        select(Conversation).where(Conversation.id == conversation_id, Conversation.user_id == ctx.user_id)
    )
    if conversation is None:
        raise CommerceError("CONVERSATION_NOT_FOUND", "No such conversation.", http_status=404)
    messages = db.scalars(
        select(ChatMessage).where(ChatMessage.conversation_id == conversation.id).order_by(ChatMessage.id)
    ).all()
    return {
        "id": conversation.id,
        "title": conversation.title,
        "pending": (conversation.state or {}).get("pending", {}) and conversation.state["pending"]["kind"],
        "messages": [
            {"role": m.role, "text": m.text, "cards": (m.payload or {}).get("cards", []),
             "trace": (m.payload or {}).get("trace", []), "usage": (m.payload or {}).get("usage"),
             "created_at": iso(m.created_at)}
            for m in messages
        ],
    }
