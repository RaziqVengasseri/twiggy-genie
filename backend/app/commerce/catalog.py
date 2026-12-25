"""Restaurant discovery and menus.

Hard constraints (city, open status, diet, allergens, price, ETA, spice, rating) are applied in code
before any ranking. The user's diet and allergens are ALWAYS applied, whatever the caller asks for,
so no client can "search past" them.
"""

from __future__ import annotations

import difflib
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from functools import lru_cache
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.commerce.context import UserContext
from app.commerce.errors import CommerceError
from app.commerce.free_text import SPELLINGS
from app.commerce.free_text import read as read_free_text
from app.commerce.geo import haversine_km, travel_minutes
from app.commerce.rules import (
    against_the_diet,
    allergens_in_dish,
    diet_allows,
    dish_violations,
    normalize_allergens,
    unverifiable_note,
)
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

_STOPWORDS = set("""
a an the some something anything food order me us we i you want need please get find show search for with and or of in on at to from by is are be
that this it which what has have can my our dish dishes item items like would any one restaurant restaurants place places near nearby delivery
eat meal meals lunch dinner tonight today now good nice tasty
""".split())  # noqa: SIM905 - a block of words is easier to read and extend than a list of quoted strings
# Words for a whole cuisine. "Biryani" is missing on purpose: it is a dish too, and other restaurants also cook it.
_CUISINE_CALLED = {
    "north indian": "North Indian", "south indian": "South Indian", "chinese": "Chinese", "seafood": "Seafood", "street food": "Street Food",
    "snack": "Street Food", "healthy": "Healthy", "light": "Healthy", "dessert": "Desserts", "sweet": "Desserts",
}
_CUISINE = re.compile(rf"\b({'|'.join(_CUISINE_CALLED)})s?\b")
_SIZES = {"large", "regular", "combo", "special"}


def _word_list(text: str) -> list[tuple[str, str]]:
    """The words of a name or a search as they were written, each with its plain form: "dosas" is "dosa", "briyani" is "biryani"."""
    found = [w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in _STOPWORDS and len(w) > 1]
    plain = [w[:-1] if len(w) > 4 and w.endswith("s") else w for w in found]
    return [(word, SPELLINGS.get(p, p)) for word, p in zip(found, plain, strict=True)]


@lru_cache(maxsize=4096)
def _tokens(text: str) -> frozenset[str]:
    return frozenset(plain for _, plain in _word_list(text))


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


def _query_score(tokens: frozenset[str], d: Dish, r: Restaurant) -> float:
    dish_tokens = _tokens(d.name)
    score = 2.0 * len(tokens & dish_tokens)
    score += 1.0 * len(tokens & _tokens(r.cuisine))
    # "chicken biryani" should prefer dishes containing both words over dishes with one.
    if tokens <= dish_tokens:
        score += 3.0
    # "masala dosa" means Masala Dosa before Mysore Masala Dosa.
    if tokens == _tokens(d.base_name):
        score += 2.0
    return score


def _name_match(tokens: frozenset[str], d: Dish) -> int:
    """For "the cheapest dosa" only the dish name counts. A place called Dosa Co must not come before a cheaper dosa."""
    return len(tokens & _tokens(d.name)) + (tokens == _tokens(d.base_name))


# How the note to the client names a reason, by the field of SearchExclusions that counts it.
_LEFT_OUT_FOR = {"closed_restaurants": "a closed restaurant", "diet": "the user's diet", "allergens": "allergens", "price": "the price",
                 "eta": "the delivery time", "spice": "the spice level", "rating": "the rating", "no_match": "the other filters"}


@dataclass(frozen=True)
class _Wish:
    """What the free text asks for, once the rules in it have become filters."""

    places: list[Restaurant]
    named: bool  # the text names these places
    cuisines: list[str]
    text: str
    tokens: frozenset[str]  # for the ranking
    names: frozenset[str]  # a dish must have at least one of these words
    wanted: frozenset[str]  # a dish with all of these is what was asked for
    unknown: list[str]  # words that stand on no menu of the city


def _read_wish(text: str, cuisine: str | None, in_city: list[Restaurant]) -> _Wish:
    places, named = in_city, False
    for name_of in (lambda r: r.name, lambda r: re.sub(r"\s*\d+$", "", r.name)):  # "Chaat Hub 1", or both that are called Chaat Hub
        found = [r for r in in_city if re.search(rf"\b{re.escape(name_of(r).lower())}\b", text)]
        if found:
            places, named = found, True
            for r in found:
                text = re.sub(rf"\b{re.escape(name_of(r).lower())}\b", " ", text)
            break
    cuisines = [cuisine] if cuisine else [_CUISINE_CALLED[word] for word in _CUISINE.findall(text)]
    text = " ".join(_CUISINE.sub(lambda word: " " if _CUISINE_CALLED[word[1]] in cuisines else word[0], text).split())
    tokens = _tokens(text)
    on_menus = frozenset[str]().union(*(_tokens(r.cuisine) for r in in_city), *(_tokens(d.name) for r in in_city for d in r.dishes))
    unknown = list(dict.fromkeys(word for word, plain in _word_list(text) if plain not in on_menus | {"veg"}))
    names = tokens - {"veg"} - _SIZES
    if cuisines and not cuisine and not names & on_menus:
        names = frozenset()  # "south indian breakfast": the cuisine is understood, and the note names the rest
    if not names:
        tokens -= {"veg"}  # alone it is only a diet. Next to a name it also ranks: Veg Dum Biryani comes before Paneer Biryani.
    return _Wish(places, named, cuisines, text, tokens, names, (tokens - {"veg"}) & on_menus, unknown)


def _why_not(d: Dish, r: Restaurant, eta: int, f: SearchFilters, wish: _Wish, user: UserContext, allergens: list[str]) -> str | None:
    """The first filter or rule that removes a dish, as the field of SearchExclusions that counts it."""
    own = _tokens(d.name)
    if (wish.names and not wish.names & (own | _tokens(r.cuisine))) or (f.match_all and not wish.tokens <= own):
        return "no_match"
    if f.nonveg_only and d.veg_type != "nonveg":
        return "no_match"  # a wish, not a rule: this dish is allowed, it is just not what was asked for
    if (f.veg_only and d.veg_type != "veg") or (f.jain_only and not diet_allows("jain", d.veg_type, d.jain_friendly)):
        return "diet"
    broken = {v.code for v in dish_violations(name=d.name, diet=user.diet, user_allergens=allergens, veg_type=d.veg_type,
                                              jain_friendly=d.jain_friendly, allergens=list(d.allergens or []))}
    if broken:
        return "diet" if "DIET_VIOLATION" in broken else "allergens"
    if f.max_price is not None and d.price > f.max_price:
        return "price"
    if (f.min_spice is not None and d.spice_level < f.min_spice) or (f.max_spice is not None and d.spice_level > f.max_spice):
        return "spice"
    return "eta" if f.max_eta_minutes is not None and eta > f.max_eta_minutes else None


def _name_notes(city: str, wish: _Wish, left_out: Counter[str], reasons: dict[str, set[str]], *, exact: bool, results: bool) -> list[str]:
    """Say it when a search did not find what was asked for, so that no client swaps a dish without telling the user."""
    notes = []
    if wish.unknown:
        notes.append(f"No dish, cuisine or restaurant in {city} is called: {', '.join(wish.unknown)}. "
                     + ("The results match only the other words. " if results else "")
                     + "Use the filters and sort_by for spice, price, time and rating, and tell the user if there is no such dish.")
    why = ", ".join(f"{number} for {_LEFT_OUT_FOR[reason]}" + (f" ({', '.join(sorted(reasons[reason]))})" if reasons.get(reason) else "")
                    for reason, number in left_out.most_common())
    if not exact and results:
        notes.append(f"No dish that fits has all the words of '{wish.text}'.{f' Left out: {why}.' if why else ''} The results share only "
                     "some of the words. Tell the user this and the reason, and do not swap the dish without asking.")
    elif not exact and why:
        notes.append(f"Every dish called '{wish.text}' was left out: {why}. Tell the user the reason.")
    return notes


def search(session: Session, user: UserContext, f: SearchFilters) -> SearchOut:
    said = read_free_text(f.query)
    f = replace(f, veg_only=f.veg_only or said.veg_only, jain_only=f.jain_only or said.jain_only,
                nonveg_only=f.nonveg_only or said.nonveg_only, max_price=min(filter(None, (f.max_price, said.max_price)), default=None))
    excluded_allergens = sorted({*user.allergens, *normalize_allergens([*f.exclude_allergens, *said.avoid])})
    order = _ORDER[f.sort_by]

    stmt = select(Restaurant).where(Restaurant.city == user.city).options(selectinload(Restaurant.dishes))
    if f.restaurant_id:
        stmt = stmt.where(Restaurant.id == f.restaurant_id)
    in_city = list(session.scalars(stmt))
    wish = _read_wish(said.names, (f.cuisine or "").strip() or None, in_city)

    ex = SearchExclusions()
    left_out: Counter[str] = Counter()  # dishes with every word that was asked for, by what removed them
    left_out_reasons: dict[str, set[str]] = {"allergens": set(), "diet": set()}
    found: list[tuple[RestaurantOut, list[tuple[float, bool, DishOut]]]] = []
    for r in wish.places:
        if wish.cuisines and not any(c.lower() in r.cuisine.lower() for c in wish.cuisines):
            continue
        called = {d.id for d in r.dishes if wish.wanted <= _tokens(d.name) | _tokens(r.cuisine)}
        if (closed := not r.is_open and not f.include_closed) or (f.min_rating is not None and r.rating < f.min_rating):
            reason = "closed_restaurants" if closed else "rating"
            setattr(ex, reason, getattr(ex, reason) + 1)
            left_out[reason] += len(called)
            continue
        r_out = restaurant_out(r, user)
        scored: list[tuple[float, bool, DishOut]] = []
        for d in r.dishes:
            reason = _why_not(d, r, d.prep_minutes + r_out.travel_minutes, f, wish, user, excluded_allergens)
            if reason:
                setattr(ex, reason, getattr(ex, reason) + 1)
                left_out[reason] += d.id in called
                if reason == "allergens":
                    contains = allergens_in_dish(name=d.name, veg_type=d.veg_type, allergens=list(d.allergens or []), user_allergens=excluded_allergens)
                    ex.allergen_names = sorted({*ex.allergen_names, *contains})
                    left_out_reasons[reason] |= set(contains) if d.id in called else set()
                if reason == "diet":
                    against = {against_the_diet(d.veg_type)}
                    ex.diet_reasons = sorted({*ex.diet_reasons, *against})
                    left_out_reasons[reason] |= against if d.id in called else set()
                continue
            relevance = _query_score(wish.tokens, d, r) if f.sort_by == "best" else _name_match(wish.tokens, d)
            scored.append((relevance, d.id in called, dish_out(d, user, r_out.travel_minutes)))
        found.append((r_out, scored))

    # Dishes that have only some of the words are shown when there is nothing better, and then the note says so.
    exact = any(is_it for _, scored in found for _, is_it, _ in scored)
    matches: list[tuple[float, RestaurantMatch]] = []
    total = 0
    for r_out, everything in found:
        scored = [s for s in everything if s[1] or not exact]
        ex.no_match += len(everything) - len(scored)
        if not scored:
            continue
        total += len(scored)
        scored.sort(key=lambda s: (-s[0], *order(s[2])))
        dishes = [dish for _, _, dish in scored[: max(1, f.dishes_per_restaurant)]]
        fastest = min(dish.eta_minutes or 0 for _, _, dish in scored)
        matches.append((scored[0][0], RestaurantMatch(restaurant=r_out, dishes=dishes, fastest_eta_minutes=fastest)))

    if f.sort_by == "best":
        matches.sort(key=lambda m: (-m[0], -m[1].restaurant.rating, m[1].fastest_eta_minutes or 0))
    else:
        matches.sort(key=lambda m: (-m[0], *order(m[1].dishes[0])))
    results = [m[1] for m in matches[: max(1, f.limit)]]

    notes = [unverifiable_note(excluded_allergens)]
    if said.vegan:
        notes.append("No menu has a vegan label. These are vegetarian dishes without dairy and egg on their allergen list; tell the user this.")
    notes += _name_notes(user.city, wish, +left_out if wish.wanted else Counter(), left_out_reasons, exact=exact, results=bool(results))
    if wish.cuisines and not any(c.lower() in r.cuisine.lower() for c in wish.cuisines for r in in_city):
        known = ", ".join(sorted({r.cuisine for r in in_city}))
        notes.append(f"No restaurant in {user.city} has the cuisine '{' or '.join(wish.cuisines)}'. Cuisines there: {known}.")
    elif not results and wish.named:
        names = " and ".join(r.name for r in wish.places)
        notes.append(f"{names}: closed, no orders at the moment." if ex.closed_restaurants == len(wish.places)
                     else f"{names}: no dish there matches all constraints.")
    elif not results and not wish.unknown:
        notes.append(f"No open restaurant in {user.city} has a dish matching all constraints. "
                     "See 'excluded' for which constraints removed candidates.")
    filters = {
        k: v
        for k, v in dict(
            query=f.query, cuisine=" or ".join(wish.cuisines) or None, veg_only=f.veg_only or None,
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
