"""Workflow steps for buying: find a dish, add it, preview, and place after a clear yes.

Two promises are kept here:
- a named dish is never replaced by another one. If it is missing or breaks a rule, Genie says so and offers a choice;
- nothing is placed without a yes to the exact preview that was shown.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from itertools import product
from math import ceil
from typing import Any

from app.agent import policy
from app.agent.intent import A_DESSERT, Intent, ItemWish
from app.agent.policy import DIET_WORDS
from app.agent.replies import (
    allergens_text,
    contents,
    flatten,
    friendly_error,
    items_text,
    join_words,
    line_as_option,
    money,
    option,
    option_lines,
)
from app.agent.state import BEFORE_AN_ORDER, Pending
from app.agent.turn import WHAT_NEXT, Turn
from app.agent.vocabulary import (
    base_name,
    city_of,
    cuisine_of,
    dish_names,
    find_restaurant,
    names_match,
    short_name,
    size_of,
)
from app.commerce.rules import strictest, unverifiable_allergens
from app.config import get_settings

_BREAKFAST = "idli dosa upma vada"
_WISHES = {"query", "match_all_words", "cuisine", "min_rating", "min_spice", "sort_by"}  # nice to have. The other search inputs are limits
MAX_PER_DISH = 25


@dataclass
class Found:
    """What a menu or a search offered for one wish."""

    fits: list[dict[str, Any]] = field(default_factory=list)
    blocked: list[tuple[dict[str, Any], str]] = field(default_factory=list)  # right dish, but breaks a rule
    similar: list[dict[str, Any]] = field(default_factory=list)  # fits the rules, but is not exactly the named dish


@dataclass
class Together:
    """What one restaurant offers for several wishes at once."""

    menu: dict[str, Any]
    plan: list[tuple[dict[str, Any], int]] | None  # a different dish for each wish, within the limit
    lowest: int | None  # what such a set costs at least. None: not everything is there
    found: list[dict[str, Any] | None]  # the best match for each wish alone


def is_named_dish(name: str, intent: Intent) -> bool:
    """Is this the dish the user named, not just a similar one? Size counts, because sizes are sold separately."""
    if intent.size and size_of(name) != intent.size:
        return False
    if intent.exact_dish:
        return base_name(name).lower() == (intent.dish_query or "").lower()
    return names_match(name, intent.dish_query or "")


class OrderingSteps(Turn):
    # ------------------------------------------------------------------------- order_food, add_item

    async def order(self, intent: Intent) -> None:
        preview = intent.intent == "order_food"
        if intent.options or intent.every:
            await self.choose_several(intent)
            return
        if intent.option_index or (intent.pick and intent.target_reference):
            focus, listed = self.state.focus or {}, [o["dish_id"] for o in self.state.last_options]
            if self.asked_dish and intent.quantity == intent.option_index and not (self.previous and self.previous.kind == "choose_option"):  # "how much is an idli?" - "two please"
                await self.add(self.asked_dish, intent.quantity or 1, preview=True)
                return
            if intent.quantity == intent.option_index and self.proposed():  # "approve ₹686 for two?" - "then just one"
                await self.run_steps([{"intent": {"intent": "change_quantity", "quantity": intent.quantity, "target_reference": "it", "certain": True} | intent.limits}])
                return
            only_a_number = intent.quantity == intent.option_index and focus.get("where") == "cart"
            another_one = focus.get("picked") and focus["dish_id"] in listed and (intent.quantity or 0) <= len(listed) and listed[(intent.quantity or 1) - 1] != focus["dish_id"]
            if only_a_number and not another_one:  # "sorry, two": two of that dish
                await self.run_steps([{"intent": {"intent": "change_quantity", "quantity": intent.quantity, "target_reference": "it", "certain": True} | intent.limits}])
            elif self.state.last_options:
                await self.choose_again(intent)
            else:
                self.ask("Which dish would you like?")
            return
        focus = self.state.focus
        if intent.size and focus and not (intent.dish_query or intent.cuisine or intent.meal_type):  # "the large one"
            if focus.get("where") == "cart" and size_of(focus["name"]) == intent.size:
                await self.already_there(focus, intent.model_copy(update={"quantity": None}))
                return
            await self.run_steps([{"intent": {"intent": "swap_item", "size": intent.size, "target_reference": "it", "certain": True}}])
            return
        if intent.target_reference == "it" and not intent.dish_query:
            await self.order_it(intent, preview)
            return
        if self.listed_before(intent) and self.previous:  # "you choose" from the list on the screen
            await self.choose(None, "best", self.previous.data, intent.quantity)
            return
        if intent.too_many:
            self.ask_quantity(intent, intent.dish_query or "that dish", too_many=True)
            return
        if self.previous and self.previous.kind == "choose_option" and _only_a_place(intent):
            await self.same_wish_there(intent)
            return
        only_limits = intent.has_hard_constraints() and not (
            intent.has_food_signal() or intent.spice or intent.diet or intent.allergens or intent.min_rating)
        if only_limits and (self.previous or self.state.focus or self.state.order.request):
            await self.set_preferences(intent)  # "under 300" while something is being discussed
            return
        if not intent.has_food_signal() and not intent.has_hard_constraints() and not intent.avoid_dishes:
            if intent.intent == "add_item":  # "add something"
                self.ask("What would you like to add? Tell me a dish, a cuisine or a budget.")
            else:
                await self.not_understood(intent)
            return
        quantity = intent.quantity or 1
        cart = await self.cart_in_progress()
        if self.may_be_an_edit(intent, cart):
            return
        if intent.only and cart and self.lines_matching(cart, intent.dish_query):  # "only the dosa": the others go
            self.remember_limits(intent, None)  # "one dosa under 250 only"
            await self.remove_the_rest(cart, [intent.dish_query])
            return
        if cart and await self.ordered_before(intent, cart):
            return
        self.mention_unused_words(intent)
        self.remember_limits(intent, cart)
        self.state.order.ask_for(_request(intent, self.limits_each_dish(intent, cart)))
        if intent.one_of:
            await self.offer_each(intent, cart, preview)
        elif intent.other_items:
            await self.order_several(intent, cart, preview)
        elif intent.restaurant_name or intent.same_restaurant:
            await self.order_from_restaurant(intent, cart, quantity, preview)
        else:
            await self.order_from_anywhere(intent, cart, quantity, preview)

    def listed_before(self, intent: Intent) -> list[dict[str, Any]]:
        """The list on the screen, if the message leaves the choice to Genie and asks for nothing else."""
        waiting = self.previous
        plain = intent.recommendation_requested and not (intent.has_hard_constraints() or intent.other_restaurant or intent.compare)
        only_that = plain and not intent.model_copy(update={"recommendation_requested": False}).has_food_signal()
        return waiting.data["options"] if only_that and waiting and waiting.kind == "choose_option" and len(waiting.data["options"]) > 1 else []

    def may_be_an_edit(self, intent: Intent, cart: dict | None) -> bool:
        """Without a model, "kindly dispose of the dosa" looks like a request for a dosa. If one is in the cart, ask."""
        if intent.certain or not intent.unread or intent.source != "rules" or not cart or not intent.dish_query:
            return False
        line = next((ln for ln in cart["items"] if names_match(ln["name"], intent.dish_query or "")), None)
        if line is None:
            return False
        self.ask(f'I didn\'t understand "{" ".join(intent.unread[:3])}". Your cart has {line["quantity"]} × {line["name"]}. '
                 "Would you like one more, or to remove or swap it?")
        return True

    async def ordered_before(self, intent: Intent, cart: dict[str, Any]) -> bool:
        """The dish is in the cart already. "Three dosas" then means three in all, and "the dosa" is the one that is there.
        "One dosa" next to two of them can mean both things, so that is asked. Only "add", "more" and "another" add to it."""
        listed = self.previous and self.previous.kind == "choose_option" and any(names_match(o["name"], intent.dish_query or "") for o in self.previous.data["options"])
        if intent.intent != "order_food" or not intent.dish_query or listed or intent.one_of or intent.restaurant_name or intent.other_restaurant:
            return False
        found = [self.lines_matching(cart, name) for name in (intent.dish_query, *(item.dish for item in intent.other_items))]
        if len(found) == 1 and len(found[0]) > 1:  # two kinds of dosa are there
            if intent.quantity or not intent.definite:
                return False
            self.say(f"It's in your cart already: {items_text(found[0])}.")
            self.keep_waiting()
            return True
        if any(len(lines) > 1 for lines in found) or not found[0] and not intent.other_items:
            return False
        if intent.other_items:
            if not any(found):
                return False
            wishes = all_wishes(intent)
            steps = [Intent(intent="change_quantity", target_reference=lines[0]["name"].lower(), quantity=wish.quantity, certain=True) if lines
                     else Intent(intent="order_food", dish_query=wish.dish, quantity=wish.quantity, certain=True)
                     for wish, lines in zip(wishes, found, strict=True) if not lines or lines[0]["quantity"] != wish.quantity]
            self.remember_limits(intent, None)  # "two dosas and a vada under 500": all of it together
            if steps:
                await self.run_steps([{"intent": step.model_dump(exclude_none=True)} for step in steps])
            else:
                self.say(f"That's what your cart has already: {items_text(cart['items'])}.")
                self.keep_waiting()
            return True
        line = found[0][0]
        there, wanted = line["quantity"], intent.quantity
        described = intent.max_total or intent.max_eta_minutes or intent.spice or intent.qualities or intent.compare or intent.pick or intent.unread
        if intent.size and size_of(line["name"]) != intent.size or described and not (wanted or intent.definite):
            return False
        if wanted and wanted != there and (intent.exactly or wanted > there):
            step = {"intent": "change_quantity", "target_reference": line["name"].lower(), "quantity": wanted, "certain": True}
            await self.run_steps([{"intent": step | intent.limits}])
        elif wanted and wanted < there:
            self.focus_on(line_as_option(line, cart), "cart")
            self.ask(f"Your cart has {there} × {line['name']}. Do you want {wanted} in total, or {wanted} more?",
                     Pending(kind="clarify", data={"choices": [f"{wanted} in total", f"{wanted} more"]}))
        else:
            await self.already_there(line_as_option(line, cart), intent.model_copy(update={"quantity": None}))
        return True

    async def order_from_anywhere(self, intent: Intent, cart: dict | None, quantity: int, preview: bool) -> None:
        home = None if intent.other_restaurant else cart["restaurant_id"] if cart else self.home
        if home:  # a cart holds one restaurant, so look there first
            menu = await self.read_menu(home)
            good_enough = menu and (intent.min_rating or 0) <= menu["restaurant"]["rating"]
            here = self.match_menu(menu, intent, cart, quantity) if menu and good_enough else Found()
            if here.fits and not _is_a_guess(intent):
                await self.add(_best(here.fits, intent)[0], quantity, preview=preview)
                return
            if here.blocked and cart:
                await self.refuse_and_offer(intent, here, menu, quantity, preview)
                return
        found, data, args = await self.search(intent, cart, quantity)
        if found is None:
            return
        if found.fits:
            ranked = await self.rank(intent, found.fits)
            if _is_a_guess(intent):
                self.offer(ranked[:3], quantity, preview, "Would you like one of these?")
                return
            alternatives = ranked[1:4]
            await self.add(ranked[0], quantity, preview=preview, alternatives=alternatives, wish=intent)
        elif found.similar:
            size = f"{intent.size} " if intent.size else ""
            self.say(f"I couldn't find {size}{intent.dish_query} exactly as you asked.")
            self.offer(found.similar[:3], quantity, preview, "Would you like one of these?")
        else:
            await self.nothing_found(intent, cart, data, args, quantity, preview)

    async def same_wish_there(self, intent: Intent) -> None:
        """A list from several places, answered with only a place: "from Desi Cafe 55", "from the same restaurant"."""
        assert self.previous is not None
        if self.previous.data.get("replace"):
            await self.refine(intent.model_copy(update={"intent": "refine", "compare": "different"}))
            return
        wish = intent.model_copy(update=self.state.order.request)
        self.previous = None
        if wish.dish_query:
            await self.order(wish)
        else:
            await self.browse(wish.model_copy(update={"intent": "browse"}))

    async def choose_again(self, intent: Intent) -> None:
        """"no, the second one": a new pick from the same list replaces the first pick, unless the user says "also"."""
        options, focus = self.state.last_options, self.state.focus or {}
        first_pick = focus.get("dish_id") if focus.get("where") == "cart" and intent.intent != "add_item" else None
        data = {"options": options, "preview": True, "replace": first_pick if first_pick in [o["dish_id"] for o in options] else None}
        only_a_number = intent.quantity == intent.option_index
        self.remember_limits(intent, await self.cart_in_progress())
        await self.choose(intent.option_index, intent.pick, data, None if only_a_number else intent.quantity)

    async def choose_several(self, intent: Intent) -> None:
        """"1 and 2", "the first two", "both": several dishes of the list, if one restaurant has them all."""
        options, waiting = self.state.last_options, self.previous
        if not options:
            if not self.keep_waiting():
                self.ask("Which dish would you like?")
            return
        places = [n if n > 0 else len(options) + n + 1 for n in intent.options] or list(range(1, len(options) + 1))
        unclear = intent.target_reference == "both dishes" and len(options) != 2 or not all(1 <= n <= len(options) for n in places)
        chosen = [] if unclear else [options[n - 1] for n in dict.fromkeys(places)]
        kitchens = list(dict.fromkeys(o["restaurant_name"] for o in chosen))
        if unclear:
            self.say(f"I've listed {len(options)} dish{'es' if len(options) > 1 else ''}.")
        elif len(kitchens) > 1:
            self.say(f"Those are from {join_words(kitchens)}, and one order holds dishes from one restaurant only.")
        elif waiting and waiting.data.get("replace") and len(chosen) > 1:
            self.say("I can swap it for one dish only.")
        else:
            there = [line["dish_id"] for line in (await self.cart_in_progress() or {}).get("items", [])]
            new = [o for o in chosen if o["dish_id"] not in there]
            if new:
                await self.run_steps([{"add": o, "quantity": o.get("quantity") or 1, "preview": True} for o in new])
                return
            self.say("Those are in your cart already.")
        if not self.keep_waiting():
            self.ask(f"Which one would you like, 1 to {len(options)}?")

    async def order_it(self, intent: Intent, preview: bool) -> None:
        """"add it": the dish shown last, not something new."""
        focus, waiting = self.state.focus, self.previous
        quantity = intent.quantity or (self.asked_dish or {}).get("asked") or 1  # "how much are two idlis?" - "add them"
        buying = waiting is not None and waiting.kind in BEFORE_AN_ORDER
        self.remember_limits(intent, None if buying or not (self.state.cart or {}).get("items") else self.state.cart, (focus or {}).get("dish_id"))
        if self.proposed() and not intent.quantity:
            self.keep_waiting("I need a clear yes for that first.")
        elif waiting and waiting.kind == "choose_option" and len(waiting.data["options"]) > 1 and not self.asked_dish:
            waiting.data["quantity"] = intent.quantity or waiting.data.get("quantity")
            self.keep_waiting()
        elif focus and focus["where"] == "offered":
            await self.add(focus, quantity, preview=True)
        elif waiting and waiting.kind == "choose_option":
            await self.choose(1, None, waiting.data, intent.quantity)
        elif focus:
            await self.already_there(focus, intent)
        elif not self.keep_waiting():
            self.ask("Which dish do you mean?")

    async def already_there(self, focus: dict[str, Any], intent: Intent) -> None:
        """"I'll take it", but it is in the cart already. A second one is money, so that needs a number or "one more"."""
        cart = await self.cart_in_progress()
        line = next((ln for ln in (cart or {}).get("items", []) if ln["dish_id"] == focus["dish_id"]), None)
        if line is None:  # removed on the page in the meantime
            await self.add(focus, intent.quantity or 1, preview=True)
        elif intent.quantity:
            self.state.focus = dict(focus, where="cart")
            more = intent.intent == "add_item"  # "add two of them" is two more, "I'll take two of them" is two
            await self.change_quantity(intent.model_copy(update={"quantity_change": intent.quantity, "quantity": None} if more else {}))
        else:
            self.state.focus = dict(focus, where="cart")
            self.say(f"It's in your cart already: {line['quantity']} × {line['name']}.")
            buying = self.previous is not None and self.previous.kind in BEFORE_AN_ORDER
            if intent.max_eta_minutes or intent.max_total and (buying or line["unit_price"] > intent.max_total or len((cart or {})["items"]) == 1):
                await self.set_preferences(Intent(intent="set_preferences", certain=True, **intent.limits))  # "sure, but it has to be less than 250"
            elif not self.keep_waiting():
                self.say('Say "checkout" to review the order, or "one more" to add another.')

    # ------------------------------------------------------------------------- limits

    @staticmethod
    def limits_each_dish(intent: Intent, cart: dict | None, leaving: str | None = None) -> bool:
        """"under 300" caps this order. "under 300 each" caps a dish, and so does "a dessert under 150" once the cart has (other) food."""
        others = any(line["dish_id"] != leaving for line in (cart or {}).get("items", []))
        return intent.limit_scope == "item" or (intent.limit_scope is None and others)

    def remember_limits(self, intent: Intent, cart: dict | None, leaving: str | None = None) -> None:
        """Also while looking around: "show me dosas under 300" and then "order the masala dosa" must stay under 300.

        `cart` is None if the limit can only be about the whole order: "one more, under 500", "checkout under 300".
        """
        order, known = self.state.order, self.rules
        if intent.max_total and not self.limits_each_dish(intent, cart, leaving):
            order.limit = intent.max_total
        elif intent.max_total and intent.limit_scope is None:
            self.open_limit = intent
        if intent.max_eta_minutes:
            order.max_eta = intent.max_eta_minutes
        if cart is None and (order.limit, order.max_eta) != (known.limit, known.max_eta):
            self.note(policy.labels(None, [], [], order.limit if order.limit != known.limit else None, order.max_eta if order.max_eta != known.max_eta else None, self.state.below))

    def asks_which_limit(self, cart: dict | None, new: list[tuple[dict[str, Any], int]], leaving: str | None = None) -> bool:
        """"Add a vada under 500" with food in the cart. Genie asks what the limit is for, but only if that makes a difference."""
        intent, self.open_limit = self.open_limit, None
        others = sum(line["line_total"] for line in (cart or {}).get("items", []) if line["dish_id"] != leaving)
        limit, price = (intent.max_total or 0) if intent else 0, sum(dish["price"] * quantity for dish, quantity in new)
        if intent and cart and price > limit and len(new) == 1:  # chosen from a list: "the first one, under 300"
            dish, quantity = new[0]
            self.state.focus = dict(dish, where="offered")
            self.ask(f"{quantity} × {dish['name']} costs {money(price)}, {self.over(price, limit)}, so I haven't added it. Would you like something cheaper, or a new limit?",
                     Pending(kind="clarify", data={"slot": "limit", "option": dish, "quantity": quantity, "choices": ["Something cheaper", "A new limit"]}))
            return True
        if intent is None or cart is None or limit <= others:
            return False  # below what is there already: it can only mean the new dish
        total = others + price
        if total <= limit or any(dish["restaurant_id"] != cart["restaurant_id"] for dish, _ in new):  # another restaurant replaces this cart
            self.state.order.limit = limit
            return False
        names = join_words([f"{quantity} × {dish['name']}" for dish, quantity in new])
        self.ask(f"{names} would make your total {money(total)}. Is {self.limit_text(limit)} your limit for {'that dish' if len(new) == 1 else 'those dishes'} alone? (yes/no)",
                 Pending(kind="clarify", data={"on_yes": intent.model_copy(update={"limit_scope": "item"}).model_dump(exclude_none=True), "whole_order": limit}
                         | ({"option": new[0][0], "quantity": new[0][1]} if len(new) == 1 and leaving is None else {})))
        return True

    def price_cap(self, intent: Intent, cart: dict | None, quantity: int) -> int | None:
        """The most one portion may cost, from the wish itself and from what is left of the order limit."""
        caps = []
        if intent.max_total:
            caps.append(intent.max_total if intent.limit_scope == "item" else intent.max_total // quantity)
        if self.state.order.limit:
            caps.append((self.state.order.limit - (cart["total"] if cart else 0)) // quantity)
        return min(caps) if caps else None

    # ------------------------------------------------------------------------- finding dishes

    def search_args(self, intent: Intent, cap: int | None) -> dict[str, Any]:
        rules = self.rules
        everywhere = rules.avoid or intent.pick == "best"  # 20 is every restaurant of a city, so "the best rated dish" is exact
        args: dict[str, Any] = {"query": intent.dish_query, "cuisine": intent.cuisine, "limit": 20 if everywhere else 8}
        if intent.dish_query:
            args["match_all_words"] = True  # a named dish must really be that dish
            if intent.size:
                args["query"] = f"{intent.dish_query} {intent.size}"
        if intent.meal_type == "dessert":
            args["cuisine"] = args["cuisine"] or "Desserts"
        elif intent.meal_type == "breakfast" and not intent.dish_query:
            args["query"] = _BREAKFAST
        elif intent.meal_type == "snack" and not intent.dish_query and not intent.cuisine:
            args["cuisine"] = "Street Food"
        args["veg_only"] = any(d in ("veg", "jain") for d in rules.diets) or None
        args["jain_only"] = "jain" in rules.diets or None
        args["nonveg_only"] = intent.diet == "nonveg" or None
        args["sort_by"] = _SORT_BY.get(_extreme(intent) or "")
        args["exclude_allergens"] = list(rules.allergens) or None
        args["min_rating"] = intent.min_rating
        args["max_price"] = max(1, cap) if cap is not None else None
        args["max_eta_minutes"] = rules.max_eta or intent.max_eta_minutes
        if intent.spice:
            low, high = policy.spice_range(intent.spice)
            args["min_spice"], args["max_spice"] = low or None, high if high < 5 else None
        return {k: v for k, v in args.items() if v is not None}

    async def search(self, intent: Intent, cart: dict | None, quantity: int, *, everywhere: bool = False) -> tuple[Found | None, dict, dict]:
        args = self.search_args(intent, self.price_cap(intent, cart, quantity)) | ({"limit": 20} if everywhere else {})
        outcome = await self.call("search_restaurants", args)
        if not outcome.ok:
            self.say(friendly_error(outcome, "I couldn't search the menus"))
            return None, {}, args
        not_there = (self.state.order.restaurant or {}).get("id") if intent.other_restaurant else None
        options = [o for o in flatten(outcome.data) if self.rules.allows(o) and o["restaurant_id"] != not_there]
        if not intent.dish_query:
            return Found(fits=options), outcome.data, args
        exact = [o for o in options if is_named_dish(o["name"], intent)]
        return Found(fits=exact, similar=[] if exact else options), outcome.data, args

    def match_menu(self, menu: dict, intent: Intent, cart: dict | None, quantity: int, *, any_price: bool = False) -> Found:
        """Compare one restaurant's menu with the wish and every active rule."""
        found, cap = Found(), None if any_price else self.price_cap(intent, cart, quantity)
        for dish in menu["dishes"]:
            o = option(dish, menu["restaurant"])
            if intent.dish_query and not names_match(o["name"], intent.dish_query):
                continue
            if not intent.dish_query and not _wish_fits(o, intent):
                continue
            if intent.diet == "nonveg" and o["veg_type"] != "nonveg":
                continue
            why = self.why_not(o, intent, cap, quantity)
            named = not intent.dish_query or is_named_dish(o["name"], intent)
            if not why:
                (found.fits if named else found.similar).append(o)
            elif named:
                found.blocked.append((o, why))
        return found

    def why_not(self, o: dict[str, Any], intent: Intent, cap: int | None, quantity: int) -> str:
        problems = self.rules.problems(o)
        if problems:
            return join_words(problems)
        if cap is not None and o["price"] > cap:
            each = f" each, so {money(o['price'] * quantity)} for {quantity}" if quantity > 1 else ""
            return f"costs {money(o['price'])}{each}, above the {money(max(cap * quantity, 0))} you can still spend"
        eta = self.rules.max_eta or intent.max_eta_minutes
        if eta and (o.get("eta_minutes") or 0) > eta:
            return f"needs about {o['eta_minutes']} minutes, longer than the {eta} you asked for"
        if intent.spice and not policy.spice_fits(o, intent.spice):
            return f"has spice level {o['spice_level']} of 5"
        return ""

    async def rank(self, intent: Intent, options: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Order safe candidates by the wish. The model may help choose for words like "light", at most once."""
        ranked, qualities, extreme = list(options), set(intent.qualities), _extreme(intent)
        if extreme:  # "the cheapest" has one right answer, so there is nothing for a model to choose
            ranked.sort(key=_EXTREME_ORDER[extreme])
            if intent.best_place and ranked:
                ranked.sort(key=lambda o: -(o.get("place_rating") or 0))  # the sort is stable: the best dish of the best rated place
                rated = ranked[0].get("place_rating")
                best = list(dict.fromkeys(o["restaurant_name"] for o in ranked if o.get("place_rating") == rated))
                several = f"restaurants near you with {intent.dish_query} are {join_words(best)}, {'both' if len(best) == 2 else 'all'} rated"
                self.say(f"The best rated {several if len(best) > 1 else f'restaurant near you with {intent.dish_query} is {best[0]}, rated'} {rated}.")
            return ranked if intent.dish_query or intent.pick else _meals_first(ranked, intent)
        if qualities & {"light", "healthy"}:
            ranked.sort(key=_lightest)
        elif intent.recommendation_requested or intent.intent == "recommend" or qualities & {"nice", "special", "tasty", "good"}:
            ranked.sort(key=lambda c: (-c["rating"], c["eta_minutes"] or 0))
        if not intent.dish_query:
            ranked = _meals_first(ranked, intent)
        qualitative = bool(qualities - {"double"}) or (intent.meal_type and not intent.dish_query)
        if qualitative and self.agent.llm.enabled and len(ranked) > 1:
            choice = await self.model_choice(intent, ranked[:10])
            if choice is not None:
                ranked.remove(choice)
                ranked.insert(0, choice)
        return ranked

    async def model_choice(self, intent: Intent, options: list[dict[str, Any]]) -> dict[str, Any] | None:
        shown = ("dish_id", "name", "cuisine", "price", "spice_level", "prep_minutes", "rating")
        request = {"meal_type": intent.meal_type, "qualities": intent.qualities, "spice": intent.spice, "dish": intent.dish_query}
        ids = [o["dish_id"] for o in options]
        result = await self.agent.llm.complete_json(
            "Pick the single best dish for the request from the candidate list. Every candidate already satisfies the "
            'user\'s safety rules. Reply as JSON {"dish_id": "..."}. Use only ids from the list.',
            f"Request: {request}\nCandidates: {[{k: o[k] for k in shown} for o in options]}",
            purpose="reasoning", user_id=self.user.user_id, conversation_id=self.conversation_id,
            schema=("choice", {"type": "object", "properties": {"dish_id": {"type": "string", "enum": ids}},
                               "required": ["dish_id"], "additionalProperties": False}),
        )
        self.llm_usage.add(result.usage)
        chosen = (result.data or {}).get("dish_id")
        return next((o for o in options if o["dish_id"] == chosen), None)  # an id outside the list is ignored

    # ------------------------------------------------------------------------- a named restaurant

    async def restaurant_menu(self, intent: Intent, cart: dict | None = None) -> dict | None:
        """The menu the user pointed at ("from Chaat Hub 1", "from the same place"), or a question about it."""
        if intent.restaurant_name:
            place, close = find_restaurant(intent.restaurant_name, self.user.city)
            if place is None:
                missing = f'I couldn\'t find a restaurant called "{intent.restaurant_name}" in {self.user.city}.'
                elsewhere = city_of(intent.restaurant_name)
                if elsewhere:
                    wish = intent.model_copy(update={"intent": "browse", "restaurant_name": None, "is_question": False})
                    wish.topic = None if wish.has_food_signal() else "places"
                    self.ask(f"{intent.restaurant_name} is in {elsewhere}, and Twiggy delivers only within {self.user.city}. "
                             "Would you like something from a restaurant near you?",
                             Pending(kind="clarify", data={"on_yes": wish.model_dump(exclude_none=True)}))
                elif len(close) == 1:
                    self.ask(f"{missing} Did you mean {close[0].name}? (yes/no)", Pending(kind="clarify", data={
                        "on_yes": intent.model_dump(exclude_none=True) | {"restaurant_name": close[0].name}}))
                elif close:
                    names = [c.name for c in close]
                    called_so = all(short_name(name).lower() == intent.restaurant_name.lower() for name in names)
                    self.ask(f"{self.user.city} has {join_words(names)}. Which one do you mean?" if called_so
                             else f"{missing} Did you mean {join_words(names, 'or')}?", Pending(kind="clarify", data={
                        "slot": "restaurant", "choices": names, "intent": intent.model_dump(exclude_none=True)}))
                else:
                    self.ask(f"{missing} Could you check the name?")
                return None
            place_id = place.id
        else:
            known = (cart or {}).get("restaurant_id") or (self.state.order.restaurant or {}).get("id")
            if not known:
                request = self.state.order.request if _only_a_place(intent) else {}
                wish = intent.model_copy(update=request | ({"intent": "browse"} if request and not request.get("dish_query") else {}))
                names = list(dict.fromkeys(o["restaurant_name"] for o in self.state.last_options))
                self.ask(f"Which restaurant do you mean{': ' + join_words(names, 'or') if names else ''}?", Pending(kind="clarify", data={
                    "slot": "restaurant", "choices": names, "intent": wish.model_dump(exclude_none=True)}))
                return None
            place_id = known
        menu = await self.read_menu(place_id)
        if menu is None:
            self.say("I couldn't open that menu right now. Please try again.")
            return None
        self.state.order.restaurant = {"id": menu["restaurant"]["id"], "name": menu["restaurant"]["name"]}
        return menu

    async def order_from_restaurant(self, intent: Intent, cart: dict | None, quantity: int, preview: bool) -> None:
        menu = await self.restaurant_menu(intent, cart)
        if menu is None:
            return
        name = menu["restaurant"]["name"]
        if not menu["orderable"]:
            self.say(f"{name} is closed right now, so it can't take orders.")
            instead = f"Shall I order {intent.dish_query} from one of these instead?"
            if not intent.dish_query or not await self.offer_elsewhere(intent, quantity, preview, instead):
                self.offer_open_places()
            return
        same_cart = cart if cart and cart["restaurant_id"] == menu["restaurant"]["id"] else None
        found = self.match_menu(menu, intent, same_cart, quantity)
        wish_given = intent.dish_query or intent.cuisine or intent.meal_type or intent.spice or intent.qualities or intent.pick
        if found.fits:
            ranked = _best(found.fits, intent)
            if not wish_given and not intent.recommendation_requested:
                self.offer(ranked[:3], quantity, preview, f"What would you like from {name}? These are rated best there.")
                return
            if not intent.dish_query:
                word = _extreme(intent) or "best"
                self.say(f"Here's the {'top-rated' if word == 'best' else word} dish at {name} that suits you.")
            await self.add(ranked[0], quantity, preview=preview, alternatives=ranked[1:3] if not intent.dish_query else ())
        elif found.blocked:
            await self.refuse_and_offer(intent, found, menu, quantity, preview)
        elif found.similar:
            self.say(f"{name} doesn't have {intent.size + ' ' if intent.size else ''}{intent.dish_query} exactly as you asked.")
            self.offer(found.similar[:3], quantity, preview, "Would you like one of these?")
        elif intent.dish_query:
            self.say(f"{name} doesn't have {intent.dish_query} on its menu.")
            if not await self.offer_elsewhere(intent, quantity, preview, "Would you like it from one of these instead?"):
                self.offer_from_menu(menu, quantity, preview, intent)
        else:
            self.say(f"Nothing at {name} fits everything you asked for.")
            self.offer_from_menu(menu, quantity, preview, intent)

    async def refuse_and_offer(self, intent: Intent, found: Found, menu: dict | None, quantity: int, preview: bool,
                               replace: str | None = None) -> None:
        """The right dish, but it breaks a rule: say exactly why, then let the user choose."""
        dish, why = min(found.blocked, key=lambda pair: (bool(self.rules.problems(pair[0])), pair[0]["price"]))
        limit, total = self.state.order.limit, (self.state.cart or {}).get("total", 0) + dish["price"] * quantity
        if replace is None and limit and total > limit and self.rules.allows(dish):
            self.ask_for_limit(dish, quantity, preview, {"proposed_total": total, "limit": limit})
            return
        self.say(f"{base_name(dish['name'])} at {dish['restaurant_name']} {why}, so I haven't added it.")
        if found.similar:
            self.offer(found.similar[:3], quantity, preview, "Would you like one of these instead?", replace)
        elif menu:
            self.offer_from_menu(menu, quantity, preview, intent, unlike=dish["name"], replace=replace)

    def offer_from_menu(self, menu: dict, quantity: int, preview: bool, wish: Intent, unlike: str | None = None,
                        replace: str | None = None) -> bool:
        """Other dishes there, within the same limits as the wish."""
        cart = self.state.cart if (self.state.cart or {}).get("restaurant_id") == menu["restaurant"]["id"] else None
        known = {base_name(line["name"]) for line in (cart or {}).get("items", [])} | ({base_name(unlike)} if unlike else set())
        anything = Intent(intent="order_food", max_total=wish.max_total, limit_scope=wish.limit_scope, max_eta_minutes=wish.max_eta_minutes,
                          spice=wish.spice if wish.spice and policy.spice_range(wish.spice)[1] <= 2 else None)
        safe = [o for o in self.match_menu(menu, anything, cart, quantity).fits if base_name(o["name"]) not in known]
        if not safe:
            self.say(f"Nothing else at {menu['restaurant']['name']} fits your diet, allergies and limits.")
            return False
        self.offer(_different_dishes(_best(safe))[:3], quantity, preview,
                   f"These at {menu['restaurant']['name']} do fit. Would you like one of them?", replace)
        return True

    def offer_open_places(self) -> None:
        if not self.keep_waiting() and not self.more_to_come:
            self.ask("Shall I show you the restaurants that are open?",
                     Pending(kind="clarify", data={"on_yes": {"intent": "browse", "topic": "places"}}))

    async def offer_elsewhere(self, intent: Intent, quantity: int, preview: bool, question: str,
                              replace: str | None = None) -> bool:
        anywhere = intent.model_copy(update={"restaurant_name": None, "same_restaurant": False})
        found, _, _ = await self.search(anywhere, None, quantity)
        options = (found.fits or found.similar) if found else []
        if not options:
            return False
        self.offer(options[:3], quantity, preview, question, replace)
        return True

    # ------------------------------------------------------------------------- several dishes in one message

    async def order_several(self, intent: Intent, cart: dict | None, preview: bool) -> None:
        """"2 masala dosas and a medu vada": a different dish for each wish, from one restaurant, and within the limit together.

        All of it is checked before the first dish is added. If it can't be done, the cart stays as it is and the user decides.
        """
        wishes = [_one_of_several(intent, wish) for wish in all_wishes(intent)]
        here = None
        if intent.restaurant_name or intent.same_restaurant or cart and not intent.other_restaurant:
            menu = await self.restaurant_menu(intent, cart)
            if menu is None:
                return
            if menu["orderable"]:
                here = self.choose_together(menu, wishes, cart)
            elif intent.restaurant_name:
                self.say(f"{menu['restaurant']['name']} is closed right now, so it can't take orders.")
                self.offer_open_places()
                return
        nearby, alone = [], []
        if here is None or not (any(here.found) or intent.restaurant_name):
            here = None
            nearby, alone = await self.search_together(wishes)
        plans = [place for place in (here, *nearby) if place and place.plan]
        if plans:
            plan = max(plans, key=lambda place: sum(o["rating"] for o, _ in place.plan)).plan
            plan.sort(key=lambda pair: pair[0]["price"] * pair[1])  # so a budget question comes as late as possible
            if not self.asks_which_limit(cart, plan):
                await self.run_steps([{"add": o, "quantity": q, "preview": preview} for o, q in plan])
            return
        possible = [place for place in (here, *nearby) if place and place.lowest]
        if possible:
            self.say_too_much_together(intent, wishes, min(possible, key=lambda place: place.lowest or 0), cart)
        else:
            self.explain_split(intent, wishes, here, alone, cart, preview)

    def choose_together(self, menu: dict[str, Any], wishes: list[Intent], cart: dict | None) -> Together:
        """The best rated set of different dishes that fits the limit. Without one, what the cheapest set would cost."""
        there = cart["total"] if cart and cart["restaurant_id"] == menu["restaurant"]["id"] else 0
        room = self.state.order.limit - there if self.state.order.limit else None
        matches = []
        for wish in wishes:
            fits = _best(self.match_menu(menu, wish, None, wish.quantity or 1, any_price=True).fits, wish)
            matches.append([o for o in fits if wish.limit_scope != "item" or o["price"] <= (wish.max_total or o["price"])][:8])
        costs = {}
        for places in product(*(range(len(fits)) for fits in matches)):
            dishes = [fits[n] for fits, n in zip(matches, places, strict=True)]
            if len({dish["dish_id"] for dish in dishes}) == len(dishes):
                costs[places] = sum(dish["price"] * (wish.quantity or 1) for dish, wish in zip(dishes, wishes, strict=True))
        fitting = [places for places, cost in costs.items() if room is None or cost <= room]
        plan = None
        if fitting:
            best = min(fitting, key=lambda places: (sum(places), costs[places]))
            plan = [(fits[n], wish.quantity or 1) for fits, n, wish in zip(matches, best, wishes, strict=True)]
        found = [next((o for o in fits if room is None or o["price"] * (wish.quantity or 1) <= room), None) for fits, wish in zip(matches, wishes, strict=True)]
        return Together(menu, plan, min(costs.values(), default=None), found)

    async def search_together(self, wishes: list[Intent]) -> tuple[list[Together], list[dict | None]]:
        """Restaurants that have something for every wish, and the best match for each wish alone."""
        alone = []
        for wish in wishes:
            found, _, _ = await self.search(wish, None, wish.quantity or 1, everywhere=True)
            alone.append(found.fits if found else [])
        shared = set.intersection(*({o["restaurant_id"] for o in options} for options in alone))
        cost = {place: sum(min(o["price"] for o in options if o["restaurant_id"] == place) for options in alone) for place in shared}
        rating = {place: sum(max(o["rating"] for o in options if o["restaurant_id"] == place) for options in alone) for place in shared}
        order = sorted(shared, key=lambda place: (cost[place] if self.state.order.limit else 0, -rating[place], place))
        menus = [menu for place in order[:4] if (menu := await self.read_menu(place))]
        return [self.choose_together(menu, wishes, None) for menu in menus], [_best(options, wish)[0] if options else None for options, wish in zip(alone, wishes, strict=True)]

    def say_too_much_together(self, intent: Intent, wishes: list[Intent], place: Together, cart: dict | None) -> None:
        """"Only if the total is at most 367": the cheapest set costs 368. So nothing is added, not even one of them."""
        name, limit, lowest = place.menu["restaurant"]["name"], self.state.order.limit or 0, place.lowest or 0
        there = cart["total"] if cart and cart["restaurant_id"] == place.menu["restaurant"]["id"] else 0
        with_cart = f", which makes {money(lowest + there)} with your cart" if there else ""
        dishes = join_words([_in_words(wish) for wish in wishes])
        self.ask(f"{dishes[0].upper()}{dishes[1:]} from {name} cost at least {money(lowest)} together{with_cart}. That is {self.over(lowest + there, limit, 'the ')} "
                 "limit you set for this order, so I haven't added anything. Would you like a different limit?",
                 Pending(kind="clarify", data={"slot": "limit", "intent": intent.model_dump(exclude_none=True), "choices": ["A different limit", "Leave the cart as it is"]}),
                 again="Would you like a different limit? You can also just tell me the new amount.")

    def explain_split(self, intent: Intent, wishes: list[Intent], here: Together | None, alone: list[dict | None], cart: dict | None, preview: bool) -> None:
        """Not everything can be had together. Say what is missing, and ask before a part of it is ordered."""
        found = here.found if here else alone
        missing = [wish for wish, dish in zip(wishes, found, strict=True) if dish is None]
        names = [wish.dish_query or f"a {A_DESSERT}" for wish in missing]
        if here:
            place, reasons = here.menu["restaurant"]["name"], []
            for wish in missing:
                blocked = self.match_menu(here.menu, wish, cart, wish.quantity or 1).blocked
                if blocked:
                    dish, why = blocked[0]
                    reasons.append(f"{base_name(dish['name'])} at {place} {why}.")
                    names.remove(wish.dish_query or f"a {A_DESSERT}")
            where = f"{place}, where your cart is from," if cart and not intent.restaurant_name else place
            self.say(" ".join([f"{where} doesn't have {join_words(names, 'or')}."] * bool(names) + reasons))
        elif missing:
            self.say(f"No open restaurant near you has {join_words(names, 'or')} that fits what you asked for.")
        else:
            self.say(f"No single restaurant near you has {join_words([_in_words(wish) for wish in wishes])}, and a cart can hold only one restaurant.")
        options = [dict(dish, quantity=wish.quantity or 1) for dish, wish in zip(found, wishes, strict=True) if dish]
        if options:
            self.offer(options, None, preview, f"I haven't added anything yet. {'Which one should I order?' if len(options) > 1 else 'Shall I order just this one?'}")
        elif not self.keep_waiting():
            self.ask("I haven't added anything. What would you like instead?")

    async def offer_each(self, intent: Intent, cart: dict | None, preview: bool) -> None:
        """"A dosa or an idli", "which is cheaper, a dosa or an idli?": the best match for each. The user chooses."""
        named = bool(intent.restaurant_name or intent.same_restaurant)  # "which arrives sooner from Chaat Hub 1, ...": only there
        menu = await self.restaurant_menu(intent, cart) if named else await self.read_menu(cart["restaurant_id"]) if cart else None
        if named and menu is None:
            return
        options, missing, refused = [], [], []
        for item in all_wishes(intent):
            wish = _one_of_several(intent, item)
            match = self.match_menu(menu, wish, cart, item.quantity) if menu else Found()
            fits = match.fits
            if not fits and not named:
                found, _, _ = await self.search(wish, cart, item.quantity)
                fits = found.fits if found else []
            if fits:
                options.append(dict(_best(fits, wish)[0], quantity=item.quantity))
            elif named and match.blocked:
                refused.append(f"{base_name(match.blocked[0][0]['name'])} at {match.blocked[0][0]['restaurant_name']} {match.blocked[0][1]}, so I left it out.")
            else:
                missing.append(wish.dish_query or f"a {A_DESSERT}")
        if missing:
            self.say(f"{menu['restaurant']['name'] if named and menu else 'No open restaurant near you'} has {'no ' if named else ''}{join_words(missing, 'or')} that fits what you asked for.")
        if refused:  # "which of these fits my allergies?": say why one does not, and what the other one contains
            self.say(" ".join(refused + [f"{base_name(o['name'])} fits you: it {contents(o)}." for o in options]))
        if not options:
            if not self.keep_waiting():
                self.ask("What would you like instead?")
            return
        lead = "Which one would you like?" if len(options) > 1 else "Would you like this one?"
        if intent.pick and len(options) > 1:
            options.sort(key=_EXTREME_ORDER[intent.pick])
            lead = f"{name_the_most(options, intent.pick)} {lead}"
        self.offer(options, None, preview, lead)

    # ------------------------------------------------------------------------- changing the cart

    async def add(self, dish: dict[str, Any], quantity: int, *, preview: bool, replace_cart: bool = False,
                  alternatives: Any = (), wish: Intent | None = None) -> None:
        """Add one dish. `alternatives` are other matches for the same wish, used if the first just closed."""
        allowed = [d for d in (dish, *alternatives) if self.rules.allows(d)]
        if not allowed:  # the only door into the cart, so every rule is checked here once more
            self.say(f"{base_name(dish['name'])} {join_words(self.rules.problems(dish))}, so I haven't added it.")
            return
        if self.open_limit and not replace_cart and self.asks_which_limit(await self.cart_in_progress(), [(allowed[0], quantity)]):
            return
        for candidate in allowed:
            args = {"dish_id": candidate["dish_id"], "quantity": quantity, "max_total": self.state.order.limit,
                    "replace_cart": replace_cart}
            outcome = await self.call("add_to_cart", args)
            if outcome.ok:
                break
            if outcome.error_code == "CART_HAS_OTHER_RESTAURANT":
                await self.ask_to_replace_cart(candidate, quantity, preview, wish)
                return
            if outcome.error_code == "SPENDING_LIMIT_EXCEEDED":
                self.ask_for_limit(candidate, quantity, preview, outcome.data["details"])
                return
            if outcome.error_code in ("RESTAURANT_CLOSED", "DIET_VIOLATION", "ALLERGEN_VIOLATION"):
                continue
            self.say(friendly_error(outcome, "I couldn't add that"))
            return
        else:
            self.say(f"I couldn't add {dish['name']}: {outcome.error_message}")
            return
        self.note_shown([candidate])
        text = f"{quantity} × {candidate['name']} from {candidate['restaurant_name']} ({money(candidate['price'])} each)"
        if outcome.data["status"] == "pending_approval":
            self.ask_budget("add_to_cart", args, outcome.data["approval"]["amount"], outcome.data["approval"]["approval_id"],
                            f"I found {text}.", f"Added {text}.", preview, candidate, quantity)
            return
        first_look = self.state.focus is None and not self.state.order.previewed
        self.focus_on(candidate, "cart")
        cart = outcome.data["cart"]
        others = [line for line in cart["items"] if line["dish_id"] != candidate["dish_id"]]
        note = f" Your cart already had {items_text(others)}." if first_look and others and not self.more_to_come else ""
        await self.after_change(cart, preview, f"Added {text}.{note}")

    async def ask_to_replace_cart(self, dish: dict, quantity: int, preview: bool, wish: Intent | None) -> None:
        cart = await self.read_cart()
        if not cart or not cart.get("items"):
            self.say("Your cart changed while I was working. Please tell me again what you'd like.")
            return
        if wish is not None:  # this chat did not know about the cart: first try the restaurant it already has
            menu = await self.read_menu(cart["restaurant_id"])
            fits = _best(self.match_menu(menu, wish, cart, quantity).fits, wish) if menu else []
            if fits:
                await self.add(fits[0], quantity, preview=preview)
                return
        self.state.focus = dict(dish, where="offered")
        question = (f"Your cart has {items_text(cart['items'])} from {cart['restaurant_name']}, and a cart can hold only one "
                    f"restaurant. Replace it with {quantity} × {dish['name']} from {dish['restaurant_name']} "
                    f"({money(dish['price'] * quantity)})? (yes/no)")
        self.ask(question, Pending(kind="replace_cart", data={"option": dish, "quantity": quantity, "preview": preview}))

    def ask_budget(self, tool: str, args: dict, amount: int, approval_id: str, intro: str, done_text: str,
                   preview: bool, dish: dict | None, quantity: int | None) -> None:
        budget = money(self.user.default_budget)
        self.cards.append({"type": "approval", "kind": "budget", "amount": amount, "budget": self.user.default_budget})
        if dish and tool == "add_to_cart":
            self.state.focus = dict(dish, where="offered")
        self.ask(
            f"{intro} That would bring your total to {money(amount)}, above your usual budget of {budget}. "
            f"Approve {money(amount)} for this order only? (yes/no)",
            Pending(kind="budget_approval", data={
                "approval_id": approval_id, "amount": amount, "tool": tool, "args": args, "preview": preview,
                "done_text": done_text, "option": dish if tool == "add_to_cart" else None, "dish": dish, "quantity": quantity}),
            again=f"Do you approve {money(amount)} for this order? (yes/no)",
        )

    def ask_for_limit(self, dish: dict, quantity: int, preview: bool, details: dict[str, Any]) -> None:
        self.state.focus = dict(dish, where="offered")
        self.ask(
            f"{quantity} × {dish['name']} would make your total {money(details.get('proposed_total'))}, "
            f"{self.over(details.get('proposed_total') or 0, details.get('limit') or 0, 'the ')} limit you set for this order, so I haven't added it. "
            "Would you like something cheaper, or a new limit?",
            Pending(kind="clarify", data={"slot": "limit", "option": dish, "quantity": quantity, "preview": preview,
                                          "choices": ["Something cheaper", "A new limit"]}),
            again="Would you like something cheaper, or a new limit? You can also just tell me the new amount.",
        )

    def ask_quantity(self, intent: Intent, what: str, *, too_many: bool = False) -> None:
        most_allowed = f"One order can hold up to {MAX_PER_DISH} portions of a dish. " if too_many else ""
        self.ask(f"{most_allowed}How many portions of {what} would you like?",
                 Pending(kind="clarify", data={"slot": "quantity", "intent": intent.model_dump(exclude_none=True)}))

    async def after_change(self, cart: dict[str, Any], preview: bool, done_text: str | None) -> None:
        """Every successful cart change ends here: check conflicts, then show a new preview or the cart."""
        if done_text:
            self.say(done_text)
        wants_preview = bool((preview or self.preview_due or self.state.order.previewed) and cart.get("items"))
        if self.more_to_come:
            self.preview_due = bool(cart.get("items")) and (self.preview_due or wants_preview)
            return
        if wants_preview:
            await self.preview_and_ask(cart)
            return
        self.cards.append({"type": "cart", "cart": cart})
        if not cart.get("items"):
            self.preview_due = False  # an earlier step of this message may have asked for one
            self.ask(f"Your cart is empty now. {WHAT_NEXT}")
        elif not await self.ask_about_conflict(cart):
            wanted = self.state.order.max_eta
            if wanted and cart["eta_minutes"] > wanted:
                self.say(f"Your cart needs about {cart['eta_minutes']} minutes, longer than the {wanted} you asked for. Say \"something faster\" and I'll look.")
            self.say(f"Your cart total is {money(cart['total'])}. Say \"checkout\" when you're ready to review the order.")

    # ------------------------------------------------------------------------- preview and place

    async def checkout(self, intent: Intent) -> None:
        focus, proposal = self.state.focus, self.proposed()
        if proposal and (intent.target_reference == "it" or not (self.state.cart or {}).get("items")):
            self.keep_waiting("I need a clear yes for that first.")
            return
        if proposal:
            self.say(f"I've left out the {proposal['quantity']} × {proposal['option']['name']}, because it still needs your yes.")
        self.remember_limits(intent, None)
        if intent.target_reference == "it" and focus and focus["where"] == "offered":  # "order it" after "how much is X?"
            if intent.restaurant_name:
                await self.order(intent.model_copy(update={"intent": "order_food", "target_reference": None,
                                                           "dish_query": base_name(focus["name"]).lower(), "exact_dish": True}))
            else:
                await self.add(focus, 1, preview=True)
            return
        cart = await self.read_cart()
        if not cart or not cart.get("items"):
            self.ask(f"Your cart is empty. {WHAT_NEXT}")
            return
        await self.preview_and_ask(cart)

    async def preview_and_ask(self, cart: dict[str, Any] | None = None, prefix: str | None = None) -> None:
        self.preview_due = False
        if cart is None:
            cart = await self.read_cart()
        if cart is not None and not cart.get("items"):  # emptied on the cart page or in another chat
            self.ask(f"Your cart is empty, so there is nothing to order yet. {WHAT_NEXT}")
            return
        if cart and (await self.ask_about_conflict(cart) or self.ask_about_time(cart)):
            return
        outcome = await self.call("preview_order")
        if not outcome.ok:
            self.say(friendly_error(outcome, "I couldn't prepare the order preview"))
            return
        p = outcome.data
        self.state.order.previewed = True
        if len(p["items"]) == 1:
            self.focus_on(line_as_option(p["items"][0], p), "cart")
        self.cards.append({"type": "preview", "preview": {k: v for k, v in p.items() if k not in ("confirmation_id", "instructions")}})
        if prefix:
            self.say(prefix)
        facts = (f"{items_text(p['items'])} from {p['restaurant_name']}, total {money(p['total'])}, arriving in about "
                 f"{p['eta_minutes']} minutes at {p['delivery_address']}")
        self.say(f"Here's your order: {facts}.")
        self.state.chat.warned = []  # before an order it is always said
        self.warn_unlisted("this order")
        if p["high_value"]:
            self.say(f"It's above {money(get_settings().high_value_threshold)}, so I'll ask you to confirm twice.")
        self.ask(
            "Shall I place it? (yes/no)",
            Pending(kind="purchase_confirmation", data={
                "confirmation_id": p["confirmation_id"], "total": p["total"], "high_value": p["high_value"], "facts": facts,
                "eta": p["eta_minutes"], "address": p["delivery_address"],
                "items": [line_as_option(line, p) for line in p["items"]]}),
            again=f"Your order is still waiting: {items_text(p['items'])}, {money(p['total'])}. Shall I place it? (yes/no)",
        )

    def ask_about_time(self, cart: dict[str, Any]) -> bool:
        """The order would come later than the user wants. Whether that is fine is a question of its own, before "Shall I place it?"."""
        wanted, needs = self.state.order.max_eta, cart["eta_minutes"]
        if not wanted or needs <= wanted:
            return False
        self.cards.append({"type": "cart", "cart": cart})
        self.ask(f"Your order of {items_text(cart['items'])} needs about {needs} minutes. That is longer than the {wanted} minutes you asked for. Is {needs} minutes fine? (yes/no)",
                 Pending(kind="clarify", data={"slot": "minutes", "needs_minutes": needs, "intent": {"intent": "checkout"},
                                               "on_yes": {"intent": "checkout", "max_eta_minutes": max(5, min(needs, 240))}}))
        return True

    async def place(self, confirmation_id: str, approval_id: str | None) -> None:
        """Runs only after a clear yes to a purchase or high-value question."""
        outcome = await self.call("place_order", {"confirmation_id": confirmation_id, "high_value_approval_id": approval_id})
        if outcome.error_code == "MCP_CALL_FAILED":  # the order may exist already. The same confirmation never makes a second one
            outcome = await self.call("place_order", {"confirmation_id": confirmation_id, "high_value_approval_id": approval_id})
        if outcome.error_code == "MCP_CALL_FAILED":
            self.keep_waiting("I couldn't reach the kitchen, so I can't see whether your order went through. Say yes to try again. It can't be placed twice.")
            return
        if not outcome.ok:
            if outcome.error_code in ("CONFIRMATION_EXPIRED", "CONFIRMATION_INVALIDATED"):
                await self.preview_and_ask(prefix="That preview is no longer valid, so here is a fresh one.")
            else:
                self.say(friendly_error(outcome, "I couldn't place the order"))
            return
        data, asked = outcome.data, self.previous.data if self.previous else {}
        if data["status"] == "needs_high_value_confirmation":
            approval = data["approval"]
            self.cards.append({"type": "approval", "kind": "high_value", "amount": approval["amount"]})
            self.ask(
                f"This order totals {money(approval['amount'])}, which is above {money(get_settings().high_value_threshold)}. "
                "Please confirm once more: shall I place it? (yes/no)",
                Pending(kind="high_value_confirmation", data={
                    "confirmation_id": confirmation_id, "approval_id": approval["approval_id"], "total": approval["amount"],
                    "facts": asked.get("facts"), "eta": asked.get("eta"), "items": asked.get("items")}),
                again=f"Please confirm once more: shall I place this {money(approval['amount'])} order? (yes/no)",
            )
            return
        self.show_receipt(data["order"], "That order was already placed, so here it is again (no duplicate)."
                          if data["status"] == "already_placed" else "Order placed!")

    def show_receipt(self, order: dict[str, Any], prefix: str) -> None:
        self.state.forget_order()  # limits, "no peanuts" for this order and the budget approval end here
        self.state.remember_placed(order)
        self.cards.append({"type": "order", "order": order})
        self.say(f"{prefix} {order['restaurant_name']} has your order of {items_text(order['items'])}. Total {money(order['total'])}. "
                 f"Estimated delivery in about {order['eta_minutes']} minutes. You can ask me to track it, or cancel it before "
                 "the kitchen starts preparing.")

    # ------------------------------------------------------------------------- nothing found, and choosing

    def warn_unlisted(self, what: str) -> None:
        """No menu lists fish or sesame, so only a name can show them. Said with the first list, and with every order."""
        unlisted = [word for word in dict.fromkeys(unverifiable_allergens(list(self.rules.allergens)) + self.state.chat.unchecked)
                    if word not in self.state.chat.warned]
        if unlisted:
            self.state.chat.warned += unlisted
            self.say(f"The menus don't list {join_words(unlisted, 'or')}, so I couldn't check this order for it." if what == "this order" else
                     f"The menus don't list {join_words(unlisted, 'or')}, so I could check only the names of {what}.")

    async def nothing_found(self, intent: Intent, cart: dict | None, data: dict, args: dict, quantity: int, preview: bool) -> None:
        """Say which rule removed the matches, then offer up to three dishes that keep every rule."""
        excluded, rules = data.get("excluded", {}), self.rules
        what = " ".join(filter(None, (intent.cuisine, intent.dish_query))) if intent.dish_query else food_words(intent.cuisine) or "that"
        one = intent.dish_query or _one_dish(intent.cuisine) or "match"
        named = bool(intent.dish_query or intent.cuisine)
        cheapest = None
        if excluded.get("price") and args.get("max_price"):
            cheapest = await self.cheapest(args)
            if cheapest and cart and self.state.order.limit:
                self.say(f"Your cart is {money(cart['total'])} and your limit for this order is {self.limit_text(self.state.order.limit)}, so "
                         f"{self.left_text(self.state.order.limit, cart['total'])} is left. The cheapest match is {cheapest['name']} at {money(cheapest['price'])}.")
                self.ask("Would you like a different limit, or shall I leave the cart as it is?",
                         Pending(kind="clarify", data={"slot": "limit", "option": cheapest, "quantity": quantity, "preview": preview,
                                                       "choices": ["A different limit", "Leave the cart as it is"]}))
                return
            if cheapest:
                each = " each" if quantity > 1 else ""
                self.say(f"The cheapest {one} near you is {cheapest['name']} at {money(cheapest['price'])}{each}, "
                         f"{self.over(cheapest['price'], args['max_price'])}{each}.")
            else:
                self.say(f"No {one} fits all your limits." if named else "Nothing here fits all of that.")
        elif self.reason_given:
            pass  # the user has just been told why
        elif excluded.get("rating") and args.get("min_rating"):
            self.say(f"No open restaurant rated {args['min_rating']:g} or more has {what if named else 'a dish'} that fits you.")
        elif excluded.get("allergens") and named:
            reason = f"{allergens_text(excluded.get('allergen_names') or rules.allergens, 'and' if intent.exact_dish else 'or')}, so I won't add "
            if intent.dish_query:
                self.say(f"Every {what} near you contains {reason}it.")
            else:
                several = what.endswith("s")  # "all the desserts contain", "all the Chinese food contains"
                self.say(f"All the {what} near you contain{'' if several else 's'} {reason}{'them' if several else 'it'}.")
        elif excluded.get("diet") and named:
            strict = strictest(*rules.diets) or ""
            diet, egg = DIET_WORDS.get(strict, strict), excluded.get("diet_reasons") == ["contains egg"]
            self.say(f"The {what} options near you contain egg, so they don't fit your {diet} diet and I won't add them." if egg else
                     f"The {what} options near you don't fit your {diet} diet, so I won't add them.")
        elif excluded.get("eta") or excluded.get("spice"):
            wanted = [f"arrives within {args['max_eta_minutes']} minutes"] if excluded.get("eta") and args.get("max_eta_minutes") else []
            if excluded.get("spice"):
                wanted.append("is spicy enough" if args.get("min_spice") else "is as mild as you want it")
            self.say(f"No {one} near you {join_words(wanted)}." if named and wanted else "Nothing here fits all of that.")
        elif named:
            self.say(f"No open restaurant in {self.user.city} serves {what} right now.")
            if not intent.certain and self.keep_waiting():
                return  # no menu knows this name, so it is no reason to drop the order that waits for a yes
        else:
            self.say("I couldn't find anything that fits all of that.")
        if cart:  # another restaurant would mean losing this cart, so offer what goes with it
            menu = await self.read_menu(cart["restaurant_id"])
            if menu and self.offer_from_menu(menu, quantity, preview, intent):
                return
        options = await self.related(intent, args)
        if options:
            other = intent.cuisine and not intent.dish_query and not any(o["cuisine"] == intent.cuisine for o in options)  # rice, for someone who wants a dessert
            self.offer(options, quantity, preview, f"These are not {food_words(intent.cuisine)}, but they fit your rules. Would you like one of them?" if other
                       else "Would you like one of these instead?")
        else:
            await self.ask_about_a_limit(intent, args, cheapest, quantity, preview)

    async def ask_about_a_limit(self, intent: Intent, args: dict[str, Any], match: dict | None, quantity: int, preview: bool) -> None:
        """No dish keeps every limit. Say what comes closest. Only the user may change a limit, so this always ends in a question."""
        limits = {k: v for k, v in args.items() if k not in _WISHES}
        if args.get("max_price") and (match or (closest := await self.cheapest(limits))):
            if not match:
                self.say(f"The cheapest dish I can get you is {closest['name']} at {money(closest['price'])}.")
            again = {"option": match, "quantity": quantity, "preview": preview} if match else {"intent": intent.model_dump(exclude_none=True)}
            self.ask("Would you like a different limit?", again="What should the new limit be? For example, 400.",
                     pending=Pending(kind="clarify", data=again | {"slot": "limit", "choices": ["A different limit", "Keep my limit"]}))
        elif args.get("max_eta_minutes") and (later := await self.quickest(limits)):
            minutes = 5 * ceil(later["eta_minutes"] / 5)
            wish = intent.model_dump(exclude_none=True)
            self.ask(f"The quickest dish I can get you takes about {later['eta_minutes']} minutes. Is up to {minutes} minutes fine?", Pending(
                kind="clarify", data={"slot": "minutes", "intent": wish, "on_yes": wish | {"max_eta_minutes": minutes}}))
        elif args.get("max_price") or args.get("max_eta_minutes"):
            named = bool(intent.dish_query or intent.cuisine)
            self.say(f"{'Nothing else fits your limits either. ' if named else ''}Try a higher price, or more time.")
        else:
            self.say(f"No open restaurant in {self.user.city} has a dish that fits you right now.")

    async def cheapest(self, args: dict[str, Any]) -> dict[str, Any] | None:
        wider = {k: v for k, v in args.items() if k != "max_price"} | {"sort_by": "price", "limit": 20}
        outcome = await self.call("search_restaurants", wider)
        options = [o for o in flatten(outcome.data) if self.rules.allows(o)] if outcome.ok else []
        return min(options, key=lambda o: o["price"], default=None)

    async def quickest(self, args: dict[str, Any]) -> dict[str, Any] | None:
        wider = {k: v for k, v in args.items() if k != "max_eta_minutes"} | {"sort_by": "eta", "limit": 20}
        outcome = await self.call("search_restaurants", wider)
        options = [o for o in flatten(outcome.data) if self.rules.allows(o)] if outcome.ok else []
        return min(options, key=lambda o: o["eta_minutes"], default=None)

    async def related(self, intent: Intent, args: dict[str, Any]) -> list[dict[str, Any]]:
        """Loosen one wish at a time (never a rule or a limit): similar name, same cuisine, any dish, then a milder one."""
        attempts = []
        if args.get("min_rating"):
            args = {k: v for k, v in args.items() if k != "min_rating"}
            attempts.append(args)
        if intent.dish_query and len(intent.dish_query.split()) > 1:
            attempts.append({k: v for k, v in args.items() if k != "match_all_words"})
        no_name = {k: v for k, v in args.items() if k not in ("query", "match_all_words")}
        cuisine = no_name.get("cuisine") or cuisine_of(intent.dish_query)
        if intent.dish_query and cuisine:
            attempts.append(no_name | {"cuisine": cuisine})
        attempts.append({k: v for k, v in no_name.items() if k != "cuisine"})
        if args.get("min_spice"):  # "spicy" is a wish. "Not spicy" is a limit
            attempts.append({k: v for k, v in args.items() if k not in _WISHES})
        for attempt in attempts:
            outcome = await self.call("search_restaurants", attempt)
            options = [o for o in flatten(outcome.data) if self.rules.allows(o)] if outcome.ok else []
            if {"light", "healthy"} & set(intent.qualities):
                options.sort(key=_lightest)
            if options:
                return _meals_first(options, intent)[:3]
        return []

    def offer(self, options: list[dict[str, Any]], quantity: int | None, preview: bool, question: str,
              replace: str | None = None) -> None:
        """List dishes and wait for a choice. Nothing is added until the user picks one."""
        self.state.last_options = options
        self.state.focus = dict(options[0], where="offered") if len(options) == 1 else None
        self.note_shown(options)
        self.warn_unlisted("these dishes" if len(options) > 1 else "this dish")
        self.cards.append({"type": "options", "options": options})
        answer = "Say yes to choose it, or tell me something else." if len(options) == 1 else "Reply with a number, or tell me something else."
        self.ask(
            f"{question}\n{option_lines(options)}\n{answer}",
            Pending(kind="choose_option", data={"options": options, "quantity": quantity, "preview": preview, "replace": replace}),
            again=f"Would you like one of the options I listed, 1 to {len(options)}?" if len(options) > 1
            else f"Would you like {options[0]['name']} for {money(options[0]['price'])}? (yes/no)",
        )

    async def choose(self, index: int | None, pick: str | None, data: dict[str, Any], quantity: int | None = None) -> None:
        options = data["options"]
        if pick:
            chosen = _pick(options, pick)
        else:
            position = len(options) if index == -1 else index or 0
            if not 1 <= position <= len(options):
                self.ask(f"Please pick a number from 1 to {len(options)}." if len(options) > 1
                         else f"I've only listed {options[0]['name']}. Would you like it? (yes/no)", Pending(kind="choose_option", data=data))
                return
            chosen = options[position - 1]
        problems = self.rules.problems(chosen)
        if problems:  # a rule was added after the list was shown
            self.say(f"{chosen['name']} {join_words(problems)}, so I can't add it.")
            left = [o for o in options if self.rules.allows(o)]
            if left:
                self.offer(left, data.get("quantity"), data.get("preview", True), "These still fit. Which one would you like?", data.get("replace"))
            return
        amount = quantity or chosen.get("quantity") or data.get("quantity") or 1
        if data.get("replace"):
            cart = await self.read_cart()
            line = next((ln for ln in (cart or {}).get("items", []) if ln["dish_id"] == data["replace"]), None)
            if line and line["dish_id"] == chosen["dish_id"] and quantity in (None, line["quantity"]):
                self.say(f"That's the one you already have: {line['quantity']} × {line['name']}.")
                return
            if cart and line:
                await self.replace_line(cart, line, chosen, quantity or line["quantity"])
                return
        await self.add(chosen, amount, preview=data.get("preview", True))
        if (self.state.focus or {}).get("dish_id") == chosen["dish_id"]:
            self.state.focus["picked"] = True  # right after a pick, "sorry, two" is the second one of the list


# --------------------------------------------------------------------------- helpers


def _request(intent: Intent, price_per_dish: bool) -> dict[str, Any]:
    """The wish to repeat later. A price for each dish is part of it; a limit for the order is stored as a limit."""
    kept = ("dish_query", "exact_dish", "cuisine", "meal_type", "spice", "qualities", "size", "quantity", "min_rating")
    wish = {k: getattr(intent, k) for k in kept if getattr(intent, k)}
    if intent.diet == "nonveg":  # every other diet is a rule and is stored as one
        wish["diet"] = "nonveg"
    return wish | {"max_total": intent.max_total, "limit_scope": "item"} if price_per_dish and wish and intent.max_total else wish


def _wish_fits(o: dict[str, Any], intent: Intent) -> bool:
    if intent.cuisine and o["cuisine"] != intent.cuisine:
        return False
    if intent.meal_type == "dessert" and o["cuisine"] != "Desserts":
        return False
    if intent.meal_type == "breakfast" and not any(names_match(o["name"], w) for w in _BREAKFAST.split()):
        return False
    if intent.meal_type == "snack" and not intent.cuisine and o["cuisine"] != "Street Food":
        return False
    return not intent.spice or policy.spice_fits(o, intent.spice)


def _only_a_place(intent: Intent) -> bool:
    return bool(intent.same_restaurant or intent.restaurant_name) and not (
        intent.dish_query or intent.cuisine or intent.meal_type or intent.spice or intent.qualities or intent.recommendation_requested)


def all_wishes(intent: Intent) -> list[ItemWish]:
    return [ItemWish(dish=intent.dish_query or "", quantity=intent.quantity or 1, size=intent.size), *intent.other_items]


def _in_words(wish: Intent) -> str:
    if (wish.quantity or 1) > 1:
        return f"{wish.quantity} × {wish.dish_query or A_DESSERT}"
    return wish.dish_query or f"a {A_DESSERT}"


def _one_of_several(intent: Intent, wish: ItemWish) -> Intent:
    """One wish of "a masala dosa and something sweet" as a request of its own."""
    alone = {"quantity": wish.quantity, "size": wish.size, "other_items": [], "exact_dish": wish.dish.lower() in (name.lower() for name in dish_names())}
    if wish.dish == A_DESSERT:
        return intent.model_copy(update=alone | {"dish_query": None, "size": None, "cuisine": "Desserts", "meal_type": "dessert",
                                                 "spice": None, "qualities": []})
    return intent.model_copy(update=alone | {"dish_query": wish.dish})


def _is_for(option: dict[str, Any], wish: Intent) -> bool:
    return names_match(option["name"], wish.dish_query) if wish.dish_query else option.get("cuisine") == wish.cuisine


def food_words(cuisine: str | None) -> str | None:
    if cuisine in ("Desserts", "Street Food", "Seafood", "Biryani"):
        return cuisine.lower()
    return f"{'healthy' if cuisine == 'Healthy' else cuisine} food" if cuisine else None


def _one_dish(cuisine: str | None) -> str | None:
    if cuisine in ("Desserts", "Street Food", "Biryani"):
        return cuisine.lower().removesuffix("s")
    return f"{cuisine} dish" if cuisine else None


def _meals_first(options: list[dict[str, Any]], intent: Intent) -> list[dict[str, Any]]:
    """Nobody who asks for dinner or a pizza means a dessert first."""
    if intent.meal_type == "dessert" or intent.cuisine == "Desserts":
        return options
    return sorted(options, key=lambda o: o["cuisine"] == "Desserts")


def _best(options: list[dict[str, Any]], intent: Intent | None = None) -> list[dict[str, Any]]:
    """Best rated first, unless the user asked for another order ("the cheapest thing there")."""
    return sorted(options, key=_EXTREME_ORDER[(intent and _extreme(intent)) or "best"])


def _different_dishes(options: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One entry per dish, so a list of three is not three sizes of the same thing."""
    seen: dict[str, dict[str, Any]] = {}
    for o in options:
        seen.setdefault(base_name(o["name"]), o)
    return list(seen.values())


_SORT_BY = {"cheapest": "price", "priciest": "priciest", "fastest": "eta", "mildest": "mildest", "spiciest": "spiciest"}  # for search_restaurants
_EXTREME_ORDER: dict[str, Callable[[dict[str, Any]], tuple]] = {
    "cheapest": lambda o: (o["price"], -o["rating"]), "priciest": lambda o: (-o["price"], -o["rating"]), "fastest": lambda o: (o.get("eta_minutes") or 999, -o["rating"]),
    "mildest": lambda o: (o["spice_level"], -o["rating"]), "spiciest": lambda o: (-o["spice_level"], -o["rating"]),
    "nearest": lambda o: (o.get("distance_km") or 999, -o["rating"]), "best": lambda o: (-o["rating"], o["price"])}


def _lightest(dish: dict[str, Any]) -> tuple:
    return dish["cuisine"] != "Healthy", dish["spice_level"], dish["prep_minutes"], -dish["rating"]


def _is_a_guess(intent: Intent) -> bool:
    """No dish is named and words are left over: the wish is not really known, so Genie shows a choice and adds nothing."""
    return bool(intent.unread) and intent.source == "rules" and not intent.dish_query


def _extreme(intent: Intent) -> str | None:
    """"the cheapest dosa", "something quick": the order the user asked for, if any."""
    return intent.pick or ("cheapest" if "cheap" in intent.qualities else "fastest" if "quick" in intent.qualities else None)


def most(pick: str) -> str:
    return {"best": "best rated", "priciest": "most expensive"}.get(pick, pick)


def with_reason(dish: dict[str, Any], pick: str, *, place_first: bool = False) -> str:
    """Masala Dosa (Large) from Sweet Corner 85 at ₹272: the number that makes it the cheapest is part of the answer."""
    price = f"at {money(dish['price'])}"
    reason = {"cheapest": price, "priciest": price, "fastest": f"in about {dish.get('eta_minutes')} minutes",
              "nearest": f"{dish.get('distance_km')} km away", "best": f"rated {dish['rating']}"}.get(pick, f"with spice {dish['spice_level']} of 5")
    comma = "," if pick in ("nearest", "best") else ""
    if place_first:
        return f"{dish['restaurant_name']} is {dish['name']}{comma} {reason}"
    return f"{dish['name']} from {dish['restaurant_name']}{comma} {reason}"


def name_the_most(options: list[dict[str, Any]], pick: str) -> str:
    """The answer to "which of these is the cheapest?". If several are, it names them all."""
    top = min(_EXTREME_ORDER[pick](o)[0] for o in options)
    first = [o for o in options if _EXTREME_ORDER[pick](o)[0] == top]
    if len(first) == 1:
        return f"The {most(pick)} of these is {with_reason(first[0], pick)}."
    places = list(dict.fromkeys(o["restaurant_name"] for o in first))
    names = join_words([o["name"] for o in first]) + f" from {places[0]}" if len(places) == 1 else join_words([f"{o['name']} from {o['restaurant_name']}" for o in first])
    equal = {"cheapest": f"{money(first[0]['price'])} each", "priciest": f"{money(first[0]['price'])} each", "fastest": f"about {first[0].get('eta_minutes')} minutes",
             "nearest": f"{first[0].get('distance_km')} km away", "best": f"rated {first[0]['rating']}"}.get(pick, f"spice {first[0]['spice_level']} of 5")
    return f"There's a tie for the {most(pick)} of these: {names}, {equal}."


def _pick(options: list[dict[str, Any]], pick: str) -> dict[str, Any]:
    return min(options, key=_EXTREME_ORDER[pick])
