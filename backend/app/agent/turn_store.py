"""Between the database and a turn: who may work on a conversation, what a turn starts with, and what it leaves behind.

Three promises are kept here:
- One message at a time. Two messages of one chat would start from the same memory, and the one that finishes last would erase
  what the other one learned. So a turn takes the conversation, and the next message waits. A turn that takes too long is
  overtaken: it may still finish its reply, but the memory belongs to the later message.
- The same message sent twice (`client_message_id`) is done once and answered twice.
- The cart belongs to the account, so every turn starts with the cart, the limit and the rules as they are now.

No database lock is held while a turn works. It waits for tools and for a model, and the tools need the database themselves.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from app.agent import policy, vocabulary
from app.agent.state import ConversationState, read_state
from app.auth.service import issue_agent_token
from app.commerce.cart import cart_view, get_or_create_cart
from app.commerce.context import UserContext, load_user_context
from app.models import ChatMessage, Conversation
from app.timeutil import utcnow

TURN_MAY_TAKE = timedelta(seconds=60)  # the longest a function may run on Vercel. After that nobody is working on it any more


@dataclass
class TurnResult:
    conversation_id: str
    reply: str
    cards: list[dict[str, Any]] = field(default_factory=list)
    trace: list[dict[str, Any]] = field(default_factory=list)
    usage: dict[str, Any] = field(default_factory=dict)
    pending: str | None = None
    pending_id: str | None = None  # send it back with the answer, so it can only answer this question
    quick_replies: list[str] = field(default_factory=list)
    intent: dict[str, Any] | None = None
    context: dict[str, Any] = field(default_factory=dict)  # what Genie keeps in mind, by lifetime

    def with_question(self, user: UserContext, state: ConversationState) -> TurnResult:
        """Add the question that waits for an answer now, and what Genie keeps in mind."""
        waiting = state.pending
        self.pending, self.pending_id = (waiting.kind, waiting.id) if waiting else (None, None)
        self.quick_replies = waiting.quick_replies(self.cards) if waiting else []
        self.context = policy.context_view(user, state)
        return self


@dataclass
class OpenTurn:
    conversation_id: str
    state: ConversationState
    user: UserContext
    token: str
    elsewhere: policy.ActiveRules  # what was told outside this chat since its last message


def open_turn(session: Session, user_id: str, conversation_id: str | None, shown: str, turn_id: str, client_key: str | None,
              told: dict[str, Any] | None, overtake: bool) -> OpenTurn | TurnResult | None:
    """Take the conversation, store the message and load what counts now.

    None: another message is still being worked on. A result: this very message was answered before.
    """
    vocabulary.load(session)
    before = session.scalar(select(ChatMessage).where(ChatMessage.client_key == client_key)) if client_key else None
    if before is not None:
        answer = _answer_to(session, before)
        if answer is not None:
            return _again(session, user_id, answer)
        conversation_id, overtake = before.conversation_id, False  # its first try may still be running
    conversation = _take(session, user_id, conversation_id, turn_id, overtake=overtake)
    if conversation is None:
        return None
    if before is None:
        session.add(ChatMessage(conversation_id=conversation.id, role="user", text=shown, payload={"turn": turn_id}, client_key=client_key))
    else:
        before.payload = {"turn": turn_id}
    state, user = read_state(conversation), load_user_context(session, user_id)
    if state.turns == 0:
        conversation.title = shown[:60] or conversation.title
    cart = cart_view(session, user, get_or_create_cart(session, user_id))
    elsewhere = policy.meet_the_cart(user, state, cart.model_dump(mode="json"), told)
    return OpenTurn(conversation.id, state, user, issue_agent_token(session, user_id), elsewhere)


def save_turn(session: Session, turn_id: str, user: UserContext, state: ConversationState, result: TurnResult) -> TurnResult:
    """Store the reply and the memory, and give the conversation free for the next message."""
    conversation = session.get(Conversation, result.conversation_id, with_for_update=True, populate_existing=True)
    assert conversation is not None
    if conversation.turn_id == turn_id:
        conversation.turn_id = conversation.turn_until = None
    else:  # overtaken: the later message has gone on, and its question is the one that counts
        newest = read_state(conversation)
        newest.chat.add(state.chat)
        for order in state.placed:
            if order not in newest.placed:
                newest.remember_placed(order)
        state, question = newest, newest.pending.question if newest.pending else ""
        result.reply = f"This answers your earlier message: {result.reply}" + (f"\n\n{question}" if question else "")
    conversation.state = state.model_dump(mode="json")
    session.add(ChatMessage(conversation_id=conversation.id, role="assistant", text=result.reply,
                            payload={"turn": turn_id, "cards": result.cards, "trace": result.trace, "usage": result.usage}))
    return result.with_question(user, state)


def _take(session: Session, user_id: str, conversation_id: str | None, turn_id: str, *, overtake: bool) -> Conversation | None:
    """Reserve the conversation in one statement, so two messages can never both get it. An unknown id starts a new conversation."""
    now = utcnow()
    this_one = (Conversation.id == conversation_id, Conversation.user_id == user_id)
    free = or_(Conversation.turn_id.is_(None), Conversation.turn_until < now, overtake)
    reserved = {"turn_id": turn_id, "turn_until": now + TURN_MAY_TAKE}
    if conversation_id:
        if session.execute(update(Conversation).where(*this_one, free).values(reserved)).rowcount:
            return session.scalar(select(Conversation).where(*this_one).execution_options(populate_existing=True))
        if session.scalar(select(Conversation.id).where(*this_one)):
            return None
    conversation = Conversation(user_id=user_id, state={}, **reserved)
    session.add(conversation)
    session.flush()
    return conversation


def _answer_to(session: Session, message: ChatMessage) -> ChatMessage | None:
    later = select(ChatMessage).where(ChatMessage.conversation_id == message.conversation_id, ChatMessage.role == "assistant",
                                      ChatMessage.id > message.id).order_by(ChatMessage.id)
    return next((reply for reply in session.scalars(later) if reply.payload.get("turn") == message.payload.get("turn")), None)


def _again(session: Session, user_id: str, answer: ChatMessage) -> TurnResult:
    conversation = session.get(Conversation, answer.conversation_id)
    assert conversation is not None
    saved = answer.payload
    result = TurnResult(conversation.id, answer.text, saved.get("cards", []), saved.get("trace", []), saved.get("usage", {}))
    return result.with_question(load_user_context(session, user_id), read_state(conversation))
