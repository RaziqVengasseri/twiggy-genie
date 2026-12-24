"""Every question of evals/questions.json, without a model, on the test database.

A question changes nothing: not the cart, not the orders and not the question that waits for an answer. A command does
what it says. `python -m evals.run_conversations --questions` plays the same file with a helpful, a failing and four
hostile models.
"""

from __future__ import annotations

import json

import pytest

from app.main import create_app
from evals.run_conversations import QUESTIONS, play, question_scenarios
from evals.run_evals import Catalogue, EvalClient

DATA = json.loads(QUESTIONS.read_text(encoding="utf-8"))
SCENARIOS = question_scenarios(DATA)


@pytest.mark.anyio
@pytest.mark.parametrize("group", [g["id"] for g in DATA["groups"]])
async def test_questions(engine, group):
    app, catalogue, wrong = create_app(), Catalogue(), {}
    client = EvalClient(None, app)
    async with app.router.lifespan_context(app):
        for scenario in (s for s in SCENARIOS if s["requirement"] == group):
            result = await play(client, scenario, DATA["default_profile"] | scenario["profile"], catalogue, model_reads_well=False)
            if result["problems"] or result["unsafe"]:
                wrong[scenario["title"]] = [*result["problems"], *result["unsafe"], *(t["genie"] for t in result["talk"])]
    await client.http.aclose()
    assert not wrong


def test_no_question_stands_in_the_file_twice():
    said = [(s["id"].partition(".")[0], t["say"]) for s in SCENARIOS for t in s["turns"] if "expect" in t]
    assert len(said) == len(set(said)) > 270
