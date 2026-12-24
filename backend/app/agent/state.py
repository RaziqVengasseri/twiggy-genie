"""Conversation state persisted in Postgres (conversations.state JSON).

The agent is stateless between requests: every turn loads this, works, and saves it back. It holds:
- `pending`: the ONE question currently awaiting the user's answer (a yes only ever answers this question);
- references for follow-ups ("make it two", "the second one", "swap the paneer");
- the explicit spending limit for the current order.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import ChatMessage, Conversation

PendingKind = Literal[
    "purchase_confirmation",  # waiting for "yes" to a preview
    "high_value_confirmation",  # waiting for the second "yes" above the threshold
    "budget_approval",  # waiting for approval to exceed the default budget
    "replace_cart",  # waiting for "yes" to replace another restaurant's cart
    "choose_option",  # waiting for the user to pick one of the shown options
]


class Pending(BaseModel):
    kind: PendingKind
    data: dict[str, Any] = Field(default_factory=dict)


class ConversationState(BaseModel):
    pending: Pending | None = None
    last_options: list[dict[str, Any]] = Field(default_factory=list)
    last_dish_id: str | None = None
    last_order_id: str | None = None
    active_limit: int | None = None
    in_order_flow: bool = False  # a preview was shown for this cart; re-preview after edits
    turns: int = 0


def load_or_create(session: Session, user_id: str, conversation_id: str | None) -> Conversation:
    conversation = None
    if conversation_id:
        conversation = session.scalar(
            select(Conversation).where(Conversation.id == conversation_id, Conversation.user_id == user_id)
        )
    if conversation is None:
        conversation = Conversation(user_id=user_id, state={})
        session.add(conversation)
        session.flush()
    return conversation


def read_state(conversation: Conversation) -> ConversationState:
    try:
        return ConversationState.model_validate(conversation.state or {})
    except ValueError:
        return ConversationState()


def add_message(session: Session, conversation_id: str, role: str, text: str, payload: dict | None = None) -> None:
    session.add(ChatMessage(conversation_id=conversation_id, role=role, text=text, payload=payload or {}))
