"""What Genie remembers, and for how long.

Every turn loads this from Postgres (conversations.state), works, and saves it back. Each part has its own lifetime:

- `chat`:    facts about the person ("I'm allergic to peanuts"). Lasts for the whole conversation.
- `order`:   wishes for this order ("under 300", "no paneer"). Ends when it is placed, cleared or started over.
- `pending`: the ONE question waiting for an answer. A yes only ever answers this question.

Saved preferences (diet, allergens, budget, address) are not copied here. They are read fresh from the profile on
every turn, and a conversation can never change them.
"""

from __future__ import annotations

from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from app.agent.intent import Diet
from app.commerce.rules import strictest
from app.models import Conversation

PendingKind = Literal[
    "purchase_confirmation",  # "Shall I place it?" after a preview
    "high_value_confirmation",  # the second yes above the high-value threshold
    "budget_approval",  # may this order go above the default budget?
    "replace_cart",  # may another restaurant's cart be replaced?
    "resolve_conflict",  # an item breaks a new rule or limit: swap or remove it?
    "choose_option",  # which of the listed dishes?
    "clarify",  # one missing detail: which item, how many, which restaurant, what limit
]
_CARD_WITH_BUTTONS = {"purchase_confirmation": "preview", "high_value_confirmation": "approval", "budget_approval": "approval",
                      "choose_option": "options"}
HISTORY_LENGTH = 6
ORDERS_REMEMBERED = 12


BEFORE_AN_ORDER = ("purchase_confirmation", "high_value_confirmation")  # a yes to these places the order


class Pending(BaseModel):
    id: str = Field(default_factory=lambda: uuid4().hex[:8])  # ties a button to this question only
    kind: PendingKind
    question: str = ""  # repeated after a side question
    data: dict[str, Any] = Field(default_factory=dict)

    @property
    def asks(self) -> str:
        """What a yes or a no is about. The question about a limit has its own words for no ("keep it")."""
        slot = self.data.get("slot")
        return slot if slot in ("limit", "order") else self.kind

    @property
    def dishes(self) -> list[dict[str, Any]]:
        """The dishes a yes would add or order. They are compared with the rules again before a yes counts."""
        dish = self.data.get("option") or self.data.get("dish")
        return self.data.get("items") or self.data.get("options") or ([dish] if dish else [])

    @property
    def total(self) -> int:
        """What the cart would cost after a yes, as far as this question knows it."""
        dish = self.data.get("option") if self.kind == "replace_cart" else None
        return self.data.get("total") or self.data.get("amount") or (dish["price"] * (self.data.get("quantity") or 1) if dish else 0)

    def quick_replies(self, cards: list[dict[str, Any]]) -> list[str]:
        """Buttons for the web app, given the cards of the same reply.

        A preview, an approval and a dish list have their own buttons on their card. A question that is repeated after a
        side question has no card, so it needs plain buttons.
        """
        if any(card["type"] == _CARD_WITH_BUTTONS.get(self.kind) for card in cards):
            return []
        if self.kind == "clarify" and not self.data.get("on_yes"):
            choices = self.data.get("choices", [])[:6]
            return [str(n) for n in range(1, len(choices) + 1)] if self.data.get("slot") == "order" else choices
        options = self.data.get("options", []) if self.kind == "choose_option" else []
        return [str(n) for n in range(1, len(options) + 1)][:6] if len(options) > 1 else ["Yes", "No"]


class ChatMemory(BaseModel):
    diet: Diet | None = None
    allergens: list[str] = Field(default_factory=list)
    unchecked: list[str] = Field(default_factory=list)  # told to us, but menus do not list it
    warned: list[str] = Field(default_factory=list)  # the user already knows that these can't be checked

    def add(self, other: ChatMemory) -> None:
        """Facts about the person only add up, so nothing told in one message can be lost to another."""
        self.diet = strictest(self.diet, other.diet)
        self.allergens = list(dict.fromkeys(self.allergens + other.allergens))
        self.unchecked = list(dict.fromkeys(self.unchecked + other.unchecked))


class OrderMemory(BaseModel):
    limit: int | None = None  # explicit spending limit: stays until the user states another one
    max_eta: int | None = None
    diet: Diet | None = None
    allergens: list[str] = Field(default_factory=list)
    avoid: list[str] = Field(default_factory=list)
    approved_budget: int | None = None  # the temporary approval above the default budget
    request: dict[str, Any] = Field(default_factory=dict)  # last food request: dish, cuisine, meal, spice
    compared: dict[str, Any] = Field(default_factory=dict)  # "cheaper", "less spicy": see policy.comparison
    restaurant: dict[str, str] | None = None  # {"id", "name"} last chosen or discussed
    suggested: list[str] = Field(default_factory=list)  # dish ids already shown
    previewed: bool = False  # a preview was shown, so show a new one after every edit

    def is_empty(self) -> bool:
        return not (self.limit or self.max_eta or self.diet or self.allergens or self.avoid)

    def ask_for(self, request: dict[str, Any]) -> None:
        """Remember a food request. "Cheaper" and "less spicy" were about the one before, so a different request ends them."""
        if request != self.request:
            self.request, self.compared = request, {}


class ConversationState(BaseModel):
    pending: Pending | None = None
    chat: ChatMemory = Field(default_factory=ChatMemory)
    order: OrderMemory = Field(default_factory=OrderMemory)
    focus: dict[str, Any] | None = None  # the dish "it" refers to, with "where": cart | offered
    last_options: list[dict[str, Any]] = Field(default_factory=list)
    cart: dict[str, Any] | None = None  # the cart as this chat saw it last, to understand words and to notice changes from elsewhere
    queue: list[dict[str, Any]] = Field(default_factory=list)  # steps that wait for the answer to `pending`
    placed: list[dict[str, Any]] = Field(default_factory=list)  # orders of this chat and active ones of other chats, oldest first: "my first order", "the dosa order"
    below: int | None = None  # the number in the user's last "under 300". The limit is kept as 299, and replies say 300
    last_order_id: str | None = None  # the placed order that "it" means
    current_intent: str | None = None
    history: list[dict[str, str]] = Field(default_factory=list)  # recent questions and their answers
    turns: int = 0

    def remember_placed(self, order: dict[str, Any]) -> None:
        """This order was placed or looked up, so "it" means this one in the next message."""
        self.last_order_id = order["order_id"]
        known = {name: order[name] for name in ("order_id", "restaurant_name", "placed_at")}
        known["items"] = [{"name": line["name"], "quantity": line["quantity"]} for line in order["items"]]
        if all(other["order_id"] != order["order_id"] for other in self.placed):
            self.placed = sorted([*self.placed, known], key=lambda one: one["placed_at"])[-ORDERS_REMEMBERED:]

    def note_answer(self, kind: str, answer: str) -> None:
        self.history = [*self.history, {"question": kind, "answer": answer}][-HISTORY_LENGTH:]

    def forget_order(self) -> None:
        """The order is finished or abandoned: its temporary wishes end with it. `chat` stays.

        The restaurant is not a wish. It is what "the same restaurant" and "another one" mean in the next message.
        """
        self.order = OrderMemory(restaurant=self.order.restaurant)
        self.pending, self.focus, self.cart = None, None, None
        self.last_options, self.queue = [], []


def cart_copy(cart: dict[str, Any]) -> dict[str, Any]:
    """What a chat keeps of the cart: the dishes to understand words with, and the limit, rules and version to notice changes."""
    keep = ("dish_id", "name", "quantity", "unit_price")
    return {
        "restaurant_id": cart.get("restaurant_id"), "restaurant_name": cart.get("restaurant_name"),
        "total": cart.get("total", 0), "items": [{k: line[k] for k in keep} for line in cart.get("items", [])],
        "limit": (cart.get("budget") or {}).get("spending_limit"), "rules": cart.get("order_rules") or {}, "version": cart.get("version"),
    }


def read_state(conversation: Conversation) -> ConversationState:
    try:
        return ConversationState.model_validate(conversation.state or {})
    except ValueError:
        return ConversationState()
