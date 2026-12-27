"""Names Genie can recognise in a sentence: dishes, sizes, cuisines and restaurants.

This is language knowledge only (like a dictionary), read once from the catalogue. Prices, availability and every
change still go through the MCP tools.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import session_scope
from app.models import Dish, Restaurant

_VARIANT = re.compile(r"\s+\((Combo|Large|Regular|Special)\)$")


@dataclass(frozen=True)
class RestaurantRef:
    id: str
    name: str
    city: str


@dataclass
class _Names:
    dishes: list[str] = field(default_factory=list)
    cuisine_by_dish: dict[str, str] = field(default_factory=dict)
    restaurants: list[RestaurantRef] = field(default_factory=list)


_names = _Names()


def load(session: Session) -> None:
    """Read the names, once per process. A turn does this in its first unit of work, so the event loop never waits for it."""
    if _names.dishes:
        return
    pairs = session.execute(
        select(Dish.base_name, Restaurant.cuisine).join(Restaurant, Restaurant.id == Dish.restaurant_id).distinct()
    ).all()
    rows = session.execute(select(Restaurant.id, Restaurant.name, Restaurant.city)).all()
    _names.cuisine_by_dish = {name.lower(): cuisine for name, cuisine in pairs}
    _names.restaurants = [RestaurantRef(*row) for row in rows]
    _names.dishes = sorted({name for name, _ in pairs})


def _load() -> _Names:
    if not _names.dishes:
        with session_scope() as session:
            load(session)
    return _names


def dish_names() -> list[str]:
    return _load().dishes


def cities() -> list[str]:
    return list(dict.fromkeys(r.city for r in _load().restaurants))


def restaurant_names() -> list[str]:
    return [r.name for r in _load().restaurants]


def short_name(restaurant: str) -> str:
    """"Sweet Corner 85" -> "Sweet Corner"."""
    return re.sub(r"\s*\d+$", "", restaurant)


def _plain(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def find_restaurant(name: str, city: str) -> tuple[RestaurantRef | None, list[RestaurantRef]]:
    """(the restaurant with this name in the city, close spellings). A close spelling is never used without asking."""
    local = [r for r in _load().restaurants if r.city == city]
    exact = next((r for r in local if _plain(r.name) == _plain(name) or r.id.lower() == name.lower()), None)
    if exact:
        return exact, []
    called_so = [r for r in local if _plain(short_name(r.name)) == _plain(name)]  # "Sweet Corner" is Sweet Corner 85, if there is only one
    if called_so:
        return (called_so[0], []) if len(called_so) == 1 else (None, called_so)
    close = difflib.get_close_matches(name.lower(), [r.name.lower() for r in local], n=2, cutoff=0.7)
    return None, [r for r in local if r.name.lower() in close]


def city_of(name: str) -> str | None:
    """Where a restaurant with exactly this name is, whatever the user's own city."""
    return next((r.city for r in _load().restaurants if _plain(r.name) == _plain(name)), None)


_ALSO_CALLED = {"Bengaluru": "bangalore", "Mumbai": "bombay", "Chennai": "madras", "Delhi": "new delhi"}


def without_city(text: str, city: str) -> str:
    """"a dosa in Mumbai" -> "a dosa", for a user in Mumbai."""
    names = "|".join(filter(None, (_ALSO_CALLED.get(city), city.lower())))
    return re.sub(rf"\b(?:(?:i(?:'m| am| live| stay)|we(?:'re| are| live)) )?(?:in|at|to|from|near|around|within) (?:{names})\b[\s,]*", " ", text,
                  flags=re.IGNORECASE).strip()


def base_name(dish_name: str) -> str:
    """"Masala Dosa (Large)" -> "Masala Dosa"."""
    return _VARIANT.sub("", dish_name)


SIZES = ("large", "regular", "combo", "special")


def size_of(dish_name: str) -> str | None:
    found = _VARIANT.search(dish_name)
    return found.group(1).lower() if found else None


def words_of(text: str) -> set[str]:
    """Words for matching names: lower case, without a plural s."""
    return {w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w
            for w in re.findall(r"[a-z0-9]+", text.lower())}


def names_match(dish_name: str, query: str) -> bool:
    """Every word of the query must be in the dish name: "dosa" fits Masala Dosa, "paneer pizza" fits nothing."""
    wanted = words_of(query)
    return bool(wanted) and wanted <= words_of(dish_name)


def cuisine_of(dish_query: str | None) -> str | None:
    """The cuisine a dish belongs to, used only to suggest related food."""
    known = _load().cuisine_by_dish
    if not dish_query:
        return None
    if dish_query.lower() in known:
        return known[dish_query.lower()]
    return next((cuisine for name, cuisine in known.items() if names_match(name, dish_query)), None)
