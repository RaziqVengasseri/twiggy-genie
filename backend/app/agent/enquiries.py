"""Workflow steps that only look: prices, information, browsing, recommendations, the cart, and orders.

They have read-only tools, so whatever happens here cannot change a cart or place an order. If a question was
waiting ("Shall I place it?"), it is repeated after the answer.
"""

from __future__ import annotations

import re
from dataclasses import replace
from typing import Any

from app.agent import policy
from app.agent.cart_edits import CartSteps, _new_quantity
from app.agent.intent import Intent
from app.agent.ordering import (
    _EXTREME_ORDER,
    MAX_PER_DISH,
    _best,
    _different_dishes,
    _extreme,
    _one_dish,
    _pick,
    _request,
    all_wishes,
    most,
    name_the_most,
    with_reason,
)
from app.agent.parser import portions_meant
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
)
from app.agent.state import BEFORE_AN_ORDER, Pending
from app.agent.turn import WHAT_NEXT
from app.agent.vocabulary import base_name, names_match, size_of
from app.commerce.rules import dish_allergens, unverifiable_allergens

ABILITIES = ('Tell me what you\'d like, for example "a spicy dinner under ₹300" or "two masala dosas". You can also ask about prices, '
             "ingredients or delivery time, change your cart, and track or cancel an order.")


class EnquirySteps(CartSteps):
    # ------------------------------------------------------------------------- browse, recommend

    async def browse(self, intent: Intent) -> None:
        """"do you have desserts?", "what's the cheapest dosa?", "show me the menu at X": list matches, add nothing."""
        waiting = self.previous or self.state.pending
        if intent.target_reference == "those":
            await self.only_those(intent)
            return
        if intent.pick and intent.target_reference and waiting and waiting.data.get("slot") == "restaurant":  # restaurants were listed
            await self.list_restaurants(Intent(**waiting.data["intent"]).model_copy(update={"pick": intent.pick}))
            return
        if intent.one_of:
            self.remember_wish(intent)
            await self.offer_each(intent, None, True)
            return
        if intent.pick and intent.target_reference:
            shown = await (self.subjects(intent) if intent.options else self.discussed(every=intent.target_reference == "one"))
            if len(shown) > 1:
                shown = [dict(dish, rating=await self.rated(dish)) for dish in shown]
                self.say(name_the_most(shown, intent.pick))
                return
            if shown:
                await self.compare_with_the_rest(shown[0], intent.pick)
                return
            intent = intent.model_copy(update={"target_reference": None})  # nothing was listed: "which one is the best?" is of all dishes
            if intent.pick == "best":
                await self.recommend(intent)
                return
        if intent.topic == "places":
            await self.list_restaurants(intent)
            return
        self.remember_wish(intent)
        if intent.restaurant_name or intent.same_restaurant:
            await self.browse_restaurant(intent)
            return
        if not (intent.has_food_signal() or intent.has_hard_constraints()):
            await self.list_restaurants(intent)
            return
        self.mention_unused_words(intent)
        cart, here = self.state.cart or {}, await self.at_this_restaurant(intent)
        if here:
            self.offer(here[:4], intent.quantity, True, f"{cart['restaurant_name']}, where your cart is from, has {'these' if len(here) > 1 else 'this'}. "
                       f"Would you like {'one of these' if len(here) > 1 else 'it'}?")
            return
        found, data, args = await self.search(intent, None, 1)
        if found is None:
            return
        options = found.fits or found.similar
        if not options:
            await self.nothing_found(intent, None, data, args, intent.quantity or 1, True)
            return
        if not found.fits:
            self.say(f"I couldn't find {intent.dish_query} exactly, but these are close.")
        else:
            self.say_it_is_elsewhere(intent)
        if intent.pick:
            options = await self.rank(intent, options)
        different = _different_dishes(options)
        shown = different[:4] if len(different) > 1 and not intent.dish_query else options[:4]
        count = data.get("total_matching_dishes", len(options))
        lead = "I found 1 dish that fits. Would you like it?" if count == 1 else f"I found {count} dishes that fit. Would you like one of these?"
        if intent.pick:
            what = intent.dish_query or _one_dish(intent.cuisine) or "dish"
            lead = (f"The {most(intent.pick)} {what} I can get you is {with_reason(options[0], intent.pick)}. "
                    f"Would you like {'one of these' if len(shown) > 1 else 'it'}?")
        self.offer(shown, intent.quantity, True, lead)

    async def only_those(self, intent: Intent) -> None:
        """"Only those under 110 please": the same list again with a price for each dish. It is no limit for the order."""
        shown = self.previous.data["options"] if self.previous and self.previous.kind == "choose_option" else self.state.last_options
        places = {o["restaurant_name"] for o in shown}
        here = {"restaurant_name": places.pop()} if len(places) == 1 else {}
        self.previous = None
        await self.browse(Intent(**self.state.order.request | here | intent.limits | {"intent": "browse", "certain": True}))

    async def at_this_restaurant(self, intent: Intent) -> list[dict[str, Any]]:
        """One cart holds one restaurant, so "do you have desserts?" with a filled cart is about that restaurant first."""
        cart = self.state.cart or {}
        if not cart.get("items") or intent.pick or intent.other_restaurant or intent.compare:
            return []
        menu = await self.read_menu(cart["restaurant_id"])
        fits = self.match_menu(menu, intent, cart, 1).fits if menu and menu["orderable"] else []
        there = set() if intent.dish_query else {base_name(line["name"]) for line in cart["items"]}
        return _different_dishes(_best([o for o in fits if base_name(o["name"]) not in there], intent))

    def say_it_is_elsewhere(self, intent: Intent) -> None:
        """Before dishes of other restaurants are listed: the cart can't hold them together with what is in it."""
        cart = self.state.cart or {}
        if cart.get("items") and not (intent.pick or intent.other_restaurant or intent.compare):
            self.say(f"{cart['restaurant_name']}, where your cart is from, has nothing more like that. One cart holds dishes from one restaurant.")

    def remember_wish(self, intent: Intent) -> None:
        cart = self.state.cart
        self.remember_limits(intent, cart)
        self.state.order.ask_for(_request(intent, self.limits_each_dish(intent, cart)) or self.state.order.request)

    def beside_the_cart(self, intent: Intent, options: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """"something to go with it" is not one more of the same."""
        there = {base_name(line["name"]) for line in (self.state.cart or {}).get("items", [])} if intent.goes_with_cart else set()
        return [o for o in options if base_name(o["name"]) not in there]

    async def browse_restaurant(self, intent: Intent) -> None:
        menu = await self.restaurant_menu(intent, self.state.cart if intent.same_restaurant else None)
        if menu is None:
            return
        restaurant = menu["restaurant"]
        if not menu["orderable"]:
            self.say(f"{restaurant['name']} is closed right now, so it can't take orders.")
            self.offer_open_places()
            return
        found = self.match_menu(menu, intent, None, 1)
        options = _different_dishes(_best(self.beside_the_cart(intent, found.fits or found.similar), intent))
        if options:
            what = intent.dish_query or "dishes that fit you"
            lead = f"{restaurant['name']} ({restaurant['cuisine']}, rated {restaurant['rating']}) has {what}."
            if intent.pick:
                lead = f"The {most(intent.pick)} {intent.dish_query or 'dish'} at {with_reason(options[0], intent.pick, place_first=True)}."
            self.offer(options[:5], intent.quantity, True, f"{lead} Would you like {'one of these' if len(options) > 1 else 'it'}?")
        elif len(found.blocked) > 1 and not intent.dish_query:
            self.say(f"Nothing at {restaurant['name']} fits you: {self.why_none(found.blocked)}.")
            self.offer_open_places()
        elif found.blocked:
            dish, why = found.blocked[0]
            self.say(f"{base_name(dish['name'])} at {restaurant['name']} {why}, so it isn't something I can order for you.")
        else:
            self.say(f"{restaurant['name']} doesn't have {intent.dish_query or 'anything'} that fits what you asked for.")

    @staticmethod
    def why_none(blocked: list[tuple[dict[str, Any], str]]) -> str:
        """"All 25 dishes there contain soy", or else an example."""
        reasons = {why for _, why in blocked}
        dish, why = blocked[0]
        if len(reasons) == 1:
            return f"all {len(blocked)} dishes there {re.sub(r'^needs', 'need', re.sub(r'^contains', 'contain', re.sub(r'^isn.t', 'are not', why)))}"
        return f"every dish there breaks at least one of your rules. For example, {base_name(dish['name'])} {why}"

    async def list_restaurants(self, wish: Intent) -> None:
        """"which restaurants are open?", "the best rated chinese restaurant": only places with a dish this person can order."""
        nearest = wish.pick == "nearest"  # the search cannot sort by distance, so look at every restaurant in the city
        outcome = await self.call("search_restaurants", self.search_args(wish, self.price_cap(wish, None, 1)) | {"limit": 20 if nearest else 6})
        if not outcome.ok:
            self.say(friendly_error(outcome, "I couldn't load the restaurants"))
            return
        places = [m for m in outcome.data["results"] if any(self.rules.allows(option(d, m["restaurant"])) for d in m["dishes"])]
        if nearest:
            places = sorted(places, key=lambda m: m["restaurant"]["distance_km"])[:6]
        kind = f"{'dessert' if wish.cuisine == 'Desserts' else wish.cuisine} restaurant" if wish.cuisine else "restaurant"
        if not places:
            self.say(f"No {kind} in {self.user.city} is open with dishes that fit you right now.")
            return
        first, order = places[0], _extreme(wish)
        top = {"best": lambda m: m["restaurant"]["rating"], "fastest": lambda m: m["fastest_eta_minutes"], "cheapest": lambda m: m["dishes"][0]["price"]}.get(order or "")
        equal = [m["restaurant"]["name"] for m in places if top and top(m) == top(first)]
        names, both = join_words(equal), "both" if len(equal) == 2 else "all"
        lead = {"best": f"The best rated {kind}s for you are {names}, {both} rated {first['restaurant']['rating']}.",
                "fastest": f"{names} are the fastest: food in about {first['fastest_eta_minutes']} minutes.",
                "cheapest": f"{names} have the lowest price: a dish for {money(first['dishes'][0]['price'])}.",
                }[str(order)] if len(equal) > 1 else {
                "best": f"The best rated {kind} for you is {first['restaurant']['name']}, rated {first['restaurant']['rating']}.",
                "nearest": f"The nearest {kind} for you is {first['restaurant']['name']}, {first['restaurant']['distance_km']} km away.",
                "fastest": f"{first['restaurant']['name']} is the fastest: food in about {first['fastest_eta_minutes']} minutes.",
                "cheapest": f"{first['restaurant']['name']} has the lowest price: {first['dishes'][0]['name']} at {money(first['dishes'][0]['price'])}.",
                }.get(order or "", "")
        self.say(f"{lead} These {kind}s are open near you and have dishes that fit you:\n".lstrip()
                 + "\n".join(f"{n}. {_place_line(m, order)}" for n, m in enumerate(places, 1)))
        self.ask("Which one would you like to see, or what kind of food do you want?", Pending(kind="clarify", data={
            "slot": "restaurant", "choices": [m["restaurant"]["name"] for m in places],
            "intent": wish.model_copy(update={"intent": "browse", "topic": None, "is_question": False,
                                              "pick": None if wish.pick in ("best", "nearest") else wish.pick}).model_dump(exclude_none=True)}))

    async def compare_with_the_rest(self, dish: dict[str, Any], pick: Any) -> None:
        """"Is it the cheapest?": compared with the same dish everywhere else."""
        name, there = base_name(dish["name"]), self.state.focus and self.state.focus["where"] == "cart"
        wish = Intent(intent="browse", dish_query=name.lower(), exact_dish=True, pick=pick)
        found, _, _ = await self.search(wish, None, 1)
        if found is None:
            return
        ranked = await self.rank(wish, found.fits)
        dish = next((o for o in ranked if o["dish_id"] == dish["dish_id"]), dish)
        if not ranked or _EXTREME_ORDER[pick](dish)[0] <= _EXTREME_ORDER[pick](ranked[0])[0]:
            self.say(f"Yes. The {most(pick)} {name} I can get you is this one: {with_reason(dish, pick)}.")
            return
        self.offer(ranked[:3], dish.get("quantity"), True, f"No. The {most(pick)} {name} I can get you is {with_reason(ranked[0], pick)}. "
                                                           "Would you like one of these instead?", dish["dish_id"] if there else None)

    async def recommend(self, intent: Intent) -> None:
        """Advice with reasons. The user still has to choose."""
        listed = self.listed_before(intent)
        if listed:  # "which would you recommend?" about the list on the screen
            self.say(f"I'd take {with_reason(_pick(listed, 'best'), 'best')}, the best rating of these.")
            return
        self.remember_wish(intent)
        if intent.restaurant_name or intent.same_restaurant:
            menu = await self.restaurant_menu(intent, self.state.cart if intent.same_restaurant else None)
            if menu is None:
                return
            options = _best(self.beside_the_cart(intent, self.match_menu(menu, intent, None, 1).fits)) if menu["orderable"] else []
            data, args = {}, {}
        else:
            options, data, args = await self.at_this_restaurant(intent), {}, {}
            if not options:
                found, data, args = await self.search(intent, None, 1)
                if found is None:
                    return
                options = found.fits or found.similar
                if options:
                    self.say_it_is_elsewhere(intent)
        if not options:
            await self.nothing_found(intent, None, data, args, intent.quantity or 1, True)
            return
        self.mention_unused_words(intent)
        ranked = _different_dishes(await self.rank(intent, options))[:3]
        first = ranked[0]
        self.say(f"My pick is {first['name']} from {first['restaurant_name']}: rated {first['rating']}, spice {first['spice_level']} of 5, "
                 f"{money(first['price'])}.")
        self.offer(ranked, intent.quantity, True, "Would you like one of these?" if len(ranked) > 1 else "Would you like it?")

    # ------------------------------------------------------------------------- which dish is the question about?

    async def subjects(self, intent: Intent) -> list[dict[str, Any]]:
        """The dishes a question is about: named, "the second one", or what is being discussed. May say why there are none."""
        if intent.option_index or intent.options:  # on the list, or else in the cart
            shown = self.state.last_options
            if not shown:
                cart = await self.cart_in_progress()
                shown = [line_as_option(line, cart) for line in cart["items"]] if cart else []
            places = [n if n > 0 else len(shown) + n + 1 for n in intent.options or [intent.option_index or 0]]
            if shown and max(places) > len(shown):
                self.say(f"I only see {len(shown)}: {join_words([o['name'] for o in shown], 'and')}.")
            return [shown[n - 1] for n in places if 0 < n <= len(shown)]
        if not intent.dish_query:
            if intent.restaurant_name:
                return []
            return self.just_these(await self.discussed(every=intent.every), intent)
        if intent.other_items:  # "compare the dosa and the idli": one of each
            each = [await self.subjects(intent.model_copy(update={"dish_query": wish.dish, "size": wish.size, "other_items": [], "exact_dish": False}))
                    for wish in all_wishes(intent)]
            return [_pick(matches, "cheapest" if intent.topic == "price" else "best") for matches in each if matches]
        if intent.restaurant_name or intent.same_restaurant:
            menu = await self.restaurant_menu(intent, self.state.cart if intent.same_restaurant else None)
            if menu is None:
                return []
            matches = [option(d, menu["restaurant"]) for d in menu["dishes"] if names_match(d["name"], intent.dish_query)]
            if not matches:
                self.say(f"{menu['restaurant']['name']} doesn't have {intent.dish_query} on its menu.")
            return self.just_these(matches, intent, menu["restaurant"]["name"])
        if intent.topic != "price":  # prices are compared between restaurants
            near = await self.discussed(intent.dish_query)
            if near:
                return self.just_these(near, intent)
        # No personal filters here: the answer about a dish must be the same whether or not the user may order it.
        outcome = await self.call("search_restaurants", {"query": intent.dish_query, "match_all_words": True, "limit": 20})
        matches = flatten(outcome.data) if outcome.ok else []
        exact = [o for o in matches if base_name(o["name"]).lower() == intent.dish_query.lower()]
        if matches:
            return self.just_these(exact or matches, intent, "No open restaurant near you")
        excluded = outcome.data.get("excluded", {}) if outcome.ok else {}
        if excluded.get("allergens") or excluded.get("diet"):
            why = (f"contains {allergens_text(excluded.get('allergen_names') or self.user.allergens, 'and' if intent.exact_dish else 'or')}" if excluded.get("allergens")
                   else "contains egg" if excluded.get("diet_reasons") == ["contains egg"]
                   else f"doesn't fit your {policy.DIET_WORDS.get(self.user.diet, self.user.diet)} diet")
            self.say(f"Every {intent.dish_query} near you {why}, so it isn't something I can order for you.")
        else:
            self.say(f"I couldn't find {intent.dish_query} at any open restaurant in {self.user.city}.")
        return []

    def just_these(self, dishes: list[dict[str, Any]], intent: Intent, where: str | None = None) -> list[dict[str, Any]]:
        """"How long does a regular masala dosa take?" is not about the Mysore Masala Dosa, and not about the large one."""
        named = [d for d in dishes if base_name(d["name"]).lower() == (intent.dish_query or "").lower()] or dishes
        sized = [d for d in named if size_of(d["name"]) == intent.size] if intent.size else named
        if named and not sized and where:
            self.say(f"{where} has {'a' if where.startswith('No ') else 'no'} {intent.size} {intent.dish_query or 'one'}.")
        return sized or named

    async def rated(self, dish: dict[str, Any]) -> float:
        """A cart line has no rating, but the menu does."""
        if dish.get("rating"):
            return dish["rating"]
        menu = await self.read_menu(dish["restaurant_id"])
        return next((d["rating"] for d in (menu or {}).get("dishes", []) if d["id"] == dish["dish_id"]), 0)

    async def discussed(self, name: str | None = None, *, every: bool = False) -> list[dict[str, Any]]:
        """What "it" is in a question, or the dish with this name: in the list, just offered, or in the cart.
        `every`: "is everything vegetarian?" is about the whole cart, not only about the dish mentioned last. After "Shall I place
        it?" the word "it" is the order: "does it have nuts?" must not leave out a dish.

        Reads the real cart, because the user may have edited it on the page.
        """
        def fitting(dishes: list[dict[str, Any]]) -> list[dict[str, Any]]:
            return [d for d in dishes if not name or names_match(d["name"], name)]

        waiting, focus = self.previous or self.state.pending, self.state.focus
        listed = fitting(waiting.data["options"]) if waiting and waiting.kind == "choose_option" else []
        if not listed and focus and focus["where"] == "offered":
            listed = fitting([focus])
        if listed:
            return listed
        cart = await self.cart_in_progress()
        if cart:
            every = every or not name and waiting is not None and waiting.kind in BEFORE_AN_ORDER
            lines = [line_as_option(ln, cart) for ln in (cart["items"] if every else self.lines_matching(cart, name))]
            if lines:
                return lines
        return fitting([focus] if focus else self.state.last_options)

    # ------------------------------------------------------------------------- ask_price

    async def tell_price(self, intent: Intent) -> None:
        proposal = self.state.pending.data if self.state.pending else {}
        if not intent.dish_query and not intent.option_index and proposal.get("option") and proposal.get("quantity"):
            dish, quantity = proposal["option"], proposal["quantity"]
            self.say(f"{quantity} × {dish['name']} at {money(dish['price'])} each is {money(dish['price'] * quantity)}, "
                     "with no extra taxes or delivery fees.")
            return
        whole_order = proposal.get("items") or [] if self.state.pending and self.state.pending.kind in BEFORE_AN_ORDER else []
        named = intent.dish_query or intent.option_index or intent.options
        if intent.topic == "total" and not intent.dish_query or len(whole_order) > 1 and not named:  # "how much is it?"
            await self.tell_total(intent.avoid_dishes)
            return
        dishes = await self.subjects(intent)
        if not dishes:
            if not self.reply_text:
                self.say("Which dish would you like the price of?")
            return
        quantity = intent.quantity or 1
        self.yes_or_no(intent, [dish["price"] * quantity for dish in dishes])
        if not intent.dish_query or intent.other_items:
            self.asked_about(dishes)
            self.say(" ".join(f"{o['name']} is {money(o['price'])} at {o['restaurant_name']}." for o in dishes[:3])
                     + (f" {quantity} would be {money(dishes[0]['price'] * quantity)}." if quantity > 1 and len(dishes) == 1 else "")
                     + " There are no extra taxes or delivery fees.")
            return
        cart = await self.cart_in_progress() if not (intent.restaurant_name or intent.same_restaurant) else None
        there = [line for line in (cart or {}).get("items", []) if names_match(line["name"], intent.dish_query)]
        for line in there:  # "how much is the idli?" with an idli in the cart
            self.say(f"The {line['name']} in your cart is {money(line['unit_price'])}.")
        by_place: dict[str, list[int]] = {}
        for o in dishes:
            by_place.setdefault(o["restaurant_name"], []).append(o["price"])
        prices = [f"{money(min(p))}{' to ' + money(max(p)) if max(p) > min(p) else ''} at {place}" for place, p in list(by_place.items())[:3]]
        best = self.asked_about(dishes, intent.quantity)
        name = base_name(best["name"]) if len({base_name(o["name"]) for o in dishes}) == 1 else (intent.dish_query or best["name"]).capitalize()
        if intent.size and all(size_of(o["name"]) == intent.size for o in dishes):
            name += f" ({intent.size.capitalize()})"
        self.say(f"{name} costs {join_words(prices)}. There are no extra taxes or delivery fees.")
        if quantity > 1:
            self.say(f"{quantity} × {best['name']} at {best['restaurant_name']} would be {money(best['price'] * quantity)}.")
        problems = self.rules.problems(best)
        limit, in_cart = self.state.order.limit, 0 if there else (cart or {}).get("total", 0)
        cost = best["price"] * quantity + in_cart  # `best` is one that the limit allows, if there is any
        too_much = bool(limit and cost > limit)
        if problems:
            self.say(f"Note: it {join_words(problems)}, so I can't order it for you.")
        elif too_much:
            self.say(f"{'With what is in your cart, that' if in_cart else 'That'} is {self.over(cost, limit, 'your limit of ')}.")
        if self.state.pending is None and not there and not problems:
            self.focus_on(self.state.focus or best, "offered")
            self.say("I haven't added anything." if too_much else "I haven't added anything. Say \"add it\" if you'd like one.")

    def yes_or_no(self, intent: Intent, prices: list[int]) -> None:
        """"Is the masala dosa under 300?" gets a yes or a no first. The prices follow."""
        check, low, high = intent.price_check, min(prices), max(prices)
        if not check:
            return
        limit = self.state.order.limit
        if check == "budget":
            check, than = f"<={limit or self.user.default_budget}", f"your limit of {self.limit_text(limit)}" if limit else f"your usual budget of {money(self.user.default_budget)}"
        else:
            than = money(int(check.strip("<=>")))
        sign, amount = check.rstrip("0123456789"), int(check.strip("<=>"))
        fits = [{"<": p < amount, "<=": p <= amount, ">": p > amount, ">=": p >= amount}[sign] for p in prices]
        words = {"<": "under", "<=": "within", ">": "above", ">=": "at least"}[sign]
        if low == high:
            self.say(f"{'Yes' if fits[0] else 'No'}, {money(low)} is {'' if fits[0] else 'not '}{words} {than}.")
        elif all(fits) or not any(fits):
            cheapest = (sign[0] == "<") != all(fits)  # which price proves it: "under 300? No, the cheapest is 310"
            self.say(f"{'Yes' if all(fits) else 'No'}, the {'cheapest' if cheapest else 'dearest'} is {money(low if cheapest else high)}.")
        else:
            self.say(f"Some are {words} {than}: the cheapest is {money(low)}, the dearest {money(high)}.")

    def asked_about(self, dishes: list[dict[str, Any]], quantity: int | None = None) -> dict[str, Any]:
        """"How much is an idli?" - "add it". With food in the cart it is the idli of that restaurant, because one cart holds one restaurant."""
        cart = self.state.cart or {}
        here = [d for d in dishes if cart.get("items") and d["restaurant_id"] == cart["restaurant_id"]] or dishes
        mine = [d for d in here if self.rules.allows(d)] or here
        money_left = (self.state.order.limit or self.user.default_budget or 10**6) - cart.get("total", 0)
        affordable = [d for d in mine if d["price"] * (quantity or 1) <= money_left]  # an example that the user can pay
        best = _best(affordable)[0] if affordable else min(mine, key=lambda d: d["price"])
        inside = best["dish_id"] in [line["dish_id"] for line in cart.get("items", [])]
        self.state.focus = dict(best, where="cart") if inside else dict(best, where="offered", asked=quantity or 1)
        return best

    async def tell_total(self, without: list[str]) -> None:
        waiting = self.state.pending
        if without:  # "what's the total without the idli?"
            await self.tell_total_without(without)
            return
        if waiting and waiting.kind in BEFORE_AN_ORDER:
            self.yes_or_no(self.intent, [waiting.data["total"]])
            self.say(f"The total is {money(waiting.data['total'])}, with no extra taxes or delivery fees.")
            self.compare_with_limit(waiting.data["total"])
            return
        cart = await self.read_cart()
        if not cart or not cart.get("items"):
            self.say("Your cart is empty, so there is no total yet.")
        else:
            self.yes_or_no(self.intent, [cart["total"]])
            self.say(f"Your cart total is {money(cart['total'])} for {items_text(cart['items'])}, with no extra taxes or delivery fees.")
            self.compare_with_limit(cart["total"])

    async def tell_total_without(self, names: list[str]) -> None:
        cart = await self.read_cart()
        lines = (cart or {}).get("items", [])
        left = [line for line in lines if not any(names_match(line["name"], name) for name in names)]
        if len(left) == len(lines):
            self.say(f"There's no {join_words(names, 'or')} in your cart.")
            return
        total = sum(line["line_total"] for line in left)
        self.say(f"Without {join_words(names)}, your cart would be " + (f"{money(total)}: {items_text(left)}." if left else "empty.") + " I haven't changed anything.")

    def compare_with_limit(self, total: int) -> None:
        limit = self.state.order.limit
        if limit:
            self.say(f"Your limit for this order is {self.limit_text(limit)}, so " + (
                f"{self.left_text(limit, total)} is left." if total <= limit else f"that is {self.over(total, limit)}."))

    # ------------------------------------------------------------------------- ask_info

    async def tell_info(self, intent: Intent) -> None:
        topic = intent.topic or "general"
        if intent.what_if and await self.tell_what_if(intent.what_if):
            return
        if topic in ("price", "total"):
            await self.tell_price(intent)
        elif topic == "preferences":
            self.tell_preferences()
        elif topic == "restaurant" and (intent.restaurant_name or self.state.order.restaurant):
            await self.tell_restaurant(intent)
        elif topic == "order":
            await self.tell_cancellable(intent)
        elif topic == "time":
            await self.tell_time(intent)
        elif topic in ("ingredients", "spice", "diet"):
            await self.tell_dish(intent, topic)
        elif intent.dish_query:
            await self.tell_dish(intent, "general")
        else:
            self.tell_facts()

    async def tell_what_if(self, wish: Intent) -> bool:
        """"What if I add another dosa?", "should I remove the vada?": the new total, and then a question. Without a yes nothing changes."""
        cart = await self.cart_in_progress()
        lines = self.lines_matching(cart, wish.target_reference) if cart and wish.intent != "add_item" else []
        if cart and wish.intent == "swap_item" and wish.target_reference == "it" and wish.dish_query:  # "how much more is the special dosa?": than the dosa
            lines = [ln for ln in cart["items"] if names_match(ln["name"], wish.dish_query or "")] or lines
        line = lines[0] if len(lines) == 1 else None
        if cart is None or line is None and (lines or wish.intent not in ("add_item", "change_quantity") or not wish.dish_query):
            return False
        rest, dish = cart["total"] - (line["line_total"] if line else 0), None
        quantity = (_new_quantity(wish, line["quantity"]) or 0) if line and wish.intent == "change_quantity" else 0
        if line and wish.intent == "swap_item" or line is None:
            quantity = wish.quantity or (line["quantity"] if line else max(1, wish.quantity_change or 1))
            menu = await self.read_menu(cart["restaurant_id"])
            order = self._as_order(wish, line["name"] if line else wish.dish_query or "", quantity)
            fits = [d for d in self.match_menu(menu, order, None, quantity).fits if line is None or d["dish_id"] != line["dish_id"]] if menu else []
            if not fits:
                return False
            dish = min(fits, key=lambda d: (abs(d["price"] - line["unit_price"]), -d["rating"])) if line else _best(fits, wish)[0]
        if quantity > MAX_PER_DISH or wish.intent == "change_quantity" and line and _new_quantity(wish, 1) is None:
            return False
        total = rest + quantity * (dish["price"] if dish else line["unit_price"] if line else 0)
        more = total - cart["total"]
        change = f"your total would be {money(total)} instead of {money(cart['total'])}, {money(abs(more))} {'more' if more > 0 else 'less'}" if more else f"your total would stay at {money(total)}"
        if total:
            self.yes_or_no(self.intent, [total])
        waiting = self.state.pending
        data: dict[str, Any] = {"before": waiting.model_dump(mode="json")} if waiting else {}
        if dish and line is None:
            what = f"{quantity} × {dish['name']} cost{'s' if quantity == 1 else ''} {money(dish['price'] * quantity)}, so {change}."
            question = f"Shall I add {'it' if quantity == 1 else 'them'}?"
            pending = Pending(kind="choose_option", data=data | {"options": [dish], "quantity": quantity, "preview": True})
        else:
            assert line is not None
            name = line["name"]
            if dish:
                what, question = f"With {quantity} × {dish['name']} instead of the {name}, {change}.", "Shall I swap it?"
                step = wish.model_copy(update={"target_reference": name.lower()})
            elif quantity <= 0:
                what, question = f"Without the {name}, {change if rest else 'your cart would be empty'}.", "Shall I remove it?"
                step = Intent(intent="remove_item", target_reference=name.lower(), certain=True)
            else:
                what, question = f"With {quantity} × {name}, {change}.", f"Shall I change it to {quantity}?"
                step = Intent(intent="change_quantity", target_reference=name.lower(), quantity=quantity, certain=True)
            pending = Pending(kind="clarify", data=data | {"on_yes": step.model_dump(exclude_none=True)})
        limit = self.state.order.limit
        if limit and total > max(limit, cart["total"]):
            self.say(f"{what} That is {self.over(total, limit, 'your limit of ')}.")
        else:
            self.ask(f"{what} {question} (yes/no)", pending)
        return True

    def tell_facts(self) -> None:
        """"Is that correct?": repeat what is waiting, in full, and keep waiting."""
        waiting = self.state.pending
        if waiting and waiting.data.get("facts"):
            self.say(f"This is what I have: {waiting.data['facts']}.")
        elif waiting is None:
            self.say("I'm not sure about that one. I can tell you about prices, ingredients, spice, delivery time, restaurants or your order.")

    async def tell_dish(self, intent: Intent, topic: str) -> None:
        dishes = await self.subjects(intent)
        if not dishes:
            if not self.reply_text:
                self.say("Which dish do you mean?")
            return
        shown = _different_dishes(dishes) if intent.dish_query else dishes
        if len(shown) == 1:
            self.asked_about(shown)
        shown_now = shown if intent.every else shown[:3]
        one = intent.asked_allergens[0] if len(intent.asked_allergens) == 1 and not intent.asked_diet and topic not in ("spice", "diet") else None
        if one and len(shown_now) > 1 and one not in self.rules.allergens:
            self.say(_who_contains(one, shown_now))
        else:
            self.say(" ".join(self._describe(o, intent, topic) for o in shown_now))
        problems = self.rules.problems(shown[0])
        if problems and len(shown) == 1 and not intent.asked_allergens:
            self.say(f"For you: it {join_words(problems)}, so I can't order it.")
        elif len(shown) == 1 and self.state.pending is None and intent.dish_query and (self.state.focus or {}).get("where") == "offered" and self.rules.allows(shown[0]):
            self.focus_on(self.state.focus or shown[0], "offered")

    def _describe(self, o: dict[str, Any], intent: Intent, topic: str) -> str:
        name, listed = base_name(o["name"]), sorted(dish_allergens(o["veg_type"], o["allergens"]))
        kind = {"veg": "vegetarian", "egg": "made with egg", "nonveg": "not vegetarian"}[o["veg_type"]]
        if topic == "spice":
            return f"{name} from {o['restaurant_name']} has spice level {o['spice_level']} of 5."
        if topic == "diet":
            jain = " and Jain-friendly" if o["jain_friendly"] else " but not Jain-friendly" if o["veg_type"] == "veg" else ""
            return f"{name} from {o['restaurant_name']} is {kind}{jain}."
        if intent.asked_allergens:
            has = [a for a in intent.asked_allergens if a in listed]
            lacks = [a for a in intent.asked_allergens if a not in listed]
            # No "yes" or "no" here: "is it safe?" and "does it have dairy?" would need opposite ones.
            so = ", so I can't order it for you" if set(has) & set(self.rules.allergens) else ""
            parts = ([f"{name} is {kind}."] if intent.asked_diet else []) + ([f"The menu says {name} contains {allergens_text(has)}{so}."] if has else []) + (
                [f"The menu doesn't list {allergens_text(lacks, 'or')} for {name}."] if lacks else [])
            return " ".join(parts)
        contains = contents(o)
        if topic == "ingredients":
            return f"According to the menu, {name} {contains}. Full ingredient lists aren't available."
        rated = f"rated {o['rating']}, " if o["rating"] else ""  # a cart line has no rating
        return f"{name} from {o['restaurant_name']}: {money(o['price'])}, {rated}spice {o['spice_level']} of 5, {contains}."

    async def tell_restaurant(self, intent: Intent) -> None:
        menu = await self.restaurant_menu(intent)
        if menu is None:
            return
        r = menu["restaurant"]
        state = "open" if r["is_open"] else "closed"
        self.say(f"{r['name']} is {state} now. It serves {r['cuisine']}, is rated {r['rating']}, is {r['distance_km']} km away and "
                 f"lists its hours as {r['open_hours']}.")

    async def tell_time(self, intent: Intent) -> None:
        waiting = self.state.pending
        minutes, what = None, "Your order"
        if waiting and waiting.data.get("eta"):
            minutes = waiting.data["eta"]
        elif intent.dish_query or (self.state.focus or {}).get("where") == "offered" or (waiting and waiting.kind == "choose_option"):
            dishes = await self.subjects(intent)
            if not dishes:
                return
            fastest = min(dishes, key=lambda o: o.get("eta_minutes") or 999)
            minutes, what = fastest.get("eta_minutes"), f"{fastest['name']} from {fastest['restaurant_name']}"
        else:
            cart = await self.cart_in_progress()
            if cart:
                minutes, what = cart["eta_minutes"], "Your cart"
            elif self.state.placed:
                await self.track(intent)
                return
        if minutes is None:
            self.say("Delivery time depends on the dish and the restaurant. Tell me a dish and I'll check.")
            return
        self.say(f"{what} needs about {minutes} minutes, including cooking and delivery.")
        if intent.max_eta_minutes and minutes > intent.max_eta_minutes:
            self.say(f"So {intent.max_eta_minutes} minutes isn't possible. Say \"something faster\" and I'll look.")

    def tell_preferences(self) -> None:
        view = policy.context_view(self.user, self.state)
        saved = [policy.DIET_WORDS.get(self.user.diet, self.user.diet)]
        saved.append(f"no {allergens_text(self.user.allergens, 'or')}" if self.user.allergens else "no allergies")
        if self.user.default_budget:
            saved.append(f"usual budget {money(self.user.default_budget)}")
        self.say(f"Saved in your profile: {', '.join(saved)}.")
        if view["chat"]:
            self.say(f"Told me in this chat: {', '.join(view['chat'])}.")
        if view["order"]:
            self.say(f"For this order only: {', '.join(view['order'])}.")

    # ------------------------------------------------------------------------- the cart and orders

    async def show_cart(self, intent: Intent) -> None:
        cart = await self.read_cart()
        if cart is None:
            self.say("I couldn't load your cart right now.")
            return
        if not cart.get("items"):
            if self.state.placed and "order" in " ".join(intent.unread + [intent.topic or ""]):
                await self.track(intent)
                return
            self.say("Your cart is empty." + ("" if self.state.pending else f" {WHAT_NEXT}"))
            return
        self.cards.append({"type": "cart", "cart": cart})
        self.say(f"Your cart from {cart['restaurant_name']}: {items_text(cart['items'])}. Total {money(cart['total'])}.")

    async def leave_as_is(self, intent: Intent) -> None:
        """"Don't cancel it", "if it takes too long, cancel it", "I might start over": no clear request, so nothing changes."""
        about_order = intent.topic == "order" and self.state.pending is None
        first = not self.reply_text
        nothing = "I haven't cancelled anything" if about_order else "I've changed nothing"
        later = "" if about_order else " Tell me when you want me to do it."  # for an order, the exact words follow
        self.say({"no": f"Okay, {nothing}.",
                  "if": f"I can only act on a clear request, not on an \"if\", so {nothing}.{later}",
                  "maybe": f"{nothing}.{later}",
                  "undo": "I can't undo a change by myself. Tell me what to add, change or remove."}[intent.held or "no"])
        if self.state.pending is not None or self.more_to_come or not first:
            return
        if about_order:
            await self.tell_cancellable(intent, hint=intent.held != "no")
            return
        cart = await self.read_cart()
        if cart and cart.get("items"):
            self.say(f"Your cart has {items_text(cart['items'])}, {money(cart['total'])}. Say \"checkout\" when you're ready to review the order.")
        else:
            self.ask(f"Your cart is empty. {WHAT_NEXT}")

    # ------------------------------------------------------------------------- talk

    async def greet(self, intent: Intent) -> None:
        if self.state.pending is not None:  # the waiting question is repeated after this
            if intent.intent == "help":
                self.say(ABILITIES)
            return
        rules, unlisted = self.rules, unverifiable_allergens(list(self.rules.allergens))
        kept = replace(rules, allergens=tuple(a for a in rules.allergens if a not in unlisted), unlisted=()).in_words()  # no promise that no menu can keep
        self.say(f"Hi! {ABILITIES} " + (f"I keep to: {', '.join(kept)}. " if kept else "") + "I always ask before placing an order.")
        self.warn_unlisted("dishes")

    async def not_an_answer(self, intent: Intent) -> None:
        """The model read a yes or no, but the words were not clear enough. Consent is never guessed."""
        if not self.keep_waiting("I need a clear yes or no for this."):
            self.say(f"There's nothing waiting for your confirmation right now. {WHAT_NEXT}")

    async def not_understood(self, intent: Intent) -> None:
        sorry = "Sorry, I can read only English for now." if self.other_script else "Sorry, I didn't understand that."
        waiting, lines = self.state.pending or self.previous, (self.state.cart or {}).get("items", [])
        number = portions_meant(self.message, lines[0]["quantity"]) if len(lines) == 1 and (waiting is None or waiting.kind == "purchase_confirmation") else None
        if number:  # a number that nobody understood is asked about: "two for us please"
            wish = Intent(intent="change_quantity", target_reference="it", quantity=number, certain=True)
            self.ask(f"Do you want {number} × {lines[0]['name']}? (yes/no)", Pending(kind="clarify", data={
                "on_yes": wish.model_dump(exclude_none=True), "before": waiting.model_dump(mode="json") if waiting else None}))
            return
        if not self.keep_waiting(sorry):
            if self.other_script:
                self.say(f"{sorry} Could you write it in English?")
            self.ask("What are you in the mood for: a particular dish, a cuisine, or a budget?")


def _place_line(match: dict[str, Any], order: str | None) -> str:
    r = match["restaurant"]
    extra = {"fastest": f", food in about {match['fastest_eta_minutes']} min",
             "cheapest": f", dishes from {money(match['dishes'][0]['price'])}"}.get(order or "", "")
    return f"{r['name']}: {r['cuisine']}, rated {r['rating']}, {r['distance_km']} km away{extra}"


def _who_contains(allergen: str, dishes: list[dict[str, Any]]) -> str:
    """"Of those, which ones contain dairy?", in one or two sentences."""
    have = [base_name(o["name"]) for o in dishes if allergen in dish_allergens(o["veg_type"], o["allergens"])]
    others = [name for o in dishes if (name := base_name(o["name"])) not in have]
    said = [f"The menu says {join_words(have)} contain{'s' if len(have) == 1 else ''} {allergens_text([allergen])}."] if have else []
    return " ".join(said + ([f"{'It' if have else 'The menu'} doesn't list {allergens_text([allergen])} for {join_words(others, 'or')}."] if others else []))
