"""The sentences on the start page. Each one is checked first, so a vegetarian never reads "Chicken biryani for two"."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.commerce.catalog import SearchFilters, search
from app.commerce.context import UserContext
from app.models import Order

# What the user can say, and the search that must find something for it. The first ones that work are shown.
IDEAS: tuple[tuple[str, dict[str, Any]], ...] = (
    ("Something spicy under ₹300 that arrives in 30 minutes", {"min_spice": 3, "max_price": 300, "max_eta_minutes": 30}),
    ("Chicken biryani for two", {"query": "chicken biryani", "match_all": True}),
    ("Veg biryani for two", {"query": "veg biryani", "match_all": True}),
    ("A dessert under ₹150", {"cuisine": "Desserts", "max_price": 150}),
    ("A light lunch, nothing too spicy", {"max_spice": 2}),
    ("Something under ₹300 that arrives in 45 minutes", {"max_price": 300, "max_eta_minutes": 45}),
    ("Dinner for two under ₹700", {"max_price": 350}),
    ("Which restaurants are open?", {}),
)
SHOWN = 4


def suggestions(session: Session, user: UserContext) -> list[str]:
    works = []
    for sentence, wish in IDEAS:
        if search(session, user, SearchFilters(**wish, limit=1)).total_matching_dishes:
            works.append(sentence)
        if len(works) == SHOWN:
            break
    ordered_before = session.scalar(select(Order.id).where(Order.user_id == user.user_id).limit(1))
    return [*works, "Track my order" if ordered_before else "What can you do?"]
