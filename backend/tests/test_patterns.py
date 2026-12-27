"""No message can stop the server.

Python tries every way in which a pattern can read a text. If a repeated part has two ways to read the same words, a long row of them has
2 x 2 x 2 x ... ways: 24 blanks took 6 seconds and 26 blanks 21 seconds. While that runs, nobody else gets an answer either. The first test
builds such rows for every pattern of the app, out of the words that the pattern itself knows.
"""

from __future__ import annotations

import importlib
import json
import pkgutil
import random
import re
import time
from collections.abc import Iterator
from re import _constants as code
from re import _parser as parser
from typing import Any

import pytest

import app
from app.agent.answers import classify_answer
from app.agent.parser import extract_with_rules
from app.config import BACKEND_DIR, DATA_DIR
from evals.made_up_orders import misread

DISHES = sorted({d["name"].split(" (")[0] for d in json.loads((DATA_DIR / "dishes.json").read_text(encoding="utf-8"))})
RESTAURANTS = [r["name"] for r in json.loads((DATA_DIR / "restaurants.json").read_text(encoding="utf-8"))]
REPEATS = (code.MAX_REPEAT, code.MIN_REPEAT, code.POSSESSIVE_REPEAT)
EXAMPLE = {code.CATEGORY_SPACE: " ", code.CATEGORY_NOT_SPACE: "x", code.CATEGORY_DIGIT: "3", code.CATEGORY_NOT_DIGIT: "x",
           code.CATEGORY_WORD: "x", code.CATEGORY_NOT_WORD: " "}
TOO_SLOW = 0.2  # seconds. A normal row takes far less than a thousandth of that


def _patterns(monkeypatch: pytest.MonkeyPatch) -> list[re.Pattern]:
    """The patterns that stand in the modules, and those that functions build while they read."""
    found: dict[tuple[str, int], re.Pattern] = {}

    def collect(value: Any) -> None:
        if isinstance(value, re.Pattern) and isinstance(value.pattern, str):
            found[value.pattern, value.flags] = value
        elif isinstance(value, (tuple, list, set, frozenset)):
            for part in value:
                collect(part)
        elif isinstance(value, dict):
            collect(list(value.values()))

    for module in pkgutil.walk_packages(app.__path__, "app."):
        collect({name: value for name, value in vars(importlib.import_module(module.name)).items() if not name.startswith("__")})
    compiled = re._compile
    monkeypatch.setattr(re, "_compile", lambda pattern, flags: (done := compiled(pattern, flags), collect(done))[0])
    for name in ("questions", "judged", "conversations"):
        written = (BACKEND_DIR / "evals" / f"{name}.json").read_text(encoding="utf-8")
        for text in list(dict.fromkeys(re.findall(r'"(?:say|ask)": "([^"\\]+)"', written)))[::6]:
            misread(text, {"quantity": None, "dish": None})
            classify_answer(text)
    monkeypatch.undo()
    return list(found.values())


def _repeats(tree: Any) -> Iterator[Any]:
    """What stands inside each repeat that can go on for long."""
    for kind, value in tree:
        if kind in REPEATS:
            if value[1] == code.MAXREPEAT or value[1] > 9:
                yield value[2]
            yield from _repeats(value[2])
        elif kind is code.SUBPATTERN:
            yield from _repeats(value[3])
        elif kind is code.BRANCH:
            for way in value[1]:
                yield from _repeats(way)
        elif kind is code.ATOMIC_GROUP:
            yield from _repeats(value)


def _one_sign(kinds: list[tuple[Any, Any]], rng: random.Random) -> str:
    if kinds[0][0] is code.NEGATE:
        return next((sign for sign in "x 3,~" if not re.fullmatch("[" + "".join(_as_class(k) for k in kinds[1:]) + "]", sign)), "~")
    kind, value = rng.choice(kinds)
    return chr(value) if kind is code.LITERAL else chr(rng.randint(*value)) if kind is code.RANGE else EXAMPLE.get(value, "x")


def _as_class(kind: tuple[Any, Any]) -> str:
    name, value = kind
    if name is code.LITERAL:
        return re.escape(chr(value))
    if name is code.RANGE:
        return f"{re.escape(chr(value[0]))}-{re.escape(chr(value[1]))}"
    return {code.CATEGORY_SPACE: r"\s", code.CATEGORY_NOT_SPACE: r"\S", code.CATEGORY_DIGIT: r"\d", code.CATEGORY_NOT_DIGIT: r"\D",
            code.CATEGORY_WORD: r"\w", code.CATEGORY_NOT_WORD: r"\W"}.get(value, "")


def _example(tree: Any, rng: random.Random, target: Any = None, row: str = "") -> tuple[str, bool]:
    """A text that the pattern accepts. At the repeat `target` it writes `row` and stops there."""
    text = ""
    for kind, value in tree:
        inner = None
        if kind is code.LITERAL:
            text += chr(value)
        elif kind in (code.ANY, code.NOT_LITERAL):
            text += "x"
        elif kind is code.IN:
            text += _one_sign(value, rng)
        elif kind is code.BRANCH:
            inner = next((way for way in value[1] if target is not None and _holds(way, target)), None) or rng.choice(value[1])
        elif kind in (code.SUBPATTERN, code.ATOMIC_GROUP):
            inner = value[3] if kind is code.SUBPATTERN else value
        elif kind in REPEATS:
            low, high, body = value
            if body is target:
                return text + row, True
            if target is not None and _holds(body, target):
                inner = body
            else:
                text += "".join(_example(body, rng)[0] for _ in range(rng.choice([low, max(low, min(high, 1))])))
        if inner is not None:
            more, stop = _example(inner, rng, target, row)
            text += more
            if stop:
                return text, True
    return text, False


def _holds(tree: Any, target: Any) -> bool:
    return any(body is target for body in _repeats(tree))


def _seconds(pattern: re.Pattern, text: str) -> float:
    started = time.perf_counter()
    pattern.search(text)
    pattern.fullmatch(text)
    return time.perf_counter() - started


def test_no_pattern_tries_every_way_to_read_a_long_row(monkeypatch):
    patterns, rng, bad = _patterns(monkeypatch), random.Random(1), []
    assert len(patterns) > 400
    for pattern in patterns:
        tree = parser.parse(pattern.pattern, pattern.flags)
        for body in _repeats(tree):
            if len(body) == 1 and body[0][0] not in (code.SUBPATTERN, code.BRANCH):
                continue  # "\s+": one sign at a time has one way only
            words = [_example(body, rng)[0] for _ in range(40)]
            parts = {*words, *(word + other for word, other in zip(words, words[1:], strict=False)), *(word + " " for word in words)} - {""}
            for part in sorted(parts):
                rows = [_example(tree, rng, body, part * times)[0] + "~q" for times in (15, 19, 24)]
                if any(_seconds(pattern, row) > TOO_SLOW and _seconds(pattern, row) > TOO_SLOW for row in rows):  # twice: the laptop may be busy
                    bad.append((part, pattern.pattern[:150]))
                    break
    assert bad == []


@pytest.mark.parametrize("text", [
    "please find me four momo with a budget of 300, without onion and garlic, thank you",  # this one ran for more than a minute
    "find me one momo, my budget is 300, without any peanuts, vegetarian only please",
    "a dosa" + " " * 1990 + "x",
    "add " * 500,
    "and add " * 250,
    "no " * 660,
    "i'm hungry now, " * 120,
    "one dosa without onion and garlic under 300, " * 44,
    "? " * 1000,
    "1<" * 1000,
])
def test_a_long_message_is_read_in_a_moment(text):
    started = time.perf_counter()
    extract_with_rules(text, DISHES, RESTAURANTS)
    classify_answer(text)
    assert time.perf_counter() - started < 8  # about a second on a quiet laptop; the longest message may have 2,000 signs
