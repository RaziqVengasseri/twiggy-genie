"""Workflow steps that change a cart: quantity, remove, swap, "something cheaper", preferences and conflicts.

Every edit first finds out what the user means ("it", "the dosa"). A name that is not in the cart is reported, never
matched to something else. After every edit the cart is compared with all active rules before a new preview.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from app.agent import policy
from app.agent.intent import Intent, ItemWish
from app.agent.ordering import MAX_PER_DISH, _different_dishes, _meals_first, _one_dish, food_words
from app.agent.parser import ORDINALS
from app.agent.placed import PlacedOrderSteps
from app.agent.replies import (
    flatten,
    friendly_error,
    items_text,
    join_words,
    line_as_option,
    money,
    option,
)
from app.agent.state import Pending
from app.agent.turn import WHAT_NEXT
from app.agent.vocabulary import base_name, cuisine_of, names_match
from app.agent.workflows import CART

PRONOUNS = {"it", "that", "this", "them", "those", "these", "one", "ones"}
_WORTH_IT = 0.1  # "cheaper" should save at least a tenth, if any dish does
_WANTED = {"cheaper": "cheaper", "faster": "faster", "different": "different", "less_spicy": "less spicy", "more_spicy": "spicier",
           "spicy": "spicy", "mild": "mild", "medium": "medium spicy"}


def _with_lowest(value: Callable[[dict[str, Any]], int]) -> Callable[[list[dict[str, Any]]], list[dict[str, Any]]]:
    return lambda lines: [line for line in lines if value(line) == min(map(value, lines))]


# What the parser's descriptions mean in a real cart.
_DESCRIBED: dict[str, Callable[[list[dict[str, Any]]], list[dict[str, Any]]]] = {
    "cheapest dish": _with_lowest(lambda line: line["unit_price"]), "most expensive dish": _with_lowest(lambda line: -line["unit_price"]),
    "mildest dish": _with_lowest(lambda line: line["spice_level"]), "spiciest dish": _with_lowest(lambda line: -line["spice_level"]),
    "spicy dish": lambda lines: [line for line in lines if line["spice_level"] >= 3],
    "mild dish": lambda lines: [line for line in lines if line["spice_level"] <= 1],
    "non-veg dish": lambda lines: [line for line in lines if line["veg_type"] == "nonveg"],
    "vegetarian dish": lambda lines: [line for line in lines if line["veg_type"] == "veg"],
    "dessert": lambda lines: [line for line in lines if cuisine_of(base_name(line["name"])) == "Desserts"],
    "both dishes": lambda lines: lines,
}


def _described_lines(lines: list[dict[str, Any]], words: str | None) -> list[dict[str, Any]] | None:
    """The cart items that "second dish" or "spicy dish" describes. None if the words are a name, or just "it"."""
    if words in _DESCRIBED:
        return _DESCRIBED[words](lines) if lines else []
    ordinal = ORDINALS.get((words or "").removesuffix(" dish"))
    if ordinal is None:
        return None
    place = ordinal - 1 if ordinal > 0 else ordinal
    return [lines[place]] if -len(lines) <= place < len(lines) else []


def _is_named(reference: str | None) -> bool:
    return bool(reference) and reference not in PRONOUNS


@dataclass
class _Comparison:
    """What "something cheaper" is compared with, and what may be changed for it."""

    base: dict[str, Any]
    intent: Intent
    quantity: int
    name: str | None  # "a cheaper DOSA"
    rest: int  # what the other cart items cost
    stay: bool  # other cart items would be lost at another restaurant
    new_dish: bool  # "something else": not another size of the same dish


class CartSteps(PlacedOrderSteps):
    # ------------------------------------------------------------------------- what does "it" mean?

    def proposal(self, intent: Intent) -> dict[str, Any] | None:
        """A dish that is waiting for the user's approval and is not in the cart yet."""
        waiting = self.previous
        limit_asked = waiting.data if waiting and waiting.kind == "clarify" and waiting.data.get("option") else None
        data = self.proposed() or limit_asked
        named = intent.target_reference or ""
        if data is None or (_is_named(named) and not names_match(data["option"]["name"], named)):
            return None
        return data

    def wanted_quantity(self, line: dict[str, Any]) -> int:
        """"make it two" still counts while it waits for an answer, so "something cheaper" means two of something cheaper."""
        args = (self.previous.data.get("args") if self.previous else None) or {}
        same = args.get("action") == "set_quantity" and args.get("dish_id") == line["dish_id"]
        return args["quantity"] if same else line["quantity"]

    def lines_matching(self, cart: dict[str, Any], reference: str | None) -> list[dict[str, Any]]:
        lines = cart["items"]
        if _is_named(reference):
            exactly = [ln for ln in lines if ln["name"].lower() == reference]
            return exactly or [ln for ln in lines if names_match(ln["name"], reference or "")]
        focus = self.state.focus or {}
        touched = [ln for ln in lines if focus.get("where") == "cart" and ln["dish_id"] == focus["dish_id"]]
        return touched or lines  # one line is clear; several without a focus are not

    def target_line(self, cart: dict[str, Any], intent: Intent, verb: str) -> dict[str, Any] | None:
        matches = self.lines_matching(cart, intent.target_reference)
        if len(matches) == 1:
            return matches[0]
        self.which_line(cart, matches, intent, verb)
        return None

    def which_line(self, cart: dict[str, Any], matches: list[dict[str, Any]], intent: Intent, verb: str) -> None:
        """Several items fit, or none: ask or say so, and change nothing."""
        if matches:
            names = [ln["name"] for ln in matches]
            self.ask(f"Which one should I {verb}: {join_words(names, 'or')}?", Pending(kind="clarify", data={
                "slot": "target", "choices": names, "intent": intent.model_dump(exclude_none=True)}))
            return
        self.say(f"There's no {intent.target_reference} in your cart, so I haven't changed anything. "
                 f"It has {items_text(cart['items'])}.")
        self.keep_waiting()

    async def name_the_described(self, intent: Intent) -> Intent | None:
        """"The second one", "all the spicy dishes": from here on, the edit works with the real names of these items."""
        if _described_lines([], intent.target_reference) is None:
            return intent
        cart = await self.read_cart()
        if not cart or not cart.get("items"):
            return intent  # the step itself says that the cart is empty
        lines = _described_lines(cart["items"], intent.target_reference) or []
        several = intent.every and (intent.target_reference != "both dishes" or len(lines) == 2)
        if len(lines) != 1 and not (lines and several):
            verb = {"remove_item": "remove", "swap_item": "swap"}.get(intent.intent, "change")
            self.which_line(cart, lines, intent, verb)
            return None

        def called(line: dict[str, Any]) -> str:
            dish = base_name(line["name"]).lower()  # "idli sambar" is enough, unless it could mean another line too
            return dish if len(self.lines_matching(cart, dish)) == 1 else line["name"].lower()

        first, *more = map(called, lines)
        return intent.model_copy(update={"target_reference": first, "other_items": [ItemWish(dish=name) for name in more] or intent.other_items})

    # ------------------------------------------------------------------------- change_quantity

    async def change_quantity(self, intent: Intent) -> None:
        self.remember_limits(intent, None)
        waiting = self.proposal(intent)
        if waiting:
            quantity = _new_quantity(intent, waiting.get("quantity") or 1)
            if quantity is None or quantity > MAX_PER_DISH:
                self.ask_quantity(intent, waiting["option"]["name"], too_many=quantity is not None)
            elif quantity > 0 and waiting.get("whole_order"):  # the question about the limit is still open
                await self.order(Intent(**waiting["on_yes"] | {"quantity": quantity, "limit_scope": None}))
            elif quantity > 0:
                await self.add(waiting["option"], quantity, preview=waiting.get("preview", True))
            else:
                self.settled = True
                self.say("Okay, I won't add it.")
            return
        listed = self.previous if self.previous and self.previous.kind == "choose_option" else None
        if listed and not _is_named(intent.target_reference) and intent.quantity and len(listed.data["options"]) == 1:  # "shall I add it?" - "make it two"
            await self.choose(1, None, listed.data, intent.quantity)
            return
        if listed and not _is_named(intent.target_reference) and intent.quantity:
            listed.data["quantity"] = intent.quantity
            self.keep_waiting(f"Okay, {intent.quantity} of the one you choose.")
            return
        cart = await self.read_cart()
        if not cart or not cart.get("items"):
            await self.quantity_without_cart(intent)
            return
        if intent.dish_query and not self.lines_matching(cart, intent.target_reference):
            await self.order_instead(intent)  # "one more medu vada" when there is none yet
            return
        line = self.target_line(cart, intent, "change")
        if line is None:
            return
        if intent.restaurant_name and intent.restaurant_name.lower() != cart["restaurant_name"].lower():  # "one more from Dosa Co 25"
            await self.order(Intent(intent="add_item", dish_query=base_name(line["name"]).lower(), quantity=intent.quantity or max(intent.quantity_change or 1, 1),
                                    restaurant_name=intent.restaurant_name, certain=True))
            return
        quantity = _new_quantity(intent, line["quantity"])
        if quantity is None or quantity > MAX_PER_DISH:
            self.ask_quantity(intent.model_copy(update={"target_reference": line["name"].lower()}), line["name"], too_many=quantity is not None)
        elif quantity <= 0:
            await self.edit({"action": "remove", "dish_id": line["dish_id"]}, f"Removed {line['name']}.")
        elif quantity > line["quantity"] and intent.limit_scope == "item" and intent.max_total and line["unit_price"] > intent.max_total:  # "one more, max 300 each"
            cheaper = Intent(intent="refine", compare="cheaper", target_reference=line["name"].lower(), quantity=quantity, certain=True)
            self.ask(f"{line['name']} costs {money(line['unit_price'])}, {self.over(line['unit_price'], intent.max_total)}, so I left your cart as it is. Would you like something cheaper instead? (yes/no)",
                     Pending(kind="clarify", data={"on_yes": cheaper.model_dump(exclude_none=True)}))
        else:
            await self.edit({"action": "set_quantity", "dish_id": line["dish_id"], "quantity": quantity},
                            f"Updated {line['name']} to {quantity}.", line_as_option(line, cart))

    async def quantity_without_cart(self, intent: Intent) -> None:
        focus = self.state.focus
        if intent.dish_query:
            await self.order_instead(intent)
        elif focus and focus["where"] == "offered":
            quantity = _new_quantity(intent, 1) or 1
            self.ask(
                f"Your cart is empty. Shall I add {quantity} × {focus['name']} from {focus['restaurant_name']} "
                f"({money(focus['price'] * quantity)})? (yes/no)",
                Pending(kind="choose_option", data={"options": [focus], "quantity": quantity, "preview": True}))
        else:
            self.ask(f"Your cart is empty, so I'm not sure what to change. {WHAT_NEXT}")

    async def order_instead(self, intent: Intent) -> None:
        await self.order(intent.model_copy(update={
            "intent": "add_item", "quantity": intent.quantity or max(1, intent.quantity_change or 1),
            "target_reference": None, "quantity_change": None}))

    # ------------------------------------------------------------------------- remove_item, clear_cart

    async def remove(self, intent: Intent) -> None:
        self.remember_limits(intent, None)
        named = _is_named(intent.target_reference) and self.state.cart and self.lines_matching(self.state.cart, intent.target_reference)
        if self.proposal(intent) and not (named or intent.keep):
            self.settled = True
            self.say("Okay, I won't add it. Your cart is unchanged.")
            return
        cart = await self.read_cart()
        if not cart or not cart.get("items"):
            if self.state.placed and self.previous is None:
                self.perhaps_the_placed_one(intent)
                return
            self.say("Your cart is already empty.")
            self.keep_waiting()
            return
        if intent.keep:
            await self.remove_the_rest(cart, intent.keep)
            return
        found, missing = [], []
        for reference in [intent.target_reference, *(item.dish for item in intent.other_items)]:
            matches = self.lines_matching(cart, reference)
            if len(matches) > 1 and not intent.every:
                self.target_line(cart, intent.model_copy(update={"target_reference": reference}), "remove")
                return
            found += [line for line in matches if line not in found]
            if not matches:
                missing.append(reference or "")
        if missing and found:
            self.say(f"There's no {join_words(missing, 'or')} in your cart.")
        if not found:
            self.target_line(cart, intent, "remove")  # says what the cart does have
            return
        await self.run_steps([{"remove": line["dish_id"], "name": line["name"]} for line in found])

    async def remove_the_rest(self, cart: dict[str, Any], keep: list[str]) -> None:
        """"Everything except the dosa": the dosa stays. If there is no dosa, everything stays."""
        stays = []
        for name in keep:
            described = _described_lines(cart["items"], name)
            stays += self.lines_matching(cart, name) if described is None else described
        if len(stays) > 1 and keep == ["it"]:  # "remove everything else", and it is not clear else than what
            names = [line["name"] for line in stays]
            self.ask(f"Which one should stay: {join_words(names, 'or')}?", Pending(kind="clarify", data={
                "slot": "keep", "choices": names, "intent": {"intent": "remove_item"}}))
            return
        kept = [line["dish_id"] for line in stays]
        rest = [line for line in cart["items"] if line["dish_id"] not in kept]
        if kept and rest:
            await self.run_steps([{"remove": line["dish_id"], "name": line["name"]} for line in rest])
            return
        self.say(f"Your cart has nothing else: {items_text(cart['items'])}." if kept else
                 f"There's no {join_words(keep, 'or')} in your cart, so I haven't changed anything. It has {items_text(cart['items'])}.")
        self.keep_waiting()

    async def remove_step(self, step: dict[str, Any]) -> None:
        await self.edit({"action": "remove", "dish_id": step["remove"]}, f"Removed {step['name']}.")

    async def clear(self, intent: Intent) -> None:
        """"clear my cart", "start over": the cart and this order's wishes end. Facts about the person stay."""
        limit = self.state.order.limit if intent.limit_wish == "keep" else None  # "clear the cart, but keep my limit"
        stays = policy.labels(None, [], [], limit, below=self.state.below)
        dropped = [label for label in policy.context_view(self.user, self.state)["order"] if label not in stays]
        was_empty = not (self.state.cart or {}).get("items")
        outcome = await self.call("edit_cart", {"action": "clear"})
        if not outcome.ok:
            self.say(friendly_error(outcome, "I couldn't clear the cart"))
            return
        self.state.forget_order()
        self.state.cart = {"items": []}
        self.cards.append({"type": "cart", "cart": outcome.data["cart"]})
        self.say("Your cart is now empty." + (f" I've also dropped what was set for that order: {join_words(dropped)}." if dropped else ""))
        if limit:
            self.state.order.limit = limit
            await self.call("edit_cart", {"action": "set_limit", "max_total": limit})
            self.say(f"Your limit of {self.limit_text(limit)} stays.")
        if was_empty and self.state.placed:  # "cancel everything"
            self.say('To cancel the order you placed, say "cancel my order".')
        if self.state.chat.allergens or self.state.chat.diet:
            self.say(f"I still keep in mind: {join_words(policy.context_view(self.user, self.state)['chat'])}.")

    # ------------------------------------------------------------------------- swap_item

    async def swap(self, intent: Intent) -> None:
        waiting = self.proposal(intent)
        if waiting:
            if intent.dish_query or intent.size or _names_a_kind(intent):
                limit = intent.max_total or waiting.get("whole_order")
                await self.order(self._as_order(intent.model_copy(update={"max_total": limit}), waiting["option"]["name"], waiting.get("quantity")))
            else:
                await self.improve(waiting["option"], intent, None, None, waiting.get("quantity") or 1)
            return
        cart = await self.read_cart()
        if not cart or not cart.get("items"):
            if intent.dish_query or _names_a_kind(intent):
                await self.order(self._as_order(intent, intent.dish_query or "", None))
            elif self.state.focus or self.state.last_options:
                await self.refine(intent)
            else:
                self.ask(f"Your cart is empty, so there's nothing to swap. {WHAT_NEXT}")
            return
        line = self.target_line(cart, intent, "swap")
        if line is None:
            return
        self.remember_limits(intent, cart, line["dish_id"])
        if intent.dish_query or intent.size or _names_a_kind(intent):
            await self.swap_named(cart, line, intent)
        else:
            await self.improve(line_as_option(line, cart), intent, cart, line, line["quantity"], new_dish=True)

    @staticmethod
    def _as_order(intent: Intent, current: str, quantity: int | None) -> Intent:
        same_dish = not (intent.dish_query or _names_a_kind(intent))  # "make it large" keeps the dish and changes the size
        return intent.model_copy(update={
            "intent": "order_food", "target_reference": None, "quantity": intent.quantity or quantity,
            "dish_query": base_name(current).lower() if same_dish else intent.dish_query,
            "exact_dish": same_dish or intent.exact_dish})

    async def swap_named(self, cart: dict[str, Any], line: dict[str, Any], intent: Intent) -> None:
        quantity = intent.quantity or line["quantity"]
        there = [ln for ln in self.lines_matching(cart, intent.dish_query) if ln["dish_id"] != line["dish_id"]] if intent.dish_query and not intent.size else []
        if len(there) == 1:  # "two vadas instead of the dosa", with a vada in the cart: that one counts, and not a second kind of vada
            total = intent.quantity or there[0]["quantity"] + line["quantity"]
            await self.run_steps([{"intent": {"intent": "remove_item", "target_reference": line["name"].lower(), "certain": True}},
                                  {"intent": {"intent": "change_quantity", "target_reference": there[0]["name"].lower(), "quantity": total, "certain": True}}])
            return
        wish = self._as_order(intent, line["name"], quantity)
        menu = await self.read_menu(cart["restaurant_id"])
        if menu is None:
            self.say("I couldn't open the menu, so I left your cart as it is.")
            return
        rest = dict(cart, total=cart["total"] - line["line_total"])  # what stays when this line is replaced
        found = self.match_menu(menu, wish, rest, quantity)
        same = base_name(line["name"])  # "another dessert" is not the same one in another size
        fits = [o for o in found.fits if o["dish_id"] != line["dish_id"] and (wish.dish_query or base_name(o["name"]) != same)]
        if fits:
            fits.sort(key=lambda o: (abs(o["price"] - line["unit_price"]), -o["rating"]))
            await self.replace_line(cart, line, fits[0], quantity)
        elif found.fits and quantity != line["quantity"]:  # "make it two large ones", and it is a large one already
            await self.edit({"action": "set_quantity", "dish_id": line["dish_id"], "quantity": quantity},
                            f"Updated {line['name']} to {quantity}.", line_as_option(line, cart))
        elif found.fits:
            self.say(f"That's already what you have: {line['quantity']} × {line['name']}.")
            self.keep_waiting()
        elif found.blocked:
            await self.refuse_and_offer(wish, found, menu, quantity, True, replace=line["dish_id"])
        else:
            what = f"{intent.size} {wish.dish_query}" if intent.size else wish.dish_query or food_words(wish.cuisine) or f"{wish.meal_type} dishes"
            self.say(f"{cart['restaurant_name']} doesn't have {what}, so I left your cart as it is.")
            alone = len(cart["items"]) == 1
            question = "Would you like it from one of these instead?" if wish.dish_query else "Would you like one of these instead?"
            if alone and await self.offer_elsewhere(wish, quantity, True, question, line["dish_id"]):
                return
            if not self.keep_waiting():
                self.offer_from_menu(menu, quantity, True, wish, unlike=line["name"], replace=line["dish_id"])

    async def replace_line(self, cart: dict[str, Any], line: dict[str, Any], new: dict[str, Any], quantity: int) -> None:
        if self.asks_which_limit(cart, [(new, quantity)], line["dish_id"]):
            return
        elsewhere = new["restaurant_id"] != cart["restaurant_id"]
        if elsewhere and len(cart["items"]) > 1:  # the other items would be lost, so ask
            await self.ask_to_replace_cart(new, quantity, True, None)
            return
        place = f" from {new['restaurant_name']}" if elsewhere else ""
        spice = line["spice_level"] != new["spice_level"]
        before = f"{line['name']} ({money(line['unit_price'])}{', spice ' + str(line['spice_level']) if spice else ''})"
        many = f"{quantity} × " if quantity != line["quantity"] else ""
        after = f"{many}{new['name']}{place} ({money(new['price'])}{', spice ' + str(new['spice_level']) if spice else ''})"
        args = {"action": "replace", "dish_id": line["dish_id"], "new_dish_id": new["dish_id"], "quantity": quantity,
                "replace_cart": elsewhere}
        await self.edit(args, f"Swapped {before} for {after}.", new)

    # ------------------------------------------------------------------------- refine: "something cheaper"

    async def refine(self, intent: Intent) -> None:
        """Compare with what is being discussed: a dish waiting for approval, a list, the cart, or the last dish shown.

        "A cheaper dosa" compares with the dosa that is there. If there is none, it is an ordinary wish for a dosa.
        """
        self.mention_unused_words(intent)
        name = intent.target_reference if _is_named(intent.target_reference) else intent.dish_query
        intent = intent.model_copy(update={"target_reference": name or intent.target_reference})

        def meant(dish: dict[str, Any]) -> bool:
            return not name or names_match(dish["name"], name)

        waiting = self.proposal(intent)
        if waiting:
            if waiting.get("whole_order"):  # "is ₹500 your limit for that dish alone?" - "something cheaper": so it is for everything
                self.remember_limits(Intent(max_total=waiting.pop("whole_order")), None)
                waiting |= {"slot": "limit", "on_yes": None}
            await self.improve(waiting["option"], intent, None, None, intent.quantity or waiting.get("quantity") or 1, name=name)
            return
        listed = self.previous.data if self.previous and self.previous.kind == "choose_option" else None
        if listed and any(meant(o) for o in listed["options"]):
            nth = intent.option_index if intent.option_index and intent.option_index <= len(listed["options"]) else None  # "the first one, but milder"
            base = _extremes([listed["options"][nth - 1 if nth > 0 else nth]] if nth else [o for o in listed["options"] if meant(o)], intent)
            if intent.same_restaurant and self.state.order.restaurant:
                base["restaurant_id"], base["restaurant_name"] = self.state.order.restaurant["id"], self.state.order.restaurant["name"]
            wish = self.state.order.request.get("dish_query")  # "what dosas do you have?" and then "anything cheaper?"
            if not name and wish and all(names_match(o["name"], wish) for o in listed["options"]):
                name = wish
            await self.improve(base, intent, None, None, intent.quantity or listed.get("quantity") or 1, name=name,
                               replace=listed.get("replace"))
            return
        focus = self.state.focus if self.state.focus and meant(self.state.focus) else None
        cart = await self.cart_in_progress()
        there = bool(focus) or any(meant(ln) for ln in (cart or {}).get("items", [])) or any(meant(o) for o in self.state.last_options)
        if intent.dish_query and not there:
            await self.nothing_to_compare(intent)
        elif cart and not (focus and focus["where"] == "offered"):
            lines = self.lines_matching(cart, intent.target_reference)
            if len(lines) > 1 and intent.compare == "cheaper":
                lines = [max(lines, key=lambda ln: ln["line_total"])]
            elif len(lines) > 1 and intent.compare == "faster":
                lines = [max(lines, key=lambda ln: ln["prep_minutes"])]
            if len(lines) == 1:
                await self.improve(line_as_option(lines[0], cart), intent, cart, lines[0],
                                   intent.quantity or self.wanted_quantity(lines[0]), name=name)
            else:
                self.target_line(cart, intent, "change")
        elif focus:
            await self.improve(focus, intent, None, None, intent.quantity or 1, name=name)
        elif shown := [o for o in self.state.last_options if meant(o)]:
            await self.improve(_extremes(shown, intent), intent, None, None, intent.quantity or 1, name=name)
        elif intent.asks_for_food:
            await self.nothing_to_compare(intent)
        else:
            await self.not_understood(intent)

    async def nothing_to_compare(self, intent: Intent) -> None:
        """"a cheaper dosa" without any dosa so far: then it means a cheap one. "Something not too spicy" is a wish too."""
        mood = {"cheaper": "cheap", "faster": "quick"}.get(intent.compare or "")
        wish = intent.model_copy(update={"intent": "browse" if intent.is_question else "order_food", "target_reference": None,
                                         "compare": None, "qualities": [*intent.qualities, *([mood] if mood else [])]})
        await (self.browse(wish) if intent.is_question else self.order(wish))

    async def improve(self, base: dict[str, Any], intent: Intent, cart: dict[str, Any] | None, line: dict[str, Any] | None,
                      quantity: int, *, name: str | None = None, new_dish: bool = False, replace: str | None = None) -> None:
        """Find a better match than `base`. A statement acts on the cart; a question or "something else" only lists.

        Earlier wishes still count: after "cheaper", a less spicy dish must be cheaper too. If no dish is both, Genie says
        so and lists what comes closest. It never drops a wish silently.
        """
        self.remember_limits(intent, cart, line["dish_id"] if line else None)
        order = self.state.order
        now = policy.comparison(base, intent.compare, intent.spice, same_restaurant=intent.same_restaurant,
                                other_restaurant=intent.other_restaurant, left=order.compared.get("restaurant_not", ()))
        before = policy.earlier_wishes(order, base, now)
        wishes = before | now
        others = (cart and len(cart["items"]) > 1) or (line is None and (self.state.cart or {}).get("items"))
        leaves = line["dish_id"] if line else replace
        rest = sum(ln["quantity"] * ln["unit_price"] for ln in (cart or self.state.cart or {}).get("items", []) if ln["dish_id"] != leaves)
        look = _Comparison(base, intent, quantity, name, rest=rest, stay=bool(others),
                           new_dish=new_dish or intent.compare == "different")
        if intent.other_restaurant and others:
            self.say(f"The rest of your cart is from {base['restaurant_name']}, and one order comes from one restaurant. "
                     'To order from another one, say "start over".')
            self.keep_waiting()
            return
        wanted = " and ".join(_WANTED.get(w) or policy.spice_words(w) for w in (intent.compare, intent.spice) if w) or ("" if intent.other_restaurant else "else")
        if intent.other_restaurant:
            wanted = f"{wanted} from another restaurant".strip()
        problem = ""
        options = await self.better_options(look, wishes)
        if not options and (name or not (look.stay or "restaurant" in wishes)):
            options = await self.better_options(look, wishes, any_food=True)
            kind = name or _one_dish(base.get("cuisine") or cuisine_of(base_name(base["name"]))) or "dish like that"
            all_words = [*([wanted] if wanted not in ("else", "different") else []), *policy.wish_words(before)]
            problem = f"I couldn't find another {kind} that {'is ' + join_words(all_words) if all_words else 'fits'}, but here are other ideas."
        if not options and before:
            options = await self.better_options(look, now, any_food=True)
            options.sort(key=lambda o: policy.missed(o, before))
            problem = (f"I couldn't find anything {'else' if wanted == 'different' else wanted} that is also "
                       f"{join_words(policy.wish_words(before))}, as you asked before. These come closest.")
        if not options and intent.compare == "faster" and order.max_eta:  # nothing keeps the time, but something may still come sooner
            wanted_time, order.max_eta = order.max_eta, None
            options = await self.better_options(look, now, any_food=True)
            order.max_eta = wanted_time
            options.sort(key=lambda o: o["eta_minutes"])
            problem = f"Nothing that fits arrives within {wanted_time} minutes. These come soonest."
        if not options:
            rules = self.rules.in_words()
            if order.request.get("diet") == "nonveg":
                rules = ["non-veg", *rules]
            place = f" at {base['restaurant_name']}" if intent.same_restaurant or look.stay else ""
            self.say(f"I couldn't find anything {wanted}{place} that still fits" + (f" ({', '.join(rules)})" if rules else "")
                     + ". Nothing has changed.")
            if self.previous and self.previous.asks == "limit":  # "something cheaper" is not a choice any more
                filled = bool((self.state.cart or {}).get("items"))
                self.previous.question = "Would you like a new limit, or shall I leave the cart as it is?" if filled else "Would you like a new limit?"
                self.previous.data["choices"] = ["A new limit", "Leave the cart as it is"] if filled else ["A new limit", "No"]
            self.keep_waiting()
            return
        order.compared = {name: value for name, value in wishes.items() if name not in ("spice", "price_upto")}  # those are in the request
        if intent.spice:
            order.request["spice"] = intent.spice
        from_a_list = cart is None and self.previous is not None and self.previous.kind == "choose_option"
        not_the_dish = intent.other_restaurant and not intent.compare and base_name(options[0]["name"]) != base_name(base["name"])
        if problem or intent.is_question or intent.compare == "different" or base.get("where") == "offered" or from_a_list or not_the_dish:
            ideas = options if len({base_name(o["name"]) for o in options}) == 1 else _different_dishes(options)
            lead = "Here's another idea." if len(options) == 1 else "Here are some other ideas."
            lead = problem or (lead if wanted in ("different", "else") else f"These are {wanted}.")
            self.offer(ideas[:3], quantity, True, f"{lead} Would you like one?", line["dish_id"] if line else replace)
        elif cart and line:
            await self.replace_line(cart, line, options[0], quantity)
        else:
            await self.add(options[0], quantity, preview=True)

    async def better_options(self, look: _Comparison, wishes: dict[str, Any], *, any_food: bool = False) -> list[dict[str, Any]]:
        """Dishes that keep every rule and meet all `wishes`, best first: the same dish, then this restaurant, then others.

        `any_food` also accepts other kinds of food than the one being discussed. Those are only ever listed.
        """
        order, rules, base, intent, quantity = self.state.order, self.rules, look.base, look.intent, look.quantity
        same_dish = base_name(base["name"])
        caps = [(order.limit - look.rest) // quantity] if order.limit else []
        caps += [intent.max_total] if intent.max_total else []
        limits = ({"price_upto": min(caps)} if caps else {}) | ({"minutes_upto": rules.max_eta} if rules.max_eta else {})
        if "price_upto" in wishes and caps:
            limits["price_upto"] = min(*caps, wishes["price_upto"])
        must = wishes | limits
        skip = set(order.suggested) if intent.compare == "different" else set()
        only_meat = order.request.get("diet") == "nonveg"
        name = None if any_food else look.name

        def suits(o: dict[str, Any]) -> bool:
            return (o["dish_id"] != base["dish_id"] and o["dish_id"] not in skip and rules.allows(o) and policy.meets(o, must)
                    and (not look.new_dish or base_name(o["name"]) != same_dish)
                    and (not name or names_match(o["name"], name))
                    and (not only_meat or o["veg_type"] == "nonveg"))

        stay = look.stay or "restaurant" in wishes  # elsewhere, the other items would be lost
        shown = base.get("shown", [])  # after a list of different dishes there is no single dish or place to stay close to
        here: list[dict[str, Any]] = []
        if base.get("restaurant_id") and (stay or len(shown) < 2):
            menu = await self.read_menu(base["restaurant_id"])
            if menu and menu["orderable"]:
                here = [o for o in (option(d, menu["restaurant"]) for d in menu["dishes"]) if suits(o)]
        same = [o for o in here if base_name(o["name"]) == same_dish and len(shown) < 2]
        if not (stay or look.new_dish or same or any_food or len(shown) > 1):
            found = await self.search_more({"query": same_dish, "match_all_words": True}, must, intent)
            same = [o for o in found if suits(o) and base_name(o["name"]) == same_dish]
        close = _closeness(base, intent)
        ranked = sorted(same, key=close) + sorted((o for o in here if o not in same), key=close)

        def hardly_cheaper(o: dict[str, Any]) -> bool:
            return o["price"] > base["price"] * (1 - _WORTH_IT)

        saves_little = intent.compare == "cheaper" and all(hardly_cheaper(o) for o in ranked)
        if not stay and (not ranked or intent.compare == "different" or saves_little):
            # After an open wish ("something nice"), a list or "something else" may hold any kind of food.
            open_wish = not any(order.request.get(k) for k in ("dish_query", "cuisine", "meal_type"))
            anything = any_food or (open_wish and (intent.compare == "different" or base.get("where") == "offered"))
            cuisine = None if anything else base.get("cuisine") or cuisine_of(same_dish)
            wider = {"query": name, "match_all_words": True} if name else {"cuisine": cuisine} if cuisine else {}
            more = [o for o in await self.search_more(wider, must, intent) if suits(o) and o not in ranked]
            ranked += sorted(more, key=close)
            if anything:
                ranked = _meals_first(ranked, intent)
            if intent.compare == "different":
                ranked.sort(key=lambda o: base_name(o["name"]) in shown)
        if intent.compare == "cheaper":  # saving two rupees is not what "cheaper" means, and no approval is better than one
            budget = self.user.default_budget
            ranked.sort(key=lambda o: (bool(budget) and look.rest + o["price"] * quantity > (budget or 0), hardly_cheaper(o)))
        return ranked

    async def search_more(self, wish: dict[str, Any], must: dict[str, Any], intent: Intent | None = None) -> list[dict[str, Any]]:
        """Search the city. Every limit goes into the search itself: its answer is short, so filtering afterwards would miss dishes."""
        filters = policy.search_filters(must)
        if filters is None:
            return []
        rules = self.rules
        args = wish | filters | {"limit": 20, "exclude_allergens": list(rules.allergens) or None, "jain_only": "jain" in rules.diets or None,
                                 "nonveg_only": self.state.order.request.get("diet") == "nonveg",
                                 "sort_by": {"cheaper": "price", "faster": "eta"}.get((intent.compare if intent else None) or "")}
        outcome = await self.call("search_restaurants", {k: v for k, v in args.items() if v})
        return flatten(outcome.data) if outcome.ok else []

    # ------------------------------------------------------------------------- set_preferences

    async def set_preferences(self, intent: Intent) -> None:
        """"I'm allergic to peanuts", "keep it under 400": remember it, then check it against what is in progress."""
        order = self.state.order
        if intent.relax:
            self.refuse_to_relax()
            if intent.dish_query or intent.cuisine:
                await self.order(intent.model_copy(update={"intent": "order_food", "relax": False}))
            elif not self.keep_waiting() and not self.more_to_come:
                self.ask(WHAT_NEXT)
            return
        if intent.max_total:
            order.limit = intent.max_total
        if intent.max_eta_minutes:
            order.max_eta = intent.max_eta_minutes
        self.confirm_noted(intent)
        if intent.limit_wish == "remove":
            await self.remove_limit()
            return
        if intent.limit_wish == "change" and not intent.max_total:
            self.ask_new_limit()
            return
        if intent.limit_wish == "keep" and not (intent.max_total or self.reply_text):
            await self.keep_limit()
            return
        waiting = self.previous
        proposal = self.proposal(intent)
        if proposal:
            await self.recheck_proposal(proposal)
            return
        cart = await self.cart_in_progress()
        if cart and not intent.max_total and await self.ask_about_conflict(cart):
            return  # what is already in the cart matters more than the list
        if waiting and waiting.kind == "choose_option":
            left = [o for o in waiting.data["options"] if self.rules.allows(o) and (not order.limit or o["price"] <= order.limit)]
            if len(left) == len(waiting.data["options"]):
                self.keep_waiting()
            elif left:
                self.offer(left, waiting.data.get("quantity"), waiting.data.get("preview", True), "These still fit. Would you like one?",
                           waiting.data.get("replace"))
            else:
                await self.search_again("None of those fit any more.", buy=False)
            return
        if cart:
            await self.recheck_cart(cart, intent)
        elif order.request and (intent.max_total or intent.max_eta_minutes) and self.state.last_options:
            await self.search_again(None, buy=False)
        elif not self.keep_waiting() and not self.more_to_come:
            self.ask(WHAT_NEXT)

    def refuse_to_relax(self) -> None:
        kept = policy.active_rules(self.user, self.state).in_words()
        if not kept:
            self.say("I'm not applying any allergy or diet rule right now, so there is nothing to switch off.")
            return
        self.say(f"I can't switch off diet or allergy rules in chat, so these stay on: {', '.join(kept)}. You can change saved "
                 'ones on your Profile page. To drop what you asked for in this order only, say "start over".')

    def confirm_noted(self, intent: Intent) -> None:
        """Say what now counts for this order. Facts about the person were confirmed before (note_rules)."""
        self.note(policy.labels(None, [], intent.avoid_dishes, intent.max_total, intent.max_eta_minutes, self.state.below))
        repeated = policy.labels(intent.my_diet or intent.diet, intent.allergens)
        if repeated and not self.reply_text:
            self.say(f"I already keep to that: {', '.join(repeated)}.")

    async def recheck_proposal(self, proposal: dict[str, Any]) -> None:
        """A new rule or limit arrived while a dish was waiting for approval."""
        dish, quantity = proposal["option"], proposal.get("quantity") or 1
        problems = self.rules.problems(dish)
        if problems:
            self.reason_given = True
            await self.search_again(f"{base_name(dish['name'])} {join_words(problems)}, so I won't add it.", buy=True)
        elif proposal.get("whole_order"):
            self.keep_waiting()  # what the limit is for is still open
        else:
            await self.add(dish, quantity, preview=proposal.get("preview", True))  # asks again, with the new limit applied

    async def search_again(self, why: str | None, *, buy: bool) -> None:
        """Run the last food request again, now with the new rules. Someone who was only looking gets a list, not a dish."""
        if why:
            self.say(why)
        self.state.focus, self.previous = None, None
        wish = self.wish_again()
        if not wish:
            self.ask(WHAT_NEXT)
        elif buy:
            await self.order(Intent(intent="order_food", **wish))
        else:
            await self.browse(Intent(intent="browse", **wish))

    async def remove_limit(self) -> None:
        """"Actually, no limit": the user takes their own limit back. The usual budget still needs approval.

        Then Genie continues with what the limit had stopped: a change, a dish, or a longer list.
        """
        cart, waiting = await self.read_cart(), self.previous
        had_limit = self.state.order.limit
        if cart and cart["budget"]["spending_limit"]:  # the server keeps the limit too, and it decides
            outcome = await self.call("edit_cart", {"action": "set_limit", "remove_limit": True})
            if not outcome.ok:
                self.say(friendly_error(outcome, "I couldn't remove the limit from your cart"))
                return
            had_limit, cart = cart["budget"]["spending_limit"], outcome.data["cart"]
        self.state.order.limit = None
        budget = f" I'll still ask before going above your usual budget of {money(self.user.default_budget)}." if self.user.default_budget else ""
        self.say(f"Okay, no spending limit for this order.{budget}")
        stopped = waiting.data if waiting and waiting.kind == "clarify" and (waiting.data.get("slot") == "limit" or waiting.data.get("whole_order")) else {}
        wish = stopped.get("intent") or stopped.get("on_yes")  # nothing was below the limit, or Genie asked what the limit is for
        if stopped.get("args"):
            await self.edit({k: v for k, v in stopped["args"].items() if k != "max_total"}, stopped["done_text"], stopped.get("dish"))
        elif stopped.get("option"):
            await self.add(stopped["option"], stopped["quantity"], preview=stopped.get("preview", True))
        elif wish:
            await self.run_steps([{"intent": {k: v for k, v in wish.items() if k not in ("max_total", "limit_scope")}}])
        elif had_limit and waiting and waiting.kind == "choose_option" and self.state.order.request:
            await self.search_again(None, buy=False)
        elif had_limit and cart and cart["items"]:
            await self.after_change(cart, False, None)
        elif not self.keep_waiting() and not self.more_to_come:
            self.ask(WHAT_NEXT)

    async def keep_limit(self) -> None:
        """"Stay within my limit", "no, don't raise it": nothing changes. To a question about more money, it is a no."""
        waiting, limit, budget = self.previous, self.state.order.limit, self.user.default_budget
        if waiting and (waiting.asks == "limit" or waiting.kind == "budget_approval"):
            await self.resolve(waiting, False)
            self.settled = True
            return
        if not limit and not budget:
            self.ask_new_limit()
            return
        self.say(f"Your limit for this order stays at {self.limit_text(limit)}." if limit else
                 f"I'll always ask you before I go above your usual budget of {money(budget)}.")
        if self.keep_waiting() or self.more_to_come:
            return
        cart = await self.cart_in_progress()
        if cart:
            await self.after_change(cart, False, None)
        else:
            self.ask(WHAT_NEXT)

    def ask_new_limit(self) -> None:
        """"Raise my limit": to what? What the old limit stopped waits for the answer."""
        waiting = self.previous
        if waiting and waiting.kind == "budget_approval":  # that question has its own amount
            self.keep_waiting()
            return
        stopped = {k: v for k, v in waiting.data.items() if k != "choices"} if waiting and waiting.asks == "limit" else {"slot": "limit"}
        now = f" It is {self.limit_text(self.state.order.limit)} now." if self.state.order.limit else ""
        self.ask(f"What should the limit for this order be, in rupees?{now}", Pending(kind="clarify", data=stopped))

    async def recheck_cart(self, cart: dict[str, Any], intent: Intent) -> None:
        if intent.max_total:
            cart = await self.store_limit(cart)
        await self.after_change(cart, False, None)

    async def store_limit(self, cart: dict[str, Any]) -> dict[str, Any]:
        """Keep the limit with the cart as well, so the server enforces it too, also on the cart page."""
        limit = self.state.order.limit
        if not limit or cart["total"] > limit or cart["budget"]["spending_limit"] == limit:
            return cart
        allowed, self.allowed = self.allowed, CART  # a limit only takes freedom away, so any message may store one
        outcome = await self.call("edit_cart", {"action": "set_limit", "max_total": limit})
        self.allowed = allowed
        return outcome.data["cart"] if outcome.ok and outcome.data["status"] == "applied" else cart

    # ------------------------------------------------------------------------- conflicts

    def conflict_in(self, cart: dict[str, Any]) -> tuple[dict[str, Any], str, str, bool] | None:
        """The first thing in the cart that breaks an active rule: which line, what to say, why it blocks, over the limit?"""
        for line in cart["items"]:
            problems = self.rules.problems(line)
            if problems:
                return line, f"Your cart has {line['name']}, which {join_words(problems)}.", f"{line['name']} {join_words(problems)}", False
        limit = self.state.order.limit
        if limit and cart["total"] > limit:
            focus = self.state.focus or {}
            line = next((ln for ln in cart["items"] if ln["dish_id"] == focus.get("dish_id")), max(cart["items"], key=lambda ln: ln["line_total"]))
            return line, f"Your cart is {money(cart['total'])}, {self.over(cart['total'], limit, 'your limit of ')}.", f"the total is {self.over(cart['total'], limit, 'your ')} limit", True
        return None

    async def ask_about_conflict(self, cart: dict[str, Any]) -> bool:
        """Compare the whole cart with every active rule. If something breaks one, propose ONE fix and wait."""
        conflict = self.conflict_in(cart)
        if conflict:
            line, problem, because, over_limit = conflict
            await self.propose_fix(cart, line, problem, because, over_limit=over_limit)
        return conflict is not None

    async def propose_fix(self, cart: dict[str, Any], line: dict[str, Any], problem: str, blocked_because: str, *,
                          over_limit: bool = False) -> None:
        limit, rest = self.state.order.limit, cart["total"] - line["line_total"]
        in_cart = {ln["dish_id"] for ln in cart["items"]}
        menu = await self.read_menu(cart["restaurant_id"])
        options = [option(d, menu["restaurant"]) for d in menu["dishes"]] if menu else []
        safe = [o for o in options if o["dish_id"] not in in_cart and self.rules.allows(o)
                and (not limit or rest + o["price"] * line["quantity"] <= limit)]
        if not safe and len(cart["items"]) == 1:  # nothing else would be lost by going to another restaurant
            known = cuisine_of(base_name(line["name"]))
            must = ({"price_upto": limit // line["quantity"]} if limit else {}) | (
                {"minutes_upto": self.rules.max_eta} if self.rules.max_eta else {})
            safe = [o for o in await self.search_more({"cuisine": known} if known else {}, must) if self.rules.allows(o) and policy.meets(o, must)]
        before = policy.earlier_wishes(self.state.order, line_as_option(line, cart))
        safe.sort(key=lambda o: (over_limit and base_name(o["name"]) != base_name(line["name"]), policy.missed(o, before),
                                 abs(o["price"] - line["unit_price"]), -o["rating"]))
        remove = {"action": "remove", "dish_id": line["dish_id"]}
        fewer = min(line["quantity"] - 1, (limit - rest) // line["unit_price"]) if over_limit and limit else 0
        if safe:
            new, elsewhere = safe[0], safe[0]["restaurant_id"] != cart["restaurant_id"]
            place = f" from {new['restaurant_name']}" if elsewhere else ""
            swap = f"{line['name']} for {new['name']}{place} ({money(new['price'])})"
            if new["name"] == line["name"]:  # some menus list one name at two prices
                swap = f"the {money(line['unit_price'])} {line['name']} for the {money(new['price'])} one{place}"
            fix, done = f"Swap {swap}?", f"Swapped {swap}."
            args = {"action": "replace", "dish_id": line["dish_id"], "new_dish_id": new["dish_id"], "quantity": line["quantity"],
                    "replace_cart": elsewhere}
        elif fewer > 0:
            new = line_as_option(line, cart)
            fix, done = f"Make it {fewer} × {line['name']} instead?", f"Updated {line['name']} to {fewer}."
            args = {"action": "set_quantity", "dish_id": line["dish_id"], "quantity": fewer}
        else:
            new, args = None, remove
            fix, done = f"Nothing else at {cart['restaurant_name']} fits. Remove {line['name']}?", f"Removed {line['name']}."
        self.ask(f"{problem} {fix} (yes/no)", Pending(kind="resolve_conflict", data={
            "args": args, "done_text": done, "dish": new, "blocked_because": blocked_because}))

    # ------------------------------------------------------------------------- the one place that edits

    async def edit(self, args: dict[str, Any], done_text: str, dish: dict[str, Any] | None = None) -> None:
        """Change a cart line. `dish` is what there will be more of; like add(), this never adds food that breaks a rule."""
        now = next((ln["quantity"] for ln in (self.state.cart or {}).get("items", []) if ln["dish_id"] == args["dish_id"]), 0)
        if dish and self.rules.problems(dish) and (args["action"] == "replace" or args.get("quantity", 0) > now):
            cart = await self.cart_in_progress()
            if not (cart and await self.ask_about_conflict(cart)):
                self.say(f"{base_name(dish['name'])} {join_words(self.rules.problems(dish))}, so I left your cart as it is.")
                self.keep_waiting()
            return
        limit = self.state.order.limit
        if limit and args["action"] in ("set_quantity", "replace"):
            args = dict(args, max_total=limit)
        outcome = await self.call("edit_cart", args)
        if not outcome.ok:
            if outcome.error_code == "SPENDING_LIMIT_EXCEEDED":
                self.ask_limit_for_edit(args, done_text, dish, outcome.data["details"].get("proposed_total"))
            else:
                self.say(friendly_error(outcome, "I couldn't change the cart"))
                self.keep_waiting()
            return
        if outcome.data["status"] == "pending_approval":
            approval = outcome.data["approval"]
            self.ask_budget("edit_cart", args, approval["amount"], approval["approval_id"], "I can do that.", done_text,
                            self.state.order.previewed, dish, args.get("quantity"))
            return
        if dish and dish.get("restaurant_id"):
            self.focus_on(dish, "cart")
            self.note_shown([dish])
        elif args["action"] == "remove" and (self.state.focus or {}).get("dish_id") == args["dish_id"]:
            self.state.focus = None
        await self.after_change(outcome.data["cart"], False, done_text)

    def ask_limit_for_edit(self, args: dict[str, Any], done_text: str, dish: dict[str, Any] | None, total: int | None) -> None:
        self.ask(f"That would make your total {money(total)}, {self.over(total or 0, self.state.order.limit or 0, 'the ')} limit you set "
                 "for this order, so I left your cart as it is. What would you like to do: keep it, or set a new limit?",
                 Pending(kind="clarify", data={"slot": "limit", "args": args, "done_text": done_text, "dish": dish,
                                               "choices": ["Keep it", "Set a new limit"]}),
                 again="Your cart is unchanged. Would you like to keep it, or set a new limit?")

    def ask_for_other_limit(self, waiting: Pending) -> None:
        """A new limit is below the total that was waiting for a yes."""
        data = waiting.data
        if data.get("option"):
            self.ask_for_limit(data["option"], data.get("quantity") or 1, data.get("preview", True),
                               {"proposed_total": waiting.total, "limit": self.state.order.limit})
        elif data.get("args"):
            self.ask_limit_for_edit(data["args"], data["done_text"], data.get("dish"), waiting.total)
        else:
            self.ask('Your cart has changed since then. Say "checkout" to review the order again.')

    def mention_special_requests(self, intent: Intent) -> None:
        if intent.special_requests:
            wishes = join_words([f'"{wish}"' for wish in intent.special_requests])
            self.say(f"I can't pass on special requests such as {wishes}. Dishes come as listed on the menu.")

    def mention_unused_words(self, intent: Intent) -> None:
        """Never ignore part of a request silently."""
        if intent.unread and (intent.source == "rules" or intent.intent == "recommend"):
            words = join_words([f'"{w}"' for w in intent.unread[:3]])
            self.say(f"The menus say nothing about {words}, so I haven't used that." if intent.intent == "recommend"
                     else f"I didn't understand {words}, so I haven't used that part.")


# --------------------------------------------------------------------------- helpers


def _names_a_kind(intent: Intent) -> bool:
    """"Swap the dosa for something sweet": no dish is named, but only a dessert will do."""
    return bool(intent.cuisine) or intent.meal_type in ("dessert", "breakfast", "snack")


def _new_quantity(intent: Intent, current: int) -> int | None:
    if intent.too_many:
        return MAX_PER_DISH + 1
    if intent.quantity is not None:
        return intent.quantity
    if "double" in intent.qualities:
        return current * 2
    if intent.quantity_change is not None:
        return current + intent.quantity_change
    return None


def _extremes(options: list[dict[str, Any]], intent: Intent) -> dict[str, Any]:
    """Compare with the whole list: "cheaper" means cheaper than the cheapest one shown."""
    spice = max if intent.spice and policy.spice_range(intent.spice)[1] == 5 else min
    return dict(options[0], where="offered", shown=list({base_name(o["name"]) for o in options}), price=min(o["price"] for o in options),
                spice_level=spice(o["spice_level"] for o in options),
                eta_minutes=min((o["eta_minutes"] for o in options if o.get("eta_minutes")), default=None))


def _closeness(base: dict[str, Any], intent: Intent) -> Callable[[dict[str, Any]], tuple]:
    if intent.compare == "faster":
        return lambda o: (o.get("eta_minutes") or 999, -o["rating"])
    if intent.compare in ("cheaper", "different"):
        return lambda o: (-o["rating"], o["price"])
    return lambda o: (abs(o["price"] - base["price"]), -o["rating"])
