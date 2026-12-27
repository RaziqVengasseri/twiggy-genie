"""Workflow steps for orders that are placed already: which one is meant, how it is going, and cancelling it.

Cancelling can't be undone. So if a message can mean more than one order, Genie asks which one, and never guesses. Orders belong
to the account and not to one chat, so an active order from another chat can be meant as well.
"""

from __future__ import annotations

from typing import Any

from app.agent.intent import Intent
from app.agent.ordering import OrderingSteps
from app.agent.replies import friendly_error, items_text, join_words
from app.agent.state import Pending
from app.agent.vocabulary import names_match

ON_ITS_WAY = ("PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY")
_PLACE = {"first": 0, "second": 1, "third": 2, "previous": -2, "last": -1}


def _status(order: dict[str, Any]) -> str:
    return order["status"].replace("_", " ").lower()


def _name(order: dict[str, Any]) -> str:
    return f"{items_text(order['items'])} from {order['restaurant_name']}"


class PlacedOrderSteps(OrderingSteps):
    # ------------------------------------------------------------------------- which order?

    @staticmethod
    def names_an_order(intent: Intent) -> bool:
        return bool(intent.order_ids or intent.which_order or intent.dish_query or intent.restaurant_name)

    async def learn_orders(self) -> dict[str, Any] | None:
        """The latest order as it is now, or None without any. All active orders are remembered, and which can still be cancelled."""
        latest, it = await self.call("track_order", {}), self.state.last_order_id
        if not latest.ok:
            return None
        active = [*latest.data["other_active_orders"], latest.data]
        for order in active:
            self.state.remember_placed(order)
        self.state.last_order_id = it or latest.data["order_id"]
        self.active = [order["order_id"] for order in active if order["status"] in ON_ITS_WAY]
        self.cancellable = [order["order_id"] for order in active if order["cancellable"]]
        return latest.data

    def orders_meant(self, intent: Intent) -> list[dict[str, Any]]:
        """The known orders that fit the words: "the first one", "the dosa order", "the one from Chaat Hub 1". Oldest first."""
        orders = self.state.placed
        if intent.order_ids:
            return [order for order in orders if order["order_id"] in intent.order_ids]
        if intent.which_order == "other":
            orders = [order for order in orders if order["order_id"] != self.state.last_order_id]
        elif intent.which_order in _PLACE:
            place = _PLACE[intent.which_order]
            orders = [orders[place]] if -len(orders) <= place < len(orders) else []
        dishes = [name for name in (intent.dish_query, *(item.dish for item in intent.other_items)) if name]
        return [order for order in orders
                if (not dishes or any(names_match(line["name"], dish) for line in order["items"] for dish in dishes))
                and (not intent.restaurant_name or intent.restaurant_name.lower() in order["restaurant_name"].lower())]

    def place_in_words(self, order: dict[str, Any]) -> str:
        """Nothing for the only order Genie knows, or else "first ", "second ", "last "."""
        ids = [known["order_id"] for known in self.state.placed]
        if len(ids) < 2 or order["order_id"] not in ids:
            return ""
        place = ids.index(order["order_id"])
        return "last " if place == len(ids) - 1 else ("first ", "second ", "third ")[place] if place < 3 else ""

    async def look_up(self, intent: Intent) -> list[dict[str, Any]]:
        """The orders a question is about, as they are now: the one it names, or else every order that is on its way."""
        latest = await self.learn_orders()
        if latest is None:
            return []
        meant = [order["order_id"] for order in self.orders_meant(intent)] if self.names_an_order(intent) else self.active
        if self.names_an_order(intent) and not meant:
            self.say("I don't see such an order among your active ones. This is your latest one:")
        found = []
        for order_id in meant or [latest["order_id"]]:
            if order_id == latest["order_id"]:
                found.append(latest)
                continue
            outcome = await self.call("track_order", {"order_id": order_id})
            if outcome.ok:
                found.append(outcome.data)
            else:
                self.say(friendly_error(outcome, "I couldn't look up the order"))
        for order in found:
            self.state.remember_placed(order)
            self.cards.append({"type": "order", "order": order})
        if len(found) > 1:
            self.state.last_order_id = None  # "it" could mean any of these
        return found

    # ------------------------------------------------------------------------- track_order

    async def track(self, intent: Intent) -> None:
        in_cart = [line for line in (self.state.cart or {}).get("items", []) if intent.dish_query and names_match(line["name"], intent.dish_query)]
        if in_cart and not (await self.learn_orders() and self.orders_meant(intent)):
            self.say(f"{in_cart[0]['name']} is still in your cart, so it isn't ordered yet.")
            return
        said = self.reply_text
        orders = await self.look_up(intent)
        if not orders and self.reply_text == said:
            self.say("You don't have any orders yet.")
        for order in orders:
            left = f" About {order['minutes_remaining']} minutes to go." if order["status"] in ON_ITS_WAY else ""
            what = f"order of {_name(order)}" if len(self.state.placed) > 1 else f"order from {order['restaurant_name']}"
            self.say(f"Your {what} is {_status(order)}.{left}")

    async def tell_cancellable(self, intent: Intent, hint: bool = True) -> None:
        """"Can I still cancel?" is a question: answer it, cancel nothing."""
        said = self.reply_text
        orders = await self.look_up(intent)
        if not orders and self.reply_text == said:
            self.say("You don't have any placed orders, so there is nothing to cancel.")
        for order in orders:
            what = f"Your order of {_name(order)}" if len(self.state.placed) > 1 else f"Your order from {order['restaurant_name']}"
            if order["cancellable"] and not hint:
                self.say(f"{what} is {_status(order)}.")
            elif order["cancellable"]:
                self.say(f"{what} is {_status(order)}. It can be cancelled until the kitchen starts preparing it. "
                         f"Say \"cancel my {self.place_in_words(order)}order\" to do it.")
            elif order["status"] == "CANCELLED":
                self.say(f"{what} is already cancelled.")
            else:
                self.say(f"{what} is {_status(order)}, so it can't be cancelled any more.")

    # ------------------------------------------------------------------------- cancel_order

    async def cancel(self, intent: Intent) -> None:
        waiting = self.previous
        if waiting and waiting.kind in ("purchase_confirmation", "high_value_confirmation", "budget_approval") and not intent.every \
                and not (self.names_an_order(intent) and await self.learn_orders() and self.orders_meant(intent)):
            self.state.note_answer(waiting.kind, "no")
            self.settled = True
            self.say("Okay, I haven't placed this order. Your cart is still there if you change your mind.")
            return  # they mean the order being prepared here, not one that was placed earlier
        orders = await self.which_to_cancel(intent)
        for order in orders:
            outcome = await self.call("cancel_order", {"order_id": order["order_id"]})
            if not outcome.ok:
                self.say(friendly_error(outcome, "I couldn't cancel the order"))
                continue
            self.state.remember_placed(outcome.data)
            self.cards.append({"type": "order", "order": outcome.data})
            others = [other for other in self.state.placed if other not in orders and other["order_id"] != order["order_id"]]
            self.say(f"Done: your order {'of ' + _name(outcome.data) if others or len(orders) > 1 else 'from ' + outcome.data['restaurant_name']} is cancelled.")
        if orders and waiting:
            self.keep_waiting()

    async def which_to_cancel(self, intent: Intent) -> list[dict[str, Any]]:
        """The orders to cancel now. Empty if there is none, or if a question must be answered first."""
        if intent.order_ids:  # the user chose from a list, or said yes to these
            return self.orders_meant(intent)
        if await self.learn_orders() is None:
            self.say("You don't have an order to cancel.")
            return []
        orders = self.orders_meant(intent)
        if intent.which_order == "unclear":  # "all my orders except the last one": what stays is easy to misread, so the user picks what goes
            self.ask_which_order([order for order in self.state.placed if order["order_id"] in self.cancellable] or self.state.placed[-1:])
            return []
        if len(orders) == 1:
            return orders
        still = [order for order in orders or self.state.placed if order["order_id"] in self.cancellable]
        if not still:
            return self.state.placed[-1:]  # the server says why it can't be cancelled
        if len(still) == 1 and orders:
            return still
        if orders and (intent.every or intent.other_items):
            self.ask(f"Shall I cancel {'both orders' if len(still) == 2 else f'all {len(still)} orders'}: {join_words([_name(order) for order in still])}? (yes/no)",
                     Pending(kind="clarify", data={"on_yes": {"intent": "cancel_order", "order_ids": [order["order_id"] for order in still]}}))
            return []
        self.ask_which_order(still, None if orders else "None of your orders fits that.")
        return []

    def ask_which_order(self, orders: list[dict[str, Any]], note: str | None = None) -> None:
        if note:
            self.say(note)
        ids = [order["order_id"] for order in orders]
        if len(orders) == 1:
            self.ask(f"Shall I cancel your order of {_name(orders[0])}? (yes/no)",
                     Pending(kind="clarify", data={"on_yes": {"intent": "cancel_order", "order_ids": ids}}))
            return
        lines = "\n".join(f"{number}. {_name(order)}" for number, order in enumerate(orders, 1))
        self.ask(f"Which order should I cancel?\n{lines}", Pending(kind="clarify", data={
            "slot": "order", "choices": ids, "intent": {"intent": "cancel_order"}}))

    def orders_chosen(self, read: Intent, ids: list[str]) -> list[str] | None:
        """The answer to "Which order should I cancel?": ids, none if it is unclear, or None if the message is about something else."""
        if read.every or read.option_index or read.options:
            places = range(1, len(ids) + 1) if read.every else read.options or [read.option_index or 0]
            return [ids[place if place < 0 else place - 1] for place in places if 0 < abs(place) <= len(ids)]
        name = read.dish_query or (read.target_reference if read.intent in ("remove_item", "cancel_order") else None)
        if not (name or read.restaurant_name) or read.intent not in ("order_food", "remove_item", "cancel_order"):
            return None
        meant = [order["order_id"] for order in self.orders_meant(Intent(dish_query=name, restaurant_name=read.restaurant_name)) if order["order_id"] in ids]
        return meant if len(meant) == 1 else [] if meant else None

    def perhaps_the_placed_one(self, intent: Intent) -> None:
        """"Can you cancel the dosa?" with an empty cart: it can only mean the order that was placed. That is worth one question."""
        name = intent.target_reference if intent.target_reference and len(intent.target_reference) > 2 else None
        orders = [order for order in self.state.placed if name and any(names_match(line["name"], name) for line in order["items"])] or self.state.placed
        self.say("Your cart is already empty.")
        self.ask_which_order(orders)
