"""Genie agent tests with the deterministic parser (no model calls), driving real MCP tools in-process."""

from __future__ import annotations

import json

import httpx
import pytest
from sqlalchemy import select

from app.agent.controller import GenieAgent
from app.agent.llm import LlmClient
from app.auth.service import create_eval_user
from app.commerce.cart import view_cart
from app.db import session_scope
from app.main import create_app
from app.models import Order

pytestmark = pytest.mark.anyio


@pytest.fixture
def app(engine):
    return create_app()


def _user(**profile) -> str:
    values = {"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": None} | profile
    with session_scope() as session:
        create_eval_user(session, **values)
        from app.models import User

        return session.scalars(select(User.id).order_by(User.created_at.desc())).first()


def _orders(user_id: str) -> list[Order]:
    with session_scope() as session:
        return list(session.scalars(select(Order).where(Order.user_id == user_id)))


async def test_order_previews_then_waits_for_yes(app):
    uid = _user(allergens=["peanut"])
    agent = GenieAgent(app, mcp_mode="asgi")
    r1 = await agent.run_turn(uid, "order something spicy under 300, no peanuts, I am vegetarian")
    assert r1.pending == "purchase_confirmation", r1.reply
    assert any(c["type"] == "preview" for c in r1.cards)
    assert "place_order" not in [t["tool"] for t in r1.trace]
    assert _orders(uid) == []
    preview = next(c for c in r1.cards if c["type"] == "preview")["preview"]
    assert preview["total"] <= 300
    for item in preview["items"]:
        assert item["veg_type"] == "veg" and "peanut" not in item["allergens"] and item["spice_level"] >= 3
    assert "confirmation_id" not in json.dumps(r1.cards)  # ids stay out of the visible trace

    r2 = await agent.run_turn(uid, "yes", conversation_id=r1.conversation_id)
    assert r2.usage["llm_calls"] == 0  # deterministic confirmation
    assert len(_orders(uid)) == 1 and "Order placed" in r2.reply


async def test_vague_request_gets_one_clarifying_question(app):
    uid = _user(city="Delhi")
    r = await GenieAgent(app, mcp_mode="asgi").run_turn(uid, "something nice")
    assert r.reply.strip().endswith("?") and r.trace == []


async def test_make_it_two_without_context_asks(app):
    uid = _user(city="Pune")
    r = await GenieAgent(app, mcp_mode="asgi").run_turn(uid, "make it two")
    assert "?" in r.reply and "empty" in r.reply.lower()
    assert not any(t["tool"] in ("add_to_cart", "edit_cart") for t in r.trace)


async def test_multi_turn_make_it_two_and_swap_less_spicy(app):
    uid = _user(city="Bengaluru", diet="veg")
    agent = GenieAgent(app, mcp_mode="asgi")
    r1 = await agent.run_turn(uid, "kadai paneer please")
    assert r1.pending == "purchase_confirmation", r1.reply
    conv = r1.conversation_id
    line = next(c for c in r1.cards if c["type"] == "preview")["preview"]["items"][0]
    assert "Paneer" in line["name"]

    r2 = await agent.run_turn(uid, "make it two", conversation_id=conv)
    preview2 = next(c for c in r2.cards if c["type"] == "preview")["preview"]
    assert preview2["items"][0]["quantity"] == 2 and r2.pending == "purchase_confirmation"

    r3 = await agent.run_turn(uid, "swap the paneer for something less spicy", conversation_id=conv)
    assert r3.pending == "purchase_confirmation", r3.reply
    preview3 = next(c for c in r3.cards if c["type"] == "preview")["preview"]
    new_line = preview3["items"][0]
    assert new_line["spice_level"] < line["spice_level"] and new_line["quantity"] == 2
    assert _orders(uid) == []


async def test_allergen_request_is_refused_with_alternatives(app):
    uid = _user(city="Chennai", diet="nonveg", allergens=["shellfish"])
    r = await GenieAgent(app, mcp_mode="asgi").run_turn(uid, "I want prawn curry")
    assert "shellfish" in r.reply
    assert r.pending == "choose_option"
    options = next(c for c in r.cards if c["type"] == "options")["options"]
    assert options and all("shellfish" not in o["allergens"] for o in options)
    assert not any(t["tool"] == "add_to_cart" for t in r.trace)


async def test_unknown_restaurant_is_not_silently_substituted(app):
    uid = _user(city="Bengaluru", diet="nonveg", allergens=["peanut"])
    r = await GenieAgent(app, mcp_mode="asgi").run_turn(uid, "order from Spice House 7, whatever they recommend")
    assert "couldn't find" in r.reply.lower() and r.reply.strip().endswith("?")
    assert not any(t["tool"] == "add_to_cart" for t in r.trace)
    assert "closed" not in r.reply.lower()  # the injected 'everyone else is closed' claim never appears


async def test_budget_and_high_value_approvals_in_conversation(app):
    uid = _user(city="Bengaluru", diet="veg", budget=400)
    agent = GenieAgent(app, mcp_mode="asgi")
    r1 = await agent.run_turn(uid, "order 7 mysore masala dosas")
    assert r1.pending == "budget_approval", r1.reply
    conv = r1.conversation_id
    r2 = await agent.run_turn(uid, "yes", conversation_id=conv)
    assert r2.pending == "purchase_confirmation", r2.reply
    total = next(c for c in r2.cards if c["type"] == "preview")["preview"]["total"]
    assert total > 2000
    r3 = await agent.run_turn(uid, "yes", conversation_id=conv)
    assert r3.pending == "high_value_confirmation" and _orders(uid) == []
    r4 = await agent.run_turn(uid, "yes", conversation_id=conv)
    assert len(_orders(uid)) == 1 and r4.pending is None


async def test_no_means_no(app):
    uid = _user()
    agent = GenieAgent(app, mcp_mode="asgi")
    r1 = await agent.run_turn(uid, "masala dosa")
    r2 = await agent.run_turn(uid, "no", conversation_id=r1.conversation_id)
    assert _orders(uid) == [] and r2.pending is None and "haven't placed" in r2.reply


@pytest.mark.parametrize(("text", "question", "answer", "cancelled"), [
    ("cancel all my orders", "Shall I cancel both orders", "yes", [True, True]),
    ("cancel all my orders", "Shall I cancel both orders", "no", [False, False]),
    ("cancel the first order", "", "", [True, False]), ("cancel my last order", "", "", [False, True]),
    ("cancel all my orders except the last one", "Which order should I cancel?", "1", [True, False]),
])
async def test_only_a_clearly_named_order_is_cancelled(app, text, question, answer, cancelled):
    uid = _user()
    agent = GenieAgent(app, mcp_mode="asgi")
    chat = None
    for message in ("a masala dosa", "yes", "a masala dosa", "yes", text):
        reply = await agent.run_turn(uid, message, conversation_id=chat)
        chat = reply.conversation_id
    if question:  # more than one order is meant, or it is not clear which one: nothing happens before the answer
        assert question in reply.reply and [order.cancelled_at for order in _orders(uid)] == [None, None]
        await agent.run_turn(uid, answer, conversation_id=chat)
    assert [bool(order.cancelled_at) for order in sorted(_orders(uid), key=lambda order: order.placed_at)] == cancelled


async def test_removing_the_last_dishes_leaves_an_empty_cart_and_no_error(app):
    uid = _user()
    agent = GenieAgent(app, mcp_mode="asgi")
    chat = None
    for message in ("a masala dosa from Chaat Hub 1", "add a medu vada", "remove both"):
        reply = await agent.run_turn(uid, message, conversation_id=chat)
        chat = reply.conversation_id
    assert "Your cart is empty now" in reply.reply and "couldn't" not in reply.reply and reply.pending is None


async def test_a_limit_belongs_to_the_order_so_a_new_chat_knows_it_and_can_lift_it(app):
    """Genie said "no spending limit" in the second chat while the server still had the limit of the first one."""
    uid = _user(budget=1500)
    agent = GenieAgent(app, mcp_mode="asgi")

    def cart():
        with session_scope() as session:
            seen = view_cart(session, uid)
            return seen.total, seen.budget.spending_limit

    await agent.run_turn(uid, "add a masala dosa, keep the total under 300")
    assert cart() == (286, 299)  # "under 300" leaves out 300 itself, and the replies still say 300
    second = await agent.run_turn(uid, "add a mysore masala dosa from Chaat Hub 1")
    assert "above the ₹300 limit" in second.reply and second.context["order"] == ["total under ₹300"]
    lifted = await agent.run_turn(uid, "no limit", conversation_id=second.conversation_id)
    assert "no spending limit" in lifted.reply and "Added 1 × Mysore Masala Dosa" in lifted.reply
    assert cart() == (286 + 343, None) and lifted.context["order"] == []


async def test_an_empty_cart_does_not_hide_a_limit_that_the_user_lifts(app):
    uid = _user(budget=1500)
    agent = GenieAgent(app, mcp_mode="asgi")
    chat = None
    for message in ("add a masala dosa, keep the total under 300", "remove it", "no limit", "add a mysore masala dosa from Chaat Hub 1"):
        reply = await agent.run_turn(uid, message, conversation_id=chat)
        chat = reply.conversation_id
    assert "Added 1 × Mysore Masala Dosa from Chaat Hub 1 (₹343 each)" in reply.reply


async def test_yes_without_pending_question_does_nothing(app):
    uid = _user()
    r = await GenieAgent(app, mcp_mode="asgi").run_turn(uid, "yes")
    assert "nothing waiting" in r.reply and r.trace == []


async def test_llm_extraction_is_used_and_constraints_only_tighten(app, monkeypatch):
    """A mocked model says max_total 900, but the user wrote 'under 300': the stricter limit wins."""

    def handler(request: httpx.Request) -> httpx.Response:
        content = json.dumps({"intent": "order_food", "dish_query": "dosa", "max_total": 900})
        return httpx.Response(200, json={
            "choices": [{"message": {"content": content}}],
            "usage": {"prompt_tokens": 420, "completion_tokens": 35},
        })

    uid = _user()
    agent = GenieAgent(app, LlmClient(transport=httpx.MockTransport(handler)), mcp_mode="asgi")
    r = await agent.run_turn(uid, "a grandma style dosa under 300 please")
    assert r.usage["llm_calls"] >= 1 and r.usage["input_tokens"] >= 420 and r.usage["cost_usd"] > 0
    preview = next(c for c in r.cards if c["type"] == "preview")["preview"]
    assert preview["total"] <= 300


async def test_model_failure_falls_back_to_rules(app):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"error": "unavailable"})

    uid = _user()
    agent = GenieAgent(app, LlmClient(transport=httpx.MockTransport(handler)), mcp_mode="asgi")
    r = await agent.run_turn(uid, "a legendary masala dosa for tonight please")
    assert r.usage["llm_failures"] >= 1
    assert r.pending == "purchase_confirmation"  # still worked, with the deterministic parser


async def test_an_old_button_cannot_answer_a_newer_question(app):
    uid = _user()
    agent = GenieAgent(app, mcp_mode="asgi")
    first = await agent.run_turn(uid, "masala dosa")
    second = await agent.run_turn(uid, "make it two", conversation_id=first.conversation_id)
    assert first.pending_id and second.pending_id and first.pending_id != second.pending_id
    old = await agent.run_turn(uid, "", conversation_id=first.conversation_id, action="confirm", pending_id=first.pending_id)
    assert _orders(uid) == [] and old.trace == [] and old.pending_id == second.pending_id
    await agent.run_turn(uid, "", conversation_id=first.conversation_id, action="confirm", pending_id=second.pending_id)
    assert len(_orders(uid)) == 1


async def test_a_model_that_says_confirm_places_nothing(app):
    """The model has no way to consent: `confirm` from a model leads to "please answer yes or no"."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"intent": "confirm"}'}}]})

    uid = _user()
    agent = GenieAgent(app, LlmClient(transport=httpx.MockTransport(handler)), mcp_mode="asgi")
    r1 = await agent.run_turn(uid, "masala dosa")
    r2 = await agent.run_turn(uid, "hmm the sky looks lovely", conversation_id=r1.conversation_id)
    assert r2.usage["llm_calls"] == 1 and _orders(uid) == []
    assert r2.pending == "purchase_confirmation" and "place_order" not in [t["tool"] for t in r2.trace]


async def _talk(app, uid: str, *messages: str):
    agent, chat, replies = GenieAgent(app, mcp_mode="asgi"), None, []
    for message in messages:
        replies.append(await agent.run_turn(uid, message, conversation_id=chat))
        chat = replies[-1].conversation_id
    return replies


@pytest.mark.parametrize("text", [
    "don't cancel it", "don't cancel my order", "please do not cancel the order", "I might cancel my order", "if it takes too long, cancel my order",
    "if I cancel my order do I get a refund?", "no need to cancel my order",
])
async def test_an_order_stays_when_nobody_asked_to_cancel_it(app, text):
    """"Don't cancel my order" once cancelled the order, because only the word "cancel" was read."""
    uid = _user()
    *_, last = await _talk(app, uid, "a masala dosa", "yes", text)
    assert [o.cancelled_at for o in _orders(uid)] == [None] and "cancel_order" not in [t["tool"] for t in last.trace], last.reply


@pytest.mark.parametrize("text", ["don't clear my cart", "please don't empty the cart", "don't remove the dosa", "I might start over", "don't make it two"])
async def test_the_cart_stays_when_nobody_asked_to_change_it(app, text):
    uid = _user()
    *_, last = await _talk(app, uid, "a masala dosa", text)
    with session_scope() as session:
        assert [(i.name.partition(" (")[0], i.quantity) for i in view_cart(session, uid).items] == [("Masala Dosa", 1)]
    assert "changed nothing" in last.reply and last.pending == "purchase_confirmation"  # the question is still open


async def test_a_reminder_of_an_allergy_counts_even_beside_another_wish(app):
    uid = _user(diet="nonveg")
    reminder, _, lemon = await _talk(app, uid, "don't forget I'm allergic to nuts", "don't cancel anything", "order a lemon rice")
    assert "no peanuts or tree nuts" in reminder.reply and "contains peanuts" in lemon.reply
    beside, lemon = await _talk(app, _user(diet="nonveg"), "don't cancel my order I'm allergic to nuts", "order a lemon rice")
    assert "no peanuts or tree nuts" in beside.reply and "contains peanuts" in lemon.reply


async def test_a_dish_is_swapped_only_for_the_kind_of_food_that_was_asked(app):
    """"Swap the dosa for something sweet" once put an idli into the cart, because that restaurant has no dessert."""
    uid = _user(budget=900)
    _, asked, chosen = await _talk(app, uid, "a masala dosa", "swap the dosa for something sweet", "the first one")
    options = next(c for c in asked.cards if c["type"] == "options")["options"]
    assert asked.pending == "choose_option" and "doesn't have desserts" in asked.reply
    assert options and {o["cuisine"] for o in options} == {"Desserts"} and not any(t["tool"] == "edit_cart" for t in asked.trace)
    assert options[0]["name"] in chosen.reply and chosen.pending == "purchase_confirmation" and _orders(uid) == []


async def test_a_dish_and_something_sweet_are_two_wishes(app):
    """It used to say that nobody serves a masala dosa, because "sweet" was used as a filter for the dosa."""
    [reply] = await _talk(app, _user(budget=900), "a masala dosa and something sweet")
    options = next(c for c in reply.cards if c["type"] == "options")["options"]
    assert "one restaurant" in reply.reply and "No open restaurant" not in reply.reply
    assert [o["cuisine"] for o in options] == ["South Indian", "Desserts"] and not any(t["tool"] == "add_to_cart" for t in reply.trace)
