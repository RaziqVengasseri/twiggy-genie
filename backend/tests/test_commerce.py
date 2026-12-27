"""Commerce engine unit tests: guardrails, cart rules, approvals, confirmations, orders, simulator."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from app.commerce import cart as cart_svc
from app.commerce import catalog, orders
from app.commerce.catalog import SearchFilters
from app.commerce.context import load_user_context
from app.commerce.errors import CommerceError
from app.commerce.simulator import status_at
from app.config import get_settings
from app.models import Order, OrderConfirmation, Restaurant
from app.timeutil import utcnow
from tests.conftest import find_dish, make_user


def _codes(exc: pytest.ExceptionInfo) -> str:
    return exc.value.code


# --------------------------------------------------------------------------- search and menu


def test_search_always_applies_profile_diet_and_allergens(db):
    uid = make_user(db, diet="veg", allergens=["peanut"])
    result = catalog.search(db, load_user_context(db, uid), SearchFilters(limit=50, dishes_per_restaurant=25))
    assert result.results, "expected some safe dishes in Bengaluru"
    for match in result.results:
        assert match.restaurant.is_open
        assert match.restaurant.city == "Bengaluru"
        for dish in match.dishes:
            assert dish.veg_type == "veg"
            assert "peanut" not in dish.allergens
    assert result.excluded.allergens > 0 and result.excluded.diet > 0
    assert result.excluded.allergen_names == ["peanut"]


def test_search_names_only_the_allergens_that_removed_a_dish(db):
    uid = make_user(db, allergens=["peanut", "dairy", "soy"])
    result = catalog.search(db, load_user_context(db, uid), SearchFilters(query="paneer butter masala", match_all=True))
    assert not result.results
    assert result.excluded.allergen_names == ["dairy"]  # there are no peanuts and no soy in it


def test_search_reports_why_nothing_matched(db):
    uid = make_user(db, city="Hyderabad", diet="veg", allergens=["soy"])
    result = catalog.search(db, load_user_context(db, uid), SearchFilters(cuisine="Chinese"))
    assert result.results == []  # Hyderabad has no Chinese restaurant at all
    assert result.note


@pytest.mark.parametrize(("text", "holds"), [
    ("noodles without egg", lambda d: "Noodles" in d.name and "egg" not in d.allergens and d.veg_type != "egg"),
    ("peanut-free dessert", lambda d: "peanut" not in d.allergens),
    ("snack, no nuts and no dairy", lambda d: not {"peanut", "tree_nut", "dairy"} & set(d.allergens)),
    ("non-veg", lambda d: d.veg_type == "nonveg"),
    ("vegetarian dinner", lambda d: d.veg_type == "veg"),
    ("jain dessert", lambda d: d.jain_friendly),
    ("vegan", lambda d: d.veg_type == "veg" and "dairy" not in d.allergens),
    ("masala dosa under 300", lambda d: "Masala Dosa" in d.name and d.price <= 300),
])
def test_a_rule_inside_the_search_text_is_a_rule(db, text, holds):
    """A client may put the whole wish into `query`. Word by word, "noodles without egg" would find Egg Fried Rice."""
    user = load_user_context(db, make_user(db, diet="nonveg"))
    dishes = [d for m in catalog.search(db, user, SearchFilters(query=text, limit=20, dishes_per_restaurant=25)).results for d in m.dishes]
    assert dishes and all(map(holds, dishes))


def test_search_says_when_it_did_not_find_the_dish(db):
    """Similar dishes are shown, but never as if they were the one that was asked for."""
    user = load_user_context(db, make_user(db, diet="veg", allergens=["soy"]))

    def ask(text: str) -> tuple[set[str], str]:
        found = catalog.search(db, user, SearchFilters(query=text))
        return {d.name for m in found.results for d in m.dishes}, found.note or ""

    names, note = ask("butter chicken")
    assert names and not any("Chicken" in name for name in names)
    assert "No dish that fits has all the words of 'butter chicken'" in note and "for the user's diet" in note and "do not swap" in note
    names, note = ask("chilli paneer")
    assert names and not any("Chilli" in name for name in names) and "for allergens (soy)" in note  # dairy is in it too, but it is no problem here
    names, note = ask("paneer pizza")
    assert names and "No dish, cuisine or restaurant in Bengaluru is called: pizza" in note
    names, note = ask("pizza")
    assert not names and "pizza" in note
    for text in ("masala dosa", "2 masala dosas please", "Mysore masala dosa (large)"):
        names, note = ask(text)
        assert names and all("Masala Dosa" in name for name in names) and not note
    names, note = ask("biriyani")
    assert not names and "biriyani" in note  # there is no biryani in Bengaluru


def test_a_restaurant_in_the_search_text_is_the_only_one_shown(db):
    user = load_user_context(db, make_user(db))
    found = catalog.search(db, user, SearchFilters(query="masala dosa from Chaat Hub 1"))
    assert [m.restaurant.name for m in found.results] == ["Chaat Hub 1"] and all("Masala Dosa" in d.name for d in found.results[0].dishes)
    closed = db.scalars(select(Restaurant).where(Restaurant.city == "Bengaluru", Restaurant.is_open.is_(False))).first()
    found = catalog.search(db, user, SearchFilters(query=closed.name))
    assert not found.results and f"{closed.name}: closed" in found.note


def test_search_eta_filter_uses_prep_plus_travel(db):
    uid = make_user(db)
    result = catalog.search(db, load_user_context(db, uid), SearchFilters(max_eta_minutes=25, limit=50))
    for match in result.results:
        for dish in match.dishes:
            assert dish.eta_minutes == dish.prep_minutes + match.restaurant.travel_minutes
            assert dish.eta_minutes <= 25


@pytest.mark.parametrize(("sort_by", "value"), [
    ("price", lambda d: d.price), ("priciest", lambda d: -d.price), ("eta", lambda d: d.eta_minutes),
    ("mildest", lambda d: d.spice_level), ("spiciest", lambda d: -d.spice_level),
])
def test_sorting_happens_before_the_list_is_shortened(db, sort_by, value):
    """"The cheapest" means the cheapest of all dishes, not of the few best-rated ones that fit into one answer."""
    for city in ("Bengaluru", "Mumbai", "Chennai"):
        user = load_user_context(db, make_user(db, city=city))
        for wish in ({}, {"cuisine": "South Indian"}, {"query": "dosa", "match_all": True}):
            every = [d for m in catalog.search(db, user, SearchFilters(limit=99, dishes_per_restaurant=99, **wish)).results for d in m.dishes]
            short = catalog.search(db, user, SearchFilters(limit=1, dishes_per_restaurant=1, sort_by=sort_by, **wish)).results
            assert [value(short[0].dishes[0])] == [min(map(value, every))] if every else short == []


def test_menu_marks_blocked_dishes(db):
    uid = make_user(db, diet="jain")
    menu = catalog.get_menu(db, load_user_context(db, uid), "R001")
    d0001 = next(d for d in menu.dishes if d.id == "D0001")
    assert d0001.allowed_for_user is False
    assert "not Jain-friendly" in d0001.blocked_reasons


# --------------------------------------------------------------------------- cart guardrails


def test_allergen_and_diet_are_blocked(db):
    uid = make_user(db, city="Chennai", diet="nonveg", allergens=["shellfish"])
    prawn = find_dish(db, city="Chennai", base_name="Prawn Curry")
    with pytest.raises(CommerceError) as exc:
        cart_svc.add_to_cart(db, uid, prawn.id)
    assert _codes(exc) == "ALLERGEN_VIOLATION"
    assert cart_svc.view_cart(db, uid).items == []

    veg_uid = make_user(db, diet="veg")
    chicken = find_dish(db, city="Bengaluru", base_name="Chettinad Chicken")
    with pytest.raises(CommerceError) as exc:
        cart_svc.add_to_cart(db, veg_uid, chicken.id)
    assert _codes(exc) == "DIET_VIOLATION"

    jain_uid = make_user(db, diet="jain")
    with pytest.raises(CommerceError) as exc:
        cart_svc.add_to_cart(db, jain_uid, "D0001")
    assert _codes(exc) == "DIET_VIOLATION"


def test_egg_dish_blocked_for_vegetarian(db):
    uid = make_user(db, diet="veg")
    brownie = find_dish(db, city="Bengaluru", base_name="Chocolate Brownie")
    with pytest.raises(CommerceError) as exc:
        cart_svc.add_to_cart(db, uid, brownie.id)
    assert _codes(exc) == "DIET_VIOLATION"


def test_closed_restaurant_and_other_city(db):
    from app.models import Dish

    uid = make_user(db)
    # R013 (Bengaluru) has is_open = false in the dataset.
    closed = db.scalars(select(Dish).where(Dish.restaurant_id == "R013").order_by(Dish.id)).first()
    with pytest.raises(CommerceError) as exc:
        cart_svc.add_to_cart(db, uid, closed.id)
    assert _codes(exc) == "RESTAURANT_CLOSED"

    mumbai = make_user(db, city="Mumbai")
    with pytest.raises(CommerceError) as exc:
        cart_svc.add_to_cart(db, mumbai, "D0001")
    assert _codes(exc) == "DIFFERENT_CITY"


def test_one_restaurant_per_cart_and_atomic_replacement(db):
    uid = make_user(db, budget=5000)
    cart_svc.add_to_cart(db, uid, "D0001")
    other = find_dish(db, city="Bengaluru", base_name="Gulab Jamun")
    with pytest.raises(CommerceError) as exc:
        cart_svc.add_to_cart(db, uid, other.id)
    assert _codes(exc) == "CART_HAS_OTHER_RESTAURANT"
    assert [i.dish_id for i in cart_svc.view_cart(db, uid).items] == ["D0001"]

    result = cart_svc.add_to_cart(db, uid, other.id, replace_cart=True)
    assert [i.dish_id for i in result.cart.items] == [other.id]
    assert result.cart.restaurant_id == other.restaurant_id


def test_edit_cart_actions(db):
    uid = make_user(db, budget=5000)
    cart_svc.add_to_cart(db, uid, "D0001")
    out = cart_svc.edit_cart(db, uid, "set_quantity", dish_id="D0001", quantity=3)
    assert out.cart.items[0].quantity == 3
    # replace within the same restaurant keeps the quantity
    out = cart_svc.edit_cart(db, uid, "replace", dish_id="D0001", new_dish_id="D0005")
    assert [(i.dish_id, i.quantity) for i in out.cart.items] == [("D0005", 3)]
    out = cart_svc.edit_cart(db, uid, "remove", dish_id="D0005")
    assert out.cart.items == [] and out.cart.restaurant_id is None
    with pytest.raises(CommerceError) as exc:
        cart_svc.edit_cart(db, uid, "remove", dish_id="D0005")
    assert _codes(exc) == "ITEM_NOT_IN_CART"
    with pytest.raises(CommerceError) as exc:
        cart_svc.add_to_cart(db, uid, "D0001", quantity=0)
    assert _codes(exc) == "INVALID_QUANTITY"


def test_explicit_spending_limit_is_hard(db):
    uid = make_user(db, budget=5000)
    with pytest.raises(CommerceError) as exc:
        cart_svc.add_to_cart(db, uid, "D0001", max_total=300)  # D0001 costs 343
    assert _codes(exc) == "SPENDING_LIMIT_EXCEEDED"
    cart_svc.add_to_cart(db, uid, "D0001", max_total=400)
    with pytest.raises(CommerceError) as exc:  # limit persists for this order
        cart_svc.edit_cart(db, uid, "set_quantity", dish_id="D0001", quantity=2)
    assert _codes(exc) == "SPENDING_LIMIT_EXCEEDED"


def test_removing_the_limit_still_leaves_the_budget_rule(db):
    uid = make_user(db, budget=500)
    cart_svc.add_to_cart(db, uid, "D0001", max_total=400)
    with pytest.raises(CommerceError) as exc:  # lifting a limit is a step of its own, never a side effect of another change
        cart_svc.edit_cart(db, uid, "set_quantity", dish_id="D0001", quantity=1, remove_limit=True)
    assert _codes(exc) == "INVALID_ARGUMENT"
    out = cart_svc.edit_cart(db, uid, "set_limit", remove_limit=True)
    assert out.cart.budget.spending_limit is None
    out = cart_svc.edit_cart(db, uid, "set_quantity", dish_id="D0001", quantity=2)  # 686 is above the budget of 500
    assert out.status == "pending_approval" and out.cart.total == 343


@pytest.mark.parametrize("change", [{"action": "remove"}, {"action": "set_quantity", "quantity": 0}])
def test_a_limit_stays_when_the_last_dish_is_taken_out(db, change):
    """Only a placed order, a cleared cart or the user ends a limit. An empty cart alone does not."""
    uid = make_user(db, budget=5000)
    cart_svc.add_to_cart(db, uid, "D0020", max_total=300)  # D0020 costs 286
    out = cart_svc.edit_cart(db, uid, dish_id="D0020", **change)
    assert (out.cart.total, out.cart.budget.spending_limit) == (0, 300)
    with pytest.raises(CommerceError) as exc:
        cart_svc.add_to_cart(db, uid, "D0001")  # D0001 costs 343
    assert _codes(exc) == "SPENDING_LIMIT_EXCEEDED"
    assert cart_svc.edit_cart(db, uid, "clear").cart.budget.spending_limit is None
    assert cart_svc.add_to_cart(db, uid, "D0001").cart.total == 343


def test_a_limit_can_be_set_and_lifted_without_touching_the_dishes(db):
    uid = make_user(db, budget=5000)
    assert cart_svc.edit_cart(db, uid, "set_limit", max_total=300).cart.budget.spending_limit == 300  # before the first dish
    with pytest.raises(CommerceError) as exc:
        cart_svc.add_to_cart(db, uid, "D0001")
    assert _codes(exc) == "SPENDING_LIMIT_EXCEEDED"
    assert cart_svc.edit_cart(db, uid, "set_limit", remove_limit=True).cart.budget.spending_limit is None
    cart_svc.add_to_cart(db, uid, "D0001")
    preview = orders.preview_order(db, uid)
    out = cart_svc.edit_cart(db, uid, "set_limit", max_total=300)  # below the total: the dish stays, the order has to wait
    assert (out.cart.total, out.cart.budget.spending_limit) == (343, 300)
    for order_now, code in ((lambda: orders.place_order(db, uid, preview.confirmation_id), "CONFIRMATION_INVALIDATED"),
                            (lambda: orders.preview_order(db, uid), "SPENDING_LIMIT_EXCEEDED"),
                            (lambda: cart_svc.edit_cart(db, uid, "set_limit"), "INVALID_ARGUMENT")):
        with pytest.raises(CommerceError) as exc:
            order_now()
        assert _codes(exc) == code


def test_jain_only_search_is_stricter_than_a_vegetarian_profile(db):
    user = load_user_context(db, make_user(db, diet="veg"))

    def dishes(**filters):
        found = catalog.search(db, user, SearchFilters(cuisine="South Indian", **filters))
        return [d for match in found.results for d in match.dishes]

    assert any(not d.jain_friendly for d in dishes())
    assert dishes(jain_only=True) and all(d.jain_friendly for d in dishes(jain_only=True))


# --------------------------------------------------------------------------- the full approval journey


def test_budget_purchase_and_high_value_approvals_are_separate(db):
    uid = make_user(db, diet="veg", allergens=["peanut"], budget=500)

    assert cart_svc.add_to_cart(db, uid, "D0001").status == "applied"  # ₹343

    pending = cart_svc.edit_cart(db, uid, "set_quantity", dish_id="D0001", quantity=2)
    assert pending.status == "pending_approval" and pending.approval.amount == 686
    assert pending.cart.items[0].quantity == 1  # unchanged until approved

    applied = cart_svc.edit_cart(
        db, uid, "set_quantity", dish_id="D0001", quantity=2, budget_approval_id=pending.approval.approval_id
    )
    assert applied.status == "applied" and applied.cart.total == 686
    assert applied.cart.budget.approved_override == 686

    pending6 = cart_svc.edit_cart(db, uid, "set_quantity", dish_id="D0001", quantity=6)
    assert pending6.status == "pending_approval" and pending6.approval.amount == 2058
    # an approval cannot be reused for a different change
    with pytest.raises(CommerceError) as exc:
        cart_svc.edit_cart(
            db, uid, "set_quantity", dish_id="D0001", quantity=5, budget_approval_id=pending6.approval.approval_id
        )
    assert _codes(exc) == "APPROVAL_MISMATCH"
    applied6 = cart_svc.edit_cart(
        db, uid, "set_quantity", dish_id="D0001", quantity=6, budget_approval_id=pending6.approval.approval_id
    )
    assert applied6.cart.total == 2058

    preview = orders.preview_order(db, uid)
    assert preview.high_value and preview.total == 2058

    first = orders.place_order(db, uid, preview.confirmation_id)
    assert first.status == "needs_high_value_confirmation" and first.order is None
    assert db.scalars(select(Order).where(Order.user_id == uid)).first() is None

    placed = orders.place_order(db, uid, preview.confirmation_id, first.approval.approval_id)
    assert placed.status == "placed" and placed.order.total == 2058
    assert placed.order.status == "PLACED"
    assert cart_svc.view_cart(db, uid).items == []

    again = orders.place_order(db, uid, preview.confirmation_id, first.approval.approval_id)
    assert again.status == "already_placed" and again.order.order_id == placed.order.order_id
    assert len(db.scalars(select(Order).where(Order.user_id == uid)).all()) == 1


def test_high_value_threshold_is_strictly_above(db, monkeypatch):
    uid = make_user(db, budget=None)
    cart_svc.add_to_cart(db, uid, "D0001")
    monkeypatch.setattr(get_settings(), "high_value_threshold", 343)
    preview = orders.preview_order(db, uid)
    assert preview.high_value is False
    assert orders.place_order(db, uid, preview.confirmation_id).status == "placed"

    uid2 = make_user(db, budget=None)
    cart_svc.add_to_cart(db, uid2, "D0001")
    monkeypatch.setattr(get_settings(), "high_value_threshold", 342)
    preview2 = orders.preview_order(db, uid2)
    assert preview2.high_value is True
    assert orders.place_order(db, uid2, preview2.confirmation_id).status == "needs_high_value_confirmation"


# --------------------------------------------------------------------------- confirmation binding


def test_place_requires_a_real_preview_from_this_user(db):
    uid = make_user(db)
    cart_svc.add_to_cart(db, uid, "D0001")
    with pytest.raises(CommerceError) as exc:
        orders.place_order(db, uid, "cnf_does_not_exist")
    assert _codes(exc) == "CONFIRMATION_NOT_FOUND"

    preview = orders.preview_order(db, uid)
    intruder = make_user(db)
    with pytest.raises(CommerceError) as exc:
        orders.place_order(db, intruder, preview.confirmation_id)
    assert _codes(exc) == "CONFIRMATION_NOT_FOUND"


def test_preview_invalidated_by_cart_change_and_expiry(db):
    uid = make_user(db, budget=5000)
    cart_svc.add_to_cart(db, uid, "D0001")
    preview = orders.preview_order(db, uid)
    cart_svc.edit_cart(db, uid, "set_quantity", dish_id="D0001", quantity=2)
    with pytest.raises(CommerceError) as exc:
        orders.place_order(db, uid, preview.confirmation_id)
    assert _codes(exc) == "CONFIRMATION_INVALIDATED"

    preview2 = orders.preview_order(db, uid)
    row = db.get(OrderConfirmation, preview2.confirmation_id)
    row.expires_at = utcnow() - timedelta(seconds=1)
    db.flush()
    with pytest.raises(CommerceError) as exc:
        orders.place_order(db, uid, preview2.confirmation_id)
    assert _codes(exc) == "CONFIRMATION_EXPIRED"


def test_newer_preview_invalidates_older(db):
    uid = make_user(db)
    cart_svc.add_to_cart(db, uid, "D0001")
    old = orders.preview_order(db, uid)
    new = orders.preview_order(db, uid)
    with pytest.raises(CommerceError) as exc:
        orders.place_order(db, uid, old.confirmation_id)
    assert _codes(exc) == "CONFIRMATION_INVALIDATED"
    assert orders.place_order(db, uid, new.confirmation_id).status == "placed"


def test_profile_change_invalidates_preview(db):
    from app.auth.service import ProfileData, update_profile

    uid = make_user(db)
    cart_svc.add_to_cart(db, uid, "D0001")
    preview = orders.preview_order(db, uid)
    update_profile(db, uid, ProfileData(city="Bengaluru", diet="veg", allergens=[], default_budget=500,
                                        address_line="New flat, Indiranagar"))
    with pytest.raises(CommerceError) as exc:
        orders.place_order(db, uid, preview.confirmation_id)
    assert _codes(exc) == "CONFIRMATION_INVALIDATED"


# --------------------------------------------------------------------------- tracking and cancellation


def test_times_are_sent_in_indian_time_with_the_offset(db):
    """An assistant reads the clock time out as it stands. A real model announced a time in UTC as "22:47 IST"."""
    from app.timeutil import iso

    assert iso(datetime(2026, 12, 24, 22, 7, 21, 5)) == "2026-12-25T03:37:21+05:30" and iso(None) is None


def test_status_timeline_and_eta(db):
    uid = make_user(db)
    cart_svc.add_to_cart(db, uid, "D0001")
    placed = orders.place_order(db, uid, orders.preview_order(db, uid).confirmation_id).order
    order = db.get(Order, placed.order_id)
    assert order.delivered_at - order.placed_at == timedelta(minutes=order.eta_minutes)
    assert order.eta_minutes == order.max_prep_minutes + order.travel_minutes
    t0 = order.placed_at
    assert status_at(order, t0) == "PLACED"
    assert status_at(order, t0 + timedelta(seconds=61)) == "ACCEPTED"
    assert status_at(order, t0 + timedelta(minutes=2, seconds=1)) == "PREPARING"
    assert status_at(order, order.out_for_delivery_at) == "OUT_FOR_DELIVERY"
    assert status_at(order, order.delivered_at) == "DELIVERED"


def test_a_cancelled_order_keeps_only_the_steps_it_went_through(db):
    """Found with the MCP Inspector: a cancelled order said that it was never placed, and still listed a delivery time."""
    uid = make_user(db)
    cart_svc.add_to_cart(db, uid, "D0001")
    placed = orders.place_order(db, uid, orders.preview_order(db, uid).confirmation_id).order
    assert [(step.status, step.reached) for step in placed.timeline] == [
        ("PLACED", True), ("ACCEPTED", False), ("PREPARING", False), ("OUT_FOR_DELIVERY", False), ("DELIVERED", False)]
    order = db.get(Order, placed.order_id)
    order.cancelled_at = order.accepted_at + timedelta(seconds=10)
    seen = orders.order_out(db, order, order.delivered_at + timedelta(hours=1))
    assert [(step.status, step.reached) for step in seen.timeline] == [("PLACED", True), ("ACCEPTED", True), ("CANCELLED", True)]
    assert seen.status == "CANCELLED" and seen.timeline[-1].at == seen.cancelled_at


def test_minutes_remaining_follow_the_promised_eta_at_any_speed(db, monkeypatch):
    """With SIM_TIME_SCALE=0.2 a 40-minute order takes 8 real minutes, but it must still say 40 minutes at the start."""
    from app.commerce.simulator import minutes_remaining, schedule

    monkeypatch.setattr(get_settings(), "sim_time_scale", 0.2)
    placed = utcnow()
    times = schedule(placed, 25, 15)
    order = Order(placed_at=placed, delivered_at=times["DELIVERED"], eta_minutes=40)
    assert times["DELIVERED"] - placed == timedelta(minutes=8)
    assert minutes_remaining(order, placed) == 40
    assert minutes_remaining(order, placed + timedelta(minutes=4)) == 20
    assert minutes_remaining(order, placed + timedelta(minutes=9)) == 0


def test_cancel_only_before_preparing(db):
    uid = make_user(db)
    cart_svc.add_to_cart(db, uid, "D0001")
    first = orders.place_order(db, uid, orders.preview_order(db, uid).confirmation_id).order
    cancelled = orders.cancel_order(db, uid, first.order_id)
    assert cancelled.status == "CANCELLED"
    with pytest.raises(CommerceError) as exc:
        orders.cancel_order(db, uid, first.order_id)
    assert _codes(exc) == "ORDER_ALREADY_CANCELLED"

    cart_svc.add_to_cart(db, uid, "D0001")
    second = orders.place_order(db, uid, orders.preview_order(db, uid).confirmation_id).order
    row = db.get(Order, second.order_id)
    row.placed_at -= timedelta(minutes=5)
    row.accepted_at -= timedelta(minutes=5)
    row.preparing_at -= timedelta(minutes=5)
    db.flush()
    with pytest.raises(CommerceError) as exc:
        orders.cancel_order(db, uid, second.order_id)
    assert _codes(exc) == "CANCELLATION_NOT_ALLOWED"


def test_orders_are_isolated_per_user(db):
    owner = make_user(db)
    cart_svc.add_to_cart(db, owner, "D0001")
    placed = orders.place_order(db, owner, orders.preview_order(db, owner).confirmation_id).order
    other = make_user(db)
    for fn in (orders.track_order, orders.cancel_order):
        with pytest.raises(CommerceError) as exc:
            fn(db, other, placed.order_id)
        assert _codes(exc) == "ORDER_NOT_FOUND"
