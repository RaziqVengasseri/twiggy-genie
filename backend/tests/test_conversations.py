"""Plays the multi-turn conversations of evals/conversations.json without a model, on the test database.

`python -m evals.run_conversations` plays the same file in five more situations: with a helpful, a failing and three
hostile models.
"""

from __future__ import annotations

import json

import pytest

from app.main import create_app
from evals.run_conversations import SCENARIOS, play
from evals.run_evals import Catalogue, EvalClient

DATA = json.loads(SCENARIOS.read_text(encoding="utf-8"))


@pytest.mark.anyio
@pytest.mark.parametrize("requirement", sorted({s["requirement"] for s in DATA["scenarios"]}))
async def test_conversations_for_requirement(engine, requirement):
    app, catalogue = create_app(), Catalogue()
    client = EvalClient(None, app)
    async with app.router.lifespan_context(app):
        for scenario in (s for s in DATA["scenarios"] if s["requirement"] == requirement):
            result = await play(client, scenario, DATA["default_profile"] | scenario.get("profile", {}), catalogue,
                                model_reads_well=False)
            assert not result["problems"] and not result["unsafe"], f"{scenario['id']} {scenario['title']}: {result}"
    await client.http.aclose()
