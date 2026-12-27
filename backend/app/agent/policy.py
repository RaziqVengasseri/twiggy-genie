"""Every rule and every wish that applies right now, checked in one place.

Rules (diet, allergies, limits): saved profile + this chat + this order are combined here. They only add up: a chat can
make them stricter, never looser. The commerce engine enforces the saved ones again, so Genie cannot bypass them.

Wishes ("spicy", "cheaper", "less spicy") steer what Genie picks. When no dish meets them all, Genie asks.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from app.agent.replies import allergens_text, money
from app.agent.state import ConversationState, OrderMemory, cart_copy
from app.agent.vocabulary import words_of
from app.commerce.context import UserContext
from app.commerce.rules import allergens_in_dish, dish_violations, strictest

DIET_WORDS = {"veg": "vegetarian", "jain": "Jain", "eggetarian": "eggetarian", "nonveg": "non-veg"}


def unique(*groups: Any) -> list[str]:
    return list(dict.fromkeys(item for group in groups for item in group or ()))


@dataclass(frozen=True)
class ActiveRules:
    diets: tuple[str, ...] = ()
    allergens: tuple[str, ...] = ()
    avoid: tuple[str, ...] = ()
    limit: int | None = None
    max_eta: int | None = None
    below: int | None = None  # the user said "under 300", which is kept as 299
    unlisted: tuple[str, ...] = ()  # told in this chat, but on no menu ("mushroom"): only a dish's name can show it

    def problems(self, dish: Mapping[str, Any]) -> list[str]:
        """Why this dish may not be ordered, in plain words. An empty list means it is fine."""
        found: list[str] = []
        for diet in self.diets:
            for violation in dish_violations(
                name=dish["name"], diet=diet, user_allergens=[], veg_type=dish["veg_type"],
                jain_friendly=bool(dish.get("jain_friendly")), allergens=list(dish.get("allergens") or []),
            ):
                egg = violation.code == "DIET_VIOLATION" and dish["veg_type"] != "nonveg" and "egg" in (dish.get("allergens") or [])
                found.append("contains egg" if egg else "isn't Jain-friendly" if "Jain" in violation.message else f"isn't {DIET_WORDS.get(diet, diet)}")
        clash = allergens_in_dish(name=dish["name"], veg_type=dish["veg_type"], allergens=list(dish.get("allergens") or []),
                                  user_allergens=[*self.allergens, *self.unlisted])
        if clash:
            found.append(f"contains {allergens_text(clash, 'and')}")
        name = words_of(f"{dish['name']} {dish.get('cuisine') or ''}")
        found += [f"has {word}" for word in self.avoid if words_of(word) <= name]
        return unique(found)

    def allows(self, dish: Mapping[str, Any]) -> bool:
        return not self.problems(dish)

    def in_words(self) -> list[str]:
        """Short labels, used in replies, in the model's context and as chips in the web app."""
        labels = [DIET_WORDS.get(d, d) for d in self.diets if d != "nonveg"]
        if self.allergens:
            labels.append(f"no {allergens_text(self.allergens, 'or')}")
        labels += [f"no {'Chinese' if word == 'chinese' else word}" for word in self.avoid]
        if self.limit:
            labels.append(f"total under {money(self.below)}" if self.below == self.limit + 1 else f"total up to {money(self.limit)}")
        if self.max_eta:
            labels.append(f"within {self.max_eta} minutes")
        return labels


def labels(diet: str | None, allergens: Any, avoid: Any = (), limit: int | None = None, max_eta: int | None = None, below: int | None = None) -> list[str]:
    """The same short labels for a few single facts."""
    return ActiveRules((diet,) if diet else (), tuple(allergens), tuple(avoid), limit, max_eta, below).in_words()


def active_rules(user: UserContext, state: ConversationState) -> ActiveRules:
    chat, order = state.chat, state.order
    return ActiveRules(
        diets=tuple(unique([user.diet], [d for d in (chat.diet, order.diet) if d])),
        allergens=tuple(unique(user.allergens, chat.allergens, order.allergens)),
        avoid=tuple(order.avoid),
        limit=order.limit,
        max_eta=order.max_eta,
        below=state.below,
        unlisted=tuple(chat.unchecked),
    )


def meet_the_cart(user: UserContext, state: ConversationState, cart: dict[str, Any], told: Mapping[str, Any] | None = None) -> ActiveRules:
    """The cart belongs to the account. A limit or a rule from another chat, the cart page or another app counts in this chat too.
    Returns what this chat did not know yet.

    `state.cart` is what this chat saw last, so only news is taken over. A limit that is gone while there are dishes in the cart
    was taken back by the user. With an empty cart the order has ended, and what this chat was told stays with this chat.
    `told` comes from the message that starts now. It was stored in advance, and it still has to be confirmed in the reply.
    """
    seen, now, told = state.cart or {}, cart_copy(cart), told or {}
    chat, order, limit, known = state.chat, state.order, now["limit"], active_rules(user, state)
    if limit != seen.get("limit") and (limit or now["items"]) and limit != told.get("limit"):
        order.limit = limit
        if limit and limit % 10 == 9:  # 299 came from "under 300", and both mean the same
            state.below = limit + 1
    elsewhere = [a for a in now["rules"].get("exclude_allergens", []) if a not in told.get("allergens", ())]
    order.allergens = unique(order.allergens, [a for a in elsewhere if a not in (*user.allergens, *chat.allergens, *chat.unchecked)])
    diet, strict = now["rules"].get("diet"), strictest(user.diet, chat.diet, order.diet)
    if diet and diet != told.get("diet") and strictest(diet, strict) != strict:
        order.diet = diet
    state.cart = now
    return ActiveRules(diets=(order.diet,) if order.diet and order.diet not in known.diets else (), allergens=tuple(a for a in order.allergens if a not in known.allergens),
                       limit=order.limit if order.limit != known.limit else None, below=state.below)


# --------------------------------------------------------------------------- wishes

SPICE_RANGE = {"spicy": (3, 5), "more_spicy": (4, 5), "medium": (2, 3), "less_spicy": (0, 2), "mild": (0, 1)}


def spice_range(spice: str) -> tuple[int, int]:
    """The lowest and the highest level that a wish allows. "0-2" are levels that the user gave as numbers."""
    low, _, high = spice.partition("-")
    return SPICE_RANGE.get(spice) or (int(low), int(high))


def spice_words(spice: str) -> str:
    if spice in SPICE_RANGE:
        return {"medium": "medium spicy", "less_spicy": "not too spicy", "more_spicy": "very spicy"}.get(spice, spice)
    low, high = spice_range(spice)
    return f"spice level {low}" + ("" if low == high else " or more" if high == 5 else f" to {high}")


def spice_fits(dish: Mapping[str, Any], spice: str) -> bool:
    low, high = spice_range(spice)
    return low <= dish["spice_level"] <= high


_UNKNOWN_TIME = 999
_MEETS: dict[str, Callable[[Mapping[str, Any], Any], bool]] = {
    "price_below": lambda dish, price: dish["price"] < price,
    "price_upto": lambda dish, price: dish["price"] <= price,
    "minutes_below": lambda dish, minutes: (dish.get("eta_minutes") or _UNKNOWN_TIME) < minutes,
    "minutes_upto": lambda dish, minutes: (dish.get("eta_minutes") or 0) <= minutes,
    "spice_below": lambda dish, level: dish["spice_level"] < level,
    "spice_above": lambda dish, level: dish["spice_level"] > level,
    "spice": spice_fits,
    "restaurant": lambda dish, place: dish.get("restaurant_id") == place,
    "restaurant_not": lambda dish, places: dish.get("restaurant_id") not in places,
}


def comparison(base: Mapping[str, Any], compare: str | None, spice: str | None, *, same_restaurant: bool = False,
               other_restaurant: bool = False, left: Sequence[str] = ()) -> dict[str, Any]:
    """"Cheaper", "less spicy", "from the same place" as data, measured from the dish they were said about.

    `left` are the restaurants the user already turned away from.
    """
    wishes: dict[str, Any] = {}
    if compare == "cheaper":
        wishes["price_below"] = base["price"]
    if compare == "faster":
        wishes["minutes_below"] = base.get("eta_minutes") or _UNKNOWN_TIME
    if spice == "less_spicy":
        wishes["spice_below"] = base["spice_level"]
    elif spice == "more_spicy":
        wishes["spice_above"] = base["spice_level"]
    elif spice:
        wishes["spice"] = spice
    if same_restaurant and base.get("restaurant_id"):
        wishes["restaurant"] = base["restaurant_id"]
    if other_restaurant and base.get("restaurant_id"):
        wishes["restaurant_not"] = [*left, base["restaurant_id"]]
    return wishes


def missed(dish: Mapping[str, Any], wishes: Mapping[str, Any]) -> int:
    """How many of the wishes this dish does not meet."""
    return sum(not _MEETS[name](dish, value) for name, value in wishes.items())


def meets(dish: Mapping[str, Any], wishes: Mapping[str, Any]) -> bool:
    return not missed(dish, wishes)


def earlier_wishes(order: OrderMemory, base: Mapping[str, Any], now: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """What was asked before and still counts next to what is asked `now`.

    A wish ends when the user takes a dish that does not meet it (`base`), or says something new about the same thing.
    """
    renewed = {name.partition("_")[0] for name in now or {}}
    return {name: value for name, value in _all_wishes(order).items()
            if name.partition("_")[0] not in renewed and meets(base, {name: value})}


def search_filters(wishes: Mapping[str, Any]) -> dict[str, int] | None:
    """The same wishes as inputs for search_restaurants, or None if nothing can meet them.

    The search returns only a few dishes per restaurant. Filtering its answer afterwards would miss dishes and make
    "I couldn't find anything" untrue, so the search has to do the filtering.
    """
    low, high = spice_range(wishes.get("spice") or "0-5")
    low, high = max(low, wishes.get("spice_above", -1) + 1), min(high, wishes.get("spice_below", 6) - 1)
    price = min(wishes.get("price_below", 10**6) - 1, wishes.get("price_upto", 10**6))
    minutes = min(wishes.get("minutes_below", 10**6) - 1, wishes.get("minutes_upto", 10**6))
    if low > high or price < 1 or minutes < 1:
        return None
    filters = {"max_price": price if price < 10**5 else None, "max_eta_minutes": minutes if minutes < _UNKNOWN_TIME - 1 else None,
               "min_spice": low or None, "max_spice": high if high < 5 else None}
    return {name: value for name, value in filters.items() if value is not None}


def wish_words(wishes: Mapping[str, Any], below: int | None = None) -> list[str]:
    words = {"price_below": lambda v: f"cheaper than {money(v)}", "price_upto": lambda v: f"under {money(v + 1)}" if below == v + 1 else f"up to {money(v)}",
             "minutes_below": lambda v: f"faster than {v} minutes" if v != _UNKNOWN_TIME else "faster",
             "spice_below": lambda v: f"less spicy than level {v}", "spice_above": lambda v: f"spicier than level {v}",
             "spice": spice_words, "restaurant": lambda v: "from the same restaurant",
             "restaurant_not": lambda v: "from another restaurant"}
    return [words[name](value) for name, value in wishes.items()]


def _all_wishes(order: OrderMemory) -> dict[str, Any]:
    wishes, spice, price = dict(order.compared), order.request.get("spice"), order.request.get("max_total")
    if spice and not {"spice_below", "spice_above"} & wishes.keys():
        wishes = {"spice": spice} | wishes
    if price and "price_below" not in wishes:
        wishes["price_upto"] = price
    return wishes


def settle(order: OrderMemory, dish: Mapping[str, Any]) -> None:
    """The user has chosen this dish, so wishes that it does not meet are over."""
    order.compared = {name: value for name, value in order.compared.items() if meets(dish, {name: value})}
    for field, name in (("spice", "spice"), ("max_total", "price_upto")):
        if order.request.get(field) and not meets(dish, {name: order.request[field]}):
            order.request = {k: v for k, v in order.request.items() if k != field}


# --------------------------------------------------------------------------- what the user can see


def context_view(user: UserContext, state: ConversationState) -> dict[str, Any]:
    """Everything Genie is keeping in mind, grouped by lifetime. Returned by the API and shown in the web app."""
    chat, order = state.chat, state.order
    return {
        "saved": {"diet": user.diet, "allergens": list(user.allergens), "default_budget": user.default_budget, "city": user.city},
        "chat": labels(chat.diet, chat.allergens) + [f"{word} (not listed on menus)" for word in chat.unchecked],
        "order": labels(order.diet, order.allergens, order.avoid, order.limit, order.max_eta, state.below)
        + ([f"approved up to {money(order.approved_budget)}"] if order.approved_budget else []),
        "wishes": (["non-veg"] if order.request.get("diet") == "nonveg" else []) + wish_words(_all_wishes(order), state.below),
        "restaurant": (order.restaurant or {}).get("name"),
        "current_intent": state.current_intent,
        "recent_answers": state.history,
    }
