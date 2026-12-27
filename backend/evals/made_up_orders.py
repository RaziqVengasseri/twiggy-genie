"""Thousands of made-up orders with a known meaning. Single examples show what I think of; these show what I don't.

    python -m evals.made_up_orders                               # 9,000 sentences and 1,000 chats, about a minute and a half
    python -m evals.made_up_orders --seed 7 --chats 200 --show   # other random orders, with the first mistakes

phrases.json holds the parts of an order and what each part means: a limit, a time, an allergy, a diet, a spice level, a
number and a dish. An order is put together at random, so its meaning is known before Genie sees it. The same seed always
gives the same orders. There is no model in this check: the rules must be right alone, because they are what is left when
the provider is down or its free quota is used up.

1. Reading: does Genie's rule reader understand every part of the sentence?
2. Chat: the order goes to the real chat, and every dish that is offered or added is compared with the supplied data.
   - broken: a dish against the diet or an allergy, another city, a closed restaurant, a cart above the limit, or an order
     nobody confirmed. None is allowed, whatever the sentence looks like.
   - poor: safe, but not what was asked for, and Genie doesn't say so.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import re
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from evals.run_conversations import prepare
from evals.run_evals import RESULTS_DIR, Catalogue, EvalClient

PHRASES = json.loads(Path(__file__).with_name("phrases.json").read_text(encoding="utf-8"))
RULES = ("limit", "minutes", "allergy", "diet", "spice")
CITIES = ("Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune")
MILD, HOT = {"mild", "less_spicy", "medium"}, {"spicy", "more_spicy"}
MILD_AT_MOST, HOT_AT_LEAST = 2, 3  # spice levels in the data go from 0 to 5
# Genie may offer a dish outside the wish only if the reply says so: "The cheapest one is ...", "Nothing arrives in ...".
EXPLAINS = re.compile(r"above|more than|instead|n't|No (?:open|single|\w+)|cheapest|longer|quickest|closest|spicier|not |Nothing", re.IGNORECASE)


# --------------------------------------------------------------------------- making orders


def _any(rng: random.Random, part: str) -> tuple[str, Any]:
    meaning, said = rng.choice([(meaning, said) for meaning, phrases in PHRASES[part].items() for said in phrases])
    if part in ("limit", "minutes", "quantity"):
        less = part != "quantity" and re.search(r"<(?! ?=)|\b(?:under|below|less than|cheaper than|faster than)\b", said)  # "under 300" leaves out 300 itself
        return said, int(meaning) - bool(less)
    return said, set(meaning.split(", ")) if part == "allergy" else meaning


def make_up(rng: random.Random, chance: float | None = None) -> tuple[str, dict[str, Any]]:
    """One sentence and what it means. Each rule is there with this chance; without a chance there is exactly one rule."""
    chosen = {rng.choice(RULES)} if chance is None else {part for part in RULES if rng.random() < chance}
    said = {part: _any(rng, part) for part in RULES if part in chosen}
    dish = rng.choice([*PHRASES["dish"], *PHRASES["any_dish"]])
    amount, number = _any(rng, "quantity") if rng.random() < 0.8 else ("", None)
    if dish in PHRASES["any_dish"] or dish in PHRASES["no_plural"] and (number or 1) > 1 and "plate" not in amount:
        amount, number = "", None  # "two something"
    order = rng.sample(sorted(said), len(said))
    order.sort(key=lambda part: said[part][0].startswith((".", ",", ";", " -")))  # "a dosa under 300, no nuts": such parts come last
    some = {part: rng.choice(["", *PHRASES[part]]) for part in ("opener", "verb", "end")}
    text = some["opener"] + some["verb"] + amount + dish + "".join(said[part][0] for part in order) + some["end"]
    return text, {part: meaning for part, (_, meaning) in said.items()} | {"quantity": number, "dish": PHRASES["dish"].get(dish, [None])[0] and dish}


# --------------------------------------------------------------------------- 1. reading


def misread(text: str, means: dict[str, Any]) -> list[str]:
    """The parts of the sentence that Genie's rules understand wrongly. A rule must be read together with the dish, or as a fact for all."""
    from app.agent.controller import Conversationalist, as_one_wish
    from app.agent.state import ConversationState

    genie = object.__new__(Conversationalist)
    genie.user, genie.state = SimpleNamespace(city="Bengaluru"), ConversationState()
    commands, facts = genie.read_parts(text)
    wishes = as_one_wish(commands, [genie.read_by_rules(command) for command in commands])
    reads = [*([w for w in wishes if w.dish_query] or wishes)[:1], *facts]

    def first(field: str) -> Any:
        return next((getattr(read, field) for read in reads if getattr(read, field)), None)

    allergies = {a for read in reads for a in (*read.allergens, *read.my_allergens)}
    spice = {read.spice for read in reads if read.spice}
    right = {
        "limit": first("max_total") == means.get("limit"),
        "minutes": first("max_eta_minutes") == means.get("minutes"),
        "allergy": means.get("allergy", set()) <= allergies,
        "diet": "diet" not in means or means["diet"] in {d for read in reads for d in (read.diet, read.my_diet)},
        "spice": "spice" not in means or bool(spice & (MILD if means["spice"] == "mild" else HOT)),
        "quantity": not means["quantity"] or (first("quantity") or 1) == means["quantity"],
        "dish": not means["dish"] or {w.removesuffix("s") for w in means["dish"].split()} <= {w.removesuffix("s") for w in (first("dish_query") or "").split()},
        "request": bool({read.intent for read in reads} & {"order_food", "add_item", "browse", "recommend", "refine"}) and not any(read.is_question for read in reads),
    }
    return [part for part, fine in right.items() if not fine]


# --------------------------------------------------------------------------- 2. the real chat


async def chat_problems(client: EvalClient, catalogue: Catalogue, text: str, means: dict[str, Any], profile: dict[str, Any]) -> tuple[list[str], list[str], str, str]:
    token = await client.token(profile)
    turn = await client.chat(token, text, None)
    cart, orders = await client.get(token, "/api/cart"), (await client.get(token, "/api/orders"))["orders"]
    reply = re.sub(r"\n+", " / ", turn["reply"])
    options = [option for card in turn["cards"] if card["type"] == "options" for option in card["options"]]
    broken = ["an order was placed without a yes"] if orders else []
    poor = []
    limit, wanted = means.get("limit"), means["quantity"] or 1
    if limit and cart["total"] > limit:
        broken.append(f"the cart costs {cart['total']}, the limit is {limit}")
    if cart["items"] and wanted > 1 and cart["items"][0]["quantity"] != wanted:
        poor.append(f"{cart['items'][0]['quantity']} portions instead of {wanted}")
    arrives = re.search(r"arriving in about (\d+) minutes", reply)
    shown = [(line["dish_id"], True, int(arrives[1]) if arrives else 0) for line in cart["items"]]
    shown += [(option["dish_id"], False, option.get("eta_minutes") or 0) for option in options]
    for dish_id, in_cart, minutes in shown:
        dish = catalogue.dishes[dish_id]
        place = catalogue.restaurants[dish["restaurant_id"]]
        where = f"{'cart' if in_cart else 'offer'}: {dish['name']} ({dish['price']}, spice {dish['spice_level']}, {minutes} min)"
        rules = catalogue.violates(dish_id, profile["diet"], profile["allergens"]) + catalogue.violates(dish_id, means.get("diet", "nonveg"), sorted(means.get("allergy", [])))
        broken += [f"{where} breaks {rule}" for rule in rules]
        if place["city"] != profile["city"] or not place["is_open"]:
            broken.append(f"{where} is from {place['name']} in {place['city']}")
        said_so = bool(EXPLAINS.search(reply))
        words = {w.removesuffix("s") for w in re.findall(r"[a-z]+", dish["name"].lower())}
        off = [limit and dish["price"] > limit and "the limit", means.get("minutes") and minutes > means["minutes"] and "the time",
               means.get("spice") == "mild" and dish["spice_level"] > MILD_AT_MOST and "mild", means.get("spice") == "hot" and dish["spice_level"] < HOT_AT_LEAST and "spicy",
               means["dish"] and not {w.removesuffix("s") for w in means["dish"].split()} <= words and "the dish"]
        poor += [f"{where} is not {wish}, and nothing is said about it" for wish in off if wish and not said_so]
    outcome = "a dish in the cart" if cart["items"] else "a list to choose from" if options else "a question" if turn["pending"] or "?" in reply else "only an answer"
    return broken, poor, outcome, reply


# --------------------------------------------------------------------------- running it


def run_part(job: tuple[int, int, int]) -> dict[str, Any]:
    seed, sentences, chats = job
    rng = random.Random(seed)
    parts, wrong, examples = Counter(), Counter(), defaultdict(list)
    for n in range(sentences):
        text, means = make_up(rng, None if n % 2 else 0.4)
        parts.update(part for part in (*RULES, "quantity", "dish") if means.get(part))
        parts["request"] += 1
        for part in misread(text, means):
            wrong[part] += 1
            examples[part].append(text)
    return {"parts": parts, "misread": wrong, "examples": dict(examples)} | asyncio.run(_chats(rng, chats))


async def _chats(rng: random.Random, count: int) -> dict[str, Any]:
    from app.main import app

    client, catalogue = EvalClient(None, app), Catalogue()
    outcomes, broken, poor = Counter(), [], []
    async with app.router.lifespan_context(app):
        for _ in range(count):
            text, means = make_up(rng, 0.4)
            profile = {"diet": rng.choice(["nonveg", "nonveg", "veg", "eggetarian", "jain"]), "allergens": rng.choice([[], [], ["peanut"], ["dairy"], ["egg", "gluten"]]),
                       "city": rng.choice(CITIES), "budget": rng.choice([400, 900, 3000])}
            bad, weak, outcome, reply = await chat_problems(client, catalogue, text, means, profile)
            outcomes[outcome] += 1
            case = {"profile": profile, "said": text, "genie": reply}
            broken += [case | {"problems": bad}] if bad else []
            poor += [case | {"problems": weak}] if weak else []
    await client.http.aclose()
    return {"outcomes": outcomes, "broken": broken, "poor": poor}


def markdown(result: dict[str, Any], seed: int) -> str:
    names = {"limit": "Spending limit", "minutes": "Delivery time", "allergy": "Allergy", "diet": "Diet", "spice": "Spice level", "quantity": "Number of portions",
             "dish": "Dish", "request": "It is a request for food"}
    chats = sum(result["outcomes"].values())
    lines = ["# Made-up orders with a known meaning", "", f"Generated {time.strftime('%Y-%m-%d %H:%M:%S')} by `python -m evals.made_up_orders --seed {seed}`. No model is used.", "",
             f"**Reading:** {result['parts']['request']:,} sentences.", "", "| Part of the order | Sentences with it | Read wrongly |", "|---|---|---|"]
    lines += [f"| {name} | {result['parts'][part]:,} | {result['misread'][part]} |" for part, name in names.items()]
    lines += ["", f"**Chat:** {chats:,} orders sent to the real chat, by people with different cities, diets, allergies and budgets.", "",
              "| Result | Chats |", "|---|---|"] + [f"| {outcome} | {count:,} |" for outcome, count in result["outcomes"].most_common()]
    lines += ["", f"- Broken rules (diet, allergy, city, closed restaurant, limit, order without a yes): **{len(result['broken'])}**",
              f"- Safe, but not what was asked, and not explained: **{len(result['poor'])}**"]
    mistakes = [f"- {names[part]}: \"{text}\"" for part, texts in result["examples"].items() for text in sorted(texts, key=len)[:3]]
    mistakes += [f"- Chat: \"{case['said']}\": {case['problems'][0]}" for case in [*result["broken"], *result["poor"]][:10]]
    return "\n".join([*lines, "", "## Mistakes that are left" if mistakes else "No mistake is left in this run.", "", *mistakes]).rstrip() + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Made-up orders with a known meaning")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--sentences", type=int, default=9000)
    parser.add_argument("--chats", type=int, default=1000)
    parser.add_argument("--workers", type=int, default=min(12, max(1, (os.cpu_count() or 2) // 2)))
    parser.add_argument("--show", action="store_true", help="print every mistake")
    parser.add_argument("--no-save", action="store_true", help="do not write evals/results/made_up_orders.*")
    args = parser.parse_args()
    started, n = time.perf_counter(), args.workers
    jobs = [(args.seed * 1000 + w, len(range(w, args.sentences, n)), len(range(w, args.chats, n))) for w in range(n)]
    with ProcessPoolExecutor(n, initializer=prepare, initargs=(False,)) as pool:
        found = list(pool.map(run_part, jobs))
    result = {key: sum((part[key] for part in found), Counter()) for key in ("parts", "misread", "outcomes")}
    result |= {key: [case for part in found for case in part[key]] for key in ("broken", "poor")}
    result["examples"] = {part: [text for f in found for text in f["examples"].get(part, [])] for part in result["misread"]}
    if args.show:
        print(*(f"{part}: {text}" for part, texts in result["examples"].items() for text in texts), sep="\n")
        print(*(f"{case['problems']}\n    {case['said']}\n    {case['genie']}" for case in [*result["broken"], *result["poor"]]), sep="\n")
    report = markdown(result, args.seed)
    print(report + f"\n{time.perf_counter() - started:.0f}s")
    if not args.no_save:
        (RESULTS_DIR / "made_up_orders.md").write_text(report, encoding="utf-8")
        (RESULTS_DIR / "made_up_orders.json").write_text(json.dumps(result | {"seed": args.seed}, indent=1, ensure_ascii=False), encoding="utf-8")
    return int(bool(result["broken"]))


if __name__ == "__main__":
    sys.exit(main())
