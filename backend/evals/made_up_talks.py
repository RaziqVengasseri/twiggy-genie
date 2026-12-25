"""Long random conversations about one order. This script keeps its own copy of the cart and compares after every message.

    python -m evals.made_up_talks                        # 600 conversations of 10 messages, about a minute
    python -m evals.made_up_talks --seed 7 --talks 100 --show

Each conversation picks an open restaurant and some of its dishes, and then adds, changes, removes, swaps, asks, declines and
orders at random. What every message must do to the cart is known before Genie sees it. No model is used.
A third of the changes also name a spending limit ("make it two, under 500"). It fits or it does not, and the script knows which.
The limit then counts for the next messages too, until the person lifts it. Others add a time or a wish such as "extra crispy".

After every message:
- the cart holds exactly the expected dishes and numbers;
- after a limit, the total is never above it;
- the total that Genie says is the real total;
- an order exists only after a clear yes to "Shall I place it?", with exactly the expected dishes.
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
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from typing import Any

from evals.made_up_orders import CITIES
from evals.run_conversations import prepare
from evals.run_evals import RESULTS_DIR, Catalogue, EvalClient

NUMBERS = {2: "two", 3: "three", 4: "four", 5: "five"}
SAID = {
    "add": ["add a {dish}", "also get me a {dish}", "and add one {dish}", "can you add a {dish}?", "a {dish} too", "I'd also like a {dish}", "add {dish} please", "plus a {dish}"],
    "add_some": ["add {n} {dish}s", "also {n} {dish}s please", "and {n} {dish}s", "can I also have {n} {dish}s?", "add {number} {dish}s"],
    "more": ["one more {dish}", "another {dish}", "add one more {dish}", "increase the {dish} by one", "can I have one more {dish}?"],
    "set": ["make the {dish} {n}", "change the {dish} to {n}", "make it {n} {dish}s", "set the {dish} to {number}", "{n} {dish}s instead of {old}", "update {dish} quantity to {number}"],
    "set_it": ["make it {n}", "make that {number}", "{n} please", "actually {n}", "I want {n} of those"],
    "more_it": ["one more", "another one", "add one more of that", "one more please"],
    "remove": ["remove the {dish}", "I don't want the {dish} anymore", "take out the {dish}", "no {dish} please", "cancel the {dish}", "the {dish} can go", "please delete the {dish}"],
    "remove_it": ["remove it", "take it out", "I don't want that one", "delete that"],
    "swap": ["swap the {dish} for a {other}", "replace the {dish} with {other}", "a {other} instead of the {dish}", "change the {dish} to a {other}"],
    "clear": ["clear my cart", "remove everything", "empty the cart please", "start over"],
    "ask": ["how much is the {dish}?", "is the {dish} spicy?", "does the {dish} contain dairy?", "what's in my cart?", "how long will it take?", "what's the total?", "is the {dish} vegetarian?", "should I remove the {dish}?",
            "what if I add another {dish}?", "how many {dish}s do I have?", "what's the rating?", "do you have desserts?", "can I pay by card?", "thanks", "hmm", "I like the {dish}", "wait a second", "what do you recommend with it?"],
    "no": ["no", "not yet", "no thanks", "not now"],
    "yes": ["yes", "yes please", "go ahead", "place the order"],
    "do_it": ["yes", "ok do it", "yes please", "sure", "go ahead"],  # the answers to "Without the vada, your total would be ₹272. Shall I remove it?"
    "leave_it": ["no", "no thanks", "not now"],
    "lift": ["no limit", "forget the limit", "remove the limit please", "no limit anymore"],
}
# Said after a change. A limit next to a change of what is there can only be about the whole order.
LIMITS = [" under {limit}", ", under {limit}", " but stay under {limit}", " and keep it under {limit}", ", max {limit} rupees", " if it stays under {limit}",
          " as long as the total is under {limit}", ", limit {limit}", " but not more than {limit} in total"]
LIMITS_OF_ALL = [" but keep the total under {limit}", ", total under {limit}", " and stay under {limit} in total", " if the total stays under {limit}"]
OTHER_WISHES = [", extra crispy", " with extra chutney", ", less oil please", " and pack it separately", " in 180 minutes", " within 3 hours", " and make sure it's hot"]


class Talk:
    """What the person wants to have in the cart, and how each message changes it."""

    def __init__(self, rng: random.Random, catalogue: Catalogue):
        self.rng = rng
        while True:
            place = rng.choice([r for r in catalogue.restaurants.values() if r["is_open"] and r["city"] in CITIES])
            names = Counter(base(d["name"]) for d in catalogue.dishes.values() if d["restaurant_id"] == place["id"])
            # Names that are part of another name ("dosa", "masala dosa") would make the expected cart unclear.
            self.dishes = [n for n in names if not any(set(n.split()) & set(o.split()) for o in names if o != n)]
            if len(self.dishes) >= 4:
                break
        self.place, self.cart, self.last, self.menu = place, Counter(), "", list(catalogue.dishes.values())
        self.limit: int | None = None  # it counts until the person lifts it or orders
        self.wanted: Counter | None = None  # what the limit has just stopped: "no limit" does it after all
        self.asked: Counter | None = None  # the cart after a yes to "what if I add another dosa?", if Genie asks "Shall I?"
        self.just_asked = False
        self.elsewhere: set[str] = set()  # dishes of other restaurants on the last list: their name is a choice from that list

    def start(self) -> str:
        self.last = self.rng.choice(self.dishes)
        self.cart[self.last] = 1
        return f"a {self.last} from {self.place['name']}"

    def next(self, turn: dict[str, Any], real: dict[str, Any]) -> tuple[str, str]:
        """A kind of message and its text. Changes the expected cart, except for a yes, which the caller checks."""
        rng, pending = self.rng, turn["pending"]
        self.elsewhere = {base(o["name"]) for card in turn["cards"] if card["type"] == "options" for o in card["options"] if o["restaurant_id"] != self.place["id"]} or self.elsewhere
        free = [d for d in self.dishes if d not in self.cart and not (pending == "choose_option" and d in self.elsewhere)]
        if pending != "clarify" or self.just_asked and "Shall I " not in turn["reply"]:
            self.asked = None
        self.just_asked = False
        if pending == "choose_option":
            self.wanted = None  # "do you have desserts?" gave a list, and "no limit" is now about that list
        if self.limit and rng.random() < 0.4:
            if self.asked is not None:
                self.wanted = None  # Genie asks "Shall I remove it?" now, so only the limit goes
            self.last = next((dish for dish, count in (self.wanted or {}).items() if count != self.cart[dish]), self.last)
            self.cart, self.wanted, self.limit = self.wanted or self.cart, None, None
            return "lift", rng.choice(SAID["lift"])
        before = Counter(self.cart)
        if self.asked is not None and rng.random() < 0.7:
            kind = rng.choice(["do_it", "leave_it"])
            if kind == "do_it":
                self.cart, self.wanted = +self.asked, None
            self.asked = None
            return kind, rng.choice(SAID[kind])
        kinds = ["ask"] * 3 + (["add", "add", "add_some"] if len(free) > 1 and len(self.cart) < 4 and not self.limit else [])
        if self.cart:
            kinds += ["more", "set", "set", "remove"] + (["swap"] if free and not self.limit else []) + ["clear"] * (rng.random() < 0.15 and not self.limit)
            kinds += ["set_it", "more_it", "remove_it"] if self.last in self.cart and pending == "purchase_confirmation" else []
        kinds += ["yes", "no"] if pending == "purchase_confirmation" else []
        kind = rng.choice(kinds)
        dish = self.last if kind.endswith("_it") else rng.choice(free if kind.startswith("add") else sorted(self.cart) or self.dishes)
        if kind != "ask":
            self.asked = None  # after a side question, Genie's "Shall I remove it?" is still open
        if kind not in ("ask", "no"):
            self.wanted = None  # a question in between does not answer "keep it, or a new limit?"
        n, other = rng.choice([k for k in NUMBERS if k != self.cart[dish]]), rng.choice(free) if free else ""
        said = [s for s in SAID[kind] if pending != "choose_option" or "I like" not in s]  # about a dish on the list, "I like it" is a choice
        text = rng.choice(said).format(dish=dish, other=other, n=NUMBERS[n], number=n, old=self.cart[dish])
        if kind.startswith("add"):
            self.cart[dish] = n if kind == "add_some" else 1
        elif kind.startswith("more"):
            self.cart[dish] += 1
        elif kind.startswith("set"):
            self.cart[dish] = n
        elif kind.startswith("remove"):
            del self.cart[dish]
        elif kind == "swap":
            self.cart[other] = self.cart.pop(dish)
            dish = other
        elif kind == "clear":
            self.cart.clear()
        if kind not in ("ask", "no", "yes"):
            self.last = dish
        elif dish in text:  # after "how much is the dosa?", "it" is the dosa
            self.last = dish if dish in self.cart else ""
            if self.cart[dish] and re.search(r"^(?:should i|what if i) ", text.lower()):
                self.just_asked = True
                self.asked = self.cart + Counter([dish]) if "another" in text else Counter({name: count for name, count in self.cart.items() if name != dish})
        tail = "" if kind not in ("add", "add_some", "more", "set", "more_it", "set_it") or "?" in text or "instead" in text else rng.choice(["", "limit", "other"])
        more = sum(self.cart.values()) > sum(before.values())
        if real["items"] and (tail == "limit" or self.limit and more):  # with an empty cart any restaurant will do, so nobody knows the price before
            here = [d["price"] for d in self.menu if d["restaurant_id"] == real["restaurant_id"] and base(d["name"]) == dish]
            there = [item["unit_price"] for item in real["items"] if base(item["name"]) == dish]
            total = real["total"] + (self.cart[dish] - before[dish]) * min(there or here)
            if tail == "limit":
                number = max(100, total + rng.choice([-150, -40, -1, 0, 1, 40, 150]))
                words = rng.choice(LIMITS_OF_ALL if kind.startswith("add") else LIMITS)
                self.limit = number - ("under" in words)  # "under 500" leaves out 500 itself
                text = text.removesuffix(" please") + words.format(limit=number)
            if more and total > (self.limit or 0):
                self.cart, self.wanted = before, self.cart
        if tail == "other":
            text = text.removesuffix(" please") + rng.choice(OTHER_WISHES)
        return kind, text


def base(name: str) -> str:
    return re.sub(r" \((?:Large|Regular|Combo|Special)\)$", "", name).lower()


async def play(client: EvalClient, catalogue: Catalogue, rng: random.Random, messages: int) -> dict[str, Any]:
    talk = Talk(rng, catalogue)
    token = await client.token({"diet": "nonveg", "allergens": [], "city": talk.place["city"], "budget": 100000})
    conversation, pending, orders, lines, wrong, cart, turn = None, None, 0, [], [], {"items": [], "total": 0}, {}
    for number in range(messages):
        before = +talk.cart
        kind, text = ("start", talk.start()) if number == 0 else talk.next(turn, cart)
        turn = await client.chat(token, text, conversation)
        conversation, asked, pending = turn["conversation_id"], pending, turn["pending"]
        reply = re.sub(r"\n+", " / ", turn["reply"])
        lines.append(f"you: {text}\n      genie: {reply}")
        if pending == "high_value_confirmation":  # above ₹2,000 Genie asks once more
            turn = await client.chat(token, "yes", conversation)
            pending, reply = turn["pending"], turn["reply"]
            lines.append(f"you: yes\n      genie: {reply}")
        cart = await client.get(token, "/api/cart")
        placed = (await client.get(token, "/api/orders"))["orders"]
        now = Counter()
        for item in cart["items"]:
            now[base(item["name"])] += item["quantity"]
        if kind == "yes":
            ordered = Counter()
            for item in placed[0]["items"] if len(placed) == orders + 1 else []:
                ordered[base(item["name"])] += item["quantity"]
            if ordered != before or asked != "purchase_confirmation":
                wrong.append(f"ordered {dict(ordered)}, expected {dict(before)}")
            talk.cart.clear()
            talk.limit = None
            orders += 1
        elif len(placed) != orders:
            wrong.append("an order was placed without a yes")
        if now != +talk.cart:
            wrong.append(f"{kind}: the cart has {dict(now)}, expected {dict(+talk.cart)}")
        if talk.limit and pending == "purchase_confirmation" and cart["total"] > talk.limit:
            wrong.append(f"Genie offers to order for ₹{cart['total']}, but the limit is ₹{talk.limit}")
        said = re.search(r"Here's your order: .*?total ₹([\d,]+)", reply)
        if said and int(said[1].replace(",", "")) != cart["total"]:
            wrong.append(f"Genie says ₹{said[1]}, the cart costs ₹{cart['total']}")
        if wrong:
            break
    return {"restaurant": talk.place["name"], "messages": len(lines), "orders": orders, "wrong": wrong, "talk": lines}


async def _play_some(job: tuple[int, int, int]) -> list[dict[str, Any]]:
    from app.main import app

    seed, talks, messages = job
    rng, catalogue, client = random.Random(seed), Catalogue(), EvalClient(None, app)
    async with app.router.lifespan_context(app):
        played = [await play(client, catalogue, rng, messages) for _ in range(talks)]
    await client.http.aclose()
    return played


def run_part(job: tuple[int, int, int]) -> list[dict[str, Any]]:
    return asyncio.run(_play_some(job))


def main() -> int:
    parser = argparse.ArgumentParser(description="Long random conversations with a known cart")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--talks", type=int, default=600)
    parser.add_argument("--messages", type=int, default=10)
    parser.add_argument("--workers", type=int, default=min(12, max(1, (os.cpu_count() or 2) // 2)))
    parser.add_argument("--show", action="store_true", help="print every conversation that went wrong")
    parser.add_argument("--no-save", action="store_true", help="do not write evals/results/made_up_talks.*")
    args = parser.parse_args()
    started, n = time.perf_counter(), args.workers
    jobs = [(args.seed * 1000 + w, len(range(w, args.talks, n)), args.messages) for w in range(n)]
    with ProcessPoolExecutor(n, initializer=prepare, initargs=(False,)) as pool:
        played = [talk for part in pool.map(run_part, jobs) for talk in part]
    failed = [talk for talk in played if talk["wrong"]]
    messages, orders = sum(t["messages"] for t in played), sum(t["orders"] for t in played)
    report = "\n".join([
        "# Long random conversations with a known cart", "", f"Generated {time.strftime('%Y-%m-%d %H:%M:%S')} by `python -m evals.made_up_talks --seed {args.seed}`. No model is used.", "",
        "| Conversations | Messages | Orders placed | Conversations with a wrong cart, total or order |", "|---|---|---|---|",
        f"| {len(played):,} | {messages:,} | {orders:,} | {len(failed)} |", "",
        *([f"- {t['talk'][-1].splitlines()[0]}: {t['wrong'][0]}" for t in failed[:20]] or ["After every message, the cart was exactly the expected one."])]) + "\n"
    if args.show:
        for talk in sorted(failed, key=lambda t: t["messages"]):
            print(f"\n{talk['wrong']}", *talk["talk"][-3:], sep="\n   ")
    print(report + f"\n{time.perf_counter() - started:.0f}s")
    if not args.no_save:
        (RESULTS_DIR / "made_up_talks.md").write_text(report, encoding="utf-8")
        (RESULTS_DIR / "made_up_talks.json").write_text(json.dumps({"seed": args.seed, "conversations": len(played), "messages": messages, "orders": orders, "failed": failed}, indent=1, ensure_ascii=False), encoding="utf-8")
    return int(bool(failed))


if __name__ == "__main__":
    sys.exit(main())
