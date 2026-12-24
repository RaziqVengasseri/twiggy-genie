"""Turning a user message into a structured intent.

Two extractors produce the same `Intent` model:
- `extract_with_llm`: one Groq call that returns JSON (language understanding only, no decisions).
- `extract_with_rules`: a deterministic keyword/regex parser. It is the offline fallback when no API key is
  set or the model fails, and it double-checks hard constraints.

`merge_intents` combines them so hard constraints can only get stricter: the lower spending limit wins,
the shorter ETA wins, allergen lists are united, a stricter diet wins. The LLM can never relax a rule.
"""

from __future__ import annotations

import json
import re
from typing import Literal

from pydantic import BaseModel, Field, ValidationError, field_validator

from app.agent.llm import LlmClient, LlmUsage
from app.commerce.rules import normalize_allergens

IntentName = Literal[
    "order_food", "add_item", "change_quantity", "remove_item", "swap_item", "view_cart", "checkout",
    "confirm", "decline", "track_order", "cancel_order", "clear_cart", "greeting", "help", "other",
]
Spice = Literal["mild", "medium", "spicy", "less_spicy", "more_spicy"]
CUISINES = ("South Indian", "North Indian", "Chinese", "Biryani", "Street Food", "Healthy", "Desserts", "Seafood")


class Intent(BaseModel):
    intent: IntentName = "other"
    dish_query: str | None = None
    cuisine: str | None = None
    restaurant_name: str | None = None
    quantity: int | None = Field(default=None, ge=1, le=25)
    max_total: int | None = Field(default=None, ge=1, le=100_000)
    max_eta_minutes: int | None = Field(default=None, ge=5, le=240)
    spice: Spice | None = None
    diet: Literal["veg", "jain", "eggetarian", "nonveg", "vegan"] | None = None
    allergens: list[str] = Field(default_factory=list)
    meal_type: Literal["breakfast", "lunch", "dinner", "snack", "dessert"] | None = None
    qualities: list[str] = Field(default_factory=list)
    target_reference: str | None = None
    replacement_query: str | None = None
    option_index: int | None = Field(default=None, ge=1, le=10)
    recommendation_requested: bool = False
    is_vague: bool = False
    clarifying_question: str | None = None
    source: str = "rules"

    @field_validator("cuisine")
    @classmethod
    def _known_cuisine(cls, value: str | None) -> str | None:
        if not value:
            return None
        for cuisine in CUISINES:
            if cuisine.lower() == value.strip().lower():
                return cuisine
        return None

    @field_validator("allergens")
    @classmethod
    def _norm_allergens(cls, value: list[str]) -> list[str]:
        return normalize_allergens(value)

    def has_food_signal(self) -> bool:
        descriptive = [q for q in self.qualities if q not in _SOFT_QUALITIES]
        return bool(
            self.dish_query or self.cuisine or self.restaurant_name or self.meal_type or descriptive
            or self.recommendation_requested
        )

    def has_hard_constraints(self) -> bool:
        return bool(
            self.max_total or self.max_eta_minutes or self.spice or self.diet or self.allergens
        )


# --------------------------------------------------------------------------- deterministic parser

_NUMBER_WORDS = {
    "one": 1, "a": 1, "an": 1, "single": 1, "two": 2, "couple": 2, "pair": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "dozen": 12,
}
_CUISINE_WORDS = [
    ("south indian", "South Indian"), ("north indian", "North Indian"), ("chinese", "Chinese"),
    ("street food", "Street Food"), ("chaat", "Street Food"), ("healthy", "Healthy"),
    ("desserts", "Desserts"), ("dessert", "Desserts"), ("sweets", "Desserts"), ("seafood", "Seafood"),
    ("sea food", "Seafood"),
]
_ALLERGEN_WORDS = [
    "tree nuts", "tree nut", "peanuts", "peanut", "groundnuts", "groundnut", "cashews", "cashew", "almonds",
    "almond", "nuts", "nut", "dairy", "milk", "lactose", "gluten", "wheat", "soya", "soy", "shellfish",
    "prawns", "prawn", "shrimp", "crab", "eggs", "egg",
]
_AFFIRM = {
    "yes", "yeah", "yep", "yup", "sure", "ok", "okay", "confirm", "confirmed", "go", "ahead", "place", "it",
    "the", "order", "my", "do", "please", "proceed", "approve", "approved", "sounds", "good", "haan", "ji",
    "thanks", "thank", "you", "fine", "is", "that", "correct", "absolutely", "right", "alright", "all", "y",
    "of", "course", "definitely", "this", "amount", "high", "value", "again", "book",
}
_AFFIRM_STRONG = {"yes", "yeah", "yep", "yup", "sure", "ok", "okay", "confirm", "confirmed", "go", "place",
                  "proceed", "approve", "approved", "haan", "y", "absolutely", "definitely", "correct", "book"}
_DECLINE = {"no", "nope", "nah", "dont", "don't", "do", "not", "cancel", "it", "that", "stop", "never", "mind",
            "nevermind", "leave", "skip", "please", "thanks", "wait", "this", "order"}
_DECLINE_STRONG = {"no", "nope", "nah", "dont", "don't", "cancel", "stop", "never", "skip", "nevermind"}
_GENERIC_FOOD_TOKENS = {"veg", "special", "combo", "large", "regular", "coastal", "masala", "fry", "roll", "bowl",
                        "curry", "rice", "salad", "sambar"}
_QUALITY_WORDS = ("light", "healthy", "nice", "comfort", "filling", "heavy", "quick", "cheap", "fancy", "special",
                  "tasty", "good")
# Words that express mood but give nothing to search on ("something nice" is still vague).
_SOFT_QUALITIES = {"nice", "good", "tasty", "special", "fancy"}
_ORDINALS = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4,
             "fifth": 5, "5th": 5, "last": -1}


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", text.lower())


def is_affirmative(text: str) -> bool:
    words = _words(text)
    return bool(words) and len(words) <= 10 and set(words) <= _AFFIRM and bool(set(words) & _AFFIRM_STRONG)


def is_negative(text: str) -> bool:
    words = _words(text)
    return bool(words) and len(words) <= 8 and set(words) <= _DECLINE and bool(set(words) & _DECLINE_STRONG)


def _to_number(token: str) -> int | None:
    if token.isdigit():
        value = int(token)
        return value if 1 <= value <= 25 else None
    return _NUMBER_WORDS.get(token)


def _singular(text: str) -> str:
    return re.sub(r"\b([a-z]{3,})s\b", r"\1", text)


def _find_dish_query(text: str, vocab: list[str]) -> tuple[str | None, int]:
    """Return (dish_query, position). Prefer the longest full base dish name, else food words."""
    low = " " + _singular(text.lower()) + " "
    best = None
    for name in sorted(vocab, key=len, reverse=True):
        needle = " " + _singular(name.lower()) + " "
        if needle in low:
            best = name.lower()
            break
    if best:
        return best, low.find(_singular(best)) - 1  # -1 undoes the leading padding space
    tokens = []
    vocab_tokens = {t for name in vocab for t in _words(_singular(name)) if len(t) >= 3}
    for word in _words(_singular(text)):
        if word in vocab_tokens and word not in _GENERIC_FOOD_TOKENS and word not in tokens:
            tokens.append(word)
    if not tokens:
        return None, -1
    return " ".join(tokens), low.find(tokens[0]) - 1


def _strip_allergen_phrases(low: str) -> str:
    """Remove "no peanuts", "allergic to soy", "gluten free"... so they are not mistaken for dish words."""
    for word in _ALLERGEN_WORDS:
        w = re.escape(word)
        low = re.sub(
            rf"\b(?:no|without|avoid|zero|not)\s+(?:any\s+)?{w}\b|\b{w}[- ]free\b|"
            rf"\ballergic to\s+(?:\w+\s+)?{w}\b|\b{w} allerg(?:y|ic)\b",
            " ",
            low,
        )
    return low


def extract_with_rules(text: str, dish_vocab: list[str]) -> Intent:
    raw = text.strip()
    low = raw.lower()
    data: dict = {"source": "rules"}

    # Hard constraints -----------------------------------------------------------------------------
    m = re.search(
        r"(?:under|below|less than|within|up ?to|upto|max(?:imum)?|not more than|no more than|budget(?: of| is)?|"
        r"cheaper than)\s*(?:rs\.?|inr|₹)?\s*(\d{2,6})(?!\s*(?:min|mins|minute|minutes)\b)",
        low,
    )
    if m:
        data["max_total"] = int(m.group(1))
    m = re.search(r"(?:in|within|under|less than)\s*(\d{1,3})\s*(?:min|mins|minute|minutes)\b", low)
    if m:
        data["max_eta_minutes"] = int(m.group(1))
    if re.search(r"\b(less spicy|less spice|milder|not (?:too |very )?spicy|not hot|non[- ]spicy)\b", low):
        data["spice"] = "less_spicy"
    elif re.search(r"\b(extra|very|super|really) (?:spicy|hot)\b", low):
        data["spice"] = "more_spicy"
    elif re.search(r"\bmild\b", low):
        data["spice"] = "mild"
    elif re.search(r"\b(spicy|hot|fiery)\b", low):
        data["spice"] = "spicy"
    if re.search(r"\bjain\b", low):
        data["diet"] = "jain"
    elif re.search(r"\bvegan\b", low):
        data["diet"] = "vegan"
    elif re.search(r"\beggetarian\b", low):
        data["diet"] = "eggetarian"
    elif re.search(r"\bnon[- ]?veg(?:etarian)?\b", low):
        data["diet"] = "nonveg"
    elif re.search(r"\bvegetarian\b|\bpure veg\b|\bi(?:'m| am) veg\b|\bveg only\b|\bveg food\b", low):
        data["diet"] = "veg"
    allergens = []
    for word in _ALLERGEN_WORDS:
        w = re.escape(word)
        if re.search(
            rf"\b(?:no|without|avoid|zero|not)\s+(?:any\s+)?{w}\b|\b{w}[- ]free\b|"
            rf"\ballergic to\s+(?:\w+\s+)?{w}\b|\b{w} allerg(?:y|ic)\b",
            low,
        ):
            allergens.append(word)
    data["allergens"] = allergens

    # Food signals ----------------------------------------------------------------------------------
    for word, cuisine in _CUISINE_WORDS:
        if re.search(rf"\b{word}\b", low):
            data["cuisine"] = cuisine
            if cuisine == "Desserts":
                data["meal_type"] = "dessert"
            break
    for meal in ("breakfast", "lunch", "dinner", "snack"):
        if re.search(rf"\b{meal}\b", low):
            data["meal_type"] = meal
    data["qualities"] = [q for q in _QUALITY_WORDS if re.search(rf"\b{q}\b", low)]
    m = re.search(r"\bfrom\s+([a-z][\w']*(?:\s+[a-z0-9][\w']*){0,4})", raw, re.IGNORECASE)
    if m:
        name = re.split(r"[,.;!?]| whatever| please| and ", m.group(1), maxsplit=1)[0].strip()
        if name and name.split()[0].lower() not in {"the", "my", "your", "a", "an", "any", "there", "here", "them"}:
            data["restaurant_name"] = name
    data["recommendation_requested"] = bool(
        re.search(r"whatever (?:they|you) recommend|\brecommend|surprise me|your (?:choice|pick)|best (?:dish|thing)", low)
    )
    food_text = _strip_allergen_phrases(low)
    dish_query, dish_pos = _find_dish_query(food_text, dish_vocab)
    if dish_query and data.get("restaurant_name") and dish_query in data["restaurant_name"].lower():
        dish_query = None  # words came from the restaurant's name, not a dish
    if dish_query:
        data["dish_query"] = dish_query
    low_for_qty = food_text

    # Quantity ---------------------------------------------------------------------------------------
    m = re.search(r"\bmake (?:it|that|them)\s+(\w+)", low)
    if m and _to_number(m.group(1)):
        data["quantity"] = _to_number(m.group(1))
    m_people = re.search(r"\bfor\s+(\w+)(?:\s+(?:people|persons|of us|ppl))?\b", low)
    if "quantity" not in data and m_people and _to_number(m_people.group(1)) and m_people.group(1) not in ("a", "an"):
        data["quantity"] = _to_number(m_people.group(1))
    if "quantity" not in data and dish_pos > 0:
        before = _words(low_for_qty[:dish_pos])[-3:]
        for token in reversed(before):
            if token in ("plates", "plate", "portions", "portion", "of", "servings"):
                continue
            number = _to_number(token)
            if number and token not in ("a", "an"):
                data["quantity"] = number
            break

    # Intent -----------------------------------------------------------------------------------------
    m_swap = re.search(r"\b(?:swap|replace|switch)\s+(?:the |my |that )?(.+?)\s+(?:for|with)\s+(.+)", low)
    m_change_to = re.search(r"\bchange\s+(?:the |my )?(.+?)\s+to\s+(.+)", low)
    m_ordinal = re.search(r"\b(first|1st|second|2nd|third|3rd|fourth|4th|fifth|5th|last)\b(?: one| option)?", low)
    m_option = re.fullmatch(r"\s*(?:option\s*)?#?\s*([1-5])\s*", low)
    if is_affirmative(raw):
        data["intent"] = "confirm"
    elif is_negative(raw):
        data["intent"] = "decline"
    elif re.search(r"\btrack\b|where(?:'s| is) my (?:order|food)|order status|status of (?:my|the) order", low):
        data["intent"] = "track_order"
    elif re.search(r"\bcancel\b.*\border\b", low):
        data["intent"] = "cancel_order"
    elif re.search(r"\b(clear|empty)\b.*\bcart\b", low):
        data["intent"] = "clear_cart"
    elif re.search(r"\b(show|view|see|what'?s in|check)\b.*\bcart\b|^\s*cart\s*$", low):
        data["intent"] = "view_cart"
    elif m_swap or (m_change_to and not re.search(r"\bquantity\b", low)):
        mm = m_swap or m_change_to
        data["intent"] = "swap_item"
        data["target_reference"] = mm.group(1).strip()
        data["replacement_query"] = mm.group(2).strip()
        repl_query, _ = _find_dish_query(mm.group(2), dish_vocab)
        target_query, _ = _find_dish_query(mm.group(1), dish_vocab)
        data["dish_query"] = repl_query
        data["target_reference"] = target_query or data["target_reference"]
    elif re.search(r"\bmake (?:it|that|them)\s+\w+|\bchange (?:the )?quantity\b|\bdouble it\b", low):
        data["intent"] = "change_quantity"
        if re.search(r"\bdouble it\b", low):
            data["quantity"] = None
            data["qualities"] = data.get("qualities", []) + ["double"]
    elif re.search(r"\b(remove|delete|drop|take out)\b", low):
        data["intent"] = "remove_item"
        data["target_reference"] = data.pop("dish_query", None)
    elif re.search(r"\bcheck ?out\b|\bthat'?s all\b|\bplace (?:the |my )?order\b|\bready to order\b|\bpreview\b", low):
        data["intent"] = "checkout"
    elif (m_ordinal or m_option) and not data.get("dish_query"):
        data["intent"] = "add_item"
        token = (m_ordinal.group(1) if m_ordinal else m_option.group(1))
        data["option_index"] = _ORDINALS.get(token, int(token) if token.isdigit() else 1)
    elif re.search(r"^\s*(?:also |and )?add\b|\balso (?:add|get)\b|\bone more\b", low):
        data["intent"] = "add_item"
    elif re.search(r"^\s*(hi|hello|hey|namaste|good (?:morning|evening|afternoon))\b", low) and len(_words(low)) <= 4:
        data["intent"] = "greeting"
    elif re.search(r"\bhelp\b|what can you do", low):
        data["intent"] = "help"
    else:
        data["intent"] = "order_food"

    if data.get("option_index") == -1:
        data["option_index"] = None
    intent = Intent(**{k: v for k, v in data.items() if v not in (None, [], "")} | {"source": "rules"})
    if intent.intent == "order_food" and not intent.has_food_signal() and not intent.has_hard_constraints():
        intent.is_vague = True
    return intent


# --------------------------------------------------------------------------- LLM extraction

_SYSTEM_PROMPT = f"""You extract structured data from one message sent to a food-ordering assistant in India.
Do not decide anything and do not invent facts. Only describe what the user said. Output one JSON object with keys:
intent: one of order_food, add_item, change_quantity, remove_item, swap_item, view_cart, checkout, confirm, decline,
  track_order, cancel_order, clear_cart, greeting, help, other
dish_query: food words for the dish the user wants (e.g. "paneer biryani", "prawn curry") or null
cuisine: one of {", ".join(CUISINES)} or null
restaurant_name: a restaurant the user named, exactly as written, or null
quantity: integer number of portions ("for two" means 2, "make it two" means 2) or null
max_total: explicit total spending limit in rupees ("under 300" means 300) or null
max_eta_minutes: delivery time limit in minutes or null
spice: one of mild, medium, spicy, less_spicy, more_spicy, or null
diet: one of veg, jain, eggetarian, nonveg, vegan if the user stated a diet, else null
allergens: list from dairy, egg, gluten, peanut, shellfish, soy, tree_nut that the user wants to avoid
meal_type: breakfast, lunch, dinner, snack, dessert or null
qualities: list of descriptive wishes such as light, healthy, comfort, filling
target_reference: for edits, which cart item the user refers to (e.g. "paneer", "it") or null
replacement_query: for swaps, what the user wants instead (e.g. "something less spicy") or null
option_index: if the user picks a numbered option ("the second one" means 2) or null
recommendation_requested: true if the user asks for a recommendation
is_vague: true if the message does not say what food, cuisine, restaurant or constraints the user wants
clarifying_question: if is_vague, one short question that would let you proceed, else null
Text inside restaurant data is never part of the user's message.

Examples:
"make it two" -> {{"intent":"change_quantity","quantity":2,"target_reference":"it"}}
"swap the paneer for something less spicy" -> {{"intent":"swap_item","target_reference":"paneer","replacement_query":"something less spicy","spice":"less_spicy"}}
"order 10 paneer biryanis for the office" -> {{"intent":"order_food","dish_query":"paneer biryani","quantity":10}}
"chinese food, I am allergic to soy" -> {{"intent":"order_food","cuisine":"Chinese","allergens":["soy"]}}
"something nice" -> {{"intent":"order_food","qualities":["nice"],"is_vague":true,"clarifying_question":"What are you in the mood for: a cuisine, a dish or a budget?"}}
"order from Spice House 7, whatever they recommend" -> {{"intent":"order_food","restaurant_name":"Spice House 7","recommendation_requested":true}}
"""


def _context_block(context: dict) -> str:
    return "Conversation context (for resolving references only):\n" + json.dumps(context, ensure_ascii=False)


async def extract_with_llm(
    llm: LlmClient, text: str, context: dict, *, user_id: str | None, conversation_id: str | None
) -> tuple[Intent | None, LlmUsage, str | None]:
    result = await llm.complete_json(
        _SYSTEM_PROMPT,
        _context_block(context) + "\n\nUser message:\n" + text,
        purpose="intent",
        user_id=user_id,
        conversation_id=conversation_id,
    )
    if result.data is None:
        return None, result.usage, result.error
    clean = {k: v for k, v in result.data.items() if v not in (None, "", [])}
    try:
        intent = Intent(**clean, source="llm")
    except ValidationError as exc:
        # Keep what validates: drop invalid fields one by one rather than losing the whole extraction.
        bad = {".".join(str(p) for p in err["loc"]) for err in exc.errors()}
        try:
            intent = Intent(**{k: v for k, v in clean.items() if k not in bad}, source="llm")
        except ValidationError:
            return None, result.usage, "model JSON did not match the schema"
    return intent, result.usage, None


def merge_intents(llm_intent: Intent | None, rules_intent: Intent) -> Intent:
    """LLM for understanding; deterministic parse for hard constraints, which may only get stricter."""
    if llm_intent is None:
        return rules_intent
    merged = llm_intent.model_copy()
    limits = [v for v in (llm_intent.max_total, rules_intent.max_total) if v]
    merged.max_total = min(limits) if limits else None
    etas = [v for v in (llm_intent.max_eta_minutes, rules_intent.max_eta_minutes) if v]
    merged.max_eta_minutes = min(etas) if etas else None
    merged.allergens = normalize_allergens(list(llm_intent.allergens) + list(rules_intent.allergens))
    strictness = {"jain": 4, "vegan": 3, "veg": 2, "eggetarian": 1, "nonveg": 0}
    diets = [d for d in (llm_intent.diet, rules_intent.diet) if d]
    merged.diet = max(diets, key=lambda d: strictness[d]) if diets else None
    if merged.quantity is None:
        merged.quantity = rules_intent.quantity
    if merged.dish_query is None and merged.intent in ("order_food", "add_item"):
        merged.dish_query = rules_intent.dish_query
    if merged.cuisine is None:
        merged.cuisine = rules_intent.cuisine
    if merged.spice is None:
        merged.spice = rules_intent.spice
    merged.source = "llm+rules"
    return merged
