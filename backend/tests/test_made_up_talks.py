"""Long random conversations about one order: after every message the cart must be exactly the expected one."""

from __future__ import annotations

import random

import pytest

from app.main import create_app
from evals.made_up_talks import SAID, Talk, play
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
    talk, kinds = Talk(random.Random(1), Catalogue()), set()
    talk.start()
    for _ in range(300):
        before = dict(talk.cart)
        kind, text = talk.next("purchase_confirmation")
        kinds.add(kind)
        assert (dict(talk.cart) == before) == (kind in ("ask", "no", "yes")), (kind, text, before, dict(talk.cart))
        assert "{" not in text and all(number > 0 for number in talk.cart.values())
    assert kinds == {*SAID}
