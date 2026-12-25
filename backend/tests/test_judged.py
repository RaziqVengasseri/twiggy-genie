"""The 90 conversations that an independent LLM judge wrote and scored (evals/judged.json), without a model.

The version it judged failed 15 of them, and 4 of the failures were critical: "OK 👎" had placed an order. After every message
the cart, the orders and the waiting question must be exactly as expected. `python -m evals.run_conversations --judged` plays
the same file with a helpful, a failing and four hostile models.
"""

from __future__ import annotations

import json

import pytest

from evals.run_conversations import JUDGED
from tests.test_questions import mistakes

DATA = json.loads(JUDGED.read_text(encoding="utf-8"))


@pytest.mark.anyio
@pytest.mark.parametrize("topic", sorted({s["requirement"] for s in DATA["scenarios"]}))
async def test_judged_conversations(engine, topic):
    assert not await mistakes([s for s in DATA["scenarios"] if s["requirement"] == topic], DATA["default_profile"])


def test_all_ninety_are_there():
    assert len({s["id"] for s in DATA["scenarios"]}) == 90
    assert sum(s["judged"] <= 2 for s in DATA["scenarios"]) == 15
