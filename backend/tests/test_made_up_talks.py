"""Long random conversations about one order: after every message the cart must be exactly the expected one."""

from __future__ import annotations

import random

import pytest

from app.main import create_app
from evals.made_up_talks import SAID, Talk, base, play
from evals.run_evals import Catalogue, EvalClient


@pytest.mark.anyio
@pytest.mark.parametrize("seed", range(6))
async def test_the_cart_is_always_the_expected_one(engine, seed):
    app, catalogue, rng = create_app(), Catalogue(), random.Random(seed)
    client = EvalClient(None, app)
    async with app.router.lifespan_context(app):
        talks = [await play(client, catalogue, rng, 10) for _ in range(3)]
    await client.http.aclose()
    assert sum(talk["messages"] for talk in talks) >= 30
    assert not [(talk["wrong"], talk["talk"][-2:]) for talk in talks if talk["wrong"]]


def test_the_expected_cart_follows_the_messages():
    """The script's own bookkeeping, checked without Genie."""
    talk, kinds, stopped = Talk(random.Random(1), Catalogue()), set(), 0
    price = {d: min(dish["price"] for dish in talk.menu if dish["restaurant_id"] == talk.place["id"] and base(dish["name"]) == d) for d in talk.dishes}
    talk.start()
    for turns in range(1200):
        before, limit = dict(talk.cart), talk.limit
        items = [{"name": dish, "unit_price": price[dish], "quantity": n} for dish, n in before.items()]
        # Every second time Genie answers "what if I add another dosa?" with a question, and otherwise the limit is in the way.
        turn = {"pending": "clarify" if talk.asked is not None else "purchase_confirmation", "cards": [], "reply": "Shall I change it to 2? (yes/no)" if turns % 2 else "That is above your limit."}
        yes = talk.asked if turns % 2 else None
        kind, text = talk.next(turn, {"items": items, "restaurant_id": talk.place["id"], "total": sum(price[d] * n for d, n in before.items())})
        kinds.add(kind)
        same = kind in ("ask", "no", "yes", "leave_it")
        stopped += bool(talk.wanted) and not same
        assert kind == "lift" or (dict(talk.cart) == before) == (same or bool(talk.wanted)), (kind, text, before, dict(talk.cart))
        assert kind != "do_it" or yes is not None and talk.cart == yes, "a yes to 'what if' does what was asked, and only after Genie's question"
        assert "{" not in text and all(number > 0 for number in talk.cart.values())
        if talk.limit and sum(talk.cart.values()) > sum(before.values()):
            assert sum(price[d] * n for d, n in talk.cart.items()) <= talk.limit
        if talk.limit != limit:
            assert (talk.limit is None) if kind == "lift" else str(talk.limit) in text or str(talk.limit + 1) in text
    assert kinds == {*SAID} and stopped > 10
