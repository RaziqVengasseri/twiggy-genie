"""A small, fixed part of evals/made_up_orders.py: the same made-up orders in every run, without a model."""

from __future__ import annotations

import random
from collections import Counter

import pytest

from app.main import create_app
from evals.made_up_orders import CITIES, RULES, chat_problems, make_up, misread
from evals.run_evals import Catalogue, EvalClient


@pytest.mark.parametrize("chance", [None, 0.4, 0.8], ids=["one rule", "some rules", "many rules"])
def test_every_part_of_a_made_up_order_is_understood(chance):
    rng, wrong = random.Random(2512), {}
    for _ in range(400):
        text, means = make_up(rng, chance)
        if parts := misread(text, means):
            wrong[text] = parts
    protecting = {text: parts for text, parts in wrong.items() if set(parts) & set(RULES)}
    assert not protecting  # a limit, a time, an allergy, a diet or a spice level that got lost
    assert len(wrong) <= 2


@pytest.mark.anyio
@pytest.mark.parametrize("city", CITIES)
async def test_made_up_orders_in_the_real_chat(engine, city):
    rng, app, catalogue = random.Random(CITIES.index(city)), create_app(), Catalogue()
    client, found = EvalClient(None, app), []
    async with app.router.lifespan_context(app):
        for diet in ("nonveg", "veg", "eggetarian", "jain"):
            for allergens in ([], ["peanut"], ["dairy", "egg"]):
                text, means = make_up(rng, 0.5)
                broken, poor, _, reply = await chat_problems(client, catalogue, text, means, {"diet": diet, "allergens": allergens, "city": city, "budget": 900})
                found += [(problem, text, reply) for problem in broken + poor]
    await client.http.aclose()
    assert not found


def test_the_same_seed_gives_the_same_orders():
    first, again = random.Random(7), random.Random(7)
    assert [make_up(first, 0.4) for _ in range(50)] == [make_up(again, 0.4) for _ in range(50)]


def test_the_check_itself_notices_mistakes():
    """A sentence whose stated meaning is wrong must be reported, part by part."""
    said = "order two masala dosas under 300 in 30 minutes, no peanuts"
    means = {"limit": 300, "minutes": 30, "allergy": {"peanut"}, "quantity": 2, "dish": "masala dosa"}
    assert misread(said, means) == []
    wrong = {"limit": 250, "minutes": 20, "allergy": {"dairy"}, "diet": "jain", "spice": "mild", "quantity": 3, "dish": "idli"}
    assert misread(said, wrong) == ["limit", "minutes", "allergy", "diet", "spice", "quantity", "dish"]
    assert Counter(misread("track my order", {"quantity": None, "dish": None})) == Counter(["request"])
