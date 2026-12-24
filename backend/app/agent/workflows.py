"""The predefined workflows: one row per intent.

`step` is the method that runs. `tools` is everything it may call; `Turn.call` checks this list in code, so a wrong
guess by the model (or a bug in a step) cannot turn a question into a cart change or an order.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.agent.intent import Intent

READ = frozenset({"search_restaurants", "get_menu", "view_cart", "track_order"})
CART = READ | {"add_to_cart", "edit_cart", "preview_order"}
NONE: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Workflow:
    step: str
    tools: frozenset[str]
    keeps_question: bool = False  # a side question: answer it, then repeat the question that was waiting


WORKFLOWS: dict[str, Workflow] = {
    # Buy: these may change the cart and show a preview, never place the order.
    "order_food": Workflow("order", CART),
    "add_item": Workflow("order", CART),
    "change_quantity": Workflow("change_quantity", CART),
    "remove_item": Workflow("remove", CART),
    "swap_item": Workflow("swap", CART),
    "refine": Workflow("refine", CART),
    "clear_cart": Workflow("clear", CART),
    "checkout": Workflow("checkout", CART),
    # Look: read-only.
    "browse": Workflow("browse", READ),
    "recommend": Workflow("recommend", READ),
    "ask_price": Workflow("tell_price", READ, keeps_question=True),
    "ask_info": Workflow("tell_info", READ, keeps_question=True),
    "view_cart": Workflow("show_cart", READ, keeps_question=True),
    # After ordering
    "track_order": Workflow("track", READ, keeps_question=True),
    "cancel_order": Workflow("cancel", READ | {"cancel_order"}),
    # Remember
    "set_preferences": Workflow("set_preferences", CART),
    # Nothing: a command that is no request, such as "don't cancel it". See mood.py.
    "leave_as_is": Workflow("leave_as_is", READ, keeps_question=True),
    # Talk. "confirm" and "decline" arrive here only from the model, which is never enough: see answers.py.
    "greeting": Workflow("greet", NONE, keeps_question=True),
    "help": Workflow("greet", NONE, keeps_question=True),
    "confirm": Workflow("not_an_answer", NONE),
    "decline": Workflow("not_an_answer", NONE),
    "other": Workflow("not_understood", NONE),
}

# What a clear answer to each waiting question unlocks. Only here does place_order appear.
_PLACE = frozenset({"place_order", "view_cart", "preview_order", "get_menu"})  # an expired preview is shown again
ANSWER_TOOLS: dict[str, frozenset[str]] = {
    "purchase_confirmation": _PLACE,
    "high_value_confirmation": _PLACE,
    "budget_approval": CART,
    "replace_cart": CART,
    "resolve_conflict": CART,
    "choose_option": CART,
    "clarify": CART,
}


def tools_for(intent: Intent) -> frozenset[str]:
    """A question is read-only, whichever workflow answers it."""
    tools = WORKFLOWS[intent.intent].tools
    return tools & READ if intent.is_question else tools
