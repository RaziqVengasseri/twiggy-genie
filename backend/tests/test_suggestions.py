"""Every sentence that the start page suggests must work for the person who reads it, in every city and with every diet."""

from __future__ import annotations

import pytest

from app.main import create_app
from evals.made_up_orders import CITIES
from evals.run_evals import Catalogue, EvalClient

PEOPLE = [("veg", ["peanut"]), ("jain", []), ("eggetarian", ["dairy", "gluten"]), ("nonveg", ["shellfish"])]


@pytest.mark.anyio
@pytest.mark.parametrize("city", CITIES)
async def test_every_suggestion_has_an_answer(engine, city):
    app, catalogue, wrong = create_app(), Catalogue(), []
    client = EvalClient(None, app)
    async with app.router.lifespan_context(app):
        for diet, allergens in PEOPLE:
            token = await client.token({"diet": diet, "allergens": allergens, "city": city, "budget": 900})
            suggested = await client.get(token, "/api/suggestions")
            assert len(suggested) == len(set(suggested)) >= 3
            for sentence in suggested:
                other = await client.token({"diet": diet, "allergens": allergens, "city": city, "budget": 900})  # a new person, so the cart is empty
                turn = await client.chat(other, sentence, None)
                cart = await client.get(other, "/api/cart")
                dishes = [line["dish_id"] for line in cart["items"]] + [o["dish_id"] for c in turn["cards"] if c["type"] == "options" for o in c["options"]]
                works = dishes or turn["pending"] or sentence == "What can you do?" or sentence == "Which restaurants are open?" and "open" in turn["reply"]
                if not works or any(catalogue.violates(d, diet, allergens) for d in dishes) or "under ₹150" in sentence and not any(catalogue.dishes[d]["price"] <= 150 for d in dishes):
                    wrong.append((diet, allergens, sentence, turn["reply"]))
    await client.http.aclose()
    assert not wrong


@pytest.mark.anyio
async def test_suggestions_need_a_login_and_follow_the_orders(engine):
    app = create_app()
    client = EvalClient(None, app)
    async with app.router.lifespan_context(app):
        assert (await client.http.get("/api/suggestions")).status_code == 401
        token = await client.token({"diet": "nonveg", "allergens": [], "city": "Bengaluru", "budget": 900})
        before = await client.get(token, "/api/suggestions")
        turn = await client.chat(token, "a masala dosa", None)
        await client.chat(token, "yes", turn["conversation_id"])
        after = await client.get(token, "/api/suggestions")
    await client.http.aclose()
    assert before[-1] == "What can you do?" and after[-1] == "Track my order"
    assert "Chicken biryani for two" not in before  # no open restaurant in Bengaluru sells it
