"""One turn's working memory, and the only door to the MCP tools.

The workflow steps (ordering.py, cart_edits.py, enquiries.py) are written as methods on this object, so they share
one cart copy, one set of active rules, one reply and one permission check.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from app.agent import policy
from app.agent.intent import Intent, strictest
from app.agent.llm import LlmUsage
from app.agent.mcp_client import ToolOutcome, TwiggyMCPClient
from app.agent.replies import line_as_option, money, summarise
from app.agent.state import ConversationState, Pending
from app.agent.vocabulary import names_match, size_of, words_of
from app.agent.workflows import NONE
from app.commerce.context import UserContext

if TYPE_CHECKING:
    from app.agent.controller import GenieAgent

Emit = Callable[[dict[str, Any]], Awaitable[None]]
_HIDDEN_ARGS = {"confirmation_id", "high_value_approval_id", "budget_approval_id"}
WHAT_NEXT = "What would you like to order?"
PROPOSALS = ("budget_approval", "replace_cart")  # a dish the user asked for is waiting for permission


class ToolNotAllowed(RuntimeError):
    """A step tried a tool its workflow does not have. The turn stops and nothing is changed."""


class Turn:
    def __init__(self, agent: GenieAgent, user: UserContext, state: ConversationState, conversation_id: str,
                 emit: Emit | None):
        self.agent = agent
        self.user = user
        self.state = state
        self.conversation_id = conversation_id
        self.emit_event = emit
        self.client: TwiggyMCPClient | None = None
        self.trace: list[dict[str, Any]] = []
        self.cards: list[dict[str, Any]] = []
        self.reply_text = ""
        self.llm_usage = LlmUsage()
        self.intent: Intent | None = None
        self.allowed: frozenset[str] = NONE  # tools of the running workflow
        self.cart_now: dict[str, Any] | None = None  # the cart as a tool returned it last in this turn
        self.asked_dish: dict[str, Any] | None = None  # the message before asked about this dish, which is not in the cart
        self.previous: Pending | None = None  # the question this message replaced instead of answering
        self.more_to_come = False  # more steps of the same message follow, so hold the preview back
        self.preview_due = False
        self.open_limit: Intent | None = None  # "add a vada under 500" with food in the cart: a limit for the vada or for everything?
        self.home: str | None = None  # restaurant of a dish that is still waiting for approval: look there first
        self.reason_given = False  # already said why a dish was refused
        self.asked = False  # this turn already ends with a question
        self.settled = False  # the waiting question was dropped on purpose
        self.other_script = False  # the message has letters of another script, which the rules can't read
        self.no_rush = False  # "let me think": the question waits, but it is not repeated
        self.new_rules = False  # this message brought a diet or allergy that was not known before
        self.noted: list[str] = []  # new rules this reply has already confirmed
        self.noted_at = 0  # where the reply stands after confirming them
        self.model_read = False  # at most one reading by the model per turn
        self.menus: dict[str, dict[str, Any]] = {}  # menus read in this turn

    @property
    def rules(self) -> policy.ActiveRules:
        return policy.active_rules(self.user, self.state)

    # ------------------------------------------------------------------------- tools

    async def emit(self, event: dict[str, Any]) -> None:
        if self.emit_event:
            await self.emit_event(event)

    async def stream_text(self, text: str) -> None:
        chunk = ""
        for piece in re.split(r"(\s+)", text):
            chunk += piece
            if len(chunk) >= 24:
                await self.emit({"type": "delta", "text": chunk})
                chunk = ""
        if chunk:
            await self.emit({"type": "delta", "text": chunk})

    async def call(self, tool: str, args: dict[str, Any] | None = None) -> ToolOutcome:
        if tool not in self.allowed:
            raise ToolNotAllowed(f"{tool} is not part of this workflow")
        assert self.client is not None
        shown = {k: ("•••" if k in _HIDDEN_ARGS else v) for k, v in (args or {}).items() if v not in (None, [], False)}
        await self.emit({"type": "tool_call", "tool": tool, "args": shown})
        outcome = await self.client.call(tool, args)
        entry = {"tool": tool, "args": shown, "ok": outcome.ok, "error_code": outcome.error_code,
                 "latency_ms": outcome.latency_ms, "summary": summarise(outcome)}
        self.trace.append(entry)
        await self.emit({"type": "tool_result", **entry})
        if outcome.ok and tool in ("add_to_cart", "edit_cart", "view_cart"):
            cart = outcome.data.get("cart", outcome.data)
            self.state.cart, self.cart_now = _copy(cart), cart
            await self.emit({"type": "cart", "cart": cart})
        elif outcome.ok and tool == "place_order" and outcome.data.get("order"):
            await self.emit({"type": "cart_cleared"})
        return outcome

    async def read_cart(self) -> dict[str, Any] | None:
        outcome = await self.call("view_cart")
        return outcome.data if outcome.ok else None

    async def cart_in_progress(self) -> dict[str, Any] | None:
        """The real cart if this conversation has put something in it. The user may have edited it on the page."""
        if not (self.state.cart or {}).get("items"):
            return None
        cart = await self.read_cart()
        return cart if cart and cart.get("items") else None

    async def read_menu(self, restaurant_id: str) -> dict[str, Any] | None:
        if restaurant_id not in self.menus:
            outcome = await self.call("get_menu", {"restaurant_id": restaurant_id})
            if not outcome.ok:
                return None
            self.menus[restaurant_id] = outcome.data
        return self.menus[restaurant_id]

    # ------------------------------------------------------------------------- talking

    def say(self, text: str) -> None:
        self.reply_text = f"{self.reply_text}\n\n{text}".strip()

    def ask(self, question: str, pending: Pending | None = None, *, again: str | None = None) -> None:
        """End with one question. `pending` says what an answer will do; `again` is the wording for repeating it."""
        self.say(question)
        self.asked = True
        if pending is not None:
            pending.question = again or question
            self.state.pending = pending

    def limit_text(self, limit: int) -> str:
        """The user's own number. "Under 300" is kept as 299, but nobody said 299."""
        return money(limit + 1 if self.state.below == limit + 1 else limit)

    def over(self, amount: int, limit: int, name: str = "") -> str:
        """"above ₹250", or "not under ₹300" if the user wants less than 300 and it is exactly 300."""
        return f"{'not under' if amount == self.state.below == limit + 1 else 'above'} {name}{self.limit_text(limit)}"

    def left_text(self, limit: int, total: int) -> str:
        left = max(limit - total, 0)
        return f"less than {money(left + 1)}" if self.state.below == limit + 1 else money(left)

    def outdated(self, waiting: Pending | None) -> bool:
        """Would a yes to this question break a rule or a limit that the user gave after it was asked?"""
        limit = self.state.order.limit
        return waiting is not None and (any(self.rules.problems(dish) for dish in waiting.dishes)
                                        or bool(limit and waiting.total > limit))

    def repeat_question(self) -> bool:
        """After a side question, return to the one that is still waiting."""
        waiting = self.state.pending
        if waiting is None or not waiting.question:
            return False
        if not self.more_to_come and not self.outdated(waiting):  # otherwise a different question follows
            self.say(waiting.question)
        return True

    def keep_waiting(self, note: str | None = None) -> bool:
        """This message changed nothing, so the question before it still stands."""
        if self.previous is None:
            return False
        if note:
            self.say(note)
        self.state.pending = self.previous
        return self.repeat_question()

    def proposed(self) -> dict[str, Any] | None:
        """The dish that waits for permission (a budget or another restaurant's cart), if there is one."""
        waiting = self.previous
        return waiting.data if waiting and waiting.kind in PROPOSALS and waiting.data.get("option") else None

    # ------------------------------------------------------------------------- memory

    def note(self, news: list[str], *, chat: bool = False) -> None:
        """Confirm new rules once per reply, with how long they count."""
        news = [label for label in news if label not in self.noted]
        if news:
            self.noted += news
            self.say(f"Noted for this chat: {', '.join(news)}. To save it for next time, add it to your Profile page." if chat
                     else f"Noted for this order: {', '.join(news)}.")

    def remember_rules(self, intent: Intent) -> None:
        """Store diet and allergies: about the person (this chat) or about this order. They only get stricter."""
        chat, order = self.state.chat, self.state.order
        chat.allergens = policy.unique(chat.allergens, intent.my_allergens)
        chat.diet = strictest(chat.diet, intent.my_diet)
        chat.unchecked = policy.unique(chat.unchecked, intent.unchecked)
        if intent.intent in ("ask_price", "ask_info"):
            return  # "does it have dairy?" asks about an allergen, it does not forbid one
        order.allergens = policy.unique(order.allergens, [a for a in intent.allergens if a not in intent.my_allergens])
        order.diet = strictest(order.diet, intent.diet if intent.diet != intent.my_diet else None)
        if any(diet != "nonveg" for diet in self.rules.diets):
            order.request.pop("diet", None)  # "non-veg" was a wish, and it ends when a stricter diet applies

    def remember_tastes(self, intent: Intent) -> None:
        """Store "no paneer" for this order."""
        order = self.state.order
        if intent.intent in ("ask_price", "ask_info"):
            return
        order.avoid = policy.unique(order.avoid, intent.avoid_dishes)
        # A taste, unlike an allergy, ends when the user asks for that very food.
        wanted_now = [w for w in order.avoid if intent.dish_query and words_of(w) <= words_of(intent.dish_query)
                      and w not in intent.avoid_dishes]
        if wanted_now:
            order.avoid = [w for w in order.avoid if w not in wanted_now]
            self.say(f"Earlier you asked to avoid {' and '.join(wanted_now)}. I've dropped that, because you're asking for it now.")

    def wish_again(self) -> dict[str, Any]:
        """The last food request as Intent fields, including "cheaper": a new search has no dish to compare with."""
        order = self.state.order
        cap = order.compared.get("price_below")
        return order.request | ({"max_total": int(cap) - 1, "limit_scope": "item"} if order.request and cap else {})

    def focus_on(self, dish: dict[str, Any], where: str) -> None:
        """What "it" means from now on: a cart item, or a dish that was only shown."""
        self.state.focus = dict(dish, where=where)
        if dish.get("restaurant_id"):
            self.state.order.restaurant = {"id": dish["restaurant_id"], "name": dish["restaurant_name"]}
        if where == "cart":
            policy.settle(self.state.order, dish)

    async def now_about(self, intent: Intent) -> None:
        """"How much is the dosa?" - "remove it": "it" is the dish of that question, and no longer the one that was added last."""
        name = intent.dish_query if intent.dish_query and not intent.other_items else intent.avoid_dishes[0] if len(intent.avoid_dishes) == 1 else None
        lines = [line for line in (self.state.cart or {}).get("items", []) if name and names_match(line["name"], name) and intent.size in (None, size_of(line["name"]))]
        cart = (self.cart_now or await self.cart_in_progress()) if lines else None
        if cart:
            full = [line for line in cart["items"] if line["dish_id"] == lines[0]["dish_id"]]
            self.state.focus = dict(line_as_option(full[0], cart), where="cart") if full and len(lines) == 1 else None

    def note_shown(self, options: list[dict[str, Any]]) -> None:
        self.state.order.suggested = policy.unique(self.state.order.suggested, [o["dish_id"] for o in options])[-40:]


def _copy(cart: dict[str, Any]) -> dict[str, Any]:
    keep = ("dish_id", "name", "quantity", "unit_price")
    return {
        "restaurant_id": cart.get("restaurant_id"), "restaurant_name": cart.get("restaurant_name"),
        "total": cart.get("total", 0), "items": [{k: line[k] for k in keep} for line in cart.get("items", [])],
    }
