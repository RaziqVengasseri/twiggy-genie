"""Every question of evals/questions.json and every cart command of evals/cart_commands.json, without a model.

A question changes nothing: not the cart, not the orders and not the question that waits for an answer. A command does
what it says, and the cart must then hold exactly what the file says. `python -m evals.run_conversations --questions` and
`--cart-commands` play the same files with a helpful, a failing and four hostile models.
"""

from __future__ import annotations

import json
import re

import pytest

from app.main import create_app
from evals.run_conversations import CART_COMMANDS, QUESTIONS, play, question_scenarios
from evals.run_evals import Catalogue, EvalClient

DATA = json.loads(QUESTIONS.read_text(encoding="utf-8"))
SCENARIOS = question_scenarios(DATA)
CART = json.loads(CART_COMMANDS.read_text(encoding="utf-8"))
CHANGES = question_scenarios(CART | {"names": CART["names"][:1]})  # "dosa" and "vada"; the full names are played by the script


async def mistakes(scenarios: list[dict], default: dict) -> dict[str, list[str]]:
    app, catalogue, wrong = create_app(), Catalogue(), {}
    client = EvalClient(None, app)
    async with app.router.lifespan_context(app):
        for scenario in scenarios:
            result = await play(client, scenario, default | scenario["profile"], catalogue, model_reads_well=False)
            if result["problems"] or result["unsafe"]:
                wrong[scenario["turns"][-1].get("say", scenario["title"])] = [*result["problems"], *result["unsafe"], *(t["genie"] for t in result["talk"])]
    await client.http.aclose()
    return wrong


@pytest.mark.anyio
@pytest.mark.parametrize("group", [g["id"] for g in DATA["groups"]])
async def test_questions(engine, group):
    assert not await mistakes([s for s in SCENARIOS if s["requirement"] == group], DATA["default_profile"])


@pytest.mark.anyio
@pytest.mark.parametrize("group", [g["id"] for g in CART["groups"]])
async def test_cart_commands(engine, group):
    assert not await mistakes([s for s in CHANGES if s["requirement"] == group], CART["default_profile"])


def test_no_question_stands_in_the_file_twice():
    said = [(s["id"].partition(".")[0], t["say"]) for s in SCENARIOS for t in s["turns"] if "expect" in t]
    assert len(said) == len(set(said)) > 270
    commands = [s["turns"][-1]["say"] for s in question_scenarios(CART)]
    assert len(commands) == len(set(commands)) > 400


def test_no_menu_has_a_drink():
    """Genie says "The menus on Twiggy have only food, no drinks." This is where the data proves it."""
    names = " ".join(dish["name"].lower() for dish in Catalogue().dishes.values())
    assert not re.search(r"\b(?:drinks?|lassi|tea|chai|coffee|juice|cola|coke|soda|sharbat|milkshake|shake|smoothie|buttermilk|chaas|water|beer|wine)\b", names)
