"""Words Genie uses, and the small dish record ("option") passed between steps.

Replies are templates filled from tool results. The model never writes them, so it cannot invent a price or a dish.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from app.agent.mcp_client import ToolOutcome
from app.commerce.rules import dish_allergens

_ALLERGEN_NAMES = {"peanut": "peanuts", "tree_nut": "tree nuts"}


def money(value: int | None) -> str:
    return f"₹{value:,}" if value is not None else "-"


def contents(o: dict[str, Any]) -> str:
    """"contains dairy and tree nuts", for a dish as the menus list it."""
    listed = sorted(dish_allergens(o["veg_type"], o["allergens"]))
    return f"contains {allergens_text(listed)}" if listed else "has no listed allergens"


def join_words(words: Iterable[str], last: str = "and") -> str:
    items = list(words)
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} {last} {items[-1]}" if items else ""


def allergens_text(allergens: Iterable[str], last: str = "and") -> str:
    return join_words((_ALLERGEN_NAMES.get(a, a) for a in allergens), last)


def items_text(items: list[dict[str, Any]]) -> str:
    return ", ".join(f"{i['quantity']} × {i['name']}" for i in items)


def _portions(o: dict[str, Any]) -> str:
    return f"{o['quantity']} × " if (o.get("quantity") or 1) > 1 else ""


def option_lines(options: list[dict[str, Any]]) -> str:
    return "\n".join(
        f"{i}. {_portions(o)}{o['name']} from {o['restaurant_name']}: {money(o['price'])}{' each' if _portions(o) else ''}"
        + (f", about {o['eta_minutes']} min" if o.get("eta_minutes") else "")
        for i, o in enumerate(options, 1)
    )


# --------------------------------------------------------------------------- dish records


def option(dish: dict[str, Any], restaurant: dict[str, Any]) -> dict[str, Any]:
    return {
        "dish_id": dish["id"], "name": dish["name"], "price": dish["price"], "spice_level": dish["spice_level"],
        "veg_type": dish["veg_type"], "jain_friendly": dish.get("jain_friendly", False), "allergens": dish["allergens"],
        "prep_minutes": dish["prep_minutes"], "rating": dish["rating"], "eta_minutes": dish.get("eta_minutes"),
        "restaurant_id": restaurant["id"], "restaurant_name": restaurant["name"], "cuisine": restaurant["cuisine"],
        "distance_km": restaurant.get("distance_km"), "place_rating": restaurant.get("rating"),
    }


def line_as_option(line: dict[str, Any], cart: dict[str, Any]) -> dict[str, Any]:
    """A cart line in the same shape, so "it" can be compared with other dishes."""
    return {
        "dish_id": line["dish_id"], "name": line["name"], "price": line["unit_price"], "quantity": line["quantity"],
        "spice_level": line["spice_level"], "veg_type": line["veg_type"], "jain_friendly": line.get("jain_friendly", False),
        "allergens": line["allergens"], "prep_minutes": line["prep_minutes"], "rating": 0.0,
        "eta_minutes": cart.get("eta_minutes"), "restaurant_id": cart["restaurant_id"],
        "restaurant_name": cart["restaurant_name"], "cuisine": None,
    }


def flatten(search: dict[str, Any]) -> list[dict[str, Any]]:
    """Take one dish from each restaurant in turn, so the first options come from different places."""
    per_restaurant = [[option(d, m["restaurant"]) for d in m["dishes"]] for m in search.get("results", [])]
    depth = max((len(dishes) for dishes in per_restaurant), default=0)
    return [dishes[i] for i in range(depth) for dishes in per_restaurant if i < len(dishes)]


# --------------------------------------------------------------------------- tool results


def summarise(outcome: ToolOutcome) -> str:
    """One line per tool call for the trace shown in the web app."""
    if not outcome.ok:
        return f"{outcome.error_code}: {outcome.error_message}"[:160]
    d = outcome.data
    if outcome.name == "search_restaurants":
        return f"{d.get('total_matching_dishes', 0)} matching dishes in {len(d.get('results', []))} restaurants"
    if outcome.name == "get_menu":
        allowed = sum(1 for x in d.get("dishes", []) if x.get("allowed_for_user"))
        return f"{d['restaurant']['name']}: {allowed} of {len(d.get('dishes', []))} dishes allowed for you"
    if outcome.name in ("add_to_cart", "edit_cart"):
        return f"{d.get('status')}; cart total ₹{d.get('cart', {}).get('total')}"
    if outcome.name == "view_cart":
        return f"{d.get('item_count', 0)} items, total ₹{d.get('total')}"
    if outcome.name == "preview_order":
        return f"preview ready, total ₹{d.get('total')}, ETA {d.get('eta_minutes')} min"
    if outcome.name in ("place_order", "track_order", "cancel_order"):
        return str(d.get("status"))
    return "ok"


def friendly_error(outcome: ToolOutcome, prefix: str) -> str:
    return f"{prefix}: {outcome.error_message or outcome.error_code}"
