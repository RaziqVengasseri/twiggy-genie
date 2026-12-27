"""Preview, placement, tracking and cancellation.

The purchase approval is the confirmation id from `preview_order`. `place_order` succeeds only if:
- the id exists, belongs to this user, is unused, not invalidated and not expired;
- the cart still has the same version, contents and total, and the address is unchanged;
- the restaurant is still open and every item still passes the diet and allergen rules, those of the profile and those of this order;
- the explicit limit and default budget (or its approved override) still hold;
- above the high-value threshold, a second, separate approval has also been given.
Then, in one transaction: mark the id used (conditional UPDATE), create the order
(UNIQUE confirmation_id), and empty the cart. Retries return the existing order instead of a duplicate.
"""

from __future__ import annotations

import hashlib
import json
from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload, selectinload

from app.commerce import approvals
from app.commerce.cart import cart_view, clear_after_order, get_or_create_cart, limit_and_rules, validate_orderable_dish
from app.commerce.context import UserContext, load_user_context
from app.commerce.errors import CommerceError
from app.commerce.geo import haversine_km, travel_minutes
from app.commerce.rules import unverifiable_note
from app.commerce.simulator import cancellable, minutes_remaining, schedule, stage_times, status_at
from app.commerce.views import (
    CartLineOut,
    OrderedDish,
    OrderLineOut,
    OrderListOut,
    OrderOut,
    OtherOrder,
    PlaceOrderOut,
    PreviewOut,
    TimelineStep,
    TrackedOrder,
)
from app.config import get_settings
from app.models import Cart, Order, OrderConfirmation, OrderItem, Restaurant
from app.timeutil import iso, utcnow


def _contents_hash(lines: list[CartLineOut]) -> str:
    canonical = sorted((line.dish_id, line.quantity, line.unit_price) for line in lines)
    return hashlib.sha256(json.dumps(canonical).encode()).hexdigest()


def _address_hash(user: UserContext) -> str:
    return hashlib.sha256(user.address_fingerprint.encode()).hexdigest()


def _check_cart_is_orderable(session: Session, user: UserContext, cart: Cart) -> Restaurant:
    if not cart.items or cart.restaurant_id is None:
        raise CommerceError("CART_EMPTY", "The cart is empty.")
    restaurant, strict = None, user.with_rules(limit_and_rules(cart)[1])
    for item in cart.items:
        restaurant = validate_orderable_dish(session, item.dish, strict, to_be="ordered")  # open, same city, diet, allergens
    assert restaurant is not None
    return restaurant


def _check_money_rules(user: UserContext, cart: Cart, total: int) -> None:
    if cart.spending_limit is not None and total > cart.spending_limit:
        raise CommerceError(
            "SPENDING_LIMIT_EXCEEDED",
            f"The total ₹{total} is above the limit of ₹{cart.spending_limit} set for this order.",
            {"limit": cart.spending_limit, "total": total},
        )
    budget = user.default_budget
    if budget is not None and total > budget and total > (cart.budget_override or 0):
        raise CommerceError(
            "BUDGET_APPROVAL_REQUIRED",
            f"The total ₹{total} is above the default budget of ₹{budget} without an approval.",
            {"budget": budget, "total": total},
        )


def preview_order(session: Session, user_id: str) -> PreviewOut:
    settings = get_settings()
    user = load_user_context(session, user_id)
    cart = get_or_create_cart(session, user_id, lock=True)
    restaurant = _check_cart_is_orderable(session, user, cart)
    view = cart_view(session, user, cart)
    _check_money_rules(user, cart, view.total)

    distance = haversine_km(user.lat, user.lng, restaurant.lat, restaurant.lng)
    travel = travel_minutes(distance)
    max_prep = max(line.prep_minutes for line in view.items)
    eta = max_prep + travel

    # Only the newest preview is valid.
    session.execute(
        update(OrderConfirmation)
        .where(
            OrderConfirmation.user_id == user_id,
            OrderConfirmation.used_at.is_(None),
            OrderConfirmation.invalidated_at.is_(None),
        )
        .values(invalidated_at=utcnow())
    )
    approvals.supersede(session, user_id, "high_value_approval")
    high_value = view.total > settings.high_value_threshold
    confirmation = OrderConfirmation(
        user_id=user_id,
        cart_id=cart.id,
        restaurant_id=restaurant.id,
        cart_version=cart.version,
        contents_hash=_contents_hash(view.items),
        address_hash=_address_hash(user),
        total=view.total,
        snapshot={
            "items": [line.model_dump() for line in view.items],
            "address_line": user.address_line,
            "city": user.city,
            "lat": user.lat,
            "lng": user.lng,
            "distance_km": round(distance, 3),
            "travel_minutes": travel,
            "max_prep_minutes": max_prep,
            "eta_minutes": eta,
        },
        expires_at=utcnow() + timedelta(seconds=settings.confirmation_ttl_seconds),
    )
    session.add(confirmation)
    session.flush()
    instructions = (
        "Show this preview to the user (items, total, address, ETA) and call place_order with this "
        "confirmation_id only after the user explicitly says yes. It expires at expires_at and any cart "
        "or address change invalidates it."
    )
    if high_value:
        instructions += (
            f" The total is above ₹{settings.high_value_threshold}, so place_order will ask for a second, "
            "separate confirmation before ordering."
        )
    return PreviewOut(
        confirmation_id=confirmation.id,
        expires_at=iso(confirmation.expires_at) or "",
        restaurant_id=restaurant.id,
        restaurant_name=restaurant.name,
        items=view.items,
        total=view.total,
        eta_minutes=eta,
        delivery_address=user.address_line,
        delivery_city=user.city,
        high_value=high_value,
        requires_second_confirmation=high_value,
        note=unverifiable_note([*user.allergens, *view.order_rules.exclude_allergens]),
        instructions=instructions,
    )


def _existing_order_for(session: Session, confirmation_id: str) -> Order | None:
    return session.scalar(
        select(Order).where(Order.confirmation_id == confirmation_id).options(selectinload(Order.items))
    )


def order_for_confirmation(session: Session, user_id: str, confirmation_id: str) -> OrderOut | None:
    """What became of a confirmation whose answer got lost."""
    order = _existing_order_for(session, confirmation_id)
    return order_out(session, order, utcnow()) if order is not None and order.user_id == user_id else None


def place_order(
    session: Session, user_id: str, confirmation_id: str, high_value_approval_id: str | None = None
) -> PlaceOrderOut:
    settings = get_settings()
    now = utcnow()
    cart = get_or_create_cart(session, user_id, lock=True)  # first, so everything below is read after any other call finished
    confirmation = session.get(OrderConfirmation, (confirmation_id or "").strip())
    if confirmation is None or confirmation.user_id != user_id:
        raise CommerceError(
            "CONFIRMATION_NOT_FOUND", "Unknown confirmation id. Call preview_order and show it to the user first."
        )
    if confirmation.used_at is not None:
        existing = _existing_order_for(session, confirmation.id)
        if existing is not None:
            return PlaceOrderOut(
                status="already_placed",
                message="This confirmation was already used; returning the existing order (no duplicate).",
                order=order_out(session, existing, now),
            )
    if confirmation.invalidated_at is not None:
        raise CommerceError(
            "CONFIRMATION_INVALIDATED", "The cart or profile changed after the preview. Preview again."
        )
    if confirmation.expires_at <= now:
        raise CommerceError("CONFIRMATION_EXPIRED", "The preview expired. Call preview_order again.")

    user = load_user_context(session, user_id)
    view = cart_view(session, user, cart)
    if (
        cart.version != confirmation.cart_version
        or _contents_hash(view.items) != confirmation.contents_hash
        or view.total != confirmation.total
        or _address_hash(user) != confirmation.address_hash
    ):
        confirmation.invalidated_at = now
        session.flush()
        raise CommerceError(
            "CONFIRMATION_INVALIDATED", "The cart or address no longer matches the preview. Preview again."
        )
    restaurant = _check_cart_is_orderable(session, user, cart)
    _check_money_rules(user, cart, view.total)

    approval = None
    if view.total > settings.high_value_threshold:
        if not high_value_approval_id:
            approval = approvals.create(
                session, user_id, "high_value_approval", view.total, confirmation_id=confirmation.id
            )
            message = (
                f"The total ₹{view.total} is above ₹{settings.high_value_threshold}. Ask the user to confirm "
                "this high-value order a second time, then call place_order again with the same "
                "confirmation_id and with high_value_approval_id set to approval.approval_id. No order has been placed."
            )
            return PlaceOrderOut(
                status="needs_high_value_confirmation",
                message=message,
                approval=approvals.to_request(approval, message),
            )
        approval = approvals.find_valid(session, user_id, high_value_approval_id, "high_value_approval")
        if approval.confirmation_id != confirmation.id or approval.amount != view.total:
            raise CommerceError(
                "APPROVAL_MISMATCH", "The high-value approval belongs to a different preview. Ask again."
            )

    # Atomic section: consume the confirmation exactly once.
    consumed = session.execute(
        update(OrderConfirmation)
        .where(
            OrderConfirmation.id == confirmation.id,
            OrderConfirmation.used_at.is_(None),
            OrderConfirmation.invalidated_at.is_(None),
        )
        .values(used_at=now)
    )
    if consumed.rowcount != 1:
        session.rollback()
        existing = _existing_order_for(session, confirmation.id)
        if existing is not None:
            return PlaceOrderOut(
                status="already_placed", message="Already placed (concurrent request).",
                order=order_out(session, existing, utcnow()),
            )
        raise CommerceError("CONFIRMATION_INVALIDATED", "The preview can no longer be used. Preview again.")

    snap = confirmation.snapshot
    times = schedule(now, snap["max_prep_minutes"], snap["travel_minutes"])
    order = Order(
        user_id=user_id,
        restaurant_id=restaurant.id,
        confirmation_id=confirmation.id,
        total=view.total,
        address_line=snap["address_line"],
        city=snap["city"],
        lat=snap["lat"],
        lng=snap["lng"],
        distance_km=snap["distance_km"],
        max_prep_minutes=snap["max_prep_minutes"],
        travel_minutes=snap["travel_minutes"],
        eta_minutes=snap["eta_minutes"],
        placed_at=times["PLACED"],
        accepted_at=times["ACCEPTED"],
        preparing_at=times["PREPARING"],
        out_for_delivery_at=times["OUT_FOR_DELIVERY"],
        delivered_at=times["DELIVERED"],
        high_value_approval_id=approval.id if approval else None,
    )
    for line in view.items:
        order.items.append(
            OrderItem(
                dish_id=line.dish_id, dish_name=line.name, unit_price=line.unit_price,
                quantity=line.quantity, line_total=line.line_total,
            )
        )
    session.add(order)
    if approval is not None:
        approvals.consume(approval)
    clear_after_order(session, cart)
    try:
        session.flush()
    except IntegrityError:
        # UNIQUE(confirmation_id) caught a concurrent duplicate: return the order that won.
        session.rollback()
        existing = _existing_order_for(session, confirmation.id)
        if existing is None:
            raise
        return PlaceOrderOut(
            status="already_placed", message="Already placed (concurrent request).",
            order=order_out(session, existing, utcnow()),
        )
    return PlaceOrderOut(status="placed", message="Order placed.", order=order_out(session, order, now))


def order_out(session: Session, order: Order, now) -> OrderOut:
    restaurant = order.restaurant or session.get(Restaurant, order.restaurant_id)
    status = status_at(order, now)
    steps = stage_times(order)
    if order.cancelled_at is not None:  # it keeps the steps that it went through; the later ones will never come
        steps = {stage: at for stage, at in steps.items() if at <= order.cancelled_at} | {"CANCELLED": order.cancelled_at}
    timeline = [TimelineStep(status=stage, at=iso(at) or "", reached=at <= now) for stage, at in steps.items()]
    return OrderOut(
        order_id=order.id,
        status=status,  # type: ignore[arg-type]
        restaurant_id=order.restaurant_id,
        restaurant_name=restaurant.name if restaurant else order.restaurant_id,
        items=[
            OrderLineOut(dish_id=i.dish_id, name=i.dish_name, unit_price=i.unit_price, quantity=i.quantity,
                         line_total=i.line_total)
            for i in order.items
        ],
        total=order.total,
        delivery_address=order.address_line,
        placed_at=iso(order.placed_at) or "",
        eta_minutes=order.eta_minutes,
        minutes_remaining=minutes_remaining(order, now),
        cancellable=cancellable(order, now),
        timeline=timeline,
        cancelled_at=iso(order.cancelled_at),
    )


def _get_user_order(session: Session, user_id: str, order_id: str | None) -> Order:
    stmt = select(Order).where(Order.user_id == user_id).options(selectinload(Order.items))
    if order_id:
        stmt = stmt.where(Order.id == order_id.strip())
    else:
        stmt = stmt.order_by(Order.placed_at.desc()).limit(1)
    order = session.scalar(stmt)
    if order is None:
        raise CommerceError("ORDER_NOT_FOUND", "No such order for this user.", http_status=404)
    return order


def track_order(session: Session, user_id: str, order_id: str | None = None) -> TrackedOrder:
    order, now = _get_user_order(session, user_id, order_id), utcnow()
    others = session.scalars(
        select(Order)
        .where(Order.user_id == user_id, Order.id != order.id, Order.cancelled_at.is_(None), Order.delivered_at > now)
        .options(selectinload(Order.items), joinedload(Order.restaurant))
        .order_by(Order.placed_at.desc())
        .limit(10)
    ).all()
    return TrackedOrder(**order_out(session, order, now).model_dump(), other_active_orders=[
        OtherOrder(order_id=o.id, restaurant_name=o.restaurant.name, items=[OrderedDish(name=i.dish_name, quantity=i.quantity) for i in o.items],
                   placed_at=iso(o.placed_at) or "", status=status_at(o, now), cancellable=cancellable(o, now))
        for o in others])


def cancel_order(session: Session, user_id: str, order_id: str | None) -> OrderOut:
    order = _get_user_order(session, user_id, order_id)
    now = utcnow()
    if order.cancelled_at is not None:
        raise CommerceError("ORDER_ALREADY_CANCELLED", "This order is already cancelled.")
    if not cancellable(order, now):
        raise CommerceError(
            "CANCELLATION_NOT_ALLOWED",
            f"The order is {status_at(order, now)}; it can be cancelled only before PREPARING.",
            {"status": status_at(order, now)},
        )
    result = session.execute(
        update(Order)
        .where(Order.id == order.id, Order.cancelled_at.is_(None), Order.preparing_at > now)
        .values(cancelled_at=now)
    )
    if result.rowcount != 1:
        raise CommerceError("CANCELLATION_NOT_ALLOWED", "The order can no longer be cancelled.")
    session.refresh(order)
    return order_out(session, order, now)


def list_orders(session: Session, user_id: str, limit: int = 20) -> OrderListOut:
    rows = session.scalars(
        select(Order)
        .where(Order.user_id == user_id)
        .options(selectinload(Order.items), joinedload(Order.restaurant))
        .order_by(Order.placed_at.desc())
        .limit(limit)
    ).all()
    now = utcnow()
    return OrderListOut(orders=[order_out(session, o, now) for o in rows])
