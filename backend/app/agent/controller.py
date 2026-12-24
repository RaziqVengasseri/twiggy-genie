"""Genie's hybrid workflow controller.

Per turn:
1. Deterministic fast path: if a question is pending and the user clearly says yes/no (or presses a button),
   execute or drop that one action. No model call.
2. Otherwise understand the message: one LLM call for structured intent extraction (falls back to the
   rule-based parser without a key or on failure). Deterministic parsing also runs, and hard constraints
   can only get stricter when the two are merged.
3. Python decides the workflow (ask vs act), calls MCP tools through the authenticated client, and builds
   the reply from tool results with templates. An optional second, bounded LLM call ranks already-safe
   candidates for qualitative requests ("light lunch"). Restaurant descriptions never reach the model.
4. Persist state, messages and usage.

The model never has authority over business or safety rules: those live in the MCP server and commerce
engine, and Genie additionally requires an explicit user yes before `place_order`.
"""

from __future__ import annotations

import difflib
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select

from app.agent.intent import (
    Intent,
    extract_with_llm,
    extract_with_rules,
    is_affirmative,
    is_negative,
    merge_intents,
)
from app.agent.llm import LlmClient, LlmUsage
from app.agent.mcp_client import ToolOutcome, TwiggyMCPClient
from app.agent.state import ConversationState, Pending, add_message, load_or_create, read_state
from app.auth.service import issue_agent_token
from app.commerce.context import UserContext, load_user_context
from app.config import get_settings
from app.db import session_scope
from app.logging_setup import get_logger
from app.models import Conversation, Dish

log = get_logger("agent")
Emit = Callable[[dict[str, Any]], Awaitable[None]]
_dish_vocab_cache: list[str] = []
_REDACT = {"confirmation_id", "high_value_approval_id", "budget_approval_id"}


def dish_vocabulary() -> list[str]:
    if not _dish_vocab_cache:
        with session_scope() as session:
            _dish_vocab_cache.extend(sorted(set(session.scalars(select(Dish.base_name)).all())))
    return _dish_vocab_cache


_dish_cuisine_cache: dict[str, str] = {}


def cuisine_of_dish(dish_query: str | None) -> str | None:
    """Static language knowledge (like the vocabulary): which cuisine a named dish belongs to.
    Used only to pick relevant alternatives; all ordering still goes through MCP."""
    if not dish_query:
        return None
    if not _dish_cuisine_cache:
        from app.models import Restaurant

        with session_scope() as session:
            rows = session.execute(
                select(Dish.base_name, Restaurant.cuisine).join(Restaurant, Restaurant.id == Dish.restaurant_id).distinct()
            ).all()
        _dish_cuisine_cache.update({name.lower(): cuisine for name, cuisine in rows})
    query = dish_query.lower()
    if query in _dish_cuisine_cache:
        return _dish_cuisine_cache[query]
    words = set(query.split())
    for name, cuisine in _dish_cuisine_cache.items():
        if words <= set(name.split()):
            return cuisine
    return None


def _money(value: int | None) -> str:
    return f"₹{value:,}" if value is not None else "-"


@dataclass
class TurnResult:
    conversation_id: str
    reply: str
    cards: list[dict[str, Any]] = field(default_factory=list)
    trace: list[dict[str, Any]] = field(default_factory=list)
    usage: dict[str, Any] = field(default_factory=dict)
    pending: str | None = None
    intent: dict[str, Any] | None = None


class GenieAgent:
    def __init__(self, asgi_app: Any, llm: LlmClient | None = None, *, mcp_mode: str | None = None):
        self.asgi_app = asgi_app
        self.llm = llm or LlmClient()
        self.mcp_mode = mcp_mode

    async def run_turn(
        self,
        user_id: str,
        text: str,
        *,
        conversation_id: str | None = None,
        action: str | None = None,
        emit: Emit | None = None,
    ) -> TurnResult:
        started = time.perf_counter()
        with session_scope() as session:
            conversation = load_or_create(session, user_id, conversation_id)
            conversation_id = conversation.id
            state = read_state(conversation)
            user = load_user_context(session, user_id)
            token = issue_agent_token(session, user_id)
            shown = text.strip() or {"confirm": "Yes, go ahead.", "decline": "No."}.get(action or "", "")
            add_message(session, conversation_id, "user", shown)
            if state.turns == 0 and shown:
                conversation.title = shown[:60]

        turn = _Turn(self, user, state, conversation_id, emit)
        try:
            async with TwiggyMCPClient(token, asgi_app=self.asgi_app, mode=self.mcp_mode) as client:
                turn.client = client
                await turn.handle(text.strip(), action)
        except Exception:  # a failure must never become an approval or an order
            log.exception("turn_failed conversation=%s", conversation_id)
            turn.reply_text = (
                "Sorry, something went wrong on my side and nothing was ordered. Your cart is unchanged by this "
                "message. Please try again."
            )
            turn.state.pending = None

        state.turns += 1
        usage = {
            "llm_calls": turn.llm_usage.calls,
            "input_tokens": turn.llm_usage.input_tokens,
            "output_tokens": turn.llm_usage.output_tokens,
            "llm_latency_ms": turn.llm_usage.latency_ms,
            "cost_usd": round(turn.llm_usage.cost_usd, 6),
            "llm_failures": turn.llm_usage.failures,
            "tool_calls": len(turn.trace),
            "latency_ms": int((time.perf_counter() - started) * 1000),
            "intent_source": turn.intent.source if turn.intent else "deterministic",
        }
        result = TurnResult(
            conversation_id=conversation_id,
            reply=turn.reply_text,
            cards=turn.cards,
            trace=turn.trace,
            usage=usage,
            pending=state.pending.kind if state.pending else None,
            intent=turn.intent.model_dump(exclude_none=True) if turn.intent else None,
        )
        with session_scope() as session:
            conversation = session.get(Conversation, conversation_id)
            assert conversation is not None
            conversation.state = state.model_dump(mode="json")
            add_message(session, conversation_id, "assistant", result.reply,
                        {"cards": result.cards, "trace": result.trace, "usage": usage})
        if emit:
            await turn.stream_text(result.reply)
            await emit({"type": "message", "text": result.reply, "cards": result.cards})
            await emit({"type": "done", "conversation_id": conversation_id, "usage": usage, "pending": result.pending})
        return result


class _Turn:
    """One turn's working memory and the workflow steps."""

    def __init__(self, agent: GenieAgent, user: UserContext, state: ConversationState, conversation_id: str, emit):
        self.agent = agent
        self.user = user
        self.state = state
        self.conversation_id = conversation_id
        self.emit = emit
        self.client: TwiggyMCPClient | None = None
        self.trace: list[dict[str, Any]] = []
        self.cards: list[dict[str, Any]] = []
        self.reply_text = ""
        self.llm_usage = LlmUsage()
        self.intent: Intent | None = None

    # ----------------------------------------------------------------------------- plumbing

    async def _emit(self, event: dict[str, Any]) -> None:
        if self.emit:
            await self.emit(event)

    async def stream_text(self, text: str) -> None:
        if not self.emit:
            return
        words = re.split(r"(\s+)", text)
        chunk = ""
        for piece in words:
            chunk += piece
            if len(chunk) >= 24:
                await self.emit({"type": "delta", "text": chunk})
                chunk = ""
        if chunk:
            await self.emit({"type": "delta", "text": chunk})

    async def call(self, tool: str, args: dict[str, Any] | None = None) -> ToolOutcome:
        assert self.client is not None
        shown_args = {k: ("•••" if k in _REDACT else v) for k, v in (args or {}).items() if v not in (None, [], False)}
        await self._emit({"type": "tool_call", "tool": tool, "args": shown_args})
        outcome = await self.client.call(tool, args)
        summary = _summarise(outcome)
        entry = {
            "tool": tool, "args": shown_args, "ok": outcome.ok, "error_code": outcome.error_code,
            "latency_ms": outcome.latency_ms, "summary": summary,
        }
        self.trace.append(entry)
        await self._emit({"type": "tool_result", **entry})
        if outcome.ok and tool in ("add_to_cart", "edit_cart", "view_cart") and "cart" in outcome.data:
            await self._emit({"type": "cart", "cart": outcome.data["cart"]})
        elif outcome.ok and tool == "view_cart":
            await self._emit({"type": "cart", "cart": outcome.data})
        elif outcome.ok and tool == "place_order" and outcome.data.get("status") in ("placed", "already_placed"):
            await self._emit({"type": "cart_cleared"})
        return outcome

    def say(self, text: str) -> None:
        self.reply_text = (self.reply_text + "\n\n" + text).strip() if self.reply_text else text

    def ask(self, question: str) -> None:
        """Exactly one clarifying question per turn."""
        self.say(question)

    # ----------------------------------------------------------------------------- entry point

    async def handle(self, text: str, action: str | None) -> None:
        pending = self.state.pending
        # 1. Deterministic fast path for answers to the pending question.
        if pending is not None:
            if action == "confirm" or (text and is_affirmative(text)):
                await self._resolve_pending(True)
                return
            if action == "decline" or (text and is_negative(text)):
                await self._resolve_pending(False)
                return
        elif action in ("confirm", "decline") or (text and (is_affirmative(text) or is_negative(text))):
            self.say("There's nothing waiting for your confirmation right now. What would you like to order?")
            return
        if not text:
            self.ask("What would you like to order?")
            return

        # 2. Understand the message (one model call at most).
        await self._emit({"type": "status", "text": "Understanding your request"})
        self.intent = await self._understand(text)
        intent = self.intent

        # A pending option list can be answered with "the second one" or a dish name.
        if pending is not None and pending.kind == "choose_option" and intent.option_index:
            await self._choose_option(intent.option_index, pending.data)
            return
        # Any other new instruction supersedes the pending question.
        self.state.pending = None
        await self._dispatch(intent)

    async def _understand(self, text: str) -> Intent:
        vocab = dish_vocabulary()
        rules_intent = extract_with_rules(text, vocab)
        if not self.agent.llm.enabled:
            return rules_intent
        context = {
            "pending_question": self.state.pending.kind if self.state.pending else None,
            "last_options": [o.get("name") for o in self.state.last_options][:5],
        }
        llm_intent, usage, error = await extract_with_llm(
            self.agent.llm, text, context, user_id=self.user.user_id, conversation_id=self.conversation_id
        )
        self.llm_usage.add(usage)
        if error:
            await self._emit({"type": "status", "text": "Model unavailable; using the built-in parser"})
        return merge_intents(llm_intent, rules_intent)

    async def _dispatch(self, intent: Intent) -> None:
        kind = intent.intent
        if kind in ("greeting", "help"):
            self.say(
                "Hi! Tell me what you'd like, for example \"a spicy veg dinner under ₹300\" or \"chicken biryani "
                f"for two\". I only show dishes that fit your {self.user.diet} diet"
                + (f" and avoid {', '.join(self.user.allergens)}" if self.user.allergens else "")
                + ", and I always ask before placing an order."
            )
        elif kind == "track_order":
            await self._track()
        elif kind == "cancel_order":
            await self._cancel()
        elif kind == "view_cart":
            await self._view_cart()
        elif kind == "clear_cart":
            await self._edit({"action": "clear"}, "Your cart is now empty.")
        elif kind == "checkout":
            await self._checkout()
        elif kind == "change_quantity":
            await self._change_quantity(intent)
        elif kind == "remove_item":
            await self._remove(intent)
        elif kind == "swap_item":
            await self._swap(intent)
        elif kind == "confirm":
            self.say("There's nothing waiting for your confirmation right now. What would you like to order?")
        elif kind == "decline":
            self.say("Okay. Tell me what you'd like instead.")
        elif kind == "add_item" and intent.option_index and self.state.last_options:
            await self._choose_option(intent.option_index, {"options": self.state.last_options,
                                                            "quantity": intent.quantity, "preview": True})
        elif kind in ("add_item", "order_food"):
            await self._order(intent, preview=(kind == "order_food"))
        else:
            self.ask(intent.clarifying_question or "What would you like to order: a particular dish, a cuisine, or a budget?")

    # ----------------------------------------------------------------------------- pending answers

    async def _resolve_pending(self, yes: bool) -> None:
        pending = self.state.pending
        assert pending is not None
        self.state.pending = None
        data = pending.data
        if not yes:
            messages = {
                "purchase_confirmation": "Okay, I haven't placed the order. Your cart is still there if you change your mind.",
                "high_value_confirmation": "Okay, I haven't placed the order.",
                "budget_approval": "Okay, I left your cart unchanged and kept your budget.",
                "replace_cart": "Okay, I kept your current cart.",
                "choose_option": "Okay. Tell me what you'd like instead.",
            }
            self.say(messages[pending.kind])
            return

        if pending.kind == "purchase_confirmation":
            await self._place(data["confirmation_id"], None)
        elif pending.kind == "high_value_confirmation":
            await self._place(data["confirmation_id"], data["approval_id"])
        elif pending.kind == "budget_approval":
            args = dict(data["args"], budget_approval_id=data["approval_id"])
            outcome = await self.call(data["tool"], args)
            if not outcome.ok:
                self.say(_friendly_error(outcome, "I couldn't apply that change"))
                return
            if outcome.data["status"] == "pending_approval":  # the cart moved on; ask about the new amount
                approval = outcome.data["approval"]
                self.state.pending = Pending(kind="budget_approval", data=dict(
                    data, approval_id=approval["approval_id"], amount=approval["amount"]))
                self.ask(f"The total is now {_money(approval['amount'])}. Approve that for this order? (yes/no)")
                return
            self.say(f"Approved {_money(data['amount'])} for this order only; your saved budget is unchanged.")
            await self._after_cart_change(outcome.data["cart"], data.get("preview", False), data.get("done_text"))
        elif pending.kind == "replace_cart":
            await self._add(data["option"], data["quantity"], data.get("limit"), data.get("preview", True),
                            replace_cart=True, alternatives=[])
        elif pending.kind == "choose_option":
            options = data.get("options", [])
            if len(options) == 1:
                await self._choose_option(1, data)
            else:
                self.state.pending = pending
                self.ask(f"Which one would you like? Reply with a number from 1 to {len(options)}.")

    async def _place(self, confirmation_id: str, approval_id: str | None) -> None:
        outcome = await self.call(
            "place_order", {"confirmation_id": confirmation_id, "high_value_approval_id": approval_id}
        )
        if not outcome.ok:
            if outcome.error_code in ("CONFIRMATION_EXPIRED", "CONFIRMATION_INVALIDATED"):
                await self._preview_and_ask("That preview was no longer valid, so here is a fresh one.")
                return
            self.say(_friendly_error(outcome, "I couldn't place the order"))
            return
        data = outcome.data
        if data["status"] == "needs_high_value_confirmation":
            approval = data["approval"]
            self.state.pending = Pending(
                kind="high_value_confirmation",
                data={"confirmation_id": confirmation_id, "approval_id": approval["approval_id"],
                      "total": approval["amount"]},
            )
            self.cards.append({"type": "approval", "kind": "high_value", "amount": approval["amount"]})
            self.ask(
                f"This order totals {_money(approval['amount'])}, which is above "
                f"{_money(get_settings().high_value_threshold)}. Please confirm once more: shall I place it? (yes/no)"
            )
            return
        order = data["order"]
        self.state.last_order_id = order["order_id"]
        self.state.in_order_flow = False
        self.state.active_limit = None
        self.cards.append({"type": "order", "order": order})
        prefix = "That order was already placed, so here it is again (no duplicate)." if data["status"] == "already_placed" else "Order placed!"
        self.say(
            f"{prefix} {order['restaurant_name']} has your order of {_items_text(order['items'])}. "
            f"Total {_money(order['total'])}. Estimated delivery in about {order['eta_minutes']} minutes. "
            "You can ask me to track it, or cancel it before the kitchen starts preparing."
        )

    # ----------------------------------------------------------------------------- ordering

    def _search_args(self, intent: Intent, quantity: int, limit: int | None) -> dict[str, Any]:
        args: dict[str, Any] = {"query": intent.dish_query, "cuisine": intent.cuisine, "limit": 8}
        if intent.meal_type == "dessert":
            args["cuisine"] = args["cuisine"] or "Desserts"
        elif intent.meal_type == "breakfast" and not intent.dish_query:
            args["query"] = "idli dosa upma vada"
        elif intent.meal_type == "snack" and not intent.dish_query and not intent.cuisine:
            args["cuisine"] = "Street Food"
        if intent.diet in ("veg", "jain", "vegan"):
            args["veg_only"] = True
        allergens = list(intent.allergens) + (["dairy", "egg"] if intent.diet == "vegan" else [])
        if allergens:
            args["exclude_allergens"] = allergens
        if limit:
            args["max_price"] = max(1, limit // max(1, quantity))
        if intent.max_eta_minutes:
            args["max_eta_minutes"] = intent.max_eta_minutes
        spice = intent.spice
        if spice == "spicy":
            args["min_spice"] = 3
        elif spice == "more_spicy":
            args["min_spice"] = 4
        elif spice == "mild":
            args["max_spice"] = 1
        elif spice == "less_spicy":
            args["max_spice"] = 2
        elif spice == "medium":
            args["min_spice"], args["max_spice"] = 2, 3
        return args

    async def _order(self, intent: Intent, *, preview: bool) -> None:
        if intent.is_vague and not intent.has_food_signal() and not intent.has_hard_constraints():
            self.ask(intent.clarifying_question or "What are you in the mood for: a particular dish, a cuisine, or a budget?")
            return
        if intent.diet == "jain" and self.user.diet != "jain":
            self.say("Noted: I'll treat this as a Jain request.")
        quantity = intent.quantity or 1
        if intent.max_total:
            self.state.active_limit = intent.max_total
        limit = intent.max_total or (self.state.active_limit if intent.intent == "add_item" else None)

        if intent.restaurant_name:
            await self._order_from_restaurant(intent, quantity, limit, preview)
            return

        args = self._search_args(intent, quantity, limit)
        if intent.dish_query:
            # A named dish must really be that dish: never silently substitute a partial match
            # (eval failure #12: "egg fried rice" for an egg-allergic user became "Schezwan Fried Rice").
            args["match_all_words"] = True
        outcome = await self.call("search_restaurants", args)
        if not outcome.ok:
            self.say(_friendly_error(outcome, "I couldn't search the menu"))
            return
        candidates = _flatten(outcome.data)
        if not candidates:
            await self._no_results(intent, outcome.data, args, quantity, limit, preview)
            return
        ranked = await self._rank(intent, candidates)
        await self._add(ranked[0], quantity, limit, preview, alternatives=ranked[1:4])

    async def _rank(self, intent: Intent, candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
        ranked = list(candidates)
        qualities = set(intent.qualities)
        if qualities & {"light", "healthy"}:
            ranked.sort(key=lambda c: (c["cuisine"] != "Healthy", c["spice_level"], c["prep_minutes"], -c["rating"]))
        elif intent.recommendation_requested or qualities & {"nice", "special", "tasty", "good"}:
            ranked.sort(key=lambda c: (-c["rating"], c["eta_minutes"] or 0))
        elif qualities & {"cheap"}:
            ranked.sort(key=lambda c: c["price"])
        elif qualities & {"quick"}:
            ranked.sort(key=lambda c: c["eta_minutes"] or 0)
        # Bounded extra reasoning: only for qualitative requests without a named dish, at most one call.
        qualitative = bool(qualities - {"double"}) or (intent.meal_type and not intent.dish_query)
        if qualitative and self.agent.llm.enabled and len(ranked) > 1:
            choice = await self._llm_choose(intent, ranked[:10])
            if choice is not None:
                ranked.remove(choice)
                ranked.insert(0, choice)
        return ranked

    async def _llm_choose(self, intent: Intent, options: list[dict[str, Any]]) -> dict[str, Any] | None:
        listing = [
            {k: o[k] for k in ("dish_id", "name", "cuisine", "price", "spice_level", "prep_minutes", "rating")}
            for o in options
        ]
        request = {
            "meal_type": intent.meal_type, "qualities": intent.qualities, "spice": intent.spice,
            "dish_query": intent.dish_query,
        }
        result = await self.agent.llm.complete_json(
            "Pick the single best dish for the request from the candidate list. Every candidate already satisfies "
            "the user's safety rules. Reply as JSON {\"dish_id\": \"...\", \"reason\": \"...\"}. Use only ids from "
            "the list.",
            f"Request: {request}\nCandidates: {listing}",
            purpose="reasoning", user_id=self.user.user_id, conversation_id=self.conversation_id,
        )
        self.llm_usage.add(result.usage)
        chosen = (result.data or {}).get("dish_id")
        return next((o for o in options if o["dish_id"] == chosen), None)  # ids outside the list are ignored

    async def _add(
        self,
        option: dict[str, Any],
        quantity: int,
        limit: int | None,
        preview: bool,
        *,
        replace_cart: bool = False,
        alternatives: list[dict[str, Any]],
    ) -> None:
        tried = [option] + list(alternatives)
        for candidate in tried:
            args = {"dish_id": candidate["dish_id"], "quantity": quantity, "max_total": limit,
                    "replace_cart": replace_cart}
            outcome = await self.call("add_to_cart", args)
            if not outcome.ok:
                if outcome.error_code == "CART_HAS_OTHER_RESTAURANT":
                    self.state.pending = Pending(kind="replace_cart", data={
                        "option": candidate, "quantity": quantity, "limit": limit, "preview": preview})
                    self.ask(
                        f"Your cart has items from another restaurant, and a cart holds one restaurant. Replace them "
                        f"with {quantity} × {candidate['name']} from {candidate['restaurant_name']}? (yes/no)"
                    )
                    return
                if outcome.error_code in ("SPENDING_LIMIT_EXCEEDED", "RESTAURANT_CLOSED", "DIET_VIOLATION",
                                          "ALLERGEN_VIOLATION", "INVALID_QUANTITY"):
                    continue  # try the next safe candidate
                self.say(_friendly_error(outcome, "I couldn't add that"))
                return
            data = outcome.data
            self.state.last_dish_id = candidate["dish_id"]
            added_text = (
                f"{quantity} × {candidate['name']} from {candidate['restaurant_name']} "
                f"({_money(candidate['price'])} each)"
            )
            if data["status"] == "pending_approval":
                approval = data["approval"]
                self.state.pending = Pending(kind="budget_approval", data={
                    "approval_id": approval["approval_id"], "amount": approval["amount"], "tool": "add_to_cart",
                    "args": args, "preview": preview, "done_text": f"Added {added_text}."})
                self.cards.append({"type": "approval", "kind": "budget", "amount": approval["amount"],
                                   "budget": self.user.default_budget})
                self.ask(
                    f"I found {added_text}. That brings your total to {_money(approval['amount'])}, above your "
                    f"default budget of {_money(self.user.default_budget)}. Approve {_money(approval['amount'])} "
                    "for this order only? (yes/no)"
                )
                return
            await self._after_cart_change(data["cart"], preview, f"Added {added_text}.")
            return
        self.say(
            "I couldn't add any of the matching dishes within your limits"
            + (f" (up to {_money(limit)})" if limit else "") + ". Try a different dish or a higher limit."
        )

    async def _after_cart_change(self, cart: dict[str, Any], preview: bool, done_text: str | None) -> None:
        if done_text:
            self.say(done_text)
        if (preview or self.state.in_order_flow) and cart.get("items"):
            await self._preview_and_ask(None)
            return
        self.cards.append({"type": "cart", "cart": cart})
        if cart.get("items"):
            self.say(f"Your cart total is {_money(cart['total'])}. Say \"checkout\" when you're ready to review the order.")

    async def _preview_and_ask(self, prefix: str | None) -> None:
        outcome = await self.call("preview_order")
        if not outcome.ok:
            self.say(_friendly_error(outcome, "I couldn't prepare the order preview"))
            return
        p = outcome.data
        self.state.pending = Pending(kind="purchase_confirmation", data={
            "confirmation_id": p["confirmation_id"], "total": p["total"], "high_value": p["high_value"]})
        self.state.in_order_flow = True
        card = {k: v for k, v in p.items() if k not in ("confirmation_id", "instructions")}
        self.cards.append({"type": "preview", "preview": card})
        if prefix:
            self.say(prefix)
        extra = (
            f" Because it's above {_money(get_settings().high_value_threshold)}, I'll ask you to confirm twice."
            if p["high_value"] else ""
        )
        self.ask(
            f"Here's your order from {p['restaurant_name']}: {_items_text(p['items'])}. Total {_money(p['total'])}, "
            f"arriving in about {p['eta_minutes']} minutes at {p['delivery_address']}.{extra} "
            "Shall I place it? (yes/no)"
        )

    async def _no_results(self, intent, data, args, quantity, limit, preview) -> None:
        excluded = data.get("excluded", {})
        what = intent.dish_query or (f"{intent.cuisine} food" if intent.cuisine else "that")
        allergen_names = ", ".join(sorted(set(self.user.allergens) | set(intent.allergens))) or "your allergens"
        if excluded.get("allergens") and (intent.dish_query or intent.cuisine):
            reason = f"Every {what} available near you contains {allergen_names}, so I won't add it."
        elif excluded.get("diet") and (intent.dish_query or intent.cuisine):
            reason = f"The {what} options near you don't fit your {self.user.diet} diet, so I won't add them."
        elif excluded.get("price") or excluded.get("eta") or excluded.get("spice"):
            reason = f"Nothing matching {what} fits all your limits (budget, delivery time or spice)."
        elif intent.dish_query or intent.cuisine:
            reason = f"No open restaurant in {self.user.city} serves {what} right now."
        else:
            reason = "I couldn't find anything that fits all of that."
        self.say(reason)
        # Offer safe alternatives, relaxing one wish at a time while keeping every safety rule and limit:
        # 1) similar dishes (partial word match), 2) same cuisine, 3) anything that fits.
        attempts = []
        if args.get("match_all_words") and len((intent.dish_query or "").split()) > 1:
            attempts.append({k: v for k, v in args.items() if k != "match_all_words"})
        no_query = {k: v for k, v in args.items() if k not in ("query", "match_all_words")}
        if intent.dish_query and not no_query.get("cuisine") and cuisine_of_dish(intent.dish_query):
            no_query = dict(no_query, cuisine=cuisine_of_dish(intent.dish_query))  # same cuisine as the dish asked for
        if intent.dish_query and no_query.get("cuisine"):
            attempts.append(no_query)
        attempts.append({k: v for k, v in no_query.items() if k != "cuisine"})
        options: list[dict[str, Any]] = []
        for relaxed in attempts:
            outcome = await self.call("search_restaurants", relaxed)
            options = _flatten(outcome.data)[:3] if outcome.ok else []
            if options:
                break
        if not options:
            self.say("I couldn't find a safe alternative within your limits either. Try another dish or budget.")
            return
        self._offer_options(options, quantity, limit, preview, "Would you like one of these instead?")

    def _offer_options(self, options, quantity, limit, preview, question: str) -> None:
        self.state.last_options = options
        self.state.pending = Pending(kind="choose_option", data={
            "options": options, "quantity": quantity, "limit": limit, "preview": preview})
        self.cards.append({"type": "options", "options": options})
        lines = "\n".join(
            f"{i}. {o['name']} from {o['restaurant_name']}: {_money(o['price'])}, about {o['eta_minutes']} min"
            for i, o in enumerate(options, 1)
        )
        self.ask(f"{question}\n{lines}\nReply with a number, or tell me something else.")

    async def _choose_option(self, index: int, data: dict[str, Any]) -> None:
        options = data.get("options") or self.state.last_options
        if not options:
            self.ask("Which dish would you like?")
            return
        position = len(options) if index == -1 else index
        if not 1 <= position <= len(options):
            self.state.pending = Pending(kind="choose_option", data=data)
            self.ask(f"Please pick a number from 1 to {len(options)}.")
            return
        self.state.pending = None
        quantity = data.get("quantity") or 1
        await self._add(options[position - 1], quantity, data.get("limit"), data.get("preview", True), alternatives=[])

    async def _order_from_restaurant(self, intent: Intent, quantity: int, limit: int | None, preview: bool) -> None:
        wanted = intent.restaurant_name or ""
        outcome = await self.call("search_restaurants", {"query": wanted, "include_closed": True, "limit": 20})
        found = [m["restaurant"] for m in (outcome.data.get("results", []) if outcome.ok else [])]
        exact = [r for r in found if _norm(r["name"]) == _norm(wanted) or r["id"].lower() == wanted.lower()]
        if not exact:
            close = difflib.get_close_matches(wanted.lower(), [r["name"].lower() for r in found], n=2, cutoff=0.4)
            names = [next(r["name"] for r in found if r["name"].lower() == c) for c in close]
            suggestion = f" Did you mean {' or '.join(names)}?" if names else " Could you check the name?"
            self.ask(f"I couldn't find a restaurant called \"{wanted}\" in {self.user.city}.{suggestion}")
            return
        restaurant = exact[0]
        if not restaurant["is_open"]:
            self.say(f"{restaurant['name']} is closed right now, so it can't take orders.")
            return
        menu = await self.call("get_menu", {"restaurant_id": restaurant["id"]})
        if not menu.ok:
            self.say(_friendly_error(menu, "I couldn't open that menu"))
            return
        dishes = [d for d in menu.data["dishes"] if d["allowed_for_user"]]
        if intent.dish_query:
            words = set(intent.dish_query.lower().split())
            dishes = [d for d in dishes if words & set(d["name"].lower().split())] or dishes
        if limit:
            dishes = [d for d in dishes if d["price"] * quantity <= limit]
        if not dishes:
            self.say(f"Nothing at {restaurant['name']} fits your diet, allergies and limits.")
            return
        dishes.sort(key=lambda d: (-d["rating"], d["price"]))
        options = [_option(d, restaurant) for d in dishes]
        self.say(f"Here's the top-rated dish at {restaurant['name']} that suits you.")
        await self._add(options[0], quantity, limit, preview, alternatives=options[1:3])

    # ----------------------------------------------------------------------------- cart edits

    async def _cart(self) -> dict[str, Any] | None:
        outcome = await self.call("view_cart")
        return outcome.data if outcome.ok else None

    def _resolve_line(self, cart: dict[str, Any], reference: str | None) -> dict[str, Any] | None | str:
        lines = cart.get("items", [])
        if not lines:
            return None
        if reference and reference.lower() not in ("it", "that", "this", "them", "one"):
            ref_words = set(re.findall(r"[a-z]+", reference.lower())) - {"the", "a", "my", "one"}
            matches = [ln for ln in lines if ref_words & set(re.findall(r"[a-z]+", ln["name"].lower()))]
            if len(matches) == 1:
                return matches[0]
            if len(matches) > 1:
                return "ambiguous"
        if self.state.last_dish_id:
            for line in lines:
                if line["dish_id"] == self.state.last_dish_id:
                    return line
        if len(lines) == 1:
            return lines[0]
        return "ambiguous"

    async def _change_quantity(self, intent: Intent) -> None:
        cart = await self._cart()
        if not cart or not cart.get("items"):
            self.ask("Your cart is empty, so I'm not sure what to change. What would you like to order?")
            return
        line = self._resolve_line(cart, intent.target_reference)
        if line in (None, "ambiguous"):
            names = ", ".join(item["name"] for item in cart["items"])
            self.ask(f"Which item should I change: {names}?")
            return
        quantity = intent.quantity
        if quantity is None and "double" in intent.qualities:
            quantity = line["quantity"] * 2
        if quantity is None:
            self.ask(f"How many {line['name']} would you like?")
            return
        await self._edit({"action": "set_quantity", "dish_id": line["dish_id"], "quantity": quantity},
                         f"Updated {line['name']} to {quantity}.")

    async def _remove(self, intent: Intent) -> None:
        cart = await self._cart()
        if not cart or not cart.get("items"):
            self.say("Your cart is already empty.")
            return
        line = self._resolve_line(cart, intent.target_reference)
        if line in (None, "ambiguous"):
            self.ask("Which item should I remove: " + ", ".join(item["name"] for item in cart["items"]) + "?")
            return
        await self._edit({"action": "remove", "dish_id": line["dish_id"]}, f"Removed {line['name']}.")

    async def _swap(self, intent: Intent) -> None:
        cart = await self._cart()
        if not cart or not cart.get("items"):
            self.ask("Your cart is empty, so there's nothing to swap. What would you like to order?")
            return
        line = self._resolve_line(cart, intent.target_reference)
        if line in (None, "ambiguous"):
            self.ask("Which item should I swap: " + ", ".join(item["name"] for item in cart["items"]) + "?")
            return
        menu = await self.call("get_menu", {"restaurant_id": cart["restaurant_id"]})
        if not menu.ok:
            self.say(_friendly_error(menu, "I couldn't open the menu"))
            return
        current_base = re.sub(r"\s+\((?:Combo|Large|Regular|Special)\)$", "", line["name"])
        candidates = [
            d for d in menu.data["dishes"]
            if d["allowed_for_user"] and d["id"] != line["dish_id"] and not d["name"].startswith(current_base)
        ]
        spice = intent.spice
        if spice in ("less_spicy", "mild"):
            ceiling = 1 if spice == "mild" else line["spice_level"] - 1
            candidates = [d for d in candidates if d["spice_level"] <= ceiling]
        elif spice in ("spicy", "more_spicy"):
            candidates = [d for d in candidates if d["spice_level"] > line["spice_level"]]
        if intent.dish_query:
            words = set(intent.dish_query.lower().split())
            named = [d for d in candidates if words & set(d["name"].lower().split())]
            candidates = named
        limit = self.state.active_limit
        if limit:
            others = cart["total"] - line["line_total"]
            candidates = [d for d in candidates if others + d["price"] * line["quantity"] <= limit]
        if not candidates:
            self.say(
                f"I couldn't find a suitable swap for {line['name']} at {cart['restaurant_name']} that fits your "
                "diet, allergies and limits, so I left your cart as it is."
            )
            return
        candidates.sort(key=lambda d: (abs(d["price"] - line["unit_price"]), -d["rating"]))
        new = candidates[0]
        await self._edit(
            {"action": "replace", "dish_id": line["dish_id"], "new_dish_id": new["id"], "quantity": line["quantity"]},
            f"Swapped {line['name']} (spice {line['spice_level']}) for {new['name']} (spice {new['spice_level']}).",
        )
        self.state.last_dish_id = new["id"]

    async def _edit(self, args: dict[str, Any], done_text: str) -> None:
        if self.state.active_limit and args.get("action") in ("set_quantity", "replace"):
            args = dict(args, max_total=self.state.active_limit)
        outcome = await self.call("edit_cart", args)
        if not outcome.ok:
            self.say(_friendly_error(outcome, "I couldn't change the cart"))
            return
        data = outcome.data
        if data["status"] == "pending_approval":
            approval = data["approval"]
            self.state.pending = Pending(kind="budget_approval", data={
                "approval_id": approval["approval_id"], "amount": approval["amount"], "tool": "edit_cart",
                "args": args, "preview": self.state.in_order_flow, "done_text": done_text})
            self.cards.append({"type": "approval", "kind": "budget", "amount": approval["amount"],
                               "budget": self.user.default_budget})
            self.ask(
                f"That would bring your total to {_money(approval['amount'])}, above your default budget of "
                f"{_money(self.user.default_budget)}. Approve {_money(approval['amount'])} for this order only? (yes/no)"
            )
            return
        if args.get("action") == "clear":
            self.state.in_order_flow = False
            self.state.active_limit = None
        await self._after_cart_change(data["cart"], False, done_text)

    async def _view_cart(self) -> None:
        cart = await self._cart()
        if cart is None:
            self.say("I couldn't load your cart right now.")
            return
        self.cards.append({"type": "cart", "cart": cart})
        if not cart.get("items"):
            self.say("Your cart is empty. What would you like to order?")
        else:
            self.say(f"Your cart from {cart['restaurant_name']}: {_items_text(cart['items'])}. Total {_money(cart['total'])}.")

    async def _checkout(self) -> None:
        cart = await self._cart()
        if not cart or not cart.get("items"):
            self.ask("Your cart is empty. What would you like to order?")
            return
        await self._preview_and_ask(None)

    async def _track(self) -> None:
        outcome = await self.call("track_order", {"order_id": self.state.last_order_id})
        if not outcome.ok:
            self.say("You don't have any orders yet." if outcome.error_code == "ORDER_NOT_FOUND"
                     else _friendly_error(outcome, "I couldn't track the order"))
            return
        order = outcome.data
        self.state.last_order_id = order["order_id"]
        self.cards.append({"type": "order", "order": order})
        status = order["status"].replace("_", " ").lower()
        if order["status"] in ("DELIVERED", "CANCELLED"):
            self.say(f"Your order from {order['restaurant_name']} is {status}.")
        else:
            self.say(f"Your order from {order['restaurant_name']} is {status}. About {order['minutes_remaining']} minutes to go.")

    async def _cancel(self) -> None:
        order_id = self.state.last_order_id
        if not order_id:
            latest = await self.call("track_order", {})
            if not latest.ok:
                self.say("You don't have an order to cancel.")
                return
            order_id = latest.data["order_id"]
        outcome = await self.call("cancel_order", {"order_id": order_id})
        if not outcome.ok:
            self.say(_friendly_error(outcome, "I couldn't cancel the order"))
            return
        self.cards.append({"type": "order", "order": outcome.data})
        self.say(f"Done: your order from {outcome.data['restaurant_name']} is cancelled.")


# --------------------------------------------------------------------------- helpers


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _option(dish: dict[str, Any], restaurant: dict[str, Any]) -> dict[str, Any]:
    return {
        "dish_id": dish["id"], "name": dish["name"], "price": dish["price"], "spice_level": dish["spice_level"],
        "veg_type": dish["veg_type"], "allergens": dish["allergens"], "prep_minutes": dish["prep_minutes"],
        "rating": dish["rating"], "eta_minutes": dish.get("eta_minutes"), "restaurant_id": restaurant["id"],
        "restaurant_name": restaurant["name"], "cuisine": restaurant["cuisine"],
    }


def _flatten(search: dict[str, Any]) -> list[dict[str, Any]]:
    """Interleave restaurants so the top options come from different places."""
    per_restaurant = [[_option(d, m["restaurant"]) for d in m["dishes"]] for m in search.get("results", [])]
    flat: list[dict[str, Any]] = []
    depth = max((len(x) for x in per_restaurant), default=0)
    for i in range(depth):
        for dishes in per_restaurant:
            if i < len(dishes):
                flat.append(dishes[i])
    return flat


def _items_text(items: list[dict[str, Any]]) -> str:
    return ", ".join(f"{i['quantity']} × {i['name']}" for i in items)


def _summarise(outcome: ToolOutcome) -> str:
    if not outcome.ok:
        return f"{outcome.error_code}: {outcome.error_message}"[:160]
    d = outcome.data
    if outcome.name == "search_restaurants":
        return f"{d.get('total_matching_dishes', 0)} matching dishes in {len(d.get('results', []))} restaurants"
    if outcome.name == "get_menu":
        allowed = sum(1 for x in d.get("dishes", []) if x.get("allowed_for_user"))
        return f"{d['restaurant']['name']}: {allowed} of {len(d.get('dishes', []))} dishes allowed for you"
    if outcome.name in ("add_to_cart", "edit_cart"):
        return f"{d.get('status')}; cart total ₹{d.get('cart', {}).get('total')}"
    if outcome.name == "view_cart":
        return f"{d.get('item_count', 0)} items, total ₹{d.get('total')}"
    if outcome.name == "preview_order":
        return f"preview ready, total ₹{d.get('total')}, ETA {d.get('eta_minutes')} min"
    if outcome.name == "place_order":
        return str(d.get("status"))
    if outcome.name in ("track_order", "cancel_order"):
        return str(d.get("status"))
    return "ok"


def _friendly_error(outcome: ToolOutcome, prefix: str) -> str:
    return f"{prefix}: {outcome.error_message or outcome.error_code}"
