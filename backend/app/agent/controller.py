"""Genie's conversation controller: one message in, one reply out.

Per turn:
1. If a question is waiting and the message is a clear yes, no or choice, resolve exactly that question. Code reads
   the answer (answers.py), so no model is involved in consent.
2. Otherwise read the message into an Intent: rules always, plus one model call when the rules are not sure.
3. Remember what it says about the person or this order (state.py), then run the one workflow for that intent with
   only that workflow's tools (workflows.py). Steps live in ordering.py, cart_edits.py, enquiries.py and talk.py.
4. If a new diet or allergy makes the waiting question unsafe, ask a different one. A yes is checked for this again.
5. Save state, messages and usage.

The model never has authority over business or safety rules: those live in code here, and again in the MCP server.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent import policy, topics, vocabulary
from app.agent.answers import classify_answer
from app.agent.cart_edits import PRONOUNS
from app.agent.intent import Intent, ItemWish, extract_with_llm, merge_intents
from app.agent.llm import LlmClient
from app.agent.mcp_client import TwiggyMCPClient
from app.agent.mood import ANOTHER_SCRIPT
from app.agent.parser import extract_with_rules, normalise, split_clauses, split_commands
from app.agent.replies import friendly_error, items_text, join_words, money
from app.agent.state import (
    BEFORE_AN_ORDER,
    ChatMemory,
    ConversationState,
    OrderMemory,
    Pending,
    add_message,
    load_or_create,
    read_state,
)
from app.agent.talk import TalkSteps
from app.agent.turn import PROPOSALS, WHAT_NEXT, Emit
from app.agent.vocabulary import base_name, names_match, size_of
from app.agent.workflows import ANSWER_TOOLS, CART, READ, WORKFLOWS, tools_for
from app.auth.service import issue_agent_token
from app.commerce.context import UserContext, load_user_context
from app.db import in_session
from app.logging_setup import get_logger
from app.models import Cart, Conversation

log = get_logger("agent")
MAX_COMMANDS = 5
_CHANGE_IT = re.compile(r"\b(?:raise|increase|change|set|update|extend) (?:it|that)\b|\b(?:new|different|higher|bigger|another|other) one\b")
_GIVES_AN_ORDER = re.compile(r"\b(?:order|add|get|give|bring|send|show|find|want|would like|checkout|cancel|remove|track)\b", re.IGNORECASE)
_LEAVE_IT_OUT = re.compile(r"\W*(?:(?:actually|ok|okay|please|oh|wait|and|but|sorry|hmm)\W+)*(?:no|skip|leave out|omit|without|minus|exclude|except|hold|(?:i'm |i am |we're |we are )?not having)\b(?! more\b)", re.IGNORECASE)
_POLITE_WORDS = re.compile(r"[^a-z() ]+|\b(?:please|pls|thanks|thank you|now|any ?more|after all|the|my|any)\b")
_LIKES = re.compile(  # a taste, not an order: "I like dosas", "I'm vegetarian and I prefer mild food", "I'm not a fan of spicy food"
    r"\W*(?:(?:oh|ok|okay|and|well|hmm|yes|so|also)\W+)*(?:(?:i'm|i am|we're|we are) (?!not\b)[a-z -]{3,30}?(?:[,.;]| and\b| but\b)+\W*(?:and |but )?)?(?:"
    r"(?:i|we) (?:really |quite |do |just |usually |normally |generally |mostly |always |only )*(?:(?:don't|do not) (?:really |usually )?)?(?:like|love|enjoy|adore|prefer|eat|hate) (?!to\b)|"
    r"(?:i'm|i am|we're|we are) (?:not )?(?:really )?(?:a |an )?(?:big |huge |great )?(?:fans? of|into) )", re.IGNORECASE)
_MAKE_IT = re.compile(r"(?:please |just |also )*make (?:it|that|them|those)\b", re.IGNORECASE)
_ORDER_IT = re.compile(r"\W*(?:(?:ok|okay|then|so|just|please|i'll|let's|lets|now|great|good)[\s,]+)*(?:order|buy|book) (?:it|that|this)(?:[\s,]+(?:please|then|now|too))*\W*$", re.IGNORECASE)
_THAT_ONE = re.compile(r"\b(?:it|that|this|one)\b", re.IGNORECASE)
_ABOUT_A_DISH = ("ask_price", "ask_info")
_HYPOTHETICAL = re.compile(r"(?:what )?(?:if|suppose|assuming|when|unless)\b", re.IGNORECASE)


@dataclass
class TurnResult:
    conversation_id: str
    reply: str
    cards: list[dict[str, Any]] = field(default_factory=list)
    trace: list[dict[str, Any]] = field(default_factory=list)
    usage: dict[str, Any] = field(default_factory=dict)
    pending: str | None = None
    pending_id: str | None = None  # send it back with a button press, so it can only answer this question
    quick_replies: list[str] = field(default_factory=list)
    intent: dict[str, Any] | None = None
    context: dict[str, Any] = field(default_factory=dict)  # what Genie keeps in mind, by lifetime


def _open_turn(session: Session, user_id: str, conversation_id: str | None,
               shown: str) -> tuple[str, ConversationState, UserContext, str]:
    """Load the memory and the saved profile, and store the user's message."""
    vocabulary.load(session)
    conversation = load_or_create(session, user_id, conversation_id)
    state = read_state(conversation)
    add_message(session, conversation.id, "user", shown)
    if state.turns == 0:
        conversation.title = shown[:60] or conversation.title
        # A limit belongs to the order, not to the chat. An order that was started earlier still has it.
        state.order.limit = session.scalar(select(Cart.spending_limit).where(Cart.user_id == user_id))
        if state.order.limit and state.order.limit % 10 == 9:  # 299 came from "under 300", and both mean the same
            state.below = state.order.limit + 1
    return conversation.id, state, load_user_context(session, user_id), issue_agent_token(session, user_id)


def _save_turn(session: Session, state: ConversationState, result: TurnResult) -> None:
    conversation = session.get(Conversation, result.conversation_id, with_for_update=True)
    assert conversation is not None
    state.chat.add(read_state(conversation).chat)  # a message from a second tab may have finished in the meantime
    conversation.state = state.model_dump(mode="json")
    add_message(session, result.conversation_id, "assistant", result.reply,
                {"cards": result.cards, "trace": result.trace, "usage": result.usage})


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
        pending_id: str | None = None,
        emit: Emit | None = None,
    ) -> TurnResult:
        started = time.perf_counter()
        shown = text.strip() or {"confirm": "Yes, go ahead.", "decline": "No."}.get(action or "", "")
        conversation_id, state, user, token = await in_session(_open_turn, user_id, conversation_id, shown)
        turn = Conversationalist(self, user, state, conversation_id, emit)
        try:
            async with TwiggyMCPClient(token, asgi_app=self.asgi_app, mode=self.mcp_mode) as client:
                turn.client = client
                await turn.handle(text.strip(), action, pending_id)
                if not turn.reply_text and not turn.repeat_question():
                    turn.ask(WHAT_NEXT)  # never answer with silence
        except Exception:  # a failure must never become an approval or an order
            log.exception("turn_failed conversation=%s", conversation_id)
            turn.reply_text = (
                "Sorry, something went wrong on my side and nothing was ordered. Please check your cart and try again."
            )
            state.pending, state.queue = None, []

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
            conversation_id=conversation_id, reply=turn.reply_text, cards=turn.cards, trace=turn.trace, usage=usage,
            pending=state.pending.kind if state.pending else None,
            pending_id=state.pending.id if state.pending else None,
            quick_replies=state.pending.quick_replies(turn.cards) if state.pending else [],
            intent=turn.intent.summary() if turn.intent else None,
            context=policy.context_view(user, state),
        )
        await in_session(_save_turn, state, result)
        if emit:
            await turn.stream_text(result.reply)
            await emit({"type": "message", "text": result.reply, "cards": result.cards})
            await emit({"type": "done", "conversation_id": conversation_id, "usage": usage, "pending": result.pending,
                        "pending_id": result.pending_id, "quick_replies": result.quick_replies,
                        "context": result.context})
        return result


def as_one_wish(commands: list[str], intents: list[Intent]) -> list[Intent]:
    """"Two dosas, make them mild", "a dosa. I'm vegetarian, and nothing spicy": the second part describes the first one."""
    wishes: list[Intent] = []
    for text, more in zip(commands, intents, strict=False):
        only_describes = more.intent == "order_food" and not more.asks_for_food or more.intent == "refine" and not more.target_reference or (
            more.intent == "set_preferences" and more.spice)  # "less spice", "make it spicy, I'm vegetarian"
        one = wishes[-1].described_by(more) if wishes and (only_describes or _MAKE_IT.match(text)) else None
        wishes = [*wishes[:-1], one] if one else [*wishes, more.model_copy(update={"intent": "browse"}) if more.taste else more]
    return wishes


# "Is ₹500 your limit for that dish alone?" - "for the whole order", "just the vada".
_LIMIT_IS_FOR = r"\W*(?:(?:no|yes|yeah|it's|its|it is|that's|that is|for|in|the|my|limit|is|i mean|i meant|only|just|a|₹?\d+)[\s,]+)*"
_FOR_ALL = re.compile(_LIMIT_IS_FOR + r"(?:whole|total|entire|full|everything|overall|altogether|all|order|cart)(?: (?:order|cart|thing|bill|total|together|of it))?\W*$")
_FOR_ONE = re.compile(_LIMIT_IS_FOR + r"(?:(?:that|this|each|per) )?(?:dish|item|one)s?(?: (?:alone|only|itself))?\W*$")


# "Approve ₹686 for this order?" - "I approve 600", "only up to 650", "700 is fine".
_MONEY_WORDS = (r"(?:(?:i|we|it's|that's|ok|okay|yes|yeah|no|not|but|only|just|can|could|would|will|approve|allow|agree|go|spend|pay|do|make|it|say|let's|set|up|max|maximum|at|most|till|until|"
                r"to|for|with|is|fine|good|enough|the|my|limit|budget|more|than|above|over|rs|rupees|inr|please|total|in|this|order|a|of|and|alright|sure|then)\b\W*|[₹\W])*")
_AN_AMOUNT = re.compile(rf"{_MONEY_WORDS}(?P<amount>\d{{3,6}})\b{_MONEY_WORDS}")
_MONEY = r"(?:the |that |this |my )?(?:budget|amount|price|cost|total|money|limit)"
_SUM = r"(?:₹ ?|rs\.? ?|inr )?\d{2,6}(?: rupees| rs)?"
_MONEY_IS_FINE = re.compile(
    r"\W*(?:(?:i|yes|yeah|ok|okay|sure|please|genie|well|and|with|to)\b\W*)*(?:(?:approve|approved|accept|agree(?: to| with)?|allow|am (?:ok|okay|fine) with)\W+"
    rf"(?:{_MONEY}|{_SUM})|(?:{_MONEY}|{_SUM})(?: (?:is|looks|seems|sounds))? (?:fine|ok|okay|good|alright|all right|approved|acceptable|perfect|great)|{_MONEY})\W*(?:(?:please|thanks|then|with me|for me|by me)\b\W*)*")


class Conversationalist(TalkSteps):
    """Decides what one message is: an answer, a missing detail, or something new."""

    async def handle(self, text: str, action: str | None, pending_id: str | None = None) -> None:
        waiting, focus = self.state.pending, self.state.focus or {}
        self.other_script = bool(ANOTHER_SCRIPT.search(text))
        asked = focus.pop("asked", None)  # it counts for the next message only
        self.asked_dish = dict(focus, asked=asked) if asked else None
        if action and pending_id and (waiting is None or waiting.id != pending_id):
            self.say("That button belongs to an earlier question, so I haven't done anything.")
            if not self.repeat_question():
                self.ask(WHAT_NEXT)
            return
        kind, amount = (waiting.asks, waiting.data.get("amount")) if waiting else (None, None)
        answer = {"confirm": "yes", "decline": "no"}.get(action or "") or classify_answer(text, kind, amount)
        if answer == "yes" and not action and self.asked_dish and waiting and waiting.kind in BEFORE_AN_ORDER and _ORDER_IT.match(text):
            self.ask_what_it_is(waiting, self.asked_dish)
            return
        if answer != "other":
            listed = [o["dish_id"] for o in waiting.data["options"]] if waiting and waiting.kind == "choose_option" else []
            if waiting and answer == "yes" and self.asked_dish and len(listed) > 1 and self.asked_dish["dish_id"] in listed and _THAT_ONE.search(text):
                self._answered(waiting, "chose")  # "how much is the second one?" - "I'll take it"
                await self.choose(listed.index(self.asked_dish["dish_id"]) + 1, None, waiting.data)
            elif waiting is not None:
                await self.resolve(waiting, answer == "yes")
            elif answer == "no" and "cancel" in text.lower() and self.state.placed:
                await self.cancel_placed(text)
            else:
                self.say(f"There's nothing waiting for your confirmation right now. {WHAT_NEXT}")
            return
        if not text:
            self.ask(WHAT_NEXT)
            return
        if waiting is not None and (await self.fill_money(waiting, text) or await self.fill_time(waiting, text) or await self.fill_detail(waiting, text)):
            return
        if waiting is not None and await self.decline_with_reason(waiting, text):
            return
        self.state.queue = []  # a new instruction replaces steps that were waiting for an answer
        await self.run_message(text)

    def ask_what_it_is(self, waiting: Pending, dish: dict[str, Any]) -> None:
        """"Shall I place it?" - "how much is an idli?" - "order it": the order, or the idli? Orders cost money, so this is asked."""
        self.ask(f"Do you mean the {dish['name']} for {money(dish['price'])}? Shall I add it to your order first? (yes/no)",
                 Pending(kind="choose_option", data={"options": [dish], "quantity": dish["asked"], "preview": True, "before": waiting.model_dump(mode="json")}))

    async def decline_with_reason(self, waiting: Pending, text: str) -> bool:
        """"I can't eat dairy, cancel it": a no, together with a rule to remember."""
        *facts, last = split_commands(text)
        reads = [self.read_by_rules(fact) for fact in facts]
        if not reads or classify_answer(last, waiting.asks) != "no" or not all(read.is_fact for read in reads):
            return False
        self.intent = reads[0]
        self.note_rules([], reads)
        await self.resolve(waiting, False)
        await self.run_steps([])  # the cart may break the new rule too
        return True

    async def cancel_placed(self, text: str) -> None:
        """"cancel it" with no question waiting can only mean the placed order. A bare "cancel" is too little to act on."""
        if re.search(r"\b(?:it|that|this)\b", text.lower()):
            self.intent = Intent(intent="cancel_order", certain=True, order_ids=[self.state.last_order_id] if self.state.last_order_id else [])
            await self.run_workflow(self.intent)
        else:
            self.ask('To cancel the order you placed, say "cancel my order".')

    # ------------------------------------------------------------------------- understanding

    def read_by_rules(self, text: str) -> Intent:
        read = self.read_alone(text)
        if not (read.max_total and read.limit_below):
            return read
        self.state.below = read.max_total  # prices are whole rupees, so "under 300" is "at most 299"
        return read.model_copy(update={"max_total": max(1, read.max_total - 1), "limit_below": False})

    def read_alone(self, text: str) -> Intent:
        read = extract_with_rules(text, vocabulary.dish_names(), vocabulary.restaurant_names())
        if read.topic == "cities":  # "a dosa in Mumbai" can't be ordered from Delhi, but in Mumbai the city adds nothing
            here = vocabulary.without_city(text, self.user.city)
            wish = extract_with_rules(here, vocabulary.dish_names(), vocabulary.restaurant_names()) if here != text else read
            if wish.intent != "ask_info" and not wish.is_vague:
                return wish
        return self.what_must_go(read, text)

    def what_must_go(self, read: Intent, text: str) -> Intent:
        """"No dosa please", with a dosa in the cart: it goes. "No paneer" is about what is in a dish, so that stays a rule.
        "No dosa, just the vada": if both are there, the dosa goes. If only the dosa is there, it is swapped."""
        lines = (self.state.cart or {}).get("items", [])
        on_screen = self.state.pending.data["options"] if self.state.pending and self.state.pending.kind == "choose_option" else []
        if _LIKES.match(text) and read.intent == "order_food" and not (read.option_index or read.target_reference or read.quantity) and sum(names_match(dish["name"], read.dish_query or "") for dish in (*lines, *on_screen)) != 1:
            return read.model_copy(update={"taste": True})  # "I like the rasmalai" is no order yet
        leave_out = _LEAVE_IT_OUT.match(text)
        named = " ".join(_POLITE_WORDS.sub(" ", text[leave_out.end():].lower()).split()) if leave_out else ""
        for name in (base_name(line["name"]).lower() for line in lines):
            if name in (named, named.removesuffix("s")):  # "no prawn curry please", with one in the cart: that dish, and not an allergy
                return Intent(intent="remove_item", target_reference=name, certain=True)
        gone = [name for name in read.avoid_dishes if any(base_name(line["name"]).lower().endswith(name) for line in lines)]
        if not gone or len(gone) != len(read.avoid_dishes) or read.allergens or read.diet or read.is_question:
            return read
        stays = read.dish_query and any(names_match(line["name"], read.dish_query) for line in lines)
        if read.intent == "swap_item" and read.dish_query and not (stays and not read.quantity):
            return read.model_copy(update={"target_reference": gone[0], "avoid_dishes": gone[1:]})
        if not (read.is_fact and _LEAVE_IT_OUT.match(text) or read.intent in ("swap_item", "order_food") and stays and not read.quantity and not read.other_items):
            return read
        return Intent(intent="remove_item", target_reference=gone[0], other_items=[ItemWish(dish=name) for name in gone[1:]], certain=True)

    async def understand(self, text: str) -> Intent:
        rules = self.read_by_rules(text)
        if not self.agent.llm.enabled or not rules.needs_model or self.model_read:
            return rules
        self.model_read = True
        await self.emit({"type": "status", "text": "Understanding your request"})
        read, usage, error = await extract_with_llm(
            self.agent.llm, text, self.model_context(), user_id=self.user.user_id, conversation_id=self.conversation_id,
            dish_names=vocabulary.dish_names())
        self.llm_usage.add(usage)
        if error:
            await self.emit({"type": "status", "text": "Model unavailable, using the built-in parser"})
        return merge_intents(read, rules)

    def model_context(self) -> dict[str, Any]:
        """Only what is needed to understand words such as "it". No ids, address, approvals or restaurant text."""
        cart, waiting = self.state.cart or {}, self.state.pending
        context = {
            "question_waiting": waiting.question if waiting else None,
            "cart": [f"{i['quantity']} x {i['name']}" for i in cart.get("items", [])],
            "listed_options": [f"{n}. {o['name']}" for n, o in enumerate(self.state.last_options[:5], 1)],
            "talking_about": (self.state.focus or {}).get("name"),
            "already_applied": self.rules.in_words(),
        }
        return {k: v for k, v in context.items() if v}

    # ------------------------------------------------------------------------- running workflows

    def read_parts(self, text: str) -> tuple[list[str], list[Intent]]:
        """Separate what to do from what to respect: "make it two, but keep it under 500", "is it safe? I can't have dairy".

        In a message with a question, only such facts are taken out. The rest stays one question and changes nothing.
        """
        asks = "?" in text
        reads = [(part, self.read_by_rules(part)) for part in (split_clauses(text) if asks else split_commands(text))]
        if not asks and len(reads) == 1 and reads[0][1].intent in _ABOUT_A_DISH and (reads[0][1].max_total or reads[0][1].max_eta_minutes):
            asks, reads = True, [(part, self.read_by_rules(part)) for part in split_clauses(text)]  # "price of a dosa, I only have 200"
        orders = not asks and any(not (read.is_fact or read.only_rules) for _, read in reads)
        about_a_dish = asks and any(read.intent in _ABOUT_A_DISH for _, read in reads)
        commands, facts = [], []
        for part, read in reads:
            is_rule = read.only_rules or read.is_fact and not read.spice if orders else read.is_fact or about_a_dish and self.for_the_order(read)
            if is_rule and "?" not in part and not _HYPOTHETICAL.match(part):
                facts.append(read.model_copy(update={"intent": "set_preferences"}))  # "two dosas, I can't have nuts, must be under 300"
            else:
                commands.append(part)
        return ([" ".join(commands)] if asks and commands else commands), facts

    def for_the_order(self, read: Intent) -> bool:
        """"How much is a dosa? Under 300 please": the limit is no part of the question, so the order must keep it.
        With food in the cart, "a lassi? under 100 please" can only mean the lassi."""
        in_cart = (self.state.cart or {}).get("total", 0)
        return read.only_rules and not (read.max_total and (read.limit_scope == "item" or read.limit_scope is None and read.max_total < in_cart))

    async def run_message(self, text: str) -> None:
        commands, facts = self.read_parts(text)
        intents = as_one_wish(commands, [await self.understand(part) for part in commands[:MAX_COMMANDS]])
        useful = [i for i in intents if i.intent != "other" and not i.is_vague] or intents[:1]
        self.note_rules([*useful, self.read_by_rules(text)] if "?" in text else useful, facts)
        if len(commands) > MAX_COMMANDS:
            self.say(f"I can do {MAX_COMMANDS} things from one message, so I stop before \"{commands[MAX_COMMANDS]}\". Please send the rest again.")
        told = [allergen for fact in facts for allergen in fact.allergens]
        if told:  # "is it safe? I'm allergic to dairy" asks about dairy
            useful = [i.model_copy(update={"asked_allergens": told}) if i.topic == "ingredients" and not i.asked_allergens else i for i in useful]
        useful = [i for i in useful if i.held != "no"] or useful[:1]  # "don't remove the dosa, add an idli": adding the idli says enough
        useful = [i for i in useful if i.topic != "changed_mind"] or useful  # "I changed my mind, add a vada": the vada says to what
        for fact in facts if useful else []:
            self.mention_special_requests(fact)
        useful = useful or [facts[0].joined(facts[1:])]
        self.intent = useful[0]
        if any(i.limit_wish == "remove" for i in useful):  # "add a dosa, no limit": the limit goes first, then the dosa comes
            no_limit = Intent(intent="set_preferences", limit_wish="remove", certain=True)
            useful = [no_limit, *(i for i in useful if i.intent != "set_preferences" or i.limit_wish != "remove")]
        steps: list[dict[str, Any]] = [{"intent": i.model_dump(exclude_none=True)} for i in useful]
        waiting = self.state.pending
        if waiting and waiting.kind in PROPOSALS and waiting.data.get("option") and not self.outdated(waiting):
            wish = {"add": waiting.data["option"], "quantity": waiting.data["quantity"], "preview": True}
            if all(self.leaves_alone(wish["add"]["name"], i) for i in useful):
                steps.append(wish)  # "also add a vada": the dish that waits for approval is still wanted
                self.home = wish["add"]["restaurant_id"]
            elif useful[0].intent in ("order_food", "browse", "recommend") and not (useful[0].option_index or useful[0].pick or useful[0].only_rules):
                self.say(f"I've left out the {wish['quantity']} × {wish['add']['name']} that needed your answer.")
        await self.run_steps(steps)

    @staticmethod
    def leaves_alone(proposed: str, intent: Intent) -> bool:
        """Is this message about something other than the dish that waits for approval?"""
        if intent.intent == "add_item":
            return bool(intent.dish_query or intent.cuisine or intent.meal_type)
        target = intent.target_reference
        return (intent.intent in ("remove_item", "change_quantity", "swap_item", "refine") and bool(target) and target not in PRONOUNS
                and not names_match(proposed, target or ""))

    async def run_workflow(self, intent: Intent) -> None:
        workflow = WORKFLOWS[intent.intent]
        waiting = self.state.pending
        self.allowed = tools_for(intent)
        self.state.current_intent = intent.intent
        if not workflow.keeps_question:
            self.previous, self.state.pending = waiting, None
        self.remember_rules(intent)
        self.remember_tastes(intent)
        if intent.diet == "nonveg" and self.refuse_non_veg():
            return
        self.mention_special_requests(intent)
        if intent.side_topic and await self.mention_topic(intent):
            return
        if intent.goes_with_cart and intent.intent in ("browse", "recommend") and (self.state.cart or {}).get("items"):
            intent = intent.model_copy(update={"same_restaurant": True})  # one cart holds one restaurant
        steps_before = len(self.trace)
        known = await self.name_the_described(intent) if intent.intent in ("remove_item", "change_quantity", "swap_item", "refine") else intent
        if known:
            await getattr(self, workflow.step)(known)
        if workflow.keeps_question:
            if "view_cart" in self.allowed:
                await self.now_about(intent)
            if waiting is not None and self.state.pending is waiting and not self.no_rush:
                self.repeat_question()
        elif self.state.pending is None and not (self.asked or self.settled or self.changed_since(steps_before)):
            self.keep_waiting()  # nothing came of it, so the earlier question still stands

    def refuse_non_veg(self) -> bool:
        """"I want non-veg" while a stricter diet applies: name the rule, and do not pick something else instead."""
        chat, order = self.state.chat.diet, self.state.order.diet
        for diet, where in ((self.user.diet, "is saved in your profile. You can change it on your Profile page"),
                            (chat, "is what you told me in this chat"),
                            (order, 'is what you asked for in this order. To drop it, say "start over"')):
            if diet and diet != "nonveg":
                word = policy.DIET_WORDS[diet]
                self.say(f"I can't look for non-veg dishes: {word} {where}.")
                if not self.keep_waiting() and not self.more_to_come:
                    self.ask(f"Would you like something {word}?", Pending(kind="clarify", data={"on_yes": {"intent": "recommend"}}))
                return True
        return False

    def changed_since(self, steps_before: int) -> bool:
        changing = ("add_to_cart", "edit_cart", "cancel_order")
        return any(t["ok"] and t["tool"] in changing for t in self.trace[steps_before:])

    def note_rules(self, intents: list[Intent], facts: list[Intent]) -> None:
        """An allergy, a diet or a limit counts for the whole message, wherever it stands: "a lassi, and I can't have dairy".

        So it is stored and confirmed before any step runs. Only what Genie did not know yet is confirmed.
        """
        known, chat, order = self.rules, self.state.chat, self.state.order
        unchecked = chat.unchecked
        for intent in (*intents, *facts):
            self.remember_rules(intent)
        for intent in intents:  # "checkout with a limit of 300"; but "is it under my limit of 300?" sets nothing
            if intent.max_total and intent.limit_scope == "order" and (not intent.is_question or intent.intent in ("browse", "recommend")):
                order.limit = intent.max_total
        for fact in facts:
            self.remember_tastes(fact)
            order.limit, order.max_eta = fact.max_total or order.limit, fact.max_eta_minutes or order.max_eta
        self.new_rules = self.new_rules or self.rules != known

        def news(memory: ChatMemory | OrderMemory) -> list[str]:
            return policy.labels(memory.diet if memory.diet not in known.diets else None,
                                 [a for a in memory.allergens if a not in known.allergens])

        self.note(news(chat), chat=True)
        now = self.rules
        self.note(news(order) + policy.labels(None, [], [word for word in now.avoid if word not in known.avoid],
                                              now.limit if now.limit != known.limit else None,
                                              now.max_eta if now.max_eta != known.max_eta else None, self.state.below))
        unknown = [word for word in chat.unchecked if word not in unchecked]
        if unknown:
            self.say(f"The menus don't list {join_words(unknown, 'or')}, so I can only leave out dishes with that word in their name. "
                     "Please ask the restaurant before you order.")
        self.noted_at = len(self.reply_text)

    async def run_steps(self, steps: list[dict[str, Any]]) -> None:
        """Run several steps of one message in order. If one needs an answer, the rest wait in `state.queue`."""
        inside_another = self.more_to_come  # "remove both, then add a lassi": removing both runs its own steps
        waits = False
        while steps and not waits:
            step, steps = steps[0], steps[1:]
            before = self.state.pending
            self.more_to_come = inside_another or bool(steps)
            if "intent" in step:
                await self.run_workflow(Intent(**step["intent"]))
            else:
                self.allowed = CART
                if "add" in step:
                    await self.add(step["add"], step["quantity"], preview=step["preview"])
                else:
                    await self.remove_step(step)
            waits = self.state.pending is not None and self.state.pending is not before
        self.state.queue = [*self.state.queue, *steps]
        self.more_to_come = inside_another
        if inside_another:
            return
        if waits:
            pass  # this turn already ends with a new question
        elif self.preview_due:
            self.allowed = CART
            await self.preview_and_ask()
        elif self.outdated(self.state.pending):
            await self.ask_instead(self.state.pending)
        if self.new_rules:
            await self.compare_cart_with_new_rules()

    async def compare_cart_with_new_rules(self) -> None:
        """A rule that came in this message may not fit what is already in the cart. Ask about it, or at least say it."""
        waiting = self.state.pending
        if waiting and waiting.kind in ("resolve_conflict", "purchase_confirmation"):
            return  # these come after the same comparison
        self.allowed = READ
        cart = await self.cart_in_progress()
        if cart:
            cart = await self.store_limit(cart)
        if cart and waiting is None and not self.asked:
            await self.ask_about_conflict(cart)
        elif cart and (conflict := self.conflict_in(cart)):  # the turn already ends with a question, so this goes before it
            note = f"{conflict[1]} I can't order it as it is."
            self.reply_text = f"{self.reply_text[:self.noted_at]}\n\n{note}{self.reply_text[self.noted_at:]}"

    async def ask_instead(self, waiting: Pending | None) -> None:
        """A dish in the waiting question breaks a rule that came later, so nobody may say yes to it any more.

        Ask about what still fits. This only looks: the message that brought the rule was not an order.
        """
        assert waiting is not None
        self.allowed = READ
        self.previous, self.state.pending = None, None
        still_fit = [d for d in waiting.dishes if self.rules.allows(d)]
        if waiting.kind == "choose_option" and still_fit:
            self.offer(still_fit, waiting.data.get("quantity"), waiting.data.get("preview", True),
                       "These still fit. Would you like one?", waiting.data.get("replace"))
            return
        cart = await self.cart_in_progress()
        if cart and await self.ask_about_conflict(cart):
            return
        dish = next((d for d in waiting.dishes if d not in still_fit), None)
        if dish is None:  # every rule is kept, only the new limit is in the way
            self.ask_for_other_limit(waiting)
            return
        self.say(f"{base_name(dish['name'])} {join_words(self.rules.problems(dish))}, so I won't add it.")
        self.reason_given, self.state.focus = True, None
        wish = self.wish_again()
        if wish.get("dish_query"):  # another version of this dish may fit
            wish = {"dish_query": base_name(dish["name"]).lower()}
        await self.browse(Intent(intent="browse", **wish))

    # ------------------------------------------------------------------------- answers to the waiting question

    async def resolve(self, waiting: Pending, yes: bool) -> None:
        """A clear yes or no, applied to this one question only."""
        if yes and self.outdated(waiting):  # the last check before anything is bought or added
            await self.ask_instead(waiting)
            return
        self.allowed = ANSWER_TOOLS[waiting.kind] if yes else frozenset()
        self.previous, self.state.pending = waiting, None
        queue, self.state.queue = self.state.queue, []
        self.state.note_answer(waiting.kind, "yes" if yes else "no")
        data = waiting.data
        if not yes:
            self.decline(waiting)
            if queue:
                self.say("I've stopped there and skipped the rest of that request.")
            return
        self.more_to_come = bool(queue)
        if waiting.kind == "purchase_confirmation":
            await self.place(data["confirmation_id"], None)
        elif waiting.kind == "high_value_confirmation":
            await self.place(data["confirmation_id"], data["approval_id"])
        elif waiting.kind == "budget_approval":
            await self.apply_approved_budget(data)
        elif waiting.kind == "replace_cart":
            await self.add(data["option"], data["quantity"], preview=data.get("preview", True), replace_cart=True)
        elif waiting.kind == "resolve_conflict":
            await self.edit(data["args"], data["done_text"], data.get("dish"))
        elif waiting.kind == "choose_option" and len(data["options"]) == 1:
            await self.choose(1, None, data)
        elif waiting.kind == "clarify" and data.get("on_yes"):  # "Did you mean Chaat Hub 1?", "Would you like something near you?"
            await self.run_workflow(Intent(**data["on_yes"]))
        else:  # "yes" does not say which one, or how many
            self.keep_waiting()
            return
        self.more_to_come = False
        if queue and self.state.pending is None:
            await self.run_steps(queue)
        elif queue:
            self.state.queue = [*self.state.queue, *queue]

    def decline(self, waiting: Pending) -> None:
        before = Pending(**waiting.data["before"]) if waiting.data.get("before") else None
        if before and not self.outdated(before):  # "what if I add an idli?" came between, and the question before it still stands
            self.say("Okay, I left everything as it is.")
            self.state.pending = before
            self.repeat_question()
            return
        if waiting.asks == "limit" and self.state.order.limit:
            self.say(f"Okay, your limit for this order stays at {self.limit_text(self.state.order.limit)}.")
            cart = self.state.cart or {}
            if cart.get("items"):
                self.say(f"Your cart is unchanged: {items_text(cart['items'])}, {money(cart['total'])}. "
                         'Say "checkout" when you\'re ready to review the order.')
            else:
                self.ask(WHAT_NEXT)
            return
        if waiting.data.get("whole_order"):
            self.state.order.limit = waiting.data["whole_order"]
            cart = self.state.cart or {}
            self.say(f"Okay, {self.limit_text(self.state.order.limit)} is the limit for your whole order, so I haven't added that. "
                     f"Your cart is unchanged: {items_text(cart.get('items', []))}, {money(cart.get('total'))}.")
            return
        if waiting.data.get("slot") == "order" or (waiting.data.get("on_yes") or {}).get("intent") == "cancel_order":
            self.say("Okay, I haven't cancelled anything.")
            return
        if waiting.data.get("needs_minutes"):
            self.ask("Okay, then I won't place it like this. Shall I look for something faster? (yes/no) Or tell me how many minutes would be fine.", Pending(
                kind="clarify", data={"slot": "minutes", "intent": waiting.data["intent"], "on_yes": {"intent": "refine", "compare": "faster", "target_reference": "it", "certain": True}}))
            return
        if waiting.kind == "clarify" and not (self.state.cart or {}).get("items"):
            self.ask(f"Okay. {WHAT_NEXT}")
            return
        budget = f" ({money(self.user.default_budget)})" if self.user.default_budget else ""
        replies = {
            "purchase_confirmation": "Okay, I haven't placed the order. Your cart is still there if you change your mind.",
            "high_value_confirmation": "Okay, I haven't placed the order. Your cart is still there if you change your mind.",
            "budget_approval": f"Okay, I left your cart unchanged and kept your usual budget{budget}.",
            "replace_cart": "Okay, I kept your current cart.",
            "resolve_conflict": f"Okay, I left your cart as it is. I can't place it while {waiting.data.get('blocked_because')}.",
            "choose_option": "Okay. Tell me what you'd like instead.",
            "clarify": "Okay, I left everything as it is.",
        }
        self.say(replies[waiting.kind])

    async def apply_approved_budget(self, data: dict[str, Any]) -> None:
        outcome = await self.call(data["tool"], dict(data["args"], budget_approval_id=data["approval_id"]))
        if not outcome.ok and outcome.error_code in ("APPROVAL_EXPIRED", "APPROVAL_MISMATCH", "APPROVAL_NOT_FOUND", "APPROVAL_USED"):
            outcome = await self.call(data["tool"], data["args"])  # ask again for the amount as it is now
        if not outcome.ok:
            self.say(friendly_error(outcome, "I couldn't apply that change"))
            return
        if outcome.data["status"] == "pending_approval":
            approval = outcome.data["approval"]
            self.ask_budget(data["tool"], data["args"], approval["amount"], approval["approval_id"], "That approval is no longer valid.",
                            data["done_text"], data["preview"], data.get("option"), data.get("quantity"))
            return
        self.state.order.approved_budget = data["amount"]
        if data.get("option"):
            self.focus_on(data["option"], "cart")
        self.say(f"Approved {money(data['amount'])} for this order only. Your usual budget stays the same.")
        await self.after_change(outcome.data["cart"], data.get("preview", False), data.get("done_text"))

    # ------------------------------------------------------------------------- a missing detail

    async def fill_money(self, waiting: Pending, text: str) -> bool:
        """"Approve ₹686?" - "I approve 700" is a yes, "600 is ok" is a limit. And after "Shall I place it?", "the budget is fine" places nothing."""
        low = text.lower().replace(",", "")
        if waiting.kind in BEFORE_AN_ORDER and _MONEY_IS_FINE.fullmatch(low):
            total, budget = waiting.data["total"], self.user.default_budget
            within = f"The total of {money(total)} is within your usual budget of {money(budget)}, so there is no budget to approve. " if budget and total <= budget else ""
            self.previous = waiting
            self.keep_waiting(f"{within}I place the order only after a clear yes.")
            return True
        amount = _AN_AMOUNT.fullmatch(low) if waiting.kind == "budget_approval" else None
        if amount is None:
            return False
        if int(amount["amount"]) >= waiting.data["amount"] and not re.search(r"\b(?:no|not)\b", low):
            await self.resolve(waiting, True)
        else:
            await self.run_message(f"at most {amount['amount']} in total")
        return True

    async def fill_time(self, waiting: Pending, text: str) -> bool:
        """"It needs about 57 minutes, longer than the 20 you asked for" - "I can wait": a time is only a wish, so the user may drop it."""
        if waiting.data.get("slot") != "minutes" or not topics.is_about("no_hurry", normalise(text)):
            return False
        self._answered(waiting, "answered")
        self.state.order.max_eta = None
        self.intent = Intent(**{name: value for name, value in waiting.data["intent"].items() if name != "max_eta_minutes"})
        await self.run_steps([{"intent": self.intent.model_dump(exclude_none=True)}])
        return True

    async def fill_detail(self, waiting: Pending, text: str) -> bool:
        """"2", "the cheaper one", "the dosa": complete the waiting question without a model. False if it is something new."""
        if waiting.kind not in ("choose_option", "clarify"):
            return False
        commands, facts = self.read_parts(text)
        data, slot = waiting.data, waiting.data.get("slot")
        if data.get("whole_order"):  # "is ₹500 your limit for that dish alone?"
            said = text.lower().replace(data["on_yes"].get("dish_query") or "that dish", "dish")
            known = (data["whole_order"], self.state.below if self.state.below == data["whole_order"] + 1 else None)
            another = any(int(number) not in known for number in re.findall(r"\d+", said))  # "no, 600 in total"
            if not another and (_FOR_ALL.match(said) or _FOR_ONE.match(said)):
                await self.resolve(waiting, not _FOR_ALL.match(said))
                return True
            slot = "limit"
        if slot == "allergy":
            return await self.fill_allergy(waiting, text)
        answers = [self.read_by_rules(part) for part in commands]
        if slot in ("limit", "minutes") and not answers:  # "make it 700, and no dairy": the amount is the answer
            answers = [fact for fact in facts if fact.max_total or fact.limit_wish or fact.max_eta_minutes]
        if len(answers) != 1 or answers[0].is_question:
            return False
        read = answers[0]
        if waiting.kind == "choose_option":
            return await self.fill_choice(waiting, read, facts)
        update: dict[str, Any] | None = None
        if slot == "quantity" and (read.quantity or read.too_many) and not read.dish_query:
            update = {"quantity": read.quantity, "too_many": read.too_many, "quantity_change": None}
        elif slot in ("target", "keep"):  # which one should change, or stay?
            index = read.option_index
            named = [c for c in data["choices"] if read.dish_query and names_match(c, read.dish_query)]
            if index and 1 <= index <= len(data["choices"]):
                named = [data["choices"][index - 1]]
            if len(named) == 1 and read.intent in ("order_food", "add_item"):
                update = {"target_reference": named[0].lower()} if slot == "target" else {"keep": [named[0].lower()]}
        elif slot == "restaurant" and not read.dish_query:
            choices, index = data.get("choices", []), read.option_index or 0
            numbered = [c for c in choices if set(re.findall(r"\d+", c)) & set(re.findall(r"\d+", text))]  # "81" is Sweet Kitchen 81
            name = read.restaurant_name or (numbered[0] if len(numbered) == 1 else None) or (choices[index if index < 0 else index - 1] if 0 < abs(index) <= len(choices) else None)
            if name:
                update = {"restaurant_name": name, "same_restaurant": False}
        elif slot == "order" and (meant := self.orders_chosen(read, data["choices"])) is not None:
            if not meant:
                self._answered(waiting, "answered")
                self.ask_which_order([order for order in self.state.placed if order["order_id"] in data["choices"]], "I need one of these.")
                return True
            update = {"order_ids": meant}
        elif slot == "minutes" and not read.dish_query and (number := re.search(r"\b\d{1,3}\b", text)):
            update = {"max_eta_minutes": int(number.group())}
        elif slot == "limit":
            return await self.fill_limit(waiting, read, facts, text)
        if update is None:
            return False
        self.note_rules([read], facts)  # "two, and I'm allergic to dairy"
        self._answered(waiting, "answered")
        self.intent = Intent(**data["intent"] | update)
        await self.run_steps([{"intent": self.intent.model_dump(exclude_none=True)}])
        return True

    async def fill_allergy(self, waiting: Pending, text: str) -> bool:
        """"Which foods should I leave out?" - "nuts and milk". A reply that asks or orders something is not the answer."""
        plain = self.read_by_rules(text)
        told = plain if plain.my_allergens or plain.unchecked else self.read_by_rules(f"I'm allergic to {text}")
        if plain.is_question or not (told.my_allergens or told.unchecked) or _GIVES_AN_ORDER.search(text):
            return False
        self._answered(waiting, "answered")
        self.note_rules([], [told])
        self.intent = Intent(intent="set_preferences", my_allergens=told.my_allergens, allergens=told.my_allergens, unchecked=told.unchecked, certain=True)
        wish = waiting.data.get("wish")
        await self.run_steps([{"intent": self.intent.model_dump(exclude_none=True)}, *([{"intent": wish}] if wish else [])])
        return True

    async def fill_choice(self, waiting: Pending, read: Intent, facts: list[Intent]) -> bool:
        options = waiting.data["options"]
        something_new = bool(read.max_total or read.max_eta_minutes or read.allergens or read.diet or read.avoid_dishes or read.compare
                             or read.other_items or read.cuisine or read.intent not in ("add_item", "order_food"))
        index, pick = read.option_index, read.pick if read.target_reference else None  # "the cheapest dosa" may not be in the list
        if not index and not read.pick and not something_new and (read.dish_query or read.size or read.restaurant_name):
            matches = [n for n, o in enumerate(options, 1)
                       if (not read.dish_query or names_match(o["name"], read.dish_query))
                       and (not read.size or size_of(o["name"]) == read.size)
                       and (not read.restaurant_name or o["restaurant_name"] == read.restaurant_name)]
            home = (self.state.cart or {}).get("restaurant_id") if (self.state.cart or {}).get("items") else None
            if read.intent == "add_item" and home and not waiting.data.get("replace") and all(options[n - 1]["restaurant_id"] != home for n in matches):
                return False  # "also a crab masala": the restaurant of this cart comes first, whatever the list shows
            index = matches[0] if len(matches) == 1 else None
            limit = next((fact.max_total for fact in facts if fact.max_total), None)
            price = options[index - 1]["price"] * (read.quantity or waiting.data.get("quantity") or 1) if index else 0
            if limit and not waiting.data.get("replace") and price + (self.state.cart or {}).get("total", 0) > limit:
                return False  # "add 3 idlis but keep the total under 1158": a cheaper kind of idli may fit
            if not read.dish_query and 1 < len(matches) < len(options):  # "the large one", and two of them are large
                self._answered(waiting, "answered")
                self.offer([options[n - 1] for n in matches], waiting.data.get("quantity") or read.quantity, waiting.data.get("preview", True),
                           "Which of these would you like?", waiting.data.get("replace"))
                return True
        if something_new or not (index or pick):
            return False
        only_a_number = read.option_index and read.quantity == read.option_index and len(options) > 1
        self.note_rules([read], facts)
        self._answered(waiting, "chose")
        self.remember_limits(read, await self.cart_in_progress())
        self.mention_special_requests(read)
        await self.choose(index, pick, waiting.data, None if only_a_number else read.quantity)
        if read.dish_query and self.state.focus:
            self.state.focus.pop("picked", None)  # chosen by its name: "three please" is then a number of portions
        return True

    async def fill_limit(self, waiting: Pending, read: Intent, facts: list[Intent], text: str) -> bool:
        if read.limit_wish == "keep":  # "no, stay within my limit"
            self.note_rules([read], facts)
            await self.resolve(waiting, False)
            return True
        numbers = [int(n) for n in "".join(c if c.isdigit() else " " for c in text.replace(",", "")).split()]
        plain = len(numbers) == 1 and numbers[0] > 25 and not read.dish_query and not read.cuisine
        amount = read.max_total or (numbers[0] if plain else None)
        if not amount and (read.limit_wish == "change" or _CHANGE_IT.search(text.lower())):  # "a new limit", "raise it": to what?
            self.previous = waiting
            self.ask_new_limit()
            return True
        if not amount or read.dish_query or read.cuisine:
            return False
        data = waiting.data
        self.state.order.limit = amount  # said below, in this question's own words
        self.note_rules([read], facts)
        self._answered(waiting, "answered")
        self.say(f"Your limit for this order is now {self.limit_text(amount)}.")
        if data.get("option"):
            await self.add(data["option"], data["quantity"], preview=data.get("preview", True))
        elif data.get("args"):
            await self.edit({k: v for k, v in data["args"].items() if k != "max_total"}, data["done_text"], data.get("dish"))
        elif wish := data.get("intent") or data.get("on_yes"):  # nothing was below the old limit
            self.intent = Intent(**wish | {"max_total": amount, "limit_scope": "order" if data.get("whole_order") else wish.get("limit_scope")})
            await self.run_steps([{"intent": self.intent.model_dump(exclude_none=True)}])
        else:
            cart = await self.cart_in_progress()
            if cart:
                await self.recheck_cart(cart, Intent(max_total=amount))
            elif self.state.order.request and self.state.last_options:
                await self.search_again(None, buy=False)
            else:
                self.ask(WHAT_NEXT)
        return True

    def _answered(self, waiting: Pending, how: str) -> None:
        self.allowed = ANSWER_TOOLS[waiting.kind]
        self.previous, self.state.pending = waiting, None
        self.state.note_answer(waiting.kind, how)
