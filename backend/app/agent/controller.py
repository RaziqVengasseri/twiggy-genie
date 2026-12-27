"""Genie's conversation controller: one message in, one reply out.

Per turn:
1. If a question is waiting and the message is a clear yes, no or choice, resolve exactly that question. Code reads
   the answer (answers.py), so no model is involved in consent.
2. Otherwise read the message into an Intent: rules always, plus one model call when the rules are not sure. An allergy word, an amount
   or a time that neither of them explains is asked about, never passed over (open_rules.py).
3. Remember what it says about the person or this order (state.py), then run the one workflow for that intent with
   only that workflow's tools (workflows.py). Steps live in ordering.py, cart_edits.py, enquiries.py and talk.py.
4. If a new diet or allergy makes the waiting question unsafe, ask a different one. A yes is checked for this again.
5. Save state, messages and usage.

The model never has authority over business or safety rules: those live in code here, and again in the MCP server.
"""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any
from uuid import uuid4

from sqlalchemy.exc import IntegrityError

from app.agent import policy, topics, vocabulary
from app.agent.answers import classify_answer
from app.agent.cart_edits import PRONOUNS
from app.agent.intent import READ_ONLY_INTENTS, Intent, ItemWish, extract_with_llm, merge_intents
from app.agent.llm import LlmClient
from app.agent.mcp_client import TwiggyMCPClient
from app.agent.mood import ANOTHER_SCRIPT
from app.agent.open_rules import after_the_answer, answer_to, left_open, one_by_one, only_the_food, without_the_food
from app.agent.parser import (
    allergens_named,
    extract_with_rules,
    normalise,
    split_clauses,
    split_commands,
    to_number,
    without_permissions,
)
from app.agent.replies import allergens_text, friendly_error, items_text, join_words, line_as_option, money
from app.agent.state import BEFORE_AN_ORDER, ChatMemory, OrderMemory, Pending
from app.agent.talk import TalkSteps
from app.agent.turn import PROPOSALS, WHAT_NEXT, Emit
from app.agent.turn_store import OpenTurn, TurnResult, open_turn, save_turn
from app.agent.vocabulary import base_name, names_match, size_of
from app.agent.workflows import ANSWER_TOOLS, CART, READ, WORKFLOWS, tools_for
from app.auth.service import issue_agent_token
from app.commerce.orders import order_for_confirmation
from app.commerce.rules import strictest
from app.config import get_settings
from app.db import in_session
from app.logging_setup import get_logger

log = get_logger("agent")
MAX_COMMANDS = 5
_CHANGE_IT = re.compile(r"\b(?:raise|increase|change|set|update|extend) (?:it|that)\b|\b(?:new|different|higher|bigger|another|other) one\b")
_GIVES_AN_ORDER = re.compile(r"\b(?:order|add|get|give|bring|send|show|find|want|would like|checkout|cancel|remove|track)\b", re.IGNORECASE)
_LEAVE_IT_OUT = re.compile(r"\W*(?:(?:actually|ok|okay|please|oh|wait|and|but|sorry|hmm|then|well|oops|no|on second thoughts?|you know what)\W+)*(?:no|not (?=the\b)|(?:i|we) (?:don't|do not) want|skip|leave out|omit|without|minus|exclude|except|hold|(?:i'm |i am |we're |we are )?not having)\b(?! more\b)", re.IGNORECASE)
_OF_EACH = re.compile(
    r"\W*(?:(?:actually|ok|okay|please|and|but|sorry|let's|can you|could you|i want|we want|i need|we need|give me)\W+)*(?:double (?:everything|both|all(?: of (?:it|them))?|the lot|each|each one)|"
    r"make (?:both|each|all|all of them|both of them|them all|them both|each one|everything)(?: of them)? (?P<n>\w+)|(?P<m>\w+) of (?:both|each|everything|all)|(?:make (?:it|that|them) )?(?P<k>\w+) each)"
    r"(?: dish| one)?(?: please)?[\s.!?]*$", re.IGNORECASE)
_POLITE_WORDS = re.compile(r"[^a-z() ]+|\b(?:please|pls|thanks|thank you|now|any ?more|after all|the|my|any)\b")
_LIKES = re.compile(  # a taste, not an order: "I like dosas", "I'm vegetarian and I prefer mild food", "I'm not a fan of spicy food"
    r"\W*(?:(?:oh|ok|okay|and|well|hmm|yes|so|also)\W+)*(?:(?:i'm|i am|we're|we are) (?!not\b)[a-z -]{3,30}?(?:[,.;]| and\b| but\b)+\W*(?:and |but )?)?(?:"
    r"(?:i|we) (?:really |quite |do |just |usually |normally |generally |mostly |always |only )*(?:(?:don't|do not) (?:really |usually )?)?(?:like|love|enjoy|adore|prefer|eat|hate) (?!to\b)|"
    r"(?:i'm|i am|we're|we are) (?:not )?(?:really )?(?:a |an )?(?:big |huge |great )?(?:fans? of|into) )", re.IGNORECASE)
_MAKE_IT = re.compile(r"(?:please |just |also )*make (?:it|that|them|those)\b", re.IGNORECASE)
_ORDER_IT = re.compile(r"\W*(?:(?:ok|okay|then|so|just|please|i'll|let's|lets|now|great|good)[\s,]+)*(?:order|buy|book) (?:it|that|this)(?:[\s,]+(?:please|then|now|too))*\W*$", re.IGNORECASE)
_KEEP_THE_DISH = re.compile(
    r"\W*(?:(?:no|nope|nah|ok|okay|thanks|thank you|please|actually|just|then|i'll|i will|i'd rather|let's|we'll)\b\W*)*(?:keep|leave|stay with|stick with|stick to) (?:the|my|that|both|all) "
    r"(?P<dish>[a-z' ]+?)(?: (?:please|then|thanks|as it is|as is|for now|only|instead|in (?:my|the) cart))*\W*", re.IGNORECASE)
_YES_IF = re.compile(  # "Yes, only if it's less than 250", "go ahead, provided it comes within 40 minutes"
    r"\W*(?:(?:yes|yeah|yep|yup|ok|okay|sure|fine|alright|please|genie|go ahead|go for it|do it|do that|confirm(?:ed)?|place (?:it|the order|my order)|order it)\b\W*)+(?:(?:but|and)\b\W*)?(?:only\b\W*)?"
    r"(?:if|when|as long as|so long as|provided(?: that)?|providing(?: that)?|assuming(?: that)?|on (?:the |one )?condition(?: that)?)\b(?P<met>.+)", re.IGNORECASE | re.DOTALL)
_JUST_A_NUMBER = re.compile(r"\W*(?:rs\.? ?)?\d+\W*", re.IGNORECASE)
_YES_FIRST = re.compile(r"\W*(?:yes|yeah|yep|yup|confirm(?:ed)?|place (?:it|the order))\b", re.IGNORECASE)
_IF_YOU_CAN = re.compile(r"(?:possible|you (?:can|could|may|want|like|please|don't mind|do not mind)|i (?:may|can|could)|(?:it|that)(?:'s| is) (?:ok|okay|fine|possible|all ?right))\W*", re.IGNORECASE)
_BARE_NUMBER = re.compile(  # "if it comes in 20", "if it's 250": no unit, so only the words in front can tell minutes from rupees
    r"(?P<time>\b(?:in|within|takes?|taking|needs?) (?:about |only |just |around |like )?)?(?<![\d.:])(?P<number>\d{1,5})(?![\d.:]| ?(?:percent|per cent|am|pm|o'?clock|st|nd|rd|th|stars?|portions?|plates?|pieces?|"
    r"servings?|people|persons?|times|years?|calories|kcal|km|cm|gm?|grams?|ml|kg)\b| ?%)")
_NO_MONEY = re.compile(r"\b(?:flat|room|house|door|floor|block|sector|street|road|lane|gate|tower|pin ?code|code|coupon|voucher|phone|mobile|number|no\.)\b", re.IGNORECASE)
_THAT_ONE = re.compile(r"\b(?:it|that|this|one)\b", re.IGNORECASE)
_ABOUT_A_DISH = ("ask_price", "ask_info")
_HYPOTHETICAL = re.compile(r"(?:what )?(?:if|suppose|assuming|when|unless)\b", re.IGNORECASE)


def _bare_limit(text: str, total: int = 0) -> dict[str, Any] | None:
    """"If it's 250" is about rupees and "if it comes in 20" is about minutes. A small number without such a word says too little,
    and the total itself is no news."""
    found = next((n for n in _BARE_NUMBER.finditer(normalise(text)) if int(n["number"]) != total), None) if not _NO_MONEY.search(text) else None
    if found is None:
        return None
    number = int(found["number"])
    if found["time"]:
        return {"max_eta_minutes": number} if 5 <= number <= 180 else None
    return {"max_total": number, "limit_scope": "order"} if number >= 50 else None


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
        client_message_id: str | None = None,
        emit: Emit | None = None,
    ) -> TurnResult:
        started, turn_id = time.perf_counter(), uuid4().hex
        text = text.strip()
        opened = await self._open(user_id, conversation_id, text or {"confirm": "Yes, go ahead.", "decline": "No."}.get(action or "", ""),
                                  turn_id, f"{user_id}:{client_message_id}" if client_message_id else None, emit)
        if isinstance(opened, TurnResult):  # this message was answered before, and only its answer got lost on the way
            await _finish(Conversationalist(self, None, None, opened.conversation_id, emit), opened)
            return opened
        user, state = opened.user, opened.state
        turn = Conversationalist(self, user, state, opened.conversation_id, emit)
        try:
            async with TwiggyMCPClient(opened.token, asgi_app=self.asgi_app, mode=self.mcp_mode) as client:
                turn.client = client
                await turn.handle(text, action, pending_id)
                if not turn.reply_text and not turn.repeat_question():
                    turn.ask(WHAT_NEXT)  # never answer with silence
                await turn.tell_the_cart()
                turn.mention_elsewhere(opened.elsewhere)
        except Exception:  # a failure must never become an approval or an order
            log.exception("turn_failed conversation=%s", opened.conversation_id)
            await turn.explain_failure()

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
        result = TurnResult(opened.conversation_id, turn.reply_text, turn.cards, turn.trace, usage, intent=turn.intent.summary() if turn.intent else None)
        result = await in_session(save_turn, turn_id, user, state, result)
        await _finish(turn, result)
        return result

    async def _open(self, user_id: str, conversation_id: str | None, shown: str, turn_id: str, client_key: str | None,
                    emit: Emit | None) -> OpenTurn | TurnResult:
        """Wait until this message may start. Normally that is at once; otherwise the one before it is still being worked on."""
        arrived, told = time.monotonic(), None
        while True:
            overtake = time.monotonic() - arrived >= get_settings().turn_wait_seconds
            try:
                opened = await in_session(open_turn, user_id, conversation_id, shown, turn_id, client_key, told, overtake)
            except IntegrityError:  # the same message arrived twice at the same moment, and the other one is in already
                opened = None
            if opened is not None:
                return opened
            if told is None:
                told = await self._tell_early(user_id, shown)
                if emit:
                    await emit({"type": "status", "text": "Finishing your last message first"})
            await asyncio.sleep(0.1)

    async def _tell_early(self, user_id: str, text: str) -> dict[str, Any]:
        """An allergy, a diet or a lower limit in a message that has to wait. The cart learns it at once, so the server can still stop
        an order that is being placed at this very moment."""
        reads = [extract_with_rules(part, vocabulary.dish_names(), vocabulary.restaurant_names()) for part in split_commands(text)]
        told = {"allergens": policy.unique(*((read.my_allergens if read.is_question else read.allergens) + read.unchecked for read in reads)),
                "diet": strictest(*(read.my_diet for read in reads)),
                "limit": min((read.max_total - read.limit_below for read in reads if read.max_total and read.is_fact), default=None)}
        if any(told.values()):
            token = await in_session(issue_agent_token, user_id)
            async with TwiggyMCPClient(token, asgi_app=self.asgi_app, mode=self.mcp_mode) as client:
                if told["allergens"] or told["diet"]:
                    await client.call("edit_cart", {"action": "add_rules", "exclude_allergens": told["allergens"], "diet": told["diet"]})
                cart = (await client.call("view_cart")).data if told["limit"] else {}
                if cart and told["limit"] < (cart["budget"]["spending_limit"] or told["limit"] + 1):
                    await client.call("edit_cart", {"action": "set_limit", "max_total": told["limit"], "cart_version": cart["version"]})
        return told


async def _finish(turn: Conversationalist, result: TurnResult) -> None:
    await turn.stream_text(result.reply)
    await turn.emit({"type": "message", "text": result.reply, "cards": result.cards})
    await turn.emit({"type": "done", "conversation_id": result.conversation_id, "usage": result.usage, "pending": result.pending,
                     "pending_id": result.pending_id, "quick_replies": result.quick_replies, "context": result.context})


def as_one_wish(commands: list[str], intents: list[Intent]) -> list[Intent]:
    """"Two dosas, make them mild", "a dosa. I'm vegetarian, and nothing spicy": the second part describes the first one.
    "I need dinner within 40 minutes. Order an idli": the first part describes the second one."""
    wishes: list[Intent] = []
    for text, more in zip(commands, intents, strict=False):
        if wishes and wishes[-1].is_general and more.intent in ("order_food", "add_item") and (more.dish_query or more.cuisine):
            wishes[-1] = more.within(wishes[-1])  # "I need dinner within 40 minutes. Order an idli" asks for one dish, not two
            continue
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
                r"to|for|with|is|fine|good|enough|the|my|limit|budget|more|than|above|over|rs|rupees|inr|please|total|in|this|order|a|of|and|alright|sure|then|"
                r"stretch|extend|raise|increase|push|reach|manage|afford|further|beyond|higher|far|as|bit|little|absolute|ceiling|anything|nothing|genie|today|tonight|so|well|hmm)\b|\W)*")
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
        self.message, self.other_script = text, bool(ANOTHER_SCRIPT.search(text))
        asked = focus.pop("asked", None)  # it counts for the next message only
        self.asked_dish = dict(focus, asked=asked) if asked else None
        if self.answers_another_question(text, action, pending_id):
            self.say("That answer belongs to an earlier question, so I haven't done anything." if pending_id else
                     "I can't tell which question that button belongs to, so I haven't done anything.")
            if not self.repeat_question():
                self.ask(WHAT_NEXT)
            return
        if waiting and waiting.data.get("slot") == "rule" and not action:
            if await self.fill_rule(waiting, text):
                return
            waiting = self.state.pending  # the question that waited before that one
        said, text = text, without_permissions(text, self.rules.allergens)
        if said and not text:  # "peanuts are fine", and nobody asked to leave them out
            self.say("Good to know. I wasn't leaving that out.")
            if not self.repeat_question():
                self.ask(WHAT_NEXT)
            return
        kind, amount = (waiting.asks, waiting.data.get("amount")) if waiting else (None, None)
        if waiting and waiting.kind in BEFORE_AN_ORDER and _YES_FIRST.match(text):
            amount = waiting.total  # "yes, ₹286" is a yes, if that is the total. "I approve ₹286" speaks of the budget and places nothing
        answer = {"confirm": "yes", "decline": "no"}.get(action or "") or classify_answer(text, kind, amount)
        if answer == "other" and waiting and self.keeps_what_is_there(waiting, text):
            answer = "no"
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

    def answers_another_question(self, text: str, action: str | None, pending_id: str | None) -> bool:
        """A client says with `pending_id` which question was on the screen ("" for none). A button must say it, or it does nothing.

        If that is no longer the question that waits, "yes", "2" or "the second one" would hit the wrong one. A sentence that
        says what it wants by itself is fine.
        """
        waiting = self.state.pending
        if pending_id is None:
            return bool(action and waiting)
        return pending_id != (waiting.id if waiting else "") and (action is not None or self.only_an_answer(text))

    def keeps_what_is_there(self, waiting: Pending, text: str) -> bool:
        """"Would you like one of these instead?" - "No, keep the dosa": only what is in the cart can be kept, so this is a no."""
        kept = _KEEP_THE_DISH.fullmatch(text) if waiting.kind in ("choose_option", "replace_cart", "resolve_conflict") else None
        return bool(kept) and any(names_match(line["name"], kept["dish"]) for line in (self.state.cart or {}).get("items", []))

    def only_an_answer(self, text: str) -> bool:
        if any(classify_answer(text, kind) != "other" for kind in ANSWER_TOOLS) or _JUST_A_NUMBER.fullmatch(text):
            return True
        read = self.read_by_rules(text)
        names_food = read.dish_query or read.cuisine or read.meal_type or read.restaurant_name or read.asks_for_food
        return read.intent in ("order_food", "add_item", "other") and not (read.is_question or names_food) and bool(
            read.option_index or read.options or read.every or read.quantity or read.pick)

    async def explain_failure(self) -> None:
        """Something broke on our side. Say what is true now. If an order was asked for, look whether it exists, and never guess."""
        call = next((c for c in reversed(self.client.calls if self.client else []) if c.name == "place_order"), None)
        self.reply_text, self.cards = "", []
        self.state.pending, self.state.queue = None, []
        if call is None:
            self.say("Sorry, something went wrong on my side and nothing was ordered. Please check your cart and try again.")
            return
        try:
            order = await in_session(order_for_confirmation, self.user.user_id, call.arguments["confirmation_id"])
            if order is None:
                self.say("Sorry, something went wrong on my side and the order was not placed. Say \"checkout\" to review it again.")
            else:
                self.show_receipt(order.model_dump(mode="json"), "Order placed!")
        except Exception:
            log.exception("order_unknown conversation=%s", self.conversation_id)
            self.reply_text = ("Sorry, something went wrong on my side, and I can't see right now whether your order was placed. "
                               "Please look at the Orders page before you order again.")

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
        condition = self.condition_in(text)
        if condition:
            text = f"place it only if {condition}"  # the condition counts, so this is no yes yet: the order is checked and shown again
        read = extract_with_rules(text, vocabulary.dish_names(), vocabulary.restaurant_names())
        if condition and read.intent == "checkout" and not (read.max_total or read.max_eta_minutes or read.side_topic) and (limit := _bare_limit(condition)):
            return read.model_copy(update=limit)
        if read.topic == "cities":  # "a dosa in Mumbai" can't be ordered from Delhi, but in Mumbai the city adds nothing
            here = vocabulary.without_city(text, self.user.city)
            wish = extract_with_rules(here, vocabulary.dish_names(), vocabulary.restaurant_names()) if here != text else read
            if wish.intent != "ask_info" and not wish.is_vague:
                return wish
        return self.what_must_go(read, text)

    def condition_in(self, text: str) -> str | None:
        """What a "yes, if ..." to "Shall I place it?" depends on."""
        waiting = self.state.pending
        found = _YES_IF.fullmatch(text) if waiting and waiting.kind in BEFORE_AN_ORDER else None
        return found["met"].strip() if found else None

    async def weigh_condition(self, condition: str, read: Intent) -> None:
        """"Yes, if my friend agrees": money, time and food are checked by code. Of anything else, say what is known. The order is shown again either way."""
        if read.max_total or read.max_eta_minutes or read.diet or read.allergens or read.unchecked or read.avoid_dishes or read.side_topic or _IF_YOU_CAN.fullmatch(condition):
            return
        self.allowed = READ
        cart = await self.cart_in_progress()
        if cart and read.spice:
            for line in cart["items"][:3]:
                self.say(self._describe(line_as_option(line, cart), read, "spice"))
        elif cart and re.search(r"\bopen\b", condition, re.IGNORECASE):
            self.say(f"{cart['restaurant_name']} is open now.")
        else:
            self.say("I can't check that condition for you, so I haven't placed the order yet.")

    def limit_to_ask_about(self, text: str, reads: list[Intent]) -> dict[str, Any] | None:
        """"I'd rather pay 250", "250 or nothing": after "Shall I place it?", a number that nobody understood is asked about and never passed over."""
        waiting, alone = self.state.pending, self.read_by_rules(text)
        if waiting is None or waiting.kind not in BEFORE_AN_ORDER or any(read.max_total or read.max_eta_minutes for read in reads):
            return None
        empty_question = alone.is_question and not (alone.certain or alone.topic)
        nothing_said = not alone.has_food_signal() and (alone.is_vague or alone.too_many or empty_question)
        return _bare_limit(text, waiting.total) if nothing_said else None

    def on_screen(self) -> list[dict[str, Any]]:
        return self.state.pending.data["options"] if self.state.pending and self.state.pending.kind == "choose_option" else []

    def what_is_inside(self, read: Intent) -> Intent:
        """"Remove the peanuts", and no dish here is called that: nobody can take them out of a dish, so it is a rule for this order.
        "There's no peanut in your cart" would be wrong, because the lemon rice in it contains some."""
        if read.intent not in ("remove_item", "swap_item") or not read.target_reference:
            return read
        dishes = [dish["name"] for dish in (*(self.state.cart or {}).get("items", []), *self.on_screen())]
        named = [read.target_reference, *(item.dish for item in read.other_items if read.intent == "remove_item")]
        inside = [name for name in named if only_the_food(name, vocabulary.dish_names()) and not any(names_match(dish, name) for dish in dishes)]
        if not inside:
            return read
        first, *more = [name for name in named if name not in inside] or [None]
        update = {"target_reference": first, "other_items": [ItemWish(dish=name) for name in more], "allergens": sorted({*read.allergens, *allergens_named(" ".join(inside))})}
        if first is None or read.intent == "swap_item":
            update |= {"intent": "set_preferences", "target_reference": None, "dish_query": None, "exact_dish": False, "size": None, "quantity": None, "every": False, "definite": False}
        return read.model_copy(update=update)

    def what_must_go(self, read: Intent, text: str) -> Intent:
        """"No dosa please", with a dosa in the cart: it goes. "No paneer" is about what is in a dish, so that stays a rule.
        "No dosa, just the vada": if both are there, the dosa goes. If only the dosa is there, it is swapped."""
        read = self.what_is_inside(read)
        lines, on_screen = (self.state.cart or {}).get("items", []), self.on_screen()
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
        if not self.agent.llm.enabled or self.model_read:
            return rules
        if not (rules.needs_model or get_settings().llm_reads_all or self.rule_left_open(text, [rules])):
            return rules
        self.model_read = True
        await self.emit({"type": "status", "text": "Understanding your request"})
        read, usage, error = await extract_with_llm(
            self.agent.llm, text, self.model_context(), user_id=self.user.user_id, conversation_id=self.conversation_id,
            dish_names=vocabulary.dish_names())
        self.llm_usage.add(usage)
        if error:
            await self.emit({"type": "status", "text": "Model unavailable, using the built-in parser"})
        return self.what_is_inside(merge_intents(read, rules))

    def rule_left_open(self, text: str, reads: list[Intent]) -> Intent | None:
        """An allergy word, an amount or a time in this message that no reading explains."""
        waiting, cart = self.state.pending, self.state.cart or {}
        dishes = [*self.state.last_options, *(waiting.dishes if waiting else [])]
        prices = {waiting.total if waiting else 0, cart.get("total", 0), *(dish.get("price", 0) for dish in dishes), *(line["unit_price"] for line in cart.get("items", []))}
        return left_open(text, reads, self.rules, vocabulary.dish_names(), prices)

    def ask_about_rule(self, rules: list[Intent], wishes: list[Intent], noted: list[Intent] | None = None) -> None:
        """"Proceed, so long as it contains nary a nut": nobody understood what the nut is about, and a rule must not get lost.
        So this is asked before anything else is done, and the rest of the message waits for the answer."""
        rule, waiting = rules[0], self.state.pending
        if rule.allergens:
            question = f"Should I leave out everything with {allergens_text(rule.allergens)}? (yes/no)"
        elif rule.max_total:
            question = f"Is {money(rule.max_total)} your limit for this order? (yes/no)"
        else:
            question = f"Is {rule.max_eta_minutes} minutes the longest you want to wait for this order? (yes/no)"
        stored = {name: [one.model_dump(exclude_none=True) for one in some] for name, some in (("then", rules[1:]), ("wishes", wishes), ("noted", noted or []))}
        self.ask(question, Pending(kind="clarify", data={
            "slot": "rule", "on_yes": rule.model_dump(exclude_none=True), "before": waiting.model_dump(mode="json") if waiting else None, **stored}))

    async def fill_rule(self, waiting: Pending, text: str) -> bool:
        """"Should I leave out everything with peanuts?" - "I'm allergic to them", "no, I love peanuts", "yes, and make it two".

        If the message is about something else, the rule counts. That is the safe side, and one sentence takes it back.
        """
        data, plain = waiting.data, classify_answer(text, waiting.kind)
        answer, rule = answer_to(Intent(**data["on_yes"]), text, self.read_by_rules(text), plain)
        if answer == "other":
            self._answered(waiting, "passed over")
            self.state.pending = Pending(**data["before"]) if data["before"] else None
            self.note_rules([], [rule, *(Intent(**more) for more in data["then"])])
            return False
        data["on_yes"] = rule.model_dump(exclude_none=True)
        if plain == "other" and (rest := after_the_answer(text)):
            more = without_the_food(self.read_by_rules(rest), rule.allergens)
            if more.certain and more.intent != "set_preferences" and not more.is_question and (more.has_food_signal() or more.quantity):
                data["wishes"].append(more.model_dump(exclude_none=True))
        await self.resolve(waiting, answer == "yes")
        return True

    async def follow_rule(self, data: dict[str, Any], yes: bool) -> None:
        """Now it is known what the word was about, so the message goes on as if it had been clear."""
        rule, wishes = Intent(**data["on_yes"]), [Intent(**wish).model_copy(update={"unread": [], "unchecked": []}) for wish in data["wishes"]]
        noted = [Intent(**one) for one in data["noted"]] + ([rule] if yes else [])
        self.previous, self.state.pending = None, Pending(**data["before"]) if data["before"] else None
        if yes:
            self.note_rules([], [rule])
            wishes = [without_the_food(wish, rule.allergens) for wish in wishes]
        else:
            self.say("Okay, then that is no rule for this order.")
        if data["then"]:
            self.ask_about_rule([Intent(**one) for one in data["then"]], wishes, noted)
            return
        if noted:
            only_how = [wish for wish in wishes if wish.intent in ("order_food", "add_item") and not (wish.has_food_signal() or wish.option_index)]
            rule = noted[0].joined([*noted[1:], *only_how])  # "a vegetarian meal devoid of peanuts, not exceeding 400": without the peanuts, no dish is left
            wishes = [rule, *(wish for wish in wishes if wish not in only_how)]
        self.intent = wishes[0] if wishes else rule
        if wishes:
            await self.run_steps([{"intent": wish.model_dump(exclude_none=True)} for wish in wishes])
        elif not self.repeat_question():
            self.ask(WHAT_NEXT)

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

    def for_each_dish(self, text: str) -> str:
        """"Double everything", "two of each": one command for every dish in the cart."""
        lines, said = (self.state.cart or {}).get("items", []), _OF_EACH.match(text)
        if not said or not 2 <= len(lines) <= MAX_COMMANDS:
            return text
        word = said["n"] or said["m"] or said["k"]
        number = to_number(word)
        if word and not number:
            return text  # "make everything spicy"
        kinds = [base_name(line["name"]).lower() for line in lines]
        return ", ".join(f"make the {kind if kinds.count(kind) == 1 else line['name'].lower()} {number or 2 * line['quantity']}" for line, kind in zip(lines, kinds, strict=True))

    async def run_message(self, text: str) -> None:
        text = self.for_each_dish(text)
        commands, facts = self.read_parts(text)
        intents = as_one_wish(commands, [await self.understand(part) for part in commands[:MAX_COMMANDS]])
        useful = [i for i in intents if i.intent != "other" and not i.is_vague] or intents[:1]
        if limit := self.limit_to_ask_about(text, [*intents, *facts]):
            what = f"{money(limit['max_total'])} your limit" if "max_total" in limit else f"{limit['max_eta_minutes']} minutes the longest you want to wait"
            wish = Intent(intent="set_preferences", certain=True, **limit)
            self.ask(f"Is {what} for this order? (yes/no)", Pending(kind="clarify", data={
                "on_yes": wish.model_dump(exclude_none=True), "before": self.state.pending.model_dump(mode="json") if self.state.pending else None}))
            return
        if (condition := self.condition_in(text)) and useful and useful[0].intent == "checkout" and not facts:
            await self.weigh_condition(condition, useful[0])
        self.note_rules([*useful, self.read_by_rules(text)] if "?" in text else useful, facts)
        if rule := self.rule_left_open(text, [*intents, *facts]):
            self.say("I didn't understand every word of that, and I don't want to miss an allergy." if rule.allergens else "")
            self.ask_about_rule(one_by_one(rule), [i for i in useful if i.intent not in ("other", "leave_as_is", "set_preferences") and not i.is_vague])
            return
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
        if intent.relax:
            self.refuse_to_relax()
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
            if intent.max_total and (intent.counts_for_order or intent.limit_scope == "order" and (not intent.is_question or intent.intent in ("browse", "recommend"))):
                order.limit = intent.max_total
            if intent.max_eta_minutes and intent.counts_for_order:
                order.max_eta = intent.max_eta_minutes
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
        await self.tell_the_cart()
        cart = await self.cart_in_progress()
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
        if cart and (await self.ask_about_conflict(cart) or waiting.kind in BEFORE_AN_ORDER and self.ask_about_time(cart)):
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
        if not yes and data.get("slot") == "rule":
            await self.follow_rule(data, yes)
            return
        if not yes:
            self.decline(waiting)
            if queue:
                self.say("I've stopped there and skipped the rest of that request.")
            return
        self.more_to_come = bool(queue)
        if data.get("slot") == "rule":
            await self.follow_rule(data, yes)
            return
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
        if queue and waiting.kind in BEFORE_AN_ORDER and self.state.pending is None:  # bought: what is left of that message must not start a new order
            looks = [step for step in queue if step.get("intent", {}).get("intent") in READ_ONLY_INTENTS]
            if len(looks) < len(queue):
                self.say("The rest of that request came too late for this order, so I've left it out.")
            queue = looks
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
