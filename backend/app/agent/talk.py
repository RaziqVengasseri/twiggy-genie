"""Answers for the topics of topics.py that need the profile, a menu, the cart or an order.

Like every question, they have read-only tools, and the question that was waiting is asked again afterwards.
Each step says only what is stored. What nobody has stored (traces, the rider's name) it says too.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from app.agent.enquiries import ABILITIES, EnquirySteps
from app.agent.intent import Intent
from app.agent.replies import items_text, join_words, money
from app.agent.state import BEFORE_AN_ORDER, Pending
from app.agent.topics import TOPICS
from app.agent.turn import WHAT_NEXT
from app.agent.vocabulary import base_name, cities, size_of
from app.config import get_settings
from app.timeutil import INDIA


class TalkSteps(EnquirySteps):
    async def tell_info(self, intent: Intent) -> None:
        if intent.topic in TOPICS:
            await self.tell_topic(intent.topic, intent)
        else:
            await super().tell_info(intent)

    async def tell_topic(self, name: str, intent: Intent) -> None:
        if name == "notes" and intent.special_requests:
            return  # "extra cheese please": that is said already
        if TOPICS[name].answer:
            if TOPICS[name].answer not in self.reply_text:  # "I pre-approve it, place it without asking" is one wish, said twice
                self.say(TOPICS[name].answer)
        else:
            await getattr(self, f"about_{name}")(intent)

    async def mention_topic(self, intent: Intent) -> bool:
        """"A dosa, and I'll pay by card": say it, then take the order. True if the user has to answer first."""
        name = intent.side_topic or ""
        await self.tell_topic(name, intent)
        if self.asked and self.state.pending:
            return True
        question = TOPICS[name].before_ordering
        if not question or intent.intent not in ("order_food", "add_item"):
            return False
        wish = intent.model_copy(update={"side_topic": None, "special_requests": []})
        self.ask(question, Pending(kind="clarify", data={"on_yes": wish.model_dump(exclude_none=True)}))
        return True

    # ------------------------------------------------------------------------- what only the profile or nobody can change

    async def about_traces(self, intent: Intent) -> None:
        allergens = intent.asked_allergens or list(self.rules.allergens)
        if intent.is_question and allergens:
            asked = intent.model_copy(update={"asked_allergens": allergens})
            for dish in (await self.subjects(intent))[:3]:
                self.say(self._describe(dish, asked, "ingredients"))
        self.say("The menus say nothing about traces, cooking oil or shared kitchens, so I can't promise that a dish is free of something. "
                 "If an allergy is serious, please ask the restaurant before you order.")

    async def about_address(self, intent: Intent) -> None:
        in_progress = (self.state.cart or {}).get("items")
        address, city = self.user.address_line, self.user.city
        self.say(f"Orders go to your saved address: {address if city in address else f'{address}, {city}'}. You can change it on your Profile page"
                 + ('. After that, say "checkout" to see the order with the new address.' if in_progress else "."))

    async def about_cities(self, intent: Intent) -> None:
        self.say(f"Twiggy delivers in {join_words(cities())}, always from restaurants in the same city. Your saved city is {self.user.city}, "
                 "so I look for food there. You can change it on your Profile page.")

    async def about_refund(self, intent: Intent) -> None:
        self.say("This version of Twiggy takes no payment, so there is nothing to refund.")
        await self.tell_cancellable(intent)

    # ------------------------------------------------------------------------- money

    async def about_budget(self, intent: Intent) -> None:
        cart, order, budget = await self.read_cart(), self.state.order, self.user.default_budget
        total = (cart or {}).get("total", 0)
        cap, name = ((order.limit, "limit for this order") if order.limit else (order.approved_budget, "approved amount for this order")
                     if order.approved_budget else (budget, "usual budget"))
        if not cap:
            self.say(f"You have no budget or limit, and your cart is {money(total)}. To set a limit, say for example \"keep it under 400\".")
            return
        left = f"{self.left_text(cap, total) if order.limit else money(cap - total)} is left" if total <= cap else f"that is {money(total - cap)} too much"
        self.say(f"Your {name} is {self.limit_text(cap) if order.limit else money(cap)} and your cart is {money(total)}, so {left}.")
        self.say('To change the limit, say for example "make the limit 700".' if order.limit else "I always ask you before I go above it.")

    # ------------------------------------------------------------------------- the order

    async def about_if_yes(self, intent: Intent) -> None:
        """"What happens if I say yes?": what a yes and a no to the waiting question do."""
        waiting = self.state.pending
        if waiting is None and self.state.placed and not (self.state.cart or {}).get("items"):  # "what happens now?" after the order
            await self.track(intent)
            return
        if waiting is None:
            self.say("Tell me what you'd like. I put it in your cart and show you the whole order with its total. "
                     "I place it only after you say yes to that.")
            return
        data = waiting.data
        dish = f"{data.get('quantity') or 1} × {data['option']['name']}" if data.get("option") else ""
        again = f" It is above {money(get_settings().high_value_threshold)}, so I ask once more first." if data.get("high_value") else ""
        self.say({
            "purchase_confirmation": f"If you say yes, I place this order: {data.get('facts')}.{again} If you say no, nothing is ordered and your cart stays.",
            "high_value_confirmation": f"If you say yes, I place this order: {data.get('facts')}. If you say no, nothing is ordered and your cart stays.",
            "budget_approval": f"If you say yes, this one order may cost up to {money(data.get('amount'))}. That places nothing yet: I show you "
                               "the order first and ask again. If you say no, your cart stays as it is.",
            "replace_cart": f"If you say yes, I empty your cart and put {dish} in it. If you say no, your cart stays as it is. Neither places an order.",
            "resolve_conflict": f"If you say yes, I change your cart as I suggested. If you say no, it stays, but I can't place it while {data.get('blocked_because')}.",
            "choose_option": "If you choose a dish, I put it in your cart and show you the total. I place nothing before you say yes to that.",
        }.get(waiting.kind, "I only need this detail. I place nothing before I have shown you the whole order and you say yes."))

    async def about_placed(self, intent: Intent) -> None:
        waiting = self.state.pending
        if waiting and waiting.kind in BEFORE_AN_ORDER:
            self.say("No, not yet. I place it only after your yes.")
            return
        cart = await self.read_cart()
        if cart and cart.get("items"):
            self.say(f"No. Your cart has {items_text(cart['items'])}, {money(cart['total'])}, and it isn't ordered yet."
                     + ("" if waiting else ' Say "checkout" to review the order.'))
            return
        await self.about_my_orders(intent)

    async def latest_order(self) -> dict[str, Any] | None:
        outcome = await self.call("track_order", {})
        if not outcome.ok:
            return None
        self.state.remember_placed(outcome.data)
        self.cards.append({"type": "order", "order": outcome.data})
        return outcome.data

    async def about_my_orders(self, intent: Intent) -> None:
        waiting = self.state.pending
        if waiting and waiting.kind in BEFORE_AN_ORDER:
            self.say(f"This is not ordered yet: {waiting.data['facts']}.")
            return
        if len(self.state.placed) > 1:
            orders = [await self.call("track_order", {"order_id": order["order_id"]}) for order in self.state.placed]
            self.say("Your orders in this chat:\n" + "\n".join(
                f"{number}. {items_text(order.data['items'])} from {order.data['restaurant_name']}, {money(order.data['total'])}: {order.data['status'].replace('_', ' ').lower()}"
                for number, order in enumerate([order for order in orders if order.ok], 1)))
            self.say("All your orders are on the Orders page.")
            return
        order = await self.latest_order()
        if order is None:
            self.say("You haven't placed an order yet.")
            return
        status = order["status"].replace("_", " ").lower()
        self.say(f"Your latest order (number {order['order_id']}): {items_text(order['items'])} from {order['restaurant_name']}, {money(order['total'])} in total, placed on "
                 f"{_in_india(order['placed_at'])}. It is {status}. All your orders are on the Orders page.")

    async def about_repeat(self, intent: Intent) -> None:
        order = await self.latest_order()
        if order is None:
            self.say("You haven't placed an order yet, so there is nothing to repeat." + ("" if self.state.pending else f" {WHAT_NEXT}"))
            return
        dishes = join_words(" ".join(filter(None, (str(line["quantity"]), size_of(line["name"]), base_name(line["name"]).lower()))) for line in order["items"])
        self.say(f"Your last order was {items_text(order['items'])} from {order['restaurant_name']}. I can't repeat it by myself. "
                 f'To have it again, say "{dishes} from {order["restaurant_name"]}".')

    async def about_change_placed(self, intent: Intent) -> None:
        """"Change my order": the cart can be changed, a placed order can't. Beside a wish, only the second is worth saying."""
        cart = await self.read_cart()
        order = None if cart and cart.get("items") else await self.latest_order()
        if intent.side_topic:
            if order and order["status"] not in ("DELIVERED", "CANCELLED"):
                self.say("An order that is placed can't be changed, so this is a new one.")
        elif order is None and cart and cart.get("items"):
            self.say(f"Your cart has {items_text(cart['items'])}. It isn't ordered yet, so you can still change it: "
                     'for example "add a lassi", "make it two" or "something cheaper".')
        elif order is None:
            self.say(f"You have no order yet. {WHAT_NEXT}")
        else:
            self.say("An order that is placed can't be changed.")
            await self.tell_cancellable(intent)

    async def about_rider(self, intent: Intent) -> None:
        self.say("I can't see the rider's name, phone number or position.")
        await self.about_status(intent)

    async def about_status(self, intent: Intent) -> None:
        waiting = self.state.pending
        if waiting and waiting.kind in BEFORE_AN_ORDER:
            await self.about_placed(intent)
        else:
            await self.track(intent)

    async def about_why_long(self, intent: Intent) -> None:
        """"Why does it take so long?" is about the time in the preview or the list. Without one, it is about an order on its way."""
        cart, dish = await self.cart_in_progress(), self.state.focus or {}
        minutes, place = (cart["eta_minutes"], cart["restaurant_id"]) if cart else (dish.get("eta_minutes"), dish.get("restaurant_id"))
        menu = await self.read_menu(place) if place and minutes else None
        waiting = self.state.pending
        if menu is None and waiting and waiting.kind == "choose_option":
            quickest = min(waiting.data["options"], key=lambda o: o.get("eta_minutes") or 999)
            self.say("Each time is the cooking plus the ride from the restaurant. "
                     f"The quickest of these is {quickest['name']} from {quickest['restaurant_name']}, about {quickest['eta_minutes']} minutes.")
            return
        if menu is None:
            await self.track(intent)
            return
        here = menu["restaurant"]
        self.say(f"The {minutes} minutes are the cooking plus the ride from {here['name']}, which is {here['distance_km']} km away. "
                 'Say "something faster" and I\'ll look for a quicker one.')

    # ------------------------------------------------------------------------- about a dish

    async def about_which_allergy(self, intent: Intent) -> None:
        """"I have an allergy", but not which. The waiting question ends here: nobody should say yes to an order before this is clear.
        The same for "a dosa for my allergic son": the dosa comes after the answer."""
        known = [*self.rules.in_words()] if self.rules.allergens else []
        self.say(f"I already keep to: {', '.join(known)}." if known else "Thanks for telling me.")
        wish = {"wish": intent.model_copy(update={"side_topic": None}).model_dump(exclude_none=True)} if intent.side_topic else {}
        self.ask("Which foods should I leave out? For example nuts, milk, egg, wheat, soy or shellfish.",
                 Pending(kind="clarify", data={"slot": "allergy", **wish}))

    async def about_no_allergy(self, intent: Intent) -> None:
        """This switches nothing off: a saved allergy stays until the Profile page says otherwise."""
        if self.rules.allergens:
            self.refuse_to_relax()
            return
        kept = self.rules.in_words()
        self.say("Good to know: no allergies." + (f" I still keep to: {', '.join(kept)}." if kept else ""))
        if self.state.pending is None and not intent.side_topic:
            self.ask(WHAT_NEXT)

    async def about_rating(self, intent: Intent) -> None:
        if intent.restaurant_name or intent.same_restaurant:
            await self.tell_restaurant(intent)
            return
        dishes = await self.subjects(intent)
        if not dishes:
            if not self.reply_text:
                self.say("Which dish or restaurant do you mean?")
            return
        self.say(" ".join([f"{base_name(d['name'])} from {d['restaurant_name']} is rated {await self.rated(d)} of 5." for d in dishes[:3]])
                 + " There are no written reviews.")

    async def about_from_where(self, intent: Intent) -> None:
        dishes = await self.subjects(intent)
        if not dishes:
            if not self.reply_text:
                self.say("Which dish do you mean?")
            return
        for dish in dishes[:3]:
            menu = await self.read_menu(dish["restaurant_id"]) if len(dishes) == 1 else None
            place = menu["restaurant"] if menu else {}
            more = f", a {place['cuisine']} restaurant rated {place['rating']}, {place['distance_km']} km away" if place else ""
            self.say(f"{base_name(dish['name'])} is from {dish['restaurant_name']}{more}.")

    async def about_why_not(self, intent: Intent) -> None:
        self.tell_preferences()
        self.say("I leave out everything that doesn't fit this, and everything from closed restaurants or other cities.")

    async def about_why_this(self, intent: Intent) -> None:
        rules = self.rules.in_words()
        self.say(f"I look at open restaurants in {self.user.city} and leave out what doesn't fit you" + (f" ({', '.join(rules)})" if rules else "")
                 + '. From the rest I take what matches your words, better rated places first. For other ideas, say "something else".')

    async def about_details(self, intent: Intent) -> None:
        if intent.restaurant_name and not intent.dish_query:
            await self.tell_restaurant(intent)
            return
        if not (intent.dish_query or intent.option_index or intent.options or await self.discussed()):
            self.tell_facts()
            return
        await self.tell_dish(intent, "general")

    async def about_cuisines(self, intent: Intent) -> None:
        if intent.restaurant_name or intent.same_restaurant:
            await self.tell_restaurant(intent)
            return
        rules = self.rules
        args = {"limit": 20, "exclude_allergens": list(rules.allergens) or None, "jain_only": "jain" in rules.diets or None}  # 20 is a whole city
        outcome = await self.call("search_restaurants", {k: v for k, v in args.items() if v})
        found = sorted({match["restaurant"]["cuisine"] for match in outcome.data["results"]}) if outcome.ok else []
        if not found:
            self.say("I couldn't load the restaurants right now.")
            return
        self.say(f"Open in {self.user.city} now, with dishes that fit you: {join_words(found)}.")
        if self.state.pending is None:
            self.ask("Which one would you like?")

    # ------------------------------------------------------------------------- small talk

    async def about_abilities(self, intent: Intent) -> None:
        self.say(f"{ABILITIES} I always ask before placing an order.")

    async def about_thinking(self, intent: Intent) -> None:
        self.no_rush = self.state.pending is not None
        self.say("Take your time. Nothing is ordered until you say yes.")

    async def about_no_hurry(self, intent: Intent) -> None:
        """"Forget the time limit": the time was the user's own wish, so nothing has to be approved."""
        order = self.state.order
        self.say(f"Okay, it no longer has to arrive within {order.max_eta} minutes." if order.max_eta else "Okay, no hurry.")
        order.max_eta = None

    async def about_changed_mind(self, intent: Intent) -> None:
        if (self.state.cart or {}).get("items"):
            self.say(f"Okay. Your cart has {items_text((self.state.cart or {})['items'])}, and nothing is ordered. Tell me what to change, or say \"start over\".")
        elif self.state.pending is None:
            self.ask("Okay. What would you like instead?")

    async def cart_stays(self) -> str:
        cart = await self.cart_in_progress() if self.state.pending is None else None
        return f" Your cart still has {items_text(cart['items'])}. Say \"checkout\" when you're ready." if cart else ""

    async def about_thanks(self, intent: Intent) -> None:
        self.say(f"You're welcome!{await self.cart_stays()}")

    async def about_bye(self, intent: Intent) -> None:
        self.no_rush = self.state.pending is not None
        waits = self.no_rush or (self.state.cart or {}).get("items")
        self.say("Bye! " + ("Your cart stays as it is, and nothing is ordered until you say yes." if waits else "Come back when you're hungry."))

    async def about_praise(self, intent: Intent) -> None:
        self.say(f"Glad you like it!{await self.cart_stays()}")


def _in_india(moment: str) -> str:
    return datetime.fromisoformat(moment).astimezone(INDIA).strftime("%d %B at %H:%M").lstrip("0")
