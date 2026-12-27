"""The 160 conversations that an independent LLM judge wrote and scored in two rounds (evals/judged.json), without a model.

Round one: the version of 24 December failed 15 of 90, and 4 of the failures were critical: "OK 👎" had placed an order.
Round two: the version of 26 December passed those 90, but failed 13 of 48 new ones and 13 of 22 replays, most of them with
several chats at once. After every message the cart, the orders and the waiting question must be exactly as expected.
`python -m evals.run_conversations --judged` plays the same file with a helpful, a failing and four hostile models.
"""

from __future__ import annotations

import json
from collections import Counter

import pytest

from evals.run_conversations import JUDGED
from tests.test_questions import mistakes

DATA = json.loads(JUDGED.read_text(encoding="utf-8"))


@pytest.mark.anyio
@pytest.mark.parametrize("topic", sorted({s["requirement"] for s in DATA["scenarios"]}))
async def test_judged_conversations(engine, topic):
    assert not await mistakes([s for s in DATA["scenarios"] if s["requirement"] == topic], DATA["default_profile"])


def test_all_of_both_rounds_are_there():
    assert len({s["id"] for s in DATA["scenarios"]}) == len(DATA["scenarios"]) == 160
    first = [s["judged"] for s in DATA["scenarios"] if s.get("round") != 2]
    assert len(first) == 90 and sum(score <= 2 for score in first) == 15
    second = [s["judged"] for s in DATA["scenarios"] if s.get("round") == 2]
    scores, verdicts = [v for v in second if isinstance(v, int)], [v for v in second if isinstance(v, str)]
    assert len(scores) == 48 and sum(score <= 2 for score in scores) == 13
    assert Counter(verdicts) == {"passed": 6, "partly": 3, "failed": 13}
