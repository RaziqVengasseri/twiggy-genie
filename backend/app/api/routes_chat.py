"""Genie chat endpoints.

- POST /api/chat/stream : Server-Sent Events. Events: status, tool_call, tool_result, cart, cart_cleared,
                          delta (reply text chunks), message (final text + cards),
                          done (usage, the waiting question, remembered context), error.
- POST /api/chat        : same turn, one JSON response (used by the eval runner and simple clients).
- GET  /api/conversations[/{id}] : history.
- GET  /api/suggestions : sentences for the start page that have an answer for this user.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import asdict

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select

from app.agent.controller import GenieAgent
from app.agent.policy import context_view
from app.agent.state import read_state
from app.agent.suggestions import suggestions
from app.api.deps import require_auth
from app.api.schemas import ChatIn
from app.auth.service import AuthContext
from app.commerce.context import load_user_context
from app.commerce.errors import CommerceError
from app.config import get_settings
from app.db import in_session, session_scope
from app.logging_setup import get_logger
from app.models import ChatMessage, Conversation
from app.ratelimit import check_rate_limit
from app.timeutil import iso

router = APIRouter()
log = get_logger("chat")
_running: set[asyncio.Task] = set()  # A turn is a task of its own, so it is finished and saved even if the reader closes the page


async def _rate_limit(user_id: str) -> None:
    await in_session(check_rate_limit, "chat", user_id, get_settings().rate_limit_chat_per_minute)


@router.post("/api/chat")
async def chat(body: ChatIn, request: Request, ctx: AuthContext = Depends(require_auth)) -> dict:
    await _rate_limit(ctx.user_id)
    agent = GenieAgent(request.app)
    result = await agent.run_turn(ctx.user_id, body.message, conversation_id=body.conversation_id, action=body.action,
                                  pending_id=body.pending_id, client_message_id=body.client_message_id)
    return asdict(result)


@router.post("/api/chat/stream")
async def chat_stream(body: ChatIn, request: Request, ctx: AuthContext = Depends(require_auth)) -> StreamingResponse:
    await _rate_limit(ctx.user_id)
    agent = GenieAgent(request.app)
    queue: asyncio.Queue[dict | None] = asyncio.Queue()

    async def emit(event: dict) -> None:
        await queue.put(event)

    async def run() -> None:
        try:
            await agent.run_turn(
                ctx.user_id, body.message, conversation_id=body.conversation_id, action=body.action,
                pending_id=body.pending_id, client_message_id=body.client_message_id, emit=emit,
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
        _running.add(task)
        task.add_done_callback(_running.discard)
        while (event := await queue.get()) is not None:
            yield f"event: {event['type']}\ndata: {json.dumps(event, default=str)}\n\n"

    return StreamingResponse(
        stream(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
    )


@router.get("/api/suggestions")
def start_page_suggestions(ctx: AuthContext = Depends(require_auth)) -> list[str]:
    with session_scope() as db:
        return suggestions(db, load_user_context(db, ctx.user_id))


@router.get("/api/conversations")
def list_conversations(ctx: AuthContext = Depends(require_auth)) -> list[dict]:
    with session_scope() as db:
        rows = db.scalars(
            select(Conversation).where(Conversation.user_id == ctx.user_id).order_by(Conversation.updated_at.desc()).limit(30)
        ).all()
        return [{"id": c.id, "title": c.title, "updated_at": iso(c.updated_at)} for c in rows]


@router.get("/api/conversations/{conversation_id}")
def get_conversation(conversation_id: str, ctx: AuthContext = Depends(require_auth)) -> dict:
    with session_scope() as db:
        conversation = db.scalar(
            select(Conversation).where(Conversation.id == conversation_id, Conversation.user_id == ctx.user_id)
        )
        if conversation is None:
            raise CommerceError("CONVERSATION_NOT_FOUND", "No such conversation.", http_status=404)
        messages = db.scalars(
            select(ChatMessage).where(ChatMessage.conversation_id == conversation.id).order_by(ChatMessage.id)
        ).all()
        state = read_state(conversation)
        last_cards = (messages[-1].payload or {}).get("cards", []) if messages else []
        return {
            "id": conversation.id,
            "title": conversation.title,
            "pending": state.pending.kind if state.pending else None,
            "pending_id": state.pending.id if state.pending else None,
            "quick_replies": state.pending.quick_replies(last_cards) if state.pending else [],
            "context": context_view(load_user_context(db, ctx.user_id), state),
            "messages": [
                {"role": m.role, "text": m.text, "cards": (m.payload or {}).get("cards", []),
                 "trace": (m.payload or {}).get("trace", []), "usage": (m.payload or {}).get("usage"),
                 "created_at": iso(m.created_at)}
                for m in messages
            ],
        }
