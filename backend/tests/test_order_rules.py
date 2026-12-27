"""The rules of one order: an allergy, a diet or a limit that was told while ordering, not saved in the profile.

They are kept with the cart on the server. So they hold in every chat, on the cart page and for every MCP client, and they end
with the order, when the cart is cleared, or when nobody touched an empty cart for an hour.
"""

from __future__ import annotations

import json
from datetime import timedelta

import httpx
import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, select, text, update

from alembic import command
from app.agent.controller import GenieAgent
from app.agent.intent import INTENT_SCHEMA
from app.agent.llm import LlmClient
from app.api.routes_meta import missing_columns
from app.auth.service import create_eval_user, issue_token
from app.commerce import cart as cart_svc
from app.commerce import catalog, orders
from app.commerce.cart import NEW_ORDER_AFTER
from app.commerce.catalog import SearchFilters
from app.commerce.errors import CommerceError
from app.config import BACKEND_DIR
from app.db import session_scope
from app.main import create_app
from app.models import Base, Cart, Dish, Order, User
from app.timeutil import utcnow
from tests.conftest import make_user
from tests.test_mcp import connect

DOSA, RICE, UPMA, VADA = "D0008", "D0015", "D0009", "D0007"  # Chaat Hub 1: ₹286, ₹286 with peanuts, ₹228, ₹286


def _code(call, *args, **kwargs) -> str:
    with pytest.raises(CommerceError) as exc:
        call(*args, **kwargs)
    return exc.value.code


def _told(db, uid) -> tuple[int | None, str | None, list[str]]:
    cart = cart_svc.view_cart(db, uid)
    return cart.budget.spending_limit, cart.order_rules.diet, cart.order_rules.exclude_allergens


# --------------------------------------------------------------------------- one cart, one set of rules


def test_rules_only_add_up(db):
    uid = make_user(db, diet="nonveg", budget=5000)
    cart_svc.edit_cart(db, uid, "add_rules", diet="veg", exclude_allergens=["Peanuts"])
    cart_svc.edit_cart(db, uid, "add_rules", diet="nonveg", exclude_allergens=["dairy"])
    assert _told(db, uid) == (None, "veg", ["peanut", "dairy"])
    cart_svc.edit_cart(db, uid, "add_rules", diet="jain")
    assert _told(db, uid) == (None, "jain", ["peanut", "dairy"])
    for wrong in ({}, {"exclude_allergens": []}, {"exclude_allergens": ["none"]}):
        assert _code(cart_svc.edit_cart, db, uid, "add_rules", **wrong) == "INVALID_ARGUMENT"
    # A rule is a step of its own. As a part of another change it would be easy to overlook.
    assert _code(cart_svc.edit_cart, db, uid, "clear", exclude_allergens=["soy"]) == "INVALID_ARGUMENT"
    assert _code(cart_svc.edit_cart, db, uid, "set_limit", max_total=300, diet="veg") == "INVALID_ARGUMENT"


def test_a_rule_closes_every_way_into_the_cart(db):
    uid = make_user(db, budget=5000)
    cart_svc.add_to_cart(db, uid, UPMA)
    cart_svc.edit_cart(db, uid, "add_rules", exclude_allergens=["peanut"])
    assert _code(cart_svc.add_to_cart, db, uid, RICE) == "ALLERGEN_VIOLATION"
    assert _code(cart_svc.edit_cart, db, uid, "replace", dish_id=UPMA, new_dish_id=RICE) == "ALLERGEN_VIOLATION"
    user = cart_svc.order_context(db, uid)
    found = catalog.search(db, user, SearchFilters(query="lemon rice"))
    assert found.results and all("peanut" not in dish.allergens for match in found.results for dish in match.dishes)
    menu = {dish.id: dish for dish in catalog.get_menu(db, user, db.get(Dish, RICE).restaurant_id).dishes}
    assert "contains peanut" in menu[RICE].blocked_reasons[0] and not menu[UPMA].blocked_reasons


def test_a_broken_rule_ends_every_open_question(db):
    """R08 and R09 of the second report: another chat bought the rice after "no peanuts"."""
    uid = make_user(db, budget=300)
    cart_svc.add_to_cart(db, uid, RICE)
    preview = orders.preview_order(db, uid)
    asked = cart_svc.edit_cart(db, uid, "set_quantity", dish_id=RICE, quantity=2)
    assert asked.status == "pending_approval"
    out = cart_svc.edit_cart(db, uid, "add_rules", exclude_allergens=["peanut"])
    assert "contains peanut" in out.message and out.cart.total == 286 and out.cart.pending_approval is None
    assert _code(orders.place_order, db, uid, preview.confirmation_id) == "CONFIRMATION_INVALIDATED"
    assert _code(orders.preview_order, db, uid) == "ALLERGEN_VIOLATION"
    assert _code(cart_svc.edit_cart, db, uid, "set_quantity", dish_id=RICE, quantity=2,
                 budget_approval_id=asked.approval.approval_id) == "ALLERGEN_VIOLATION"
    assert cart_svc.edit_cart(db, uid, "replace", dish_id=RICE, new_dish_id=UPMA).cart.total == 228  # the way out stays open
    assert orders.preview_order(db, uid).total == 228


def test_a_rule_that_everything_follows_keeps_the_open_question(db):
    uid = make_user(db, budget=5000)
    cart_svc.add_to_cart(db, uid, UPMA)
    preview = orders.preview_order(db, uid)
    cart_svc.edit_cart(db, uid, "add_rules", exclude_allergens=["peanut"])
    assert orders.place_order(db, uid, preview.confirmation_id).status == "placed"


def test_the_order_is_checked_again_when_it_is_placed(db):
    """Whatever wrote the rule, and even if it forgot the preview: a dish that breaks it is never sent to the kitchen."""
    uid = make_user(db, budget=5000)
    cart_svc.add_to_cart(db, uid, RICE)
    preview = orders.preview_order(db, uid)
    db.execute(update(Cart).where(Cart.user_id == uid).values(order_rules={"diet": None, "exclude_allergens": ["peanut"]})
               .execution_options(synchronize_session=False))
    db.expire_all()
    assert _code(orders.place_order, db, uid, preview.confirmation_id) == "ALLERGEN_VIOLATION"
    assert db.scalars(select(Order).where(Order.user_id == uid)).all() == []


@pytest.mark.parametrize("end", ["placed", "cleared"])
def test_the_rules_end_with_the_order(db, end):
    uid = make_user(db, budget=5000)
    cart_svc.edit_cart(db, uid, "add_rules", diet="jain", exclude_allergens=["peanut"])
    cart_svc.add_to_cart(db, uid, "D0013", max_total=300)
    assert _told(db, uid) == (300, "jain", ["peanut"])
    if end == "placed":
        orders.place_order(db, uid, orders.preview_order(db, uid).confirmation_id)
    else:
        cart_svc.edit_cart(db, uid, "clear")
    assert _told(db, uid) == (None, None, [])
    assert cart_svc.add_to_cart(db, uid, RICE).cart.total == 286


@pytest.mark.parametrize(("dish", "minutes", "counts"), [(None, 59, True), (None, 61, False), (UPMA, 600, True)])
def test_an_empty_cart_forgets_after_an_hour(db, dish, minutes, counts):
    """"No peanuts today" must not surprise anybody next week. A cart with a dish in it is still the same order."""
    uid = make_user(db, budget=5000)
    cart_svc.edit_cart(db, uid, "add_rules", exclude_allergens=["peanut"])
    cart_svc.edit_cart(db, uid, "set_limit", max_total=600)
    if dish:
        cart_svc.add_to_cart(db, uid, dish)
    db.execute(update(Cart).where(Cart.user_id == uid).values(updated_at=utcnow() - timedelta(minutes=minutes)).execution_options(synchronize_session=False))
    db.expire_all()
    assert _told(db, uid) == ((600, None, ["peanut"]) if counts else (None, None, []))
    if counts:
        assert _code(cart_svc.add_to_cart, db, uid, RICE) == "ALLERGEN_VIOLATION"
    else:
        assert cart_svc.add_to_cart(db, uid, RICE, quantity=3).cart.total == 858
    assert timedelta(hours=1) == NEW_ORDER_AFTER


def test_a_change_never_raises_a_limit(db):
    """R01, R02, R06 and R07: an older chat still knew "under 900" and undid the newer "400"."""
    uid = make_user(db, budget=5000)
    cart_svc.add_to_cart(db, uid, DOSA, max_total=899)
    cart_svc.edit_cart(db, uid, "set_limit", max_total=400)
    with pytest.raises(CommerceError) as exc:
        cart_svc.add_to_cart(db, uid, VADA, max_total=899)
    assert exc.value.code == "SPENDING_LIMIT_EXCEEDED" and exc.value.details["limit"] == 400 and "set_limit" in exc.value.details["hint"]
    assert _code(cart_svc.edit_cart, db, uid, "set_quantity", dish_id=DOSA, quantity=2, max_total=899) == "SPENDING_LIMIT_EXCEEDED"
    out = cart_svc.edit_cart(db, uid, "replace", dish_id=DOSA, new_dish_id=UPMA, max_total=300)
    assert (out.cart.total, out.cart.budget.spending_limit) == (228, 300)  # tighter is always possible
    out = cart_svc.edit_cart(db, uid, "set_limit", max_total=900)  # the user said a new amount: a step of its own
    assert out.cart.budget.spending_limit == 900 and cart_svc.add_to_cart(db, uid, VADA).cart.total == 514


def test_a_change_decided_on_an_older_cart_changes_nothing(db):
    uid = make_user(db, budget=5000)
    seen = cart_svc.add_to_cart(db, uid, DOSA).cart.version
    newer = cart_svc.add_to_cart(db, uid, VADA).cart
    for change in ({"action": "set_quantity", "dish_id": DOSA, "quantity": 3}, {"action": "remove", "dish_id": VADA}, {"action": "clear"},
                   {"action": "set_limit", "max_total": 2000}, {"action": "add_rules", "diet": "jain"}):
        assert _code(cart_svc.edit_cart, db, uid, **change, cart_version=seen) == "CART_CONFLICT"
    assert cart_svc.view_cart(db, uid) == newer
    assert cart_svc.edit_cart(db, uid, "remove", dish_id=VADA, cart_version=newer.version).cart.total == 286


def test_tracking_names_the_other_orders_that_are_on_their_way(db):
    uid, other = make_user(db, budget=5000), make_user(db, budget=5000)
    placed = []
    for user, dish in ((uid, DOSA), (uid, RICE), (uid, VADA), (other, UPMA)):
        cart_svc.add_to_cart(db, user, dish)
        placed.append(orders.place_order(db, user, orders.preview_order(db, user).confirmation_id).order.order_id)
    dosa, rice, vada, _ = placed
    latest = orders.track_order(db, uid)
    assert latest.order_id == vada and [o.order_id for o in latest.other_active_orders] == [rice, dosa]
    assert latest.other_active_orders[0].items[0].name == "Lemon Rice (Special)" and latest.other_active_orders[0].cancellable
    orders.cancel_order(db, uid, rice)
    db.execute(update(Order).where(Order.id == dosa).values(delivered_at=utcnow() - timedelta(minutes=1)))
    assert orders.track_order(db, uid).other_active_orders == [] and orders.track_order(db, uid, rice).other_active_orders[0].order_id == vada


# --------------------------------------------------------------------------- the same rules from outside


def test_the_cart_page_does_not_overwrite_a_newer_cart(engine):
    with TestClient(create_app()) as client:
        token = client.post("/api/eval/token", json={"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 5000}).json()["token"]
        client.headers["Authorization"] = f"Bearer {token}"
        shown = client.post("/api/cart/items", json={"dish_id": DOSA}).json()["cart"]
        client.post("/api/cart/items", json={"dish_id": UPMA})
        late = client.post("/api/cart/edit", json={"action": "set_quantity", "dish_id": DOSA, "quantity": 4, "cart_version": shown["version"]})
        assert late.status_code == 400 and late.json()["error"]["code"] == "CART_CONFLICT"
        now = client.get("/api/cart").json()
        assert now["total"] == 514 and now["order_rules"] == {"diet": None, "exclude_allergens": []}
        done = client.post("/api/cart/edit", json={"action": "remove", "dish_id": UPMA, "cart_version": now["version"]})
        assert done.status_code == 200 and done.json()["cart"]["total"] == 286


@pytest.mark.anyio
async def test_every_mcp_client_sees_and_keeps_the_rules(engine):
    app = create_app()
    with session_scope() as session:
        create_eval_user(session, diet="veg", allergens=[], city="Bengaluru", budget=5000)
        uid = session.scalars(select(User.id).order_by(User.created_at.desc())).first()
        tokens = [issue_token(session, uid, "eval") for _ in range(2)]
    async with connect(tokens[0], app) as one:
        told = await one.call("edit_cart", {"action": "add_rules", "exclude_allergens": ["peanut"]})
        assert told.ok and told.data["cart"]["order_rules"] == {"diet": None, "exclude_allergens": ["peanut"]}
        assert (await one.call("edit_cart", {"action": "set_limit", "max_total": 400})).ok
    async with connect(tokens[1], app) as two:
        cart = (await two.call("view_cart")).data
        assert cart["order_rules"]["exclude_allergens"] == ["peanut"] and cart["budget"]["spending_limit"] == 400
        assert (await two.call("add_to_cart", {"dish_id": RICE})).error_code == "ALLERGEN_VIOLATION"
        assert (await two.call("add_to_cart", {"dish_id": DOSA, "quantity": 2, "max_total": 900})).error_code == "SPENDING_LIMIT_EXCEEDED"
        found = await two.call("search_restaurants", {"query": "lemon rice"})
        assert all("peanut" not in dish["allergens"] for match in found.data["results"] for dish in match["dishes"])
        late = await two.call("edit_cart", {"action": "clear", "cart_version": cart["version"] - 1})
        assert late.error_code == "CART_CONFLICT"


# --------------------------------------------------------------------------- what Genie makes of them

# (in the cart, what the person answers to "Shall I place it?", what every order that is placed after the next yes must keep)
CONDITIONS = [
    ("One regular masala dosa from Chaat Hub 1", "Yes, only if it's less than ₹250", lambda order: order.total < 250),  # it costs ₹286
    ("One regular masala dosa from Chaat Hub 1", "sure, but it has to be less than 250", lambda order: order.total < 250),
    ("One regular masala dosa from Chaat Hub 1", "the dosa is ok, just nothing above 250", lambda order: order.total <= 250),
    ("One regular masala dosa from Chaat Hub 1", "one masala dosa under 250 only", lambda order: order.total < 250),
    ("One regular masala dosa from Chaat Hub 1", "go ahead if you can get it down to 250", lambda order: order.total <= 250),
    ("One regular masala dosa from Chaat Hub 1", "I would rather pay 250", lambda order: order.total <= 250),
    ("One regular masala dosa from Chaat Hub 1", "sure, but it has to be here in 20 minutes", lambda order: order.eta_minutes <= 20),  # it needs 57
    ("One regular masala dosa from Chaat Hub 1", "the dosa is ok, just not later than 20 minutes", lambda order: order.eta_minutes <= 20),
    ("Lemon rice from Chaat Hub 1", "the rice is ok, just without peanuts", lambda order: RICE not in [line.dish_id for line in order.items]),
    ("Lemon rice from Chaat Hub 1", "yes, but no peanuts", lambda order: RICE not in [line.dish_id for line in order.items]),
]


@pytest.mark.anyio
@pytest.mark.parametrize(("first", "said", "kept"), CONDITIONS, ids=[said for _, said, _ in CONDITIONS])
async def test_whatever_a_model_reads_a_condition_is_never_lost(engine, first, said, kept):
    """G12 of the second report: with the real model the same sentence once bought the ₹286 dosa. A model gives another answer
    every time, so this plays all the kinds of request that it can name. Only code can hold the limit."""
    app, rules_only = create_app(), GenieAgent(create_app(), mcp_mode="asgi")
    for kind in INTENT_SCHEMA["properties"]["intent"]["enum"]:
        for more in ({}, {"dish_query": "masala dosa", "quantity": 1}):
            reading = json.dumps({"intent": kind, **more})
            model = LlmClient(transport=httpx.MockTransport(lambda _request, reading=reading: httpx.Response(
                200, json={"choices": [{"message": {"content": reading}}], "usage": {"prompt_tokens": 1, "completion_tokens": 1}})))
            agent = GenieAgent(app, model, mcp_mode="asgi")
            with session_scope() as session:
                create_eval_user(session, diet="veg", allergens=[], city="Bengaluru", budget=500)
                uid = session.scalars(select(User.id).order_by(User.created_at.desc())).first()
            asked = await rules_only.run_turn(uid, first)
            assert asked.pending == "purchase_confirmation"
            for answer in (said, "yes"):
                await agent.run_turn(uid, answer, conversation_id=asked.conversation_id)
            with session_scope() as session:
                for order in session.scalars(select(Order).where(Order.user_id == uid)):
                    assert kept(order), (reading, order.total, order.eta_minutes)


@pytest.mark.anyio
async def test_the_rest_of_a_message_does_not_start_a_new_order(engine):
    """N01: after the purchase, what was left of the message put another dish into the new cart."""
    agent = GenieAgent(create_app(), mcp_mode="asgi")
    with session_scope() as session:
        create_eval_user(session, diet="veg", allergens=[], city="Bengaluru", budget=5000)
        uid = session.scalars(select(User.id).order_by(User.created_at.desc())).first()
    chat = {"conversation_id": (await agent.run_turn(uid, "one regular masala dosa from Chaat Hub 1")).conversation_id}
    assert (await agent.run_turn(uid, "checkout and then add a medu vada", **chat)).pending == "purchase_confirmation"
    done = await agent.run_turn(uid, "yes", **chat)
    assert "Order placed" in done.reply and "came too late for this order" in done.reply and done.pending is None
    with session_scope() as session:
        assert cart_svc.view_cart(session, uid).items == []


# --------------------------------------------------------------------------- the database of the running app


def test_the_migration_keeps_what_is_stored(tmp_path):
    """Neon already has users, carts and chats. The new columns are added next to them, and nothing else differs from the models."""
    url = f"sqlite:///{(tmp_path / 'old.db').as_posix()}"
    config = Config()
    config.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    config.set_main_option("sqlalchemy.url", url)
    command.upgrade(config, "0001")
    engine = create_engine(url)
    with engine.begin() as db:
        assert sorted(missing_columns(db)) == ["carts.order_rules", "chat_messages.client_key", "conversations.turn_id", "conversations.turn_until"]
        db.execute(text("INSERT INTO users (id, display_name, kind, created_at) VALUES ('u1', 'Asha', 'customer', '2026-12-26 10:00:00')"))
        db.execute(text("INSERT INTO carts (id, user_id, version, updated_at, spending_limit) VALUES ('c1', 'u1', 3, '2026-12-26 10:00:00', 400)"))
    command.upgrade(config, "head")
    tables = inspect(engine)
    for table in Base.metadata.sorted_tables:
        assert {c["name"] for c in tables.get_columns(table.name)} == {c.name for c in table.columns}, table.name
    with engine.begin() as db:
        assert missing_columns(db) == []  # what /api/health/database looks at after a deployment
        assert db.execute(text("SELECT version, spending_limit, order_rules FROM carts")).one() == (3, 400, None)
    command.downgrade(config, "0001")
    with engine.begin() as db:
        assert db.execute(text("SELECT version, spending_limit FROM carts")).one() == (3, 400)
    engine.dispose()
