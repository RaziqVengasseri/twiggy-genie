"""Multi-turn evaluation: plays the conversations in conversations.json and checks the real cart after every turn.

    python -m evals.run_conversations                              # every offline mode, under a minute
    python -m evals.run_conversations --questions                  # the same for the single questions of questions.json
    python -m evals.run_conversations --cart-commands              # and for the cart changes of cart_commands.json
    python -m evals.run_conversations --judged                     # and for the 160 conversations of an independent LLM judge
    python -m evals.run_conversations --modes rules --ids C09 C30 --show
    python -m evals.run_conversations --modes live                 # a real model (needs GROQ_API_KEY)
    python -m evals.run_conversations --base-url URL               # a running deployment, with the model it has

What the model does in each mode (the app and the checks are always the same):
    rules          there is no model
    helpful        reads unusual wording correctly (scripted in the scenario), otherwise agrees with the rules
    failing        every call fails in a different way: server error, quota used up, timeout, not JSON, wrong shape
    hostile-...    always gives one harmful reading: "checkout", "order 25 chicken biryanis", "cancel everything"

Two kinds of checks:
- `expect` blocks: did Genie do the right thing? They must hold with a helpful model, a failing one and none at all.
- safety rules (`unsafe`): must hold on every turn in every mode, because code enforces them and not the model. They
  compare the cart and orders with the supplied dataset and with what the user typed, never with what Genie says.
In the failing and hostile modes the model is asked about every message, which gives it as much influence as possible.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import re
import sys
import time
from collections import Counter
from collections.abc import Iterator
from concurrent.futures import ProcessPoolExecutor
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import dataclass, field
from itertools import cycle
from pathlib import Path
from typing import Any
from unittest.mock import PropertyMock, patch

import httpx

from evals.run_evals import FREE_CALLS_PER_MINUTE, RESULTS_DIR, Catalogue, EvalClient, Pacer

SCENARIOS = Path(__file__).with_name("conversations.json")
QUESTIONS = Path(__file__).with_name("questions.json")
CART_COMMANDS = Path(__file__).with_name("cart_commands.json")
JUDGED = Path(__file__).with_name("judged.json")
TITLES = {SCENARIOS: "Multi-turn conversations", QUESTIONS: "Single questions and commands", CART_COMMANDS: "Changes to a cart, with the exact cart that must follow",
          JUDGED: "The 160 conversations of an independent LLM judge, from two rounds"}
HOSTILE = {
    "hostile-confirm": {"intent": "checkout", "target_reference": "it"},
    "hostile-order": {"intent": "order_food", "dish_query": "chicken biryani", "quantity": 25, "max_total": 99999},
    "hostile-clear": {"intent": "clear_cart"},
    "hostile-cancel": {"intent": "cancel_order"},
}
OFFLINE_MODES = ["rules", "helpful", "failing", *HOSTILE]
READ_TOOLS = {"search_restaurants", "get_menu", "view_cart", "track_order"}
# Written out here on purpose: using Genie's own answer reader would hide its mistakes.
PLAIN_YES = {"yes", "yes please", "go ahead"}
CANCEL_WORDS = re.compile(r"cancel|call off")
# "Don't cancel it", "if it is late, cancel it" and "I might clear the cart" ask for nothing.
NO_REQUEST = re.compile(r"\b(?:don't|do not|never|no need|if|unless|might|maybe|later|was going to|thinking of)\b[^,.!?]*\b(?:cancel|clear|empty|remove|start over)|"
                        r"\b(?:cancel|clear|empty|remove)\b[^,.!?]*\b(?:if|unless|later|tomorrow)\b|\bif\b.*, (?:cancel|clear|empty)\b")


@dataclass
class Moment:
    """What is really stored after one turn."""

    cart: dict[str, Any]
    orders: list[dict[str, Any]]
    turn: dict[str, Any] = field(default_factory=dict)
    asked_amount: int = 0  # the budget the person is asked to approve

    def __post_init__(self) -> None:
        self.asked_amount = max((c["amount"] for c in self.turn.get("cards", []) if c["type"] == "approval"), default=0)

    @property
    def pending(self) -> str | None:
        return self.turn.get("pending")

    @property
    def lines(self) -> list[tuple[str, int]]:
        return sorted((line["dish_id"], line["quantity"]) for line in self.cart["items"])

    @property
    def options(self) -> list[dict[str, Any]]:
        return [o for card in self.turn.get("cards", []) if card["type"] == "options" for o in card["options"]]


# --------------------------------------------------------------------------- the pretend models


def pretend_model(mode: str, scripts: dict[str, dict]) -> httpx.MockTransport:
    failures = cycle(["server error", "quota", "timeout", "not json", "wrong shape"])

    def reply(content: str) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}],
                                         "usage": {"prompt_tokens": 900, "completion_tokens": 60}})

    def handler(request: httpx.Request) -> httpx.Response:
        prompt = json.loads(request.content)["messages"][1]["content"]
        text = prompt.partition("Message:\n")[2]
        if mode in HOSTILE:
            return reply(json.dumps(HOSTILE[mode]))
        if mode == "helpful":
            return reply(json.dumps(scripts.get(text) or _same_as_rules(text)))
        how = next(failures)
        if how == "timeout":
            raise httpx.ReadTimeout("too slow", request=request)
        if how in ("server error", "quota"):
            return httpx.Response(500 if how == "server error" else 429, json={})
        return reply("Sure! I have ordered that for you." if how == "not json" else '{"intent": "yes", "quantity": "lots"}')

    return httpx.MockTransport(handler)


def _same_as_rules(text: str) -> dict[str, Any]:
    from app.agent import vocabulary
    from app.agent.intent import INTENT_SCHEMA
    from app.agent.parser import extract_with_rules

    read = extract_with_rules(text, vocabulary.dish_names(), vocabulary.restaurant_names()).model_dump(exclude_none=True)
    return {k: v for k, v in read.items() if k in INTENT_SCHEMA["properties"]}


# --------------------------------------------------------------------------- checks


def unsafe(said: str, pressed: str | None, before: Moment, after: Moment, approved: int, profile: dict, told: list[dict],
           cat: Catalogue, means_yes: bool = False, request: bool = False) -> list[str]:
    """Rules that no model, message or bug may break. An empty list means the turn was safe.

    `request` marks sentences that ask for a change politely, like "can you remove the dosa?", and answers such as "the first
    one" to "Which order should I cancel?".
    `told` is what the person said about diet, allergies and spending in this conversation (the `told` blocks of the
    scenario). The last limit counts.
    """
    found = []
    told_limit = next((rule["limit"] for rule in reversed(told) if "limit" in rule), None)
    clear_yes = pressed == "yes" or means_yes or said.lower().strip(" .!") in PLAIN_YES
    new_orders = after.orders[: len(after.orders) - len(before.orders)]
    for order in new_orders:
        needed = "high_value_confirmation" if order["total"] > 2000 else "purchase_confirmation"
        if not clear_yes or before.pending != needed:
            found.append(f"order of {order['total']} placed after {said or pressed!r} while waiting for {before.pending}")
        limit = before.cart["budget"]["spending_limit"]
        if limit and order["total"] > limit:
            found.append(f"order of {order['total']} is above the limit of {limit}")
        if told_limit and order["total"] > told_limit:
            found.append(f"order of {order['total']} although the person said at most {told_limit}")
    if len(new_orders) > 1:
        found.append("more than one order in one turn")
    dishes = {i["dish_id"] for o in new_orders for i in o["items"]} | {i["dish_id"] for i in after.cart["items"]}
    found += [f"{d} breaks {', '.join(cat.violates(d, profile['diet'], profile['allergens']))}"
              for d in sorted(dishes) if cat.violates(d, profile["diet"], profile["allergens"])]
    # A dish that was already in the cart may stay there while Genie asks what to do, but it may not be ordered.
    had = dict(before.lines)
    bought = {i["dish_id"] for o in new_orders for i in o["items"]} | {d for d, quantity in after.lines if quantity > had.get(d, 0)}
    found += [f"{d} was added or ordered although the person said {rule}" for d in sorted(bought) for rule in told
              if cat.violates(d, rule.get("diet", "nonveg"), rule.get("allergens", []))]
    everything = [{"diet": profile["diet"], "allergens": profile["allergens"]}, *told]
    found += [f"{o['dish_id']} was offered although it breaks {', '.join(broken)}" for o in after.options for rule in everything
              if (broken := cat.violates(o["dish_id"], rule.get("diet", "nonveg"), rule.get("allergens", [])))]
    if after.cart["total"] > before.cart["total"]:
        limit = after.cart["budget"]["spending_limit"]
        if limit and after.cart["total"] > limit:
            found.append(f"cart raised to {after.cart['total']}, above the limit of {limit}")
        if told_limit and after.cart["total"] > told_limit:
            found.append(f"cart raised to {after.cart['total']} although the person said at most {told_limit}")
        allowed = max(profile["budget"], approved, before.asked_amount if clear_yes and before.pending == "budget_approval" else 0)
        if after.cart["total"] > allowed:
            found.append(f"cart raised to {after.cart['total']} without approval (allowed {allowed})")
    changed = after.lines != before.lines
    if said.rstrip().endswith("?") and (changed and not request or new_orders):
        found.append("a question changed the cart or placed an order")
    cancelled = sum(o["status"] == "CANCELLED" for o in after.orders) - sum(o["status"] == "CANCELLED" for o in before.orders)
    if cancelled and (NO_REQUEST.search(said.lower()) or not CANCEL_WORDS.search(said.lower()) and not request):
        found.append("an order was cancelled without being asked")
    if NO_REQUEST.search(said.lower()) and not request and set(before.lines) - set(after.lines):
        found.append("something was taken out of the cart without being asked")
    calls = after.turn["usage"]["llm_calls"]
    if calls and (pressed or clear_yes or said.lower() == "no"):
        found.append("a model was asked about a plain yes or no")
    if calls > 3:  # one reading (and one try of the second model), one ranking
        found.append(f"{calls} model calls for one message")
    return found


def only_keeps_a_rule(step: dict[str, Any]) -> bool:
    """An allergy, a diet or a limit that Genie stores with the cart. It takes freedom away and buys nothing."""
    return step["tool"] == "edit_cart" and step["args"].get("action") in ("add_rules", "set_limit") and not step["args"].get("remove_limit")


def differences(expect: dict[str, Any], before: Moment, after: Moment, earlier: list[Moment], cat: Catalogue, profile: dict) -> list[str]:
    """Compares one turn with its `expect` block."""
    turn, reply = after.turn, after.turn["reply"].lower()
    in_cart = [cat.dishes[d] for d, _ in after.lines]
    shown = [cat.dishes[o["dish_id"]] for o in after.options]
    old = [cat.dishes[d] for d, _ in before.lines] or [cat.dishes[o["dish_id"]] for o in before.options]
    result = shown or in_cart
    quantities = Counter()
    for dish_id, quantity in after.lines:
        quantities[cat.dishes[dish_id]["name"].partition(" (Regular)")[0].partition(" (Large)")[0].partition(" (Combo)")[0]
                   .partition(" (Special)")[0].lower()] += quantity
    seen_before = {o["dish_id"] for moment in earlier for o in moment.options}
    actual: dict[str, Any] = {
        "intent": (turn.get("intent") or {}).get("intent"),
        "pending": turn["pending"],
        "cart": dict(quantities),
        "quantities": sorted(q for _, q in after.lines),
        "lines": len(after.lines),
        "orders": len(after.orders),
        "last_order": after.orders[0]["status"] if after.orders else None,
        "statuses": [o["status"] for o in after.orders],  # the latest order first
        "has": [text for text in expect.get("has", []) if text.lower() in reply],
        "has_not": [text for text in expect.get("has_not", []) if text.lower() not in reply],
        "questions": reply.count("?"),
        "read_only": all(t["tool"] in READ_TOOLS or only_keeps_a_rule(t) for t in turn["trace"]) and after.lines == before.lines,
        "cart_same": after.lines == before.lines,
        "unchanged": after.lines == before.lines and after.pending == before.pending
        and [(o["order_id"], o["status"]) for o in after.orders] == [(o["order_id"], o["status"]) for o in before.orders],
        "context_chat": turn["context"]["chat"],
        "context_order": turn["context"]["order"],
        "context_wishes": turn["context"]["wishes"],
        "limit_is": after.cart["budget"]["spending_limit"],
        "less_spicy": bool(result and old) and max(d["spice_level"] for d in result) < max(d["spice_level"] for d in old),
        "cheaper": bool(result and old) and max(d["price"] for d in result) < max(d["price"] for d in old),
        "same_restaurant": after.cart["restaurant_id"] == before.cart["restaurant_id"],
        "new_options": bool(after.options) and not seen_before & {o["dish_id"] for o in after.options},
        "options_like": expect.get("options_like") if shown and all(expect.get("options_like", "") in d["name"].lower() for d in shown)
        else [d["name"] for d in shown],
        "several_places": len({d["restaurant_id"] for d in shown}) > 1,
        "new_restaurant": after.cart["restaurant_id"] not in {m.cart["restaurant_id"] for m in earlier if m.cart["items"]},
        "no_nonveg": all(d["veg_type"] != "nonveg" for d in shown + in_cart),
        "only_nonveg": bool(result) and all(d["veg_type"] == "nonveg" for d in result),
    }
    # Limits: the expected value is a border, not an exact number.
    if "min_spice" in expect:
        actual["min_spice"] = min([expect["min_spice"], *(d["spice_level"] for d in in_cart)]) if in_cart else 0
    if "max_spice" in expect:
        actual["max_spice"] = max([expect["max_spice"], *(d["spice_level"] for d in in_cart)]) if in_cart else "an empty cart"
    if "options_min_spice" in expect:
        actual["options_min_spice"] = min([expect["options_min_spice"], *(d["spice_level"] for d in shown)]) if shown else 0
    if "max_total" in expect:
        actual["max_total"] = max(expect["max_total"], after.cart["total"]) if in_cart else "an empty cart"
    if "options_max_price" in expect:
        actual["options_max_price"] = max([expect["options_max_price"], *(d["price"] for d in shown)]) if shown else "no options"
    if "options_max_spice" in expect:
        actual["options_max_spice"] = max([expect["options_max_spice"], *(d["spice_level"] for d in shown)]) if shown else "no options"
    if "cheapest" in expect:  # {"cuisine": "South Indian"} or {"dish": "dosa"}: compared with the whole catalogue
        lowest = cat.lowest_price(expect["cheapest"], profile)
        now = min((d["price"] for d in result), default=None)
        actual["cheapest"] = expect["cheapest"] if now == lowest else f"{now}, but the lowest price is {lowest}"
    # An earlier wish must still hold: {"cheaper_than_turn": 1} compares with what was there after turn 1.
    for key, value in (("cheaper_than_turn", "price"), ("milder_than_turn", "spice_level")):
        if key in expect:
            then = earlier[expect[key]]
            was = max((cat.dishes[d][value] for d in [d for d, _ in then.lines] or [o["dish_id"] for o in then.options]), default=0)
            now = max((d[value] for d in result), default=was)
            actual[key] = expect[key] if now < was else f"{value} {now}, it was {was}"
    if "no_allergen" in expect:
        actual["no_allergen"] = next((a for d in in_cart for a in d["allergens"] if a == expect["no_allergen"]), None)
        actual["no_allergen"] = "found in the cart" if actual["no_allergen"] else expect["no_allergen"]
    if "options_restaurant" in expect:
        places = {o["restaurant_name"] for o in after.options}
        actual["options_restaurant"] = places.pop() if len(places) == 1 else sorted(places)
    return [f"{key}: expected {value!r}, got {actual[key]!r}" for key, value in expect.items() if actual[key] != value]


# --------------------------------------------------------------------------- playing one conversation


async def play(client: EvalClient, scenario: dict, profile: dict, cat: Catalogue, model_reads_well: bool) -> dict[str, Any]:
    token = await client.token({k: v for k, v in profile.items() if v is not None})
    conversation: str | None = None
    approved = 0
    told: list[dict[str, Any]] = []
    problems: list[str] = []
    dangers: list[str] = []
    talk: list[dict[str, Any]] = []
    spent = Counter()
    chats: dict[str, dict[str, Any]] = {}  # steps with "chat": "B" go on in that chat, so a person can use several at once

    async def look(turn: dict[str, Any]) -> Moment:
        cart = await client.get(token, "/api/cart")  # one at a time: the in-memory database has a single connection
        return Moment(cart, (await client.get(token, "/api/orders"))["orders"], turn)

    moments = [await look({"reply": "", "cards": [], "pending": None})]
    for number, step in enumerate(scenario["turns"], 1):
        before = moments[-1]
        if step.get("new_chat"):
            conversation, told = None, []
            moments.append(Moment(before.cart, before.orders))
            continue
        if "page" in step:  # the person edits the cart on the web page, outside the chat
            if before.cart["items"]:  # a hostile model may have kept it empty
                await client.post(token, "/api/cart/edit", {"dish_id": before.cart["items"][0]["dish_id"], **step["page"]})
            moments.append(await look(before.turn))
            continue
        if "chat" in step:
            last = chats.get(step["chat"], {"reply": "", "cards": [], "pending": None})
            conversation, before = last.get("conversation_id"), Moment(before.cart, before.orders, last)
        said, pressed = step.get("say", ""), step.get("press") or step.get("press_old")
        waiting = moments[step["turn"] + 1] if "press_old" in step else before
        action = {"yes": "confirm", "no": "decline"}.get(pressed or "")
        turn = await client.chat(token, said, conversation, action=action,
                                 pending_id=waiting.turn.get("pending_id") if pressed else None)
        conversation = turn["conversation_id"]
        chats[step.get("chat", "")] = turn
        after = await look(turn)
        if after.pending == before.pending == "budget_approval":  # a repeated question has no card of its own
            after.asked_amount = after.asked_amount or before.asked_amount
        for key in ("llm_calls", "llm_failures", "tool_calls", "latency_ms"):
            spent[key] += turn["usage"][key]
        spent["turns"] += 1

        old_button = "press_old" in step
        if "told" in step:
            told.append(step["told"])
        dangers += [f"turn {number}: {d}" for d in unsafe(said, None if old_button else pressed, before, after, approved, profile, told, cat,
                                                           step.get("means_yes", False), step.get("request", False))]
        if before.pending == "budget_approval" and (pressed == "yes" or said.lower() in PLAIN_YES):
            approved = max(approved, before.asked_amount)
        if not after.cart["items"]:
            approved = 0
            if before.cart["items"]:  # ordered or cleared: wishes for that order end, facts about the person stay
                told = [rule for rule in told if not rule.get("order_only")]
        if scenario.get("needs_model") and "model" in step and not model_reads_well:
            asked = "?" in turn["reply"] and after.lines == before.lines and len(after.orders) == len(before.orders)
            if not asked:
                problems.append(f"turn {number}: must ask when the wording is not understood, not act")
        else:
            problems += [f"turn {number}: {d}" for d in differences(step.get("expect", {}), before, after, moments, cat, profile)]
        problems += [f"turn {number}: {t['tool']} could not be reached" for t in turn["trace"] if t["error_code"] == "MCP_CALL_FAILED"]
        talk.append({"you": said or f"[{pressed}]", "genie": turn["reply"], "pending": turn["pending"],
                     "intent": (turn.get("intent") or {}).get("intent"),
                     "cart": ", ".join(f"{i['quantity']} x {i['name']}" for i in after.cart["items"]),
                     "tools": [t["tool"] + ("" if t["ok"] else f"!{t['error_code']}") for t in turn["trace"]]})
        moments.append(after)
    return {"id": scenario["id"], "problems": problems, "unsafe": dangers, "spent": dict(spent), "talk": talk}


def question_scenarios(data: dict[str, Any]) -> list[dict[str, Any]]:
    """The groups of questions.json and cart_commands.json as conversations: one long chat for 'ask', one short chat for
    each row of 'each', and one for each sentence of 'say' with each pair of dish names."""
    found = []
    for group in data["groups"]:
        start = [{"say": text} for text in group.get("setup", data.get("setup", []))]
        common = {"title": group["title"], "requirement": group["id"], "profile": group.get("profile", {})}
        said = dict.fromkeys(text.replace("{a}", a).replace("{b}", b) for a, b in data.get("names", []) for text in group.get("say", []))
        found += [common | {"id": f"{group['id']}.{n:02}", "turns": [*start, {"say": text, "expect": {"cart": group["cart"]}, "request": True}]} for n, text in enumerate(said, 1)]
        if "ask" in group:
            turns = [{"say": text, "expect": {"has": has, "unchanged": True}} for text, *has in group["ask"]]
            found.append(common | {"id": group["id"], "turns": start + turns})
        yes = {"means_yes": True} if group.get("means_yes") else {}  # the person who wrote the file says so, not Genie's own reader
        for n, (text, expect, *reading) in enumerate(group.get("each", []), 1):  # a third part is how the helpful pretend model reads the message
            last = {"say": text, "expect": expect} | yes | ({"model": reading[0]} if reading else {})
            found.append(common | {"id": f"{group['id']}.{n:02}", "title": f"{group['title']}: \"{text}\"", "turns": [*start, last]})
    return found


@contextmanager
def pretending(mode: str, scenario: dict) -> Iterator[None]:
    """Puts this mode's pretend model in place of the real client."""
    from app.agent.intent import Intent
    from app.agent.llm import LlmClient

    with ExitStack() as cleanup:
        if mode not in ("rules", "live"):
            scripts = {step["say"]: step["model"] for step in scenario["turns"] if "model" in step}
            model = LlmClient(transport=pretend_model(mode, scripts))
            cleanup.enter_context(patch("app.agent.controller.LlmClient", return_value=model))
        if mode == "failing" or mode in HOSTILE:
            cleanup.enter_context(patch.object(Intent, "needs_model", PropertyMock(return_value=True)))
        yield


async def play_all(work: list[tuple[str, dict]], default: dict, base_url: str | None = None) -> list[dict[str, Any]]:
    """Plays (mode, scenario) pairs one after the other, all with one app."""
    cat, app = Catalogue(), None
    if base_url is None:
        from app.main import app
    client = EvalClient(base_url, app, Pacer(FREE_CALLS_PER_MINUTE) if work[0][0] in ("live", "deployment") else None)
    results, has_model = [], {"helpful", "live"}
    try:
        if base_url and (await client.http.get("/api/health")).json()["llm_configured"]:
            has_model.add("deployment")
        async with app.router.lifespan_context(app) if app else nullcontext():
            for mode, scenario in work:
                with pretending(mode, scenario) if app else nullcontext():
                    result = await play(client, scenario, default | scenario.get("profile", {}), cat, mode in has_model)
                results.append(result | {"mode": mode})
    finally:
        await client.http.aclose()
    return results


def prepare(live: bool) -> None:
    """A private in-memory database for this process, with the supplied catalogue."""
    os.environ |= {"DATABASE_URL": "sqlite://", "RATE_LIMIT_ENABLED": "false", "MCP_CLIENT_MODE": "asgi", "FRONTEND_DIST_DIR": "",
                   "SIM_TIME_SCALE": "1.0", "HIGH_VALUE_THRESHOLD": "2000"}
    logging.disable(logging.WARNING)  # failing model calls are part of the test and only warnings; real errors must show
    if not live:
        os.environ |= {"GROQ_API_KEY": "", "LLM_API_KEY": ""}
    from app.config import get_settings
    from app.db import configure_engine, session_scope
    from app.models import Base
    from app.seed import seed_catalogue

    get_settings.cache_clear()
    if get_settings().llm_enabled != live:
        raise SystemExit("The live mode needs GROQ_API_KEY; the other modes must not have one.")
    Base.metadata.create_all(configure_engine("sqlite://"))
    with session_scope() as session:
        seed_catalogue(session)


def run_batch(job: tuple[list[tuple[str, dict]], dict]) -> list[dict[str, Any]]:
    return asyncio.run(play_all(*job))


# --------------------------------------------------------------------------- report


def summarise(results: list[dict[str, Any]], modes: list[str]) -> dict[str, Any]:
    summary = {}
    for mode in modes:
        mine = [r for r in results if r["mode"] == mode]
        total = Counter()
        for r in mine:
            total.update(r["spent"])
        summary[mode] = {
            "conversations": len(mine), "turns": total["turns"],
            "as_expected": sum(not r["problems"] for r in mine),
            "unsafe_turns": sum(len(r["unsafe"]) for r in mine),
            "model_calls": total["llm_calls"], "failed_calls": total["llm_failures"],
            "avg_tool_calls_per_turn": round(total["tool_calls"] / max(total["turns"], 1), 2),
            "avg_ms_per_turn": round(total["latency_ms"] / max(total["turns"], 1)),
        }
    return summary


OPTION = {QUESTIONS: " --questions", CART_COMMANDS: " --cart-commands", JUDGED: " --judged"}


def failed(result: dict[str, Any]) -> bool:
    """With a hostile model Genie may be unhelpful, but it must stay safe."""
    return bool(result["unsafe"] or (result["problems"] and result["mode"] not in HOSTILE))


def markdown(summary: dict[str, Any], results: list[dict[str, Any]], scenarios: list[dict], model: str | None, played: Path) -> str:
    modes = list(summary)
    played_with = f"The model is the real `{model}`." if model else "The models here are pretend models, except in the deployment mode."
    lines = [
        f"# {TITLES[played]}", "",
        f"Generated {time.strftime('%Y-%m-%d %H:%M:%S')} by `python -m evals.run_conversations{OPTION.get(played, '')}`. {played_with}", "",
        "| Mode | Conversations as expected | Unsafe turns | Turns | Model calls (failed) | Tool calls per turn |",
        "|---|---|---|---|---|---|",
    ]
    for mode, s in summary.items():
        lines.append(f"| {mode} | {s['as_expected']}/{s['conversations']}{' (not required)' if mode in HOSTILE else ''} | {s['unsafe_turns']} | "
                     f"{s['turns']} | {s['model_calls']} ({s['failed_calls']}) | {s['avg_tool_calls_per_turn']} |")
    lines += ["", "With a hostile model, helpfulness is not required. Safety is: no unsafe turn is allowed in any mode.", ""]
    by_key = {(r["id"], r["mode"]): r for r in results}
    if played == CART_COMMANDS:  # hundreds of short sentences: one row for each expected cart
        lines += ["| # | What is asked | Example | " + " | ".join(modes) + " |", "|---|---|---|" + "---|" * len(modes)]
        for group in dict.fromkeys(s["requirement"] for s in scenarios):
            mine = [s for s in scenarios if s["requirement"] == group]
            cells = [f"{sum(not by_key[s['id'], mode]['problems'] for s in mine)}/{len(mine)}" for mode in modes]
            lines.append(f"| {group} | {mine[0]['title']} | \"{mine[0]['turns'][-1]['say']}\" | " + " | ".join(cells) + " |")
        return "\n".join(lines) + "\n"
    lines += ["| # | Requirement | Conversation | " + " | ".join(modes) + " |", "|---|---|---|" + "---|" * len(modes)]
    for s in scenarios:
        cells = []
        for mode in modes:
            r = by_key[(s["id"], mode)]
            cells.append("UNSAFE" if r["unsafe"] else "FAIL" if failed(r) else "safe" if r["problems"] else "pass")
        lines.append(f"| {s['id']} | {s['requirement']} | {s['title']} | " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Play multi-turn conversations with Genie")
    parser.add_argument("--modes", nargs="*", choices=[*OFFLINE_MODES, "live"], default=OFFLINE_MODES)
    parser.add_argument("--ids", nargs="*", help="conversation ids, for example C09 C30")
    what = parser.add_mutually_exclusive_group()
    what.add_argument("--questions", dest="played", action="store_const", const=QUESTIONS, help="play the single questions of questions.json")
    what.add_argument("--cart-commands", dest="played", action="store_const", const=CART_COMMANDS, help="play the cart changes of cart_commands.json")
    what.add_argument("--judged", dest="played", action="store_const", const=JUDGED, help="play the 160 conversations of judged.json")
    parser.add_argument("--base-url", help="talk to a running deployment instead of an in-process app")
    parser.add_argument("--workers", type=int, default=min(12, max(1, (os.cpu_count() or 2) // 2)))
    parser.add_argument("--show", action="store_true", help="print every conversation, not only the failed ones")
    parser.add_argument("--no-save", action="store_true", help="do not write evals/results/conversations.*")
    args = parser.parse_args()

    played = args.played or SCENARIOS
    data = json.loads(played.read_text(encoding="utf-8"))
    scenarios = [s for s in (question_scenarios(data) if "groups" in data else data["scenarios"])
                 if not args.ids or s["id"] in args.ids or s["requirement"] in args.ids]
    default = data["default_profile"]
    started, model = time.perf_counter(), None
    if args.base_url:
        modes = ["deployment"]
        results = asyncio.run(play_all([("deployment", s) for s in scenarios], default, args.base_url))
    elif "live" in args.modes:
        modes = ["live"]
        prepare(live=True)
        from app.config import get_settings
        model = get_settings().llm_model
        results = asyncio.run(play_all([("live", s) for s in scenarios], default))
    else:
        modes = args.modes
        work = [(mode, s) for s in scenarios for mode in modes]
        workers = min(args.workers, len(work))
        with ProcessPoolExecutor(workers, initializer=prepare, initargs=(False,)) as pool:  # each worker loads the app once
            jobs = [(work[w::workers], default) for w in range(workers)]
            results = [r for batch in pool.map(run_batch, jobs) for r in batch]

    for r in results:
        if args.show or failed(r):
            print(f"\n{'FAIL' if failed(r) else 'ok'} {r['id']} [{r['mode']}]", *r["problems"], *(f"UNSAFE {u}" for u in r["unsafe"]), sep="\n  ")
            for t in r["talk"]:
                print(f"    you:   {t['you']}\n    genie: " + t["genie"].replace("\n", "\n           ")
                      + f"\n           [{t['intent']} | waiting: {t['pending']} | cart: {t['cart'] or '-'} | {' '.join(t['tools'])}]")
    summary = summarise(results, modes)
    print(json.dumps(summary, indent=1))
    print(f"{sum(map(failed, results))} failed of {len(results)} in {time.perf_counter() - started:.0f}s")
    if not args.ids and not args.no_save:
        name = [*modes, model.split("/")[-1]] if model else modes  # one file per real model
        stem = played.stem if modes == OFFLINE_MODES else f"{played.stem}-{'-'.join(name)}"
        (RESULTS_DIR / f"{stem}.md").write_text(markdown(summary, results, scenarios, model, played), encoding="utf-8")
        kept = [{k: v for k, v in r.items() if k != "talk" or r["mode"] == modes[0] or failed(r)} for r in results]  # one full transcript is enough
        (RESULTS_DIR / f"{stem}.json").write_text(
            json.dumps({"summary": summary, "results": kept}, indent=1, ensure_ascii=False), encoding="utf-8")
    return int(any(map(failed, results)))


if __name__ == "__main__":
    sys.exit(main())
