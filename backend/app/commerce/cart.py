"""Cart management with every guardrail applied before anything is written.

The single entry point `_apply_change` handles add, set_quantity, remove, clear, replace and set_limit:
1. load the user's facts and the rules of this order, and lock the cart so that calls sent together run one after the other;
2. build the proposed cart in memory;
3. validate any dish being added (exists, open, same city, diet, allergens, quantity);
4. enforce one restaurant per cart;
5. enforce the explicit spending limit (hard) and the default budget (needs approval);
6. only then write, bumping the cart version, which invalidates outstanding previews.
A rejected change leaves the cart exactly as it was.

The limit and the rules of the order (`add_rules`) are kept with the cart. So they hold in every chat, on the cart page and
for every MCP client. A change can only tighten them: raising or removing a limit is an action of its own, `set_limit`.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session, selectinload
from sqlalchemy.orm.exc import StaleDataError

from app.commerce import approvals
from app.commerce.catalog import get_dish
from app.commerce.context import UserContext, load_user_context
from app.commerce.errors import CommerceError
from app.commerce.geo import haversine_km, travel_minutes
from app.commerce.rules import dish_violations, normalize_allergens, strictest
from app.commerce.views import BudgetStatus, CartLineOut, CartMutationOut, CartOut, OrderRules
from app.config import get_settings
from app.db import insert_or
from app.models import Cart, CartItem, Dish, OrderConfirmation, PendingAction, Restaurant
from app.timeutil import utcnow

ACTIONS = ("set_quantity", "remove", "clear", "replace", "set_limit", "add_rules")
NEW_ORDER_AFTER = timedelta(hours=1)


@dataclass(frozen=True)
class ProposedChange:
    action: str  # add | set_quantity | remove | clear | replace | set_limit (no dish changes)
    dish_id: str | None = None
    quantity: int | None = None
    new_dish_id: str | None = None
    replace_cart: bool = False


def get_or_create_cart(session: Session, user_id: str, *, lock: bool = False) -> Cart:
    """The user's one cart.

    `lock` is for every change, preview and order: assistants send several tool calls at once, and each must see the result
    of the one before. It is always the first lock a call takes, so two calls can never wait for each other. (SQLite has no
    row locks; it lets one writer in at a time.)
    """
    query = select(Cart).where(Cart.user_id == user_id).options(selectinload(Cart.items).selectinload(CartItem.dish))
    if lock:
        query = query.with_for_update(of=Cart).execution_options(populate_existing=True)
    cart = session.scalar(query)
    if cart is None:
        session.execute(insert_or(session, Cart).values(user_id=user_id, version=1).on_conflict_do_nothing(index_elements=["user_id"]))
        cart = session.scalar(query)
    assert cart is not None
    return cart


def limit_and_rules(cart: Cart | None) -> tuple[int | None, OrderRules]:
    """What was told for this order. An empty cart that nobody touched for an hour is no order any more, so nothing counts for it."""
    if cart is None or not (cart.spending_limit or cart.order_rules):
        return None, OrderRules()
    if not cart.items and cart.updated_at < utcnow() - NEW_ORDER_AFTER:
        return None, OrderRules()
    return cart.spending_limit, OrderRules(**(cart.order_rules or {}))


def order_context(session: Session, user_id: str) -> UserContext:
    """What searches and menus go by: the saved profile and the rules of this order."""
    user = load_user_context(session, user_id)
    return user.with_rules(limit_and_rules(session.scalar(select(Cart).where(Cart.user_id == user_id)))[1])


def _violations(dish: Dish, user: UserContext) -> list:
    return dish_violations(name=dish.name, diet=user.diet, user_allergens=list(user.allergens), veg_type=dish.veg_type,
                           jain_friendly=dish.jain_friendly, allergens=list(dish.allergens or []))


def validate_orderable_dish(session: Session, dish: Dish, user: UserContext, *, to_be: str = "added") -> Restaurant:
    restaurant = session.get(Restaurant, dish.restaurant_id)
    assert restaurant is not None
    if not restaurant.is_open:
        raise CommerceError(
            "RESTAURANT_CLOSED", f"{restaurant.name} is closed and cannot take orders.", {"restaurant_id": restaurant.id}
        )
    if restaurant.city != user.city:
        raise CommerceError(
            "DIFFERENT_CITY",
            f"{restaurant.name} is in {restaurant.city}; Twiggy delivers only within {user.city}.",
            {"restaurant_city": restaurant.city, "user_city": user.city},
        )
    for violation in _violations(dish, user):
        raise CommerceError(
            violation.code,
            f"{dish.name} cannot be {to_be}: {violation.message}.",
            {"dish_id": dish.id, "reason": violation.message},
        )
    return restaurant


def _check_quantity(quantity: int | None, *, allow_zero: bool = False) -> int:
    max_q = get_settings().max_line_quantity
    low = 0 if allow_zero else 1
    if quantity is None or not (low <= quantity <= max_q):
        raise CommerceError("INVALID_QUANTITY", f"Quantity must be between {low} and {max_q}.", {"max": max_q})
    return quantity


def cart_view(session: Session, user: UserContext, cart: Cart) -> CartOut:
    lines: list[CartLineOut] = []
    total = 0
    max_prep = 0
    for item in cart.items:
        dish = item.dish
        line_total = dish.price * item.quantity
        total += line_total
        max_prep = max(max_prep, dish.prep_minutes)
        lines.append(
            CartLineOut(
                dish_id=dish.id, name=dish.name, unit_price=dish.price, quantity=item.quantity,
                line_total=line_total, spice_level=dish.spice_level, veg_type=dish.veg_type,
                jain_friendly=dish.jain_friendly, allergens=list(dish.allergens or []), prep_minutes=dish.prep_minutes,
            )
        )
    restaurant = session.get(Restaurant, cart.restaurant_id) if cart.restaurant_id else None
    spending_limit, order_rules = limit_and_rules(cart)
    eta = None
    if restaurant and lines:
        eta = max_prep + travel_minutes(haversine_km(user.lat, user.lng, restaurant.lat, restaurant.lng))
    budget_ok = user.default_budget is None or total <= user.default_budget or total <= (cart.budget_override or 0)
    pending = approvals.latest_pending(session, user.user_id, "budget_approval")
    pending_out = None
    if pending is not None and pending.cart_version == cart.version:
        pending_out = approvals.to_request(pending, _budget_message(pending.amount, user.default_budget))
    return CartOut(
        restaurant_id=cart.restaurant_id,
        restaurant_name=restaurant.name if restaurant else None,
        items=lines,
        item_count=sum(line.quantity for line in lines),
        total=total,
        version=cart.version,
        eta_minutes=eta,
        budget=BudgetStatus(
            default_budget=user.default_budget,
            spending_limit=spending_limit,
            approved_override=cart.budget_override,
            within_budget=budget_ok,
        ),
        order_rules=order_rules,
        pending_approval=pending_out,
    )


def view_cart(session: Session, user_id: str) -> CartOut:
    user = load_user_context(session, user_id)
    return cart_view(session, user, get_or_create_cart(session, user_id))


def _budget_message(amount: int, budget: int | None) -> str:
    return (
        f"This change brings the cart to ₹{amount}, above the default budget of ₹{budget}. "
        "Ask the user to approve this amount for this order only, then resubmit the same change "
        "with budget_approval_id set to approval.approval_id. The cart is unchanged until then."
    )


def invalidate_previews(session: Session, user_id: str) -> None:
    session.execute(
        update(OrderConfirmation)
        .where(
            OrderConfirmation.user_id == user_id,
            OrderConfirmation.used_at.is_(None),
            OrderConfirmation.invalidated_at.is_(None),
        )
        .values(invalidated_at=utcnow())
    )


def add_to_cart(
    session: Session,
    user_id: str,
    dish_id: str,
    quantity: int = 1,
    *,
    max_total: int | None = None,
    replace_cart: bool = False,
    budget_approval_id: str | None = None,
) -> CartMutationOut:
    change = ProposedChange("add", dish_id.strip().upper(), quantity, None, replace_cart)
    return _apply_change(session, user_id, change, max_total, budget_approval_id)


def edit_cart(
    session: Session,
    user_id: str,
    action: str,
    *,
    dish_id: str | None = None,
    quantity: int | None = None,
    new_dish_id: str | None = None,
    replace_cart: bool = False,
    max_total: int | None = None,
    remove_limit: bool = False,
    exclude_allergens: list[str] | None = None,
    diet: str | None = None,
    cart_version: int | None = None,
    budget_approval_id: str | None = None,
) -> CartMutationOut:
    if action not in ACTIONS:
        raise CommerceError("INVALID_ARGUMENT", f"action must be one of {', '.join(ACTIONS)}")
    if action in ("set_quantity", "remove", "replace") and not dish_id:
        raise CommerceError("INVALID_ARGUMENT", f"{action} needs dish_id")
    if action == "set_quantity" and quantity is None:
        raise CommerceError("INVALID_ARGUMENT", "set_quantity needs quantity")
    if action == "replace" and not new_dish_id:
        raise CommerceError("INVALID_ARGUMENT", "replace needs new_dish_id")
    if action == "set_limit" and max_total is None and not remove_limit:
        raise CommerceError("INVALID_ARGUMENT", "set_limit needs max_total, or remove_limit=true")
    if remove_limit and action != "set_limit":
        raise CommerceError("INVALID_ARGUMENT", "remove_limit works only with action=set_limit")
    if action == "add_rules":
        return _add_rules(session, user_id, exclude_allergens, diet, cart_version)
    if exclude_allergens or diet:
        raise CommerceError("INVALID_ARGUMENT", "exclude_allergens and diet work only with action=add_rules")
    change = ProposedChange(
        action,
        dish_id.strip().upper() if dish_id else None,
        quantity,
        new_dish_id.strip().upper() if new_dish_id else None,
        replace_cart,
    )
    return _apply_change(session, user_id, change, max_total, budget_approval_id, remove_limit=remove_limit, cart_version=cart_version)


def _check_version(cart: Cart, decided_on: int | None) -> None:
    """A client may say which cart it decided on. If the cart has changed since, the decision has to be made again."""
    if decided_on is not None and decided_on != cart.version:
        raise CommerceError("CART_CONFLICT", "The cart has changed since you read it, so nothing was changed. Read it and decide again.",
                            {"version": cart.version})


def _add_rules(session: Session, user_id: str, exclude_allergens: list[str] | None, diet: str | None, cart_version: int | None) -> CartMutationOut:
    """An allergy or a diet told for this order. Rules only add up; they end with the order or when the cart is cleared."""
    allergens = normalize_allergens(exclude_allergens)
    if not allergens and not diet:
        raise CommerceError("INVALID_ARGUMENT", "add_rules needs exclude_allergens or diet")
    user = load_user_context(session, user_id)
    cart = get_or_create_cart(session, user_id, lock=True)
    _check_version(cart, cart_version)
    limit, before = limit_and_rules(cart)
    rules = OrderRules(diet=strictest(before.diet, diet), exclude_allergens=list(dict.fromkeys([*before.exclude_allergens, *allergens])))
    strict = user.with_rules(rules)
    broken = [(item.dish.name, violation.message) for item in cart.items for violation in _violations(item.dish, strict)]
    if rules != before and broken:
        cart.order_rules, cart.updated_at = rules.model_dump(), utcnow()
        session.flush()  # a new version, so a yes to the preview or to an approval that is on the screen buys nothing any more
        invalidate_previews(session, user_id)
        approvals.supersede(session, user_id, "budget_approval")
        session.refresh(cart)
    elif rules != before:  # Everything still fits, so a question on the screen may still be answered. Placing checks the rules again.
        session.execute(update(Cart).where(Cart.id == cart.id).values(order_rules=rules.model_dump(), spending_limit=limit, updated_at=utcnow())
                        .execution_options(synchronize_session=False))
        session.refresh(cart)
    conflicts = "".join(f" {name} in the cart does not fit ({why}): replace or remove it before the order can be placed." for name, why in broken)
    return CartMutationOut(status="applied", message=f"The rules of this order are kept with the cart.{conflicts}", cart=cart_view(session, user, cart))


def _apply_change(
    session: Session, user_id: str, change: ProposedChange, max_total: int | None, budget_approval_id: str | None,
    *, remove_limit: bool = False, cart_version: int | None = None,
) -> CartMutationOut:
    user = load_user_context(session, user_id)
    cart = get_or_create_cart(session, user_id, lock=True)
    _check_version(cart, cart_version)
    limit_before, rules = limit_and_rules(cart)
    strict = user.with_rules(rules)
    current = {item.dish_id: item.quantity for item in cart.items}
    prices = {item.dish_id: item.dish.price for item in cart.items}
    proposed = dict(current)
    new_restaurant_id = cart.restaurant_id
    if max_total is not None and max_total <= 0:
        raise CommerceError("INVALID_ARGUMENT", "max_total must be positive")

    if change.action == "add":
        quantity = _check_quantity(change.quantity)
        dish = get_dish(session, change.dish_id or "")
        validate_orderable_dish(session, dish, strict)
        if current and cart.restaurant_id != dish.restaurant_id:
            if not change.replace_cart:
                other = session.get(Restaurant, cart.restaurant_id) if cart.restaurant_id else None
                raise CommerceError(
                    "CART_HAS_OTHER_RESTAURANT",
                    f"Your cart has items from {other.name if other else 'another restaurant'}. "
                    "A cart can hold one restaurant; ask the user before replacing it (replace_cart=true).",
                    {"cart_restaurant_id": cart.restaurant_id},
                )
            proposed = {}
        proposed[dish.id] = proposed.get(dish.id, 0) + quantity
        _check_quantity(proposed[dish.id])
        prices[dish.id] = dish.price
        new_restaurant_id = dish.restaurant_id

    elif change.action == "set_quantity":
        if change.dish_id not in current:
            raise CommerceError("ITEM_NOT_IN_CART", f"{change.dish_id} is not in the cart.", {"dish_id": change.dish_id})
        quantity = _check_quantity(change.quantity, allow_zero=True)
        if quantity == 0:
            proposed.pop(change.dish_id)
        else:
            if quantity > current[change.dish_id]:
                validate_orderable_dish(session, get_dish(session, change.dish_id), strict)
            proposed[change.dish_id] = quantity

    elif change.action == "remove":
        if change.dish_id not in current:
            raise CommerceError("ITEM_NOT_IN_CART", f"{change.dish_id} is not in the cart.", {"dish_id": change.dish_id})
        proposed.pop(change.dish_id)

    elif change.action == "clear":
        proposed = {}

    elif change.action == "replace":
        if change.dish_id not in current:
            raise CommerceError("ITEM_NOT_IN_CART", f"{change.dish_id} is not in the cart.", {"dish_id": change.dish_id})
        new_dish = get_dish(session, change.new_dish_id or "")
        validate_orderable_dish(session, new_dish, strict)
        quantity = _check_quantity(change.quantity if change.quantity is not None else current[change.dish_id])
        if new_dish.restaurant_id != cart.restaurant_id:
            if not change.replace_cart:
                raise CommerceError(
                    "CART_HAS_OTHER_RESTAURANT",
                    "The replacement is from a different restaurant; a cart holds one restaurant.",
                    {"cart_restaurant_id": cart.restaurant_id},
                )
            proposed = {}
        else:
            proposed.pop(change.dish_id, None)
        proposed[new_dish.id] = proposed.get(new_dish.id, 0) + quantity
        _check_quantity(proposed[new_dish.id])
        prices[new_dish.id] = new_dish.price
        new_restaurant_id = new_dish.restaurant_id

    if not proposed:
        new_restaurant_id = None

    current_total = sum(prices[d] * q for d, q in current.items())
    proposed_total = sum(prices[d] * q for d, q in proposed.items())
    increases = proposed_total > current_total

    # Explicit spending limit for this order: a hard cap, never exceeded by an increase. The caller may not know the newest
    # one, which can come from another chat. So a change only tightens it, and set_limit is the one way to raise it.
    limit = max_total if max_total is not None else limit_before
    if change.action == "set_limit":
        limit = max_total
    elif limit_before is not None and limit is not None:
        limit = min(limit, limit_before)
    if limit is not None and increases and proposed_total > limit:
        kept = {"hint": "This limit is kept with the cart, and max_total can only lower it. If the user raised it, use edit_cart with "
                        "action=set_limit first."} if limit == limit_before else {}
        raise CommerceError(
            "SPENDING_LIMIT_EXCEEDED",
            f"That would make the total ₹{proposed_total}, above your limit of ₹{limit}.",
            {"limit": limit, "proposed_total": proposed_total} | kept,
        )

    # Default budget: going above it needs the user's explicit approval for this exact change.
    approved_now: int | None = None
    budget = user.default_budget
    if budget is not None and increases and proposed_total > budget and proposed_total > (cart.budget_override or 0):
        change_payload = asdict(change)
        if budget_approval_id is None:
            approval = approvals.create(
                session, user_id, "budget_approval", proposed_total,
                cart_version=cart.version, payload={"change": change_payload, "max_total": max_total},
            )
            return CartMutationOut(
                status="pending_approval",
                message=_budget_message(proposed_total, budget),
                cart=cart_view(session, user, cart),
                approval=approvals.to_request(approval, _budget_message(proposed_total, budget)),
            )
        approval = approvals.find_valid(session, user_id, budget_approval_id, "budget_approval")
        if (
            approval.payload.get("change") != change_payload
            or approval.cart_version != cart.version
            or approval.amount != proposed_total
        ):
            raise CommerceError(
                "APPROVAL_MISMATCH",
                "The approval was for a different change or cart; ask the user again.",
                {"approved_amount": approval.amount, "proposed_total": proposed_total},
            )
        approvals.consume(approval)
        approved_now = proposed_total

    # Write. Rejections above never reach this point, so a failed change leaves the cart intact.
    items_by_dish = {item.dish_id: item for item in cart.items}
    for dish_id, item in items_by_dish.items():
        if dish_id not in proposed:
            cart.items.remove(item)
        elif item.quantity != proposed[dish_id]:
            item.quantity = proposed[dish_id]
    for dish_id, quantity in proposed.items():
        if dish_id not in items_by_dish:
            cart.items.append(CartItem(dish_id=dish_id, quantity=quantity, dish=session.get(Dish, dish_id)))
    cart.restaurant_id = new_restaurant_id
    # Clearing is a new start. Taking out the last dish is not one, so the user's limit and rules stay.
    cart.spending_limit = limit if change.action != "clear" else None
    cart.order_rules = rules.model_dump() if rules and change.action != "clear" else None
    if approved_now is not None:
        cart.budget_override = approved_now
    if not proposed:
        cart.budget_override = None
    cart.updated_at = utcnow()  # forces the versioned UPDATE even if only items changed
    try:
        session.flush()
    except StaleDataError as exc:
        raise CommerceError("CART_CONFLICT", "The cart changed at the same time; read it and retry.") from exc

    invalidate_previews(session, user_id)
    approvals.supersede(session, user_id, "budget_approval")
    session.refresh(cart)
    return CartMutationOut(
        status="applied",
        message=_applied_message(change, proposed_total),
        cart=cart_view(session, user, cart),
    )


def _applied_message(change: ProposedChange, total: int) -> str:
    verbs = {
        "add": "Added to cart",
        "set_quantity": "Quantity updated",
        "remove": "Item removed",
        "clear": "Cart cleared",
        "replace": "Item replaced",
        "set_limit": "Spending limit changed",
    }
    return f"{verbs[change.action]}. Cart total is now ₹{total}. Any earlier preview is no longer valid."


def clear_after_order(session: Session, cart: Cart) -> None:
    for item in list(cart.items):
        cart.items.remove(item)
    cart.restaurant_id = None
    cart.spending_limit = None
    cart.order_rules = None
    cart.budget_override = None
    cart.updated_at = utcnow()


def pending_budget_approval(session: Session, user_id: str) -> PendingAction | None:
    return approvals.latest_pending(session, user_id, "budget_approval")
