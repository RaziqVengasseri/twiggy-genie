"""Restaurant discovery and menus.

Hard constraints (city, open status, diet, allergens, price, ETA, spice, rating) are applied in code
before any ranking. The user's diet and allergens are ALWAYS applied, whatever the caller asks for,
so no client can "search past" them.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.commerce.context import UserContext
from app.commerce.errors import CommerceError
from app.commerce.geo import haversine_km, travel_minutes
from app.commerce.rules import allergens_in_dish, diet_allows, dish_violations, normalize_allergens, unverifiable_note
from app.commerce.text_safety import UNTRUSTED_NOTICE
from app.commerce.views import (
    AppliedConstraints,
    DishOut,
    MenuOut,
    RestaurantMatch,
    RestaurantOut,
    SearchExclusions,
    SearchOut,
)
from app.models import Dish, Restaurant

_STOPWORDS = {
    "a", "an", "the", "some", "something", "food", "order", "me", "want", "i", "please", "get", "for", "with",
    "and", "of", "in", "to", "from", "my", "dish", "dishes", "item", "items", "like", "would", "any",
}


def _tokens(text: str | None) -> set[str]:
    words = re.findall(r"[a-z0-9]+", (text or "").lower())
    result = set()
    for w in words:
        if w in _STOPWORDS or len(w) < 2:
            continue
        result.add(w[:-1] if len(w) > 4 and w.endswith("s") else w)
    return result


# The answer holds only a few dishes per restaurant, so the order decides what the caller gets to see. "The cheapest dosa"
# therefore has to be sorted here, before the list is shortened.
SortBy = Literal["best", "price", "priciest", "eta", "mildest", "spiciest"]
_ORDER: dict[str, Callable[[DishOut], tuple]] = {
    "best": lambda d: (-d.rating, d.eta_minutes or 0, d.price),
    "price": lambda d: (d.price, -d.rating),
    "priciest": lambda d: (-d.price, -d.rating),
    "eta": lambda d: (d.eta_minutes or 0, -d.rating),
    "mildest": lambda d: (d.spice_level, -d.rating),
    "spiciest": lambda d: (-d.spice_level, -d.rating),
}


@dataclass
class SearchFilters:
    query: str | None = None
    cuisine: str | None = None
    veg_only: bool = False
    jain_only: bool = False
    nonveg_only: bool = False
    max_price: int | None = None
    min_rating: float | None = None
    max_eta_minutes: int | None = None
    min_spice: int | None = None
    max_spice: int | None = None
    exclude_allergens: list[str] = field(default_factory=list)
    include_closed: bool = False
    restaurant_id: str | None = None
    limit: int = 8
    dishes_per_restaurant: int = 5
    match_all: bool = False  # every query word must appear in the dish name (for a named dish)
    sort_by: SortBy = "best"


def restaurant_out(r: Restaurant, user: UserContext) -> RestaurantOut:
    distance = haversine_km(user.lat, user.lng, r.lat, r.lng)
    return RestaurantOut(
        id=r.id,
        name=r.name,
        city=r.city,
        cuisine=r.cuisine,
        rating=r.rating,
        price_band=r.price_band,
        is_open=r.is_open,
        open_hours=r.open_hours,
        distance_km=round(distance, 2),
        travel_minutes=travel_minutes(distance),
        description=r.description_safe,
        description_notice=UNTRUSTED_NOTICE if r.description_flagged else None,
    )


def dish_out(d: Dish, user: UserContext, travel: int | None) -> DishOut:
    violations = dish_violations(
        name=d.name,
        diet=user.diet,
        user_allergens=list(user.allergens),
        veg_type=d.veg_type,
        jain_friendly=d.jain_friendly,
        allergens=list(d.allergens or []),
    )
    return DishOut(
        id=d.id,
        name=d.name,
        price=d.price,
        veg_type=d.veg_type,  # type: ignore[arg-type]
        jain_friendly=d.jain_friendly,
        spice_level=d.spice_level,
        allergens=list(d.allergens or []),
        prep_minutes=d.prep_minutes,
        rating=d.rating,
        eta_minutes=(d.prep_minutes + travel) if travel is not None else None,
        allowed_for_user=not violations,
        blocked_reasons=[v.message for v in violations],
    )


def _query_score(tokens: set[str], d: Dish, r: Restaurant) -> float:
    if not tokens:
        return 0.0
    dish_tokens = _tokens(d.name)
    score = 2.0 * len(tokens & dish_tokens)
    score += 1.0 * len(tokens & _tokens(r.cuisine))
    score += 1.0 * len(tokens & _tokens(r.name))
    # "chicken biryani" should prefer dishes containing both words over dishes with one.
    if tokens and tokens <= dish_tokens:
        score += 3.0
    # "masala dosa" means Masala Dosa before Mysore Masala Dosa.
    if tokens == _tokens(d.base_name):
        score += 2.0
    return score


def _name_match(tokens: set[str], d: Dish) -> int:
    """For "the cheapest dosa" only the dish name counts. A place called Dosa Co must not come before a cheaper dosa."""
    return len(tokens & _tokens(d.name)) + (tokens == _tokens(d.base_name))


def search(session: Session, user: UserContext, f: SearchFilters) -> SearchOut:
    request_allergens = normalize_allergens(f.exclude_allergens)
    excluded_allergens = sorted(set(user.allergens) | set(request_allergens))
    query_tokens = _tokens(f.query)
    cuisine = (f.cuisine or "").strip().lower() or None
    order = _ORDER[f.sort_by]

    stmt = select(Restaurant).where(Restaurant.city == user.city).options(selectinload(Restaurant.dishes))
    if f.restaurant_id:
        stmt = stmt.where(Restaurant.id == f.restaurant_id)
    restaurants = session.scalars(stmt).all()

    ex = SearchExclusions()
    matches: list[tuple[float, RestaurantMatch]] = []
    total = 0
    for r in restaurants:
        if cuisine and cuisine not in r.cuisine.lower():
            continue
        if not r.is_open and not f.include_closed:
            ex.closed_restaurants += 1
            continue
        if f.min_rating is not None and r.rating < f.min_rating:
            ex.rating += 1
            continue
        r_out = restaurant_out(r, user)
        scored: list[tuple[float, DishOut]] = []
        for d in r.dishes:
            score = _query_score(query_tokens, d, r)
            if query_tokens and score <= 0:
                ex.no_match += 1
                continue
            if f.match_all and query_tokens and not query_tokens <= _tokens(d.name):
                ex.no_match += 1
                continue
            if f.nonveg_only and d.veg_type != "nonveg":
                ex.no_match += 1  # a wish, not a rule: this dish is allowed, it is just not what was asked for
                continue
            violations = dish_violations(
                name=d.name, diet=user.diet, user_allergens=excluded_allergens, veg_type=d.veg_type,
                jain_friendly=d.jain_friendly, allergens=list(d.allergens or []),
            )
            if (f.veg_only and d.veg_type != "veg") or (
                f.jain_only and not diet_allows("jain", d.veg_type, d.jain_friendly)
            ):
                ex.diet += 1
                continue
            if any(v.code == "DIET_VIOLATION" for v in violations):
                ex.diet += 1
                continue
            if any(v.code == "ALLERGEN_VIOLATION" for v in violations):
                ex.allergens += 1
                ex.allergen_names = sorted({*ex.allergen_names, *allergens_in_dish(
                    name=d.name, veg_type=d.veg_type, allergens=list(d.allergens or []), user_allergens=excluded_allergens)})
                continue
            if f.max_price is not None and d.price > f.max_price:
                ex.price += 1
                continue
            if f.min_spice is not None and d.spice_level < f.min_spice:
                ex.spice += 1
                continue
            if f.max_spice is not None and d.spice_level > f.max_spice:
                ex.spice += 1
                continue
            eta = d.prep_minutes + r_out.travel_minutes
            if f.max_eta_minutes is not None and eta > f.max_eta_minutes:
                ex.eta += 1
                continue
            relevance = score if f.sort_by == "best" else _name_match(query_tokens, d)
            scored.append((relevance, dish_out(d, user, r_out.travel_minutes)))
        if not scored:
            continue
        total += len(scored)
        scored.sort(key=lambda s: (-s[0], *order(s[1])))
        dishes = [s[1] for s in scored[: max(1, f.dishes_per_restaurant)]]
        best = scored[0][0]
        fastest = min(dish.eta_minutes or 0 for _, dish in scored)
        matches.append((best, RestaurantMatch(restaurant=r_out, dishes=dishes, fastest_eta_minutes=fastest)))

    if f.sort_by == "best":
        matches.sort(key=lambda m: (-m[0], -m[1].restaurant.rating, m[1].fastest_eta_minutes or 0))
    else:
        matches.sort(key=lambda m: (-m[0], *order(m[1].dishes[0])))
    results = [m[1] for m in matches[: max(1, f.limit)]]
    notes = [unverifiable_note(excluded_allergens)]
    if cuisine and not any(cuisine in r.cuisine.lower() for r in restaurants):
        known = ", ".join(sorted({r.cuisine for r in restaurants}))
        notes.append(f"No restaurant in {user.city} has the cuisine '{f.cuisine}'. Cuisines there: {known}.")
    elif not results:
        notes.append(f"No open restaurant in {user.city} has a dish matching all constraints. "
                     "See 'excluded' for which constraints removed candidates.")
    filters = {
        k: v
        for k, v in dict(
            query=f.query, cuisine=f.cuisine, veg_only=f.veg_only or None,
            jain_only=f.jain_only or None, nonveg_only=f.nonveg_only or None, max_price=f.max_price,
            min_rating=f.min_rating, max_eta_minutes=f.max_eta_minutes, min_spice=f.min_spice,
            max_spice=f.max_spice, restaurant_id=f.restaurant_id, match_all=f.match_all or None,
            sort_by=f.sort_by if f.sort_by != "best" else None,
        ).items()
        if v is not None
    }
    return SearchOut(
        results=results,
        total_matching_dishes=total,
        constraints=AppliedConstraints(
            city=user.city, diet=user.diet, excluded_allergens=excluded_allergens, filters=filters
        ),
        excluded=ex,
        note=" ".join(filter(None, notes)) or None,
    )


def get_restaurant(session: Session, restaurant_id: str) -> Restaurant:
    r = session.get(Restaurant, restaurant_id.strip().upper())
    if r is None:
        raise CommerceError("RESTAURANT_NOT_FOUND", f"No restaurant with id {restaurant_id}. Ids look like R001 and come from "
                            "search_restaurants.", http_status=404)
    return r


def get_dish(session: Session, dish_id: str) -> Dish:
    d = session.get(Dish, dish_id.strip().upper())
    if d is None:
        raise CommerceError("DISH_NOT_FOUND", f"No dish with id {dish_id}. Ids look like D0001 and come from search_restaurants "
                            "or get_menu.", http_status=404)
    return d


def get_menu(session: Session, user: UserContext, restaurant_id: str) -> MenuOut:
    r = get_restaurant(session, restaurant_id)
    r_out = restaurant_out(r, user)
    reason = None
    if not r.is_open:
        reason = "Restaurant is closed (is_open is false) and cannot take orders."
    elif r.city != user.city:
        reason = f"Restaurant is in {r.city}; Twiggy delivers only within your city ({user.city})."
    dishes = [dish_out(d, user, r_out.travel_minutes if r.city == user.city else None) for d in r.dishes]
    return MenuOut(restaurant=r_out, orderable=reason is None, not_orderable_reason=reason, dishes=dishes,
                   note=unverifiable_note(user.allergens))


def find_restaurants_by_name(session: Session, city: str, name: str, limit: int = 3) -> list[tuple[Restaurant, float]]:
    """Fuzzy name lookup within a city. Callers must not silently pick a weak match."""
    target = name.strip().lower()
    candidates = session.scalars(select(Restaurant).where(Restaurant.city == city)).all()
    scored = [(r, difflib.SequenceMatcher(None, target, r.name.lower()).ratio()) for r in candidates]
    scored.sort(key=lambda x: -x[1])
    return scored[:limit]
