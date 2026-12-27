"""Messages that arrive twice, too late or at the same time, and answers that get lost on the way.

None of this may buy anything twice, buy against a rule that was told in the meantime, or lose a message.
"""

from __future__ import annotations

import asyncio
import json
from contextlib import contextmanager

import pytest
from sqlalchemy import select

from app.agent.controller import GenieAgent
from app.agent.mcp_client import TwiggyMCPClient
from app.agent.state import ConversationState
from app.auth.service import create_eval_user, issue_token
from app.commerce.cart import view_cart
from app.config import get_settings
from app.db import session_scope
from app.main import create_app
from app.models import ChatMessage, Conversation, Order, User

pytestmark = pytest.mark.anyio
SEVEN_DOSAS = "order seven mysore masala dosas from Chaat Hub 1"  # ₹2,401, so it needs a second yes
ONE_DOSA = "one regular masala dosa from Chaat Hub 1"


@pytest.fixture
def app(engine):
    return create_app()


@pytest.fixture
def agent(app):
    return GenieAgent(app, mcp_mode="asgi")


@pytest.fixture
def impatient(monkeypatch):
    """A message waits a moment only for the one before it, so a paused message is overtaken at once."""
    monkeypatch.setattr(get_settings(), "turn_wait_seconds", 0.3)


def _user(**profile) -> str:
    with session_scope() as session:
        create_eval_user(session, **({"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 5000} | profile))
        return session.scalars(select(User.id).order_by(User.created_at.desc())).first()


def _orders(user_id: str) -> list[int]:
    with session_scope() as session:
        return list(session.scalars(select(Order.total).where(Order.user_id == user_id, Order.cancelled_at.is_(None))))


def _cart(user_id: str) -> dict[str, int]:
    with session_scope() as session:
        return {line.dish_id: line.quantity for line in view_cart(session, user_id).items}


def _saved(conversation_id: str) -> tuple[ConversationState, list[str]]:
    with session_scope() as session:
        said = session.scalars(select(ChatMessage.role).where(ChatMessage.conversation_id == conversation_id).order_by(ChatMessage.id))
        return ConversationState.model_validate(session.get(Conversation, conversation_id).state), list(said)


@contextmanager
def paused(monkeypatch, tool: str):
    """Holds the first call of one tool until the test lets it go, as a slow network would."""
    reached, go_on, real = asyncio.Event(), asyncio.Event(), TwiggyMCPClient.call

    async def call(self, name, arguments=None):
        if name == tool and not reached.is_set():
            reached.set()
            await go_on.wait()
        return await real(self, name, arguments)

    monkeypatch.setattr(TwiggyMCPClient, "call", call)
    yield reached, go_on
    go_on.set()


# --------------------------------------------------------------------------- the same answer twice


@pytest.mark.parametrize("answer", [{"text": "yes"}, {"text": "", "action": "confirm"}])
async def test_the_same_yes_twice_is_one_decision(agent, answer):
    uid = _user()
    first = await agent.run_turn(uid, SEVEN_DOSAS)
    chat = {"conversation_id": first.conversation_id}
    assert first.pending == "purchase_confirmation"
    second = await agent.run_turn(uid, **answer, **chat, pending_id=first.pending_id)
    assert second.pending == "high_value_confirmation" and _orders(uid) == []
    again = await agent.run_turn(uid, **answer, **chat, pending_id=first.pending_id)
    assert (again.pending, again.pending_id, again.trace) == (second.pending, second.pending_id, []) and _orders(uid) == []
    assert "earlier question" in again.reply and "shall I place this ₹2,401 order?" in again.reply
    done = await agent.run_turn(uid, **answer, **chat, pending_id=second.pending_id)
    assert "Order placed" in done.reply and _orders(uid) == [2401]


async def test_a_button_must_say_which_question_it_answers(agent):
    uid = _user()
    first = await agent.run_turn(uid, SEVEN_DOSAS)
    for _ in range(2):
        turn = await agent.run_turn(uid, "", action="confirm", conversation_id=first.conversation_id)
        assert turn.pending_id == first.pending_id and turn.trace == [] and "Shall I place it?" in turn.reply
    assert _orders(uid) == []


@pytest.mark.parametrize("late", ["yes", "1", "the second one", "that one", "number 2 please", "the cheapest one", "no", "three please", "both"])
async def test_an_answer_to_an_old_list_does_nothing(agent, late):
    uid = _user(budget=1500)
    desserts = await agent.run_turn(uid, "Show me some desserts")
    chat = {"conversation_id": desserts.conversation_id}
    dosas = await agent.run_turn(uid, "Show me some dosas", **chat)
    assert desserts.pending == dosas.pending == "choose_option" and desserts.pending_id != dosas.pending_id
    turn = await agent.run_turn(uid, late, **chat, pending_id=desserts.pending_id)
    assert (turn.pending, turn.pending_id, turn.trace) == ("choose_option", dosas.pending_id, []) and _cart(uid) == {}
    assert (await agent.run_turn(uid, late, **chat, pending_id="")).trace == []  # a screen without any question


@pytest.mark.parametrize("on_screen", ["current", None])
async def test_an_answer_to_the_current_list_counts(agent, on_screen):
    uid = _user(budget=1500)
    chat = {"conversation_id": (await agent.run_turn(uid, "Show me some desserts")).conversation_id}
    dosas = await agent.run_turn(uid, "Show me some dosas", **chat)
    turn = await agent.run_turn(uid, "1", **chat, pending_id=dosas.pending_id if on_screen else None)
    assert turn.pending == "purchase_confirmation" and len(_cart(uid)) == 1


async def test_a_sentence_that_says_what_it_wants_needs_no_question(agent):
    uid = _user(budget=1500)
    chat = {"conversation_id": (await agent.run_turn(uid, "Show me some desserts")).conversation_id}
    old = (await agent.run_turn(uid, "Show me some dosas", **chat)).pending_id
    await agent.run_turn(uid, "Show me some idlis", **chat)
    assert (await agent.run_turn(uid, ONE_DOSA, **chat, pending_id=old)).pending == "purchase_confirmation" and _cart(uid) == {"D0008": 1}


# --------------------------------------------------------------------------- the same message twice


async def test_a_message_sent_again_is_answered_again_and_done_once(agent):
    uid = _user()
    first = await agent.run_turn(uid, ONE_DOSA, client_message_id="message-1")
    again = await agent.run_turn(uid, ONE_DOSA, client_message_id="message-1")  # the page did not even learn the conversation id
    assert (again.conversation_id, again.reply, again.cards, again.pending_id) == (first.conversation_id, first.reply, first.cards, first.pending_id)
    assert _cart(uid) == {"D0008": 1} and _saved(first.conversation_id)[1] == ["user", "assistant"]
    for _ in range(2):
        done = await agent.run_turn(uid, "yes", conversation_id=first.conversation_id, pending_id=first.pending_id, client_message_id="message-2")
        assert "Order placed!" in done.reply
    assert _orders(uid) == [286]


async def test_a_message_that_arrives_twice_at_the_same_moment_is_done_once(agent):
    uid = _user()
    one, two = await asyncio.gather(*(agent.run_turn(uid, ONE_DOSA, client_message_id="double-click") for _ in range(2)))
    assert one.conversation_id == two.conversation_id and one.reply == two.reply and _cart(uid) == {"D0008": 1}


async def test_the_id_of_a_message_belongs_to_one_user(agent):
    asha, mehul = _user(), _user()
    first = await agent.run_turn(asha, ONE_DOSA, client_message_id="message-1")
    second = await agent.run_turn(mehul, "show my cart", client_message_id="message-1")
    assert first.conversation_id != second.conversation_id and "empty" in second.reply


# --------------------------------------------------------------------------- two messages at the same time


async def test_an_allergy_stops_an_order_that_is_being_placed(agent, monkeypatch, impatient):
    uid = _user(city="Pune", budget=900)
    first = await agent.run_turn(uid, "order a paneer butter masala")
    chat = {"conversation_id": first.conversation_id}
    assert first.pending == "purchase_confirmation"
    with paused(monkeypatch, "place_order") as (reached, go_on):
        yes = asyncio.create_task(agent.run_turn(uid, "yes", **chat))
        await reached.wait()
        allergy = await agent.run_turn(uid, "I'm allergic to dairy", **chat)  # overtakes the paused yes
        go_on.set()
        late = await yes
    state, said = _saved(first.conversation_id)
    assert _orders(uid) == [] and "Order placed" not in late.reply
    assert allergy.pending == "resolve_conflict" and "contains dairy" in allergy.reply
    assert state.pending.id == allergy.pending_id == late.pending_id and state.chat.allergens == ["dairy"]
    assert said == ["user", "assistant"] + ["user", "user", "assistant", "assistant"]  # every message got its reply


async def test_an_allergy_counts_while_its_message_still_waits(agent, monkeypatch):
    uid = _user(city="Pune", budget=900)
    chat = {"conversation_id": (await agent.run_turn(uid, "order a paneer butter masala")).conversation_id}
    with paused(monkeypatch, "place_order") as (reached, go_on):
        yes = asyncio.create_task(agent.run_turn(uid, "yes", **chat))
        await reached.wait()
        allergy = asyncio.create_task(agent.run_turn(uid, "I'm allergic to dairy", **chat))
        while not _rules(uid):
            await asyncio.sleep(0.02)
        go_on.set()
        assert "Order placed" not in (await yes).reply
    assert "Noted for this chat: no dairy" in (await allergy).reply and _orders(uid) == []


async def test_a_lower_limit_counts_while_its_message_still_waits(agent, monkeypatch, impatient):
    uid = _user()
    chat = {"conversation_id": (await agent.run_turn(uid, ONE_DOSA)).conversation_id}
    with paused(monkeypatch, "place_order") as (reached, go_on):
        yes = asyncio.create_task(agent.run_turn(uid, "yes", **chat))
        await reached.wait()
        lower = await agent.run_turn(uid, "keep the total under 250", **chat)
        go_on.set()
        await yes
    assert _orders(uid) == [] and "above" in lower.reply and "₹250" in lower.reply


def _rules(user_id: str) -> list[str]:
    with session_scope() as session:
        return view_cart(session, user_id).order_rules.exclude_allergens


async def test_a_slow_search_does_not_replace_a_newer_question(agent, monkeypatch, impatient):
    uid = _user(budget=900)
    chat = {"conversation_id": (await agent.run_turn(uid, "hello")).conversation_id}
    with paused(monkeypatch, "search_restaurants") as (reached, go_on):
        search = asyncio.create_task(agent.run_turn(uid, "show me some desserts", **chat))
        await reached.wait()
        order = await agent.run_turn(uid, ONE_DOSA, **chat)
        go_on.set()
        late = await search
    assert order.pending == "purchase_confirmation" and late.pending_id == order.pending_id
    assert "earlier message" in late.reply and late.reply.endswith("Shall I place it? (yes/no)")
    assert _saved(order.conversation_id)[0].pending.id == order.pending_id and _cart(uid) == {"D0008": 1}
    assert "Order placed" in (await agent.run_turn(uid, "yes", **chat, pending_id=late.pending_id)).reply


async def test_messages_sent_together_are_worked_on_one_after_the_other(agent):
    uid = _user()
    chat = (await agent.run_turn(uid, "hello")).conversation_id
    told = ["I'm allergic to peanuts", "I'm allergic to dairy", "I'm allergic to egg", "keep the total under 400"]
    await asyncio.gather(*(agent.run_turn(uid, text, conversation_id=chat) for text in told))
    state, said = _saved(chat)
    assert sorted(state.chat.allergens) == ["dairy", "egg", "peanut"] and state.order.limit == 399 and state.turns == 5
    assert said == ["user", "assistant"] * 5


# --------------------------------------------------------------------------- answers that get lost


async def test_a_screen_that_is_gone_does_not_undo_the_order(agent):
    uid = _user(budget=900)
    first = await agent.run_turn(uid, ONE_DOSA)

    async def broken_screen(event):
        if event["type"] == "tool_result" and event["tool"] == "place_order":
            raise ConnectionError("the page was closed")

    done = await agent.run_turn(uid, "yes", conversation_id=first.conversation_id, emit=broken_screen)
    state, said = _saved(first.conversation_id)
    assert "Order placed!" in done.reply and _orders(uid) == [286]
    assert state.pending is None and len(state.placed) == 1 and said[-1] == "assistant"


async def test_after_a_failure_genie_looks_whether_the_order_exists(agent, monkeypatch):
    uid = _user(budget=900)
    first = await agent.run_turn(uid, ONE_DOSA)
    real, failed = ConversationState.remember_placed, []

    def fails_once(self, order):
        if not failed:
            failed.append(order)
            raise RuntimeError("a bug")
        real(self, order)

    monkeypatch.setattr(ConversationState, "remember_placed", fails_once)
    done = await agent.run_turn(uid, "yes", conversation_id=first.conversation_id)
    assert failed and "Order placed!" in done.reply and "nothing was ordered" not in done.reply and _orders(uid) == [286]


@pytest.mark.parametrize("broken", ["always", "once"])
async def test_a_lost_answer_of_the_order_system_is_never_guessed(agent, monkeypatch, broken):
    """The order went through, but its answer did not arrive. Asking again with the same confirmation can't order twice."""
    uid = _user(budget=900)
    chat = {"conversation_id": (await agent.run_turn(uid, ONE_DOSA)).conversation_id}
    real, lost = TwiggyMCPClient.call, []

    async def call(self, name, arguments=None):
        outcome = await real(self, name, arguments)
        if name == "place_order" and (broken == "always" or not lost):
            lost.append(name)
            outcome.ok, outcome.error_code, outcome.data = False, "MCP_CALL_FAILED", {}
        return outcome

    monkeypatch.setattr(TwiggyMCPClient, "call", call)
    turn = await agent.run_turn(uid, "yes", **chat)
    if broken == "always":
        assert "can't see whether your order went through" in turn.reply and turn.pending == "purchase_confirmation"
        monkeypatch.setattr(TwiggyMCPClient, "call", real)
        turn = await agent.run_turn(uid, "yes", **chat)
    assert "already placed" in turn.reply and _orders(uid) == [286]


async def test_a_closed_page_does_not_stop_the_work(app, agent):
    """The browser goes away after the first event. The order is still placed once, and saved in the chat."""
    uid = _user(budget=900)
    first = await agent.run_turn(uid, ONE_DOSA)
    with session_scope() as session:
        token = issue_token(session, uid, "eval")
    body = json.dumps({"message": "yes", "conversation_id": first.conversation_id, "pending_id": first.pending_id}).encode()
    got_something = asyncio.Event()
    requests = [{"type": "http.request", "body": body, "more_body": False}]

    async def receive():
        if requests:
            return requests.pop()
        await got_something.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.body" and message.get("body"):
            got_something.set()

    scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"}, "http_version": "1.1", "method": "POST", "scheme": "http",
             "path": "/api/chat/stream", "raw_path": b"/api/chat/stream", "query_string": b"", "root_path": "", "client": ("test", 1), "server": ("test", 80),
             "headers": [(b"content-type", b"application/json"), (b"authorization", f"Bearer {token}".encode()), (b"host", b"test")]}
    await app(scope, receive, send)
    for _ in range(200):
        if len(_saved(first.conversation_id)[1]) == 4:
            break
        await asyncio.sleep(0.05)
    state, said = _saved(first.conversation_id)
    assert said == ["user", "assistant"] * 2 and _orders(uid) == [286] and state.pending is None and state.placed
