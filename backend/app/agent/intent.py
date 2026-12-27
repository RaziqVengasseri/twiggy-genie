"""The Intent: a small form that says what one message means.

Two readers fill in the same form:
- `parser.extract_with_rules` finds word patterns. It always runs, and works alone when no model is available.
- `extract_with_llm` makes one model call that returns JSON. It understands wording the rules do not know.

`merge_intents` combines them:
- a message worded as a question stays a question, whatever the model thinks;
- a command the rules recognise ("make it two") wins; the model decides the rest;
- limits, allergens and diets can only get stricter;
- a number, restriction or dish from the model counts only if the user's own words contain it.
The model never decides what is allowed, never picks tools and never confirms anything.
"""

from __future__ import annotations

import difflib
import json
import re
from collections.abc import Sequence
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

from app.agent.llm import LlmClient, LlmUsage
from app.agent.topics import TOPICS
from app.agent.vocabulary import words_of
from app.commerce.rules import KNOWN_ALLERGENS, normalize_allergens, strictest

IntentName = Literal[
    # buy
    "order_food", "add_item", "change_quantity", "remove_item", "swap_item", "refine", "clear_cart", "checkout",
    # look (never change anything)
    "browse", "recommend", "ask_price", "ask_info", "view_cart",
    # after ordering
    "track_order", "cancel_order",
    # remember
    "set_preferences",
    # nothing: "don't cancel it", "if it takes too long, cancel it", "I might start over"
    "leave_as_is",
    # answers and talk
    "confirm", "decline", "greeting", "help", "other",
]
LOOKS = frozenset({"ask_price", "ask_info", "view_cart", "track_order"})
READ_ONLY_INTENTS = LOOKS | {"browse", "recommend"}
SPICE_WORDS = ("mild", "medium", "spicy", "less_spicy", "more_spicy")
Diet = Literal["veg", "jain", "eggetarian", "nonveg"]
VEGAN_AVOIDS = ("dairy", "egg")
Compare = Literal["cheaper", "faster", "different"]
# What a question is about: one of these, or a subject from the closed list in topics.py.
BASIC_TOPICS = ("price", "total", "ingredients", "spice", "diet", "time", "restaurant", "places", "preferences", "order", "general")
_ONLY_THE_RULES_SAY = ("places", "what_if")
CUISINES = ("South Indian", "North Indian", "Chinese", "Biryani", "Street Food", "Healthy", "Desserts", "Seafood")
QUALITIES = ("light", "healthy", "nice", "comfort", "filling", "heavy", "quick", "cheap", "fancy", "special", "tasty",
             "good")
# Words that express mood but give nothing to search on ("something nice" is still vague).
SOFT_QUALITIES = {"nice", "good", "tasty", "special", "fancy"}


A_DESSERT = "dessert"  # an ItemWish that names no dish: "a masala dosa and something sweet"


class ItemWish(BaseModel):
    dish: str = Field(max_length=80)
    quantity: int = Field(default=1, ge=1, le=25)
    size: Literal["large", "regular", "combo", "special"] | None = None


class Intent(BaseModel):
    intent: IntentName = "other"
    # What the user wants
    dish_query: str | None = None
    exact_dish: bool = False  # dish_query is a full catalogue name
    size: Literal["large", "regular", "combo", "special"] | None = None  # sold as separate dishes
    quantity: int | None = Field(default=None, ge=1, le=25)
    too_many: int | None = None  # "50 dosas": more than one order line may hold
    other_items: list[ItemWish] = Field(default_factory=list)  # "a dosa AND two idlis"
    one_of: bool = False  # "a dosa OR an idli"
    only: bool = False  # "only the dosa please"
    definite: bool = False  # "THE dosa": one the user knows, perhaps from the cart
    exactly: bool = False  # "just one dosa", "one dosa is enough"
    taste: bool = False  # "I like dosas", "I prefer mild food": no order yet
    cuisine: str | None = None
    meal_type: Literal["breakfast", "lunch", "dinner", "snack", "dessert"] | None = None
    spice: str | None = None  # one of SPICE_WORDS, or levels as the menus give them: "0-0", "3-5"
    qualities: list[str] = Field(default_factory=list)
    recommendation_requested: bool = False
    is_vague: bool = False
    # Where from
    restaurant_name: str | None = None
    same_restaurant: bool = False
    min_rating: float | None = Field(default=None, ge=1, le=5)  # "from a place rated 4.5 or more"
    other_restaurant: bool = False  # "from another restaurant"
    goes_with_cart: bool = False  # "a dessert to go with it"
    best_place: bool = False  # "a dosa from the best rated restaurant": the rating of the place counts, not that of the dish
    price_check: str | None = None  # "is the dosa under 300?": "<300", also "<=300", ">300", ">=300" and "budget". It gets a yes or no
    keep: list[str] = Field(default_factory=list)  # "remove everything except the dosa"
    every: bool = False  # "remove all the dosas", "cancel all my orders": more than one may be meant
    # Limits for this order
    max_total: int | None = Field(default=None, ge=1, le=100_000)
    limit_below: bool = False  # "under 300": 300 itself is too much
    limit_scope: Literal["item", "order"] | None = None  # "under 150 each" vs "keep the total under 500"
    counts_for_order: bool = False  # the model sees only a question, but the rules see demands: they are kept for the order
    limit_wish: Literal["remove", "keep", "change"] | None = None  # "no limit", "keep my limit", "raise my limit" (to what?)
    max_eta_minutes: int | None = Field(default=None, ge=5, le=240)
    # Restrictions: everything in this message, and the part that describes the person ("I'm allergic to...")
    diet: Diet | None = None
    allergens: list[str] = Field(default_factory=list)
    my_diet: Diet | None = None
    my_allergens: list[str] = Field(default_factory=list)
    unchecked: list[str] = Field(default_factory=list)  # e.g. sesame: the menus do not list it
    avoid_dishes: list[str] = Field(default_factory=list)  # "no paneer"
    relax: bool = False  # "ignore my allergy", "eggs are fine today"
    special_requests: list[str] = Field(default_factory=list)  # "extra cheese": no menu here takes these
    # Follow-ups
    target_reference: str | None = None  # which cart item: "the dosa", "it"
    compare: Compare | None = None
    quantity_change: int | None = Field(default=None, ge=-25, le=25)  # "one more" is +1
    option_index: int | None = Field(default=None, ge=-1, le=25)  # -1 is "the last one"
    options: list[int] = Field(default_factory=list)  # "1 and 2", "the first two"; "both" and "all of them" set `every`
    # "the cheapest dosa" means of all dosas. "the cheapest one" also has target_reference "one": of the list just shown.
    pick: Literal["cheapest", "priciest", "mildest", "spiciest", "fastest", "best", "nearest"] | None = None
    held: Literal["no", "if", "maybe", "undo"] | None = None  # why a command is no request, see mood.py
    # Orders that are placed: "my first order", "the other one". Only code sets `order_ids`, after the user chose from a list.
    which_order: Literal["first", "second", "third", "previous", "other", "last", "unclear"] | None = None
    order_ids: list[str] = Field(default_factory=list)
    # Questions
    is_question: bool = False
    topic: str | None = None
    side_topic: str | None = None  # "a dosa, and I'll pay by card": Genie says something about it and still takes the order
    asked_allergens: list[str] = Field(default_factory=list)  # "does it contain nuts?"
    asked_diet: Diet | None = None  # "is it Jain?"
    what_if: Intent | None = None  # "what if I add another dosa?": the change that is asked about. It needs a yes first.
    # How we know
    certain: bool = False  # the rules recognised a clear command or question
    asks_for_food: bool = False  # the rules saw a wish for food, whatever else the message says
    unread: list[str] = Field(default_factory=list)  # words the rules could not explain
    named_by_model: str | None = None  # the dish that the model itself read, see open_rules.py
    source: str = "rules"

    @model_validator(mode="before")
    @classmethod
    def _vegan_in_parts(cls, data: Any) -> Any:
        """Vegan is vegetarian, without dairy and egg. As parts it adds up with every other rule: a vegan can also be Jain."""
        data = dict(data)
        for diet, allergens in (("diet", "allergens"), ("my_diet", "my_allergens"), ("asked_diet", "asked_allergens")):
            if data.get(diet) == "vegan":
                data[diet], data[allergens] = "veg", [*(data.get(allergens) or []), *VEGAN_AVOIDS]
        return data

    @field_validator("topic", "side_topic")
    @classmethod
    def _known_topic(cls, value: str | None) -> str | None:
        return value if value in BASIC_TOPICS or value in TOPICS or value in _ONLY_THE_RULES_SAY else None

    @field_validator("spice")
    @classmethod
    def _known_spice(cls, value: str | None) -> str | None:
        if value is None or value in SPICE_WORDS or re.fullmatch(r"[0-5]-[0-5]", value):
            return value
        raise ValueError("unknown spice")

    @field_validator("cuisine")
    @classmethod
    def _known_cuisine(cls, value: str | None) -> str | None:
        return next((c for c in CUISINES if value and c.lower() == value.strip().lower()), None)

    @field_validator("allergens", "my_allergens", "asked_allergens")
    @classmethod
    def _norm_allergens(cls, value: list[str]) -> list[str]:
        return normalize_allergens(value)

    def has_food_signal(self) -> bool:
        descriptive = [q for q in self.qualities if q not in SOFT_QUALITIES]
        return bool(
            self.dish_query or self.cuisine or self.restaurant_name or self.meal_type or descriptive
            or self.recommendation_requested or self.same_restaurant or (self.pick and not self.target_reference)
        )

    @property
    def needs_model(self) -> bool:
        """The rules win every clear command, so asking the model as well would only cost time and quota."""
        return not self.certain or bool(self.unread)

    @property
    def is_fact(self) -> bool:
        """"I'm allergic to dairy", "keep it under 300": nothing to do, only something to respect from now on."""
        return self.intent == "set_preferences" and not (self.limit_wish in ("remove", "change") or self.relax) and bool(
            self.allergens or self.diet or self.unchecked or self.avoid_dishes or self.max_total or self.max_eta_minutes
            or self.limit_wish)

    @property
    def limits(self) -> dict[str, Any]:
        """What was said about money and time, to pass it on to another step."""
        return {name: value for name in ("max_total", "limit_scope", "max_eta_minutes") if (value := getattr(self, name))}

    @property
    def only_rules(self) -> bool:
        """"Must be under 300", "without meat, within 30 minutes": how it must be, but not what. Next to an order it is a rule for that order."""
        rules = self.max_total or self.max_eta_minutes or self.diet or self.allergens or self.unchecked or self.avoid_dishes
        return self.intent == "order_food" and bool(rules) and not (
            self.asks_for_food or self.has_food_signal() or self.qualities or self.spice or self.min_rating or self.quantity or self.size or self.pick
            or self.option_index or self.options or self.target_reference or self.compare or self.other_items or self.one_of)

    @property
    def is_general(self) -> bool:
        """"I need dinner within 40 minutes", "I'm looking for lunch under 300": food, and how it must be, but not which."""
        which = (self.dish_query or self.cuisine or self.restaurant_name or self.same_restaurant or self.other_restaurant or self.spice or self.pick or self.min_rating
                 or self.recommendation_requested or self.other_items or self.option_index or self.options or self.target_reference or self.quantity
                 or self.special_requests or self.goes_with_cart or self.meal_type == "dessert" or set(self.qualities) - SOFT_QUALITIES - {"quick"} or self.diet == "nonveg")
        return self.intent in ("order_food", "browse", "recommend") and not which and not self.unread and not self.is_question

    def within(self, general: Intent) -> Intent:
        """"I need dinner within 40 minutes. Order an idli": one wish. The tighter of two limits counts."""
        limits = {name: min(both) for name in ("max_total", "max_eta_minutes") if (both := [v for v in (getattr(self, name), getattr(general, name)) if v])}
        return self.joined([general]).model_copy(update=limits | {"meal_type": self.meal_type or general.meal_type})

    def joined(self, others: list[Intent]) -> Intent:
        """Several facts as one: "no dairy, and keep it under 300"."""
        facts = [self, *others]
        lists = {name: list(dict.fromkeys(v for f in facts for v in getattr(f, name)))
                 for name in ("allergens", "my_allergens", "unchecked", "avoid_dishes", "special_requests")}
        last = {name: next((getattr(f, name) for f in reversed(facts) if getattr(f, name)), None)
                for name in ("max_total", "limit_scope", "max_eta_minutes")}
        diets = {name: strictest(*(getattr(f, name) for f in facts)) for name in ("diet", "my_diet")}
        return self.model_copy(update=lists | last | diets | ({"limit_wish": None} if others else {}))  # keeping a limit is no news

    def described_by(self, more: Intent) -> Intent | None:
        """"Two dosas, make them mild" is one wish. "Make it a vada" and "something cheaper" are not a description."""
        another = more.model_copy(update={"qualities": []}).has_food_signal()
        named = self.intent == "refine" and (self.dish_query or self.asks_for_food) and not (more.size or more.quantity or more.spice)  # "lemon rice, less spice. I can't have dairy"
        if not (named or self.intent in ("order_food", "add_item", "browse", "recommend")) or self.other_items or self.one_of or another or more.compare or more.option_index:
            return None
        said = {"spice": more.spice, "size": more.size, "quantity": more.quantity, "qualities": [*self.qualities, *more.qualities] if more.qualities else None}
        return self.joined([more]).model_copy(update={name: value for name, value in said.items() if value}) if any(said.values()) else None

    def has_hard_constraints(self) -> bool:
        return bool(self.max_total or self.min_rating or self.max_eta_minutes or self.spice or self.diet or self.allergens)

    def summary(self) -> dict[str, Any]:
        """What the API, the evals and the stored context show: only the fields that say something."""
        data = self.model_dump(exclude_none=True)
        hidden = ("certain", "asks_for_food", "exact_dish", "unread", "named_by_model")
        return {k: v for k, v in data.items() if v not in ([], False) and k not in hidden} | (
            {"what_if": self.what_if.summary()} if self.what_if else {})


# --------------------------------------------------------------------------- model extraction

_MODEL_INTENTS = [
    "order_food", "add_item", "change_quantity", "remove_item", "swap_item", "refine", "clear_cart", "checkout",
    "browse", "recommend", "ask_price", "ask_info", "view_cart", "track_order", "cancel_order", "set_preferences",
    "confirm", "decline", "greeting", "help", "other",
]
_DIETS = ["veg", "jain", "eggetarian", "nonveg", "vegan"]  # the model may say vegan; Intent splits it into its parts


def _nullable(kind: str, values: list[str] | tuple[str, ...] | None = None) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": [kind, "null"]}
    if values:
        schema["enum"] = [*values, None]
    return schema


def _list_of(values: list[str] | tuple[str, ...]) -> dict[str, Any]:
    return {"type": "array", "items": {"type": "string", "enum": list(values)}}


_PROPERTIES: dict[str, Any] = {
    "intent": {"type": "string", "enum": _MODEL_INTENTS},
    "dish_query": _nullable("string"),
    "quantity": _nullable("integer"),
    "other_items": {"type": "array", "items": {
        "type": "object", "properties": {"dish": {"type": "string"}, "quantity": {"type": "integer"}},
        "required": ["dish", "quantity"], "additionalProperties": False}},
    "cuisine": _nullable("string", CUISINES),
    "meal_type": _nullable("string", ["breakfast", "lunch", "dinner", "snack", "dessert"]),
    "spice": _nullable("string", list(SPICE_WORDS)),
    "qualities": _list_of(QUALITIES),
    "is_vague": {"type": "boolean"},
    "restaurant_name": _nullable("string"),
    "same_restaurant": {"type": "boolean"},
    "max_total": _nullable("integer"),
    "max_eta_minutes": _nullable("integer"),
    "diet": _nullable("string", _DIETS),
    "allergens": _list_of(KNOWN_ALLERGENS),
    "my_diet": _nullable("string", _DIETS),
    "my_allergens": _list_of(KNOWN_ALLERGENS),
    "target_reference": _nullable("string"),
    "compare": _nullable("string", ["cheaper", "faster", "different"]),
    "option_index": _nullable("integer"),
    "topic": _nullable("string", [*(t for t in BASIC_TOPICS if t not in _ONLY_THE_RULES_SAY), *TOPICS]),
}
# Strict mode: the provider guarantees the reply matches this shape, so every key must be listed as required.
INTENT_SCHEMA: dict[str, Any] = {
    "type": "object", "properties": _PROPERTIES, "required": list(_PROPERTIES), "additionalProperties": False,
}

SYSTEM_PROMPT = f"""You read one message sent to a food-ordering assistant in India and fill in a JSON form.
Describe only what the message says. Do not decide what is allowed, do not guess, and use null or [] when unsure.

intent, pick one:
- order_food: wants food ("get me...", or simply names a dish). add_item: adds to the current order
- change_quantity, remove_item, swap_item: edits an item in the cart. clear_cart: empties it or starts over
- refine: wants something else than the current dish, or complains about it (too hot, too expensive, too slow)
- checkout: ready to review and order what is in the cart
- browse: wants to see what is available. recommend: wants advice on what to pick
- ask_price: asks what something costs. ask_info: any other question or remark, also about the service or you; give its topic
- view_cart, track_order, cancel_order
- set_preferences: only states an allergy, a diet or a limit, without asking for food
- confirm, decline: only a yes or a no. greeting, help. other: makes no sense
A question is never an order: "do you have dosas" is browse, "what does it cost" is ask_price.

Fields:
- dish_query: the wanted dish in the user's words; for swap_item, the NEW dish. If those words describe one of the dishes
  listed at the end, give that name instead. A cuisine, a meal, a taste or the word "food" is not a dish: use their own fields
- other_items: further dishes
- quantity: portions, only if stated ("for two" is 2). cuisine: one of {", ".join(CUISINES)}
- spice: mild, medium or spicy; less_spicy or more_spicy when compared with something
- is_vague: true if nothing says what food is wanted. restaurant_name: exactly as written
- same_restaurant: "from there", "from the same place". max_total: rupees, only if stated
- diet, allergens: restrictions in this message. my_diet, my_allergens: only those the user says about themselves
- target_reference: which cart item an edit is about. compare: cheaper, faster or different
- option_index: the number of a listed option
- topic: what a question or a remark is about: ingredients, spice, diet, time, restaurant, order (cancelling), preferences (what you
  know about the user), {", ".join(TOPICS)}; general if none fits
The context only explains words like "it" or "the second one". Never copy values from it into the form.

Examples (keys left out here are null, false or []):
"bump that up to three" -> {{"intent":"change_quantity","quantity":3,"target_reference":"that"}}
"trade the noodles for something gentler" -> {{"intent":"swap_item","target_reference":"noodles","spice":"less_spicy"}}
"a bit pricey, what else" -> {{"intent":"refine","compare":"cheaper"}}
"nuts make me ill" -> {{"intent":"set_preferences","allergens":["peanut","tree_nut"],"my_allergens":["peanut","tree_nut"]}}
"is the upma hot?" -> {{"intent":"ask_info","dish_query":"upma","topic":"spice"}}
"any student price cuts?" -> {{"intent":"ask_info","topic":"offers"}}
"two pani puris and a kulfi" -> {{"intent":"order_food","dish_query":"pani puri","quantity":2,"other_items":[{{"dish":"kulfi","quantity":1}}]}}
"one of those crispy lentil crepes" -> {{"intent":"order_food","dish_query":"Masala Dosa","quantity":1}}
"I'm hungry" -> {{"intent":"order_food","is_vague":true}}
"""


MOST_DISH_NAMES = 100  # a bigger catalogue would make every call slow; then the model works with the user's words alone


def system_prompt(dish_names: Sequence[str]) -> str:
    """The names let the model recognise a dish that is only described: "a savoury lentil doughnut" is a Medu Vada."""
    listed = ", ".join(sorted(dish_names)) if len(dish_names) <= MOST_DISH_NAMES else ""
    return f"{SYSTEM_PROMPT}\nDishes: {listed}\n" if listed else SYSTEM_PROMPT


async def extract_with_llm(
    llm: LlmClient, text: str, context: dict, *, user_id: str | None, conversation_id: str | None, dish_names: Sequence[str] = (),
) -> tuple[Intent | None, LlmUsage, str | None]:
    result = await llm.complete_json(
        system_prompt(dish_names),
        f"Context (only for words like \"it\"):\n{json.dumps(context, ensure_ascii=False)}\n\nMessage:\n{text}",
        purpose="intent", schema=("intent", INTENT_SCHEMA), user_id=user_id, conversation_id=conversation_id,
    )
    if result.data is None:
        return None, result.usage, result.error
    clean = {k: v for k, v in result.data.items() if k in _PROPERTIES and v not in (None, "", [])}
    try:
        intent = Intent(**clean, source="llm")
    except ValidationError as exc:
        # Keep what is valid: drop only the wrong fields instead of losing the whole reading.
        bad = {str(err["loc"][0]) for err in exc.errors()}
        clean = {k: v for k, v in clean.items() if k not in bad}
        intent = Intent(**clean, source="llm")
    if "intent" not in clean:  # valid JSON that says nothing is a failed call, so the rules' reading must survive
        result.usage.failures += 1
        return None, result.usage, "the model's JSON has no usable intent"
    return _keep_grounded(intent, text), result.usage, None


# --------------------------------------------------------------------------- checking the model

_AVOID_CUE = re.compile(
    r"\b(?:no|not|non|without|avoid\w*|allerg\w*|intoleran\w*|free|can't|cannot|don't|never|skip|hold|minus|except|"
    r"hate|ill|sick|react\w*|exclud\w*|leave|vegan|plant)\b"
)
_DIET_CUE = re.compile(r"\b(?:jain|vegan|veg\w*|egg\w*|non[- ]?veg\w*|meat\w*|plant|onion|garlic)\b")


# Two readings undo something for good, so the user's own words must point that way too.
_UNDO_CUE = {
    "cancel_order": re.compile(r"\b(?:cancel\w*|call (?:it )?off|abort|undo|scrap|stop|drop|don't (?:want|need)|do not (?:want|need)|"
                               r"no longer|changed? my mind|withdraw)\b"),
    "clear_cart": re.compile(r"\b(?:clear|empty|everything|all|start|reset|scratch|over|wipe|discard|dump|bin|new)\b"),
}


def _part_said(name: str, text: str) -> float:
    """Which part of this name's words is in the text (0 to 1), allowing for plurals and small typos."""
    said, words = re.findall(r"[a-z0-9]{3,}", text), re.findall(r"[a-z0-9]{3,}", name.lower())
    return sum(bool(difflib.get_close_matches(word, said, n=1, cutoff=0.75)) for word in words) / len(words) if words else 0


def _keep_grounded(intent: Intent, text: str) -> Intent:
    """Drop what the user never wrote: a model can copy it from the context or simply guess."""
    from app.agent.parser import allergens_named, mentioned_numbers, names_a_dish, normalise

    low = text.lower().replace("’", "'")
    numbers = mentioned_numbers(low)
    if intent.quantity and intent.quantity not in numbers:
        intent.quantity = None
    if intent.max_total and intent.max_total not in numbers:
        intent.max_total = None
    if intent.max_eta_minutes and intent.max_eta_minutes not in numbers:
        intent.max_eta_minutes = None
    if (intent.allergens or intent.my_allergens) and not _AVOID_CUE.search(low):
        # No word such as "no" or "allergic". "Cashews and I are sworn enemies" is an allergy all the same: it names the food
        # and does not order it. "Prawn curry like grandma's" is an order. Losing an allergy is the worst mistake here.
        avoided = allergens_named(low) - allergens_named(intent.dish_query or "")
        intent.allergens = [a for a in intent.allergens if a in avoided]
        intent.my_allergens = [a for a in intent.my_allergens if a in avoided]
    if (intent.diet or intent.my_diet) and not _DIET_CUE.search(low):
        intent.diet, intent.my_diet = None, None
    if intent.intent in _UNDO_CUE and not _UNDO_CUE[intent.intent].search(low):
        intent.intent = "other"
    if intent.restaurant_name and not _part_said(intent.restaurant_name, low):
        intent.restaurant_name = None
    if intent.dish_query and not names_a_dish(intent.dish_query):
        intent.dish_query = None  # "chinese food": a search for a dish with this name would find nothing
    if any(_part_said(item.dish, normalise(text)) < 1 for item in intent.other_items):
        intent.other_items = []  # the rules' reading has the user's own words for these
    part = _part_said(intent.dish_query, normalise(text)) if intent.dish_query else 1
    if 0 < part < 1:
        intent.dish_query = None  # "chicken 65" is not Chettinad Chicken. The rules' reading keeps what the user wrote.
    elif not part:
        # "those steamed rice cakes" -> idli is a fair reading, but it is a guess: show dishes, add nothing.
        if intent.intent in ("order_food", "add_item"):
            intent.intent = "browse"
        elif intent.intent == "swap_item":
            intent.dish_query, intent.compare = None, "different"
    return intent


def stricter(intent: Intent, also: Intent | dict[str, Any]) -> Intent:
    """The same reading plus the person's own allergies and diet from `also`: whatever a message asks for, these always count."""
    said = also if isinstance(also, dict) else also.model_dump(include={"my_allergens", "my_diet"})
    allergens = normalize_allergens([*intent.my_allergens, *said.get("my_allergens", [])])
    diet = strictest(intent.my_diet, said.get("my_diet"))
    return intent.model_copy(update={"my_allergens": allergens, "allergens": normalize_allergens(intent.allergens + allergens),
                                     "my_diet": diet, "diet": strictest(intent.diet, diet)})


def _lowest(*values: int | None) -> int | None:
    known = [v for v in values if v]
    return min(known) if known else None


_ANY_FOOD = words_of("some something anything food dish item snack meal")


def _without_numbers_of_names(llm_intent: Intent, rules: Intent) -> Intent:
    """"One dosa from Tiffin Hub 10" was read as ten dosas. A number of a name counts as a number only if the rules read it as one too."""
    from app.agent.parser import mentioned_numbers

    of_names = mentioned_numbers(f"{rules.restaurant_name or ''} {rules.dish_query or ''}".lower())
    return llm_intent.model_copy(update={name: getattr(rules, name) for name in ("quantity", "max_total", "max_eta_minutes", "option_index")
                                         if getattr(llm_intent, name) in of_names})


def merge_intents(llm_intent: Intent | None, rules_intent: Intent) -> Intent:
    """The model brings understanding; the rules bring certainty. See the module docstring."""
    from app.agent.open_rules import without_the_food

    if llm_intent is None:
        return rules_intent
    rules = rules_intent
    only_the_model = [a for a in llm_intent.allergens if a not in rules.allergens]
    if only_the_model and not rules.certain:  # "a meal devoid of peanuts": the rules took the peanuts for a dish, and the model knows better
        rules = without_the_food(rules, only_the_model)
    llm_intent = _without_numbers_of_names(llm_intent, rules)
    merged = llm_intent.model_copy(update={"source": "llm+rules", "is_question": rules.is_question,
                                           "certain": rules.certain, "named_by_model": llm_intent.dish_query or llm_intent.target_reference})

    # 1. What kind of message is it?
    if rules.is_question:
        own_reading = rules.certain or rules.intent == "refine" or llm_intent.intent not in READ_ONLY_INTENTS
        merged.intent = rules.intent if own_reading else llm_intent.intent
        merged.topic = rules.topic if rules.topic not in (None, "general") else llm_intent.topic
    elif rules.certain or (merged.intent == "set_preferences" and rules.asks_for_food):
        merged.intent = rules.intent  # "vegan food for my trip" states a rule, but it also asks for food
    elif merged.intent == "cancel_order":  # it cannot be undone, so only the user's own clear words do it
        return stricter(rules.model_copy(update={"intent": "leave_as_is", "held": "maybe", "topic": "order", "source": "llm+rules"}),
                        llm_intent)

    says_how = rules.max_total or rules.max_eta_minutes or rules.allergens or rules.diet or rules.unchecked or rules.avoid_dishes or rules.spice
    if says_how and merged.intent in ("confirm", "decline", "greeting", "help", "other"):  # "yes, only if it's under 250": the limit must not get lost
        merged.intent = rules.intent
    elif rules.only_rules and not rules.is_question and not (rules.unread and (llm_intent.has_food_signal() or llm_intent.target_reference)):
        # "It has to be less than 250" asks for no other dish. If every word is known, a dish in the model's reading is only its context.
        merged = rules.model_copy(update={"source": "llm+rules", "named_by_model": merged.named_by_model})
    if merged.topic in TOPICS and merged.intent in ("other", "greeting", "help"):
        merged.intent = "ask_info"  # the model named a subject from the closed list, and code has the answer to it

    # 2. Details. Only the rules fill these in; the model is not asked for them.
    for name in ("asks_for_food", "held", "limit_scope", "limit_wish", "unchecked", "avoid_dishes", "relax", "special_requests", "size",
                 "quantity_change", "too_many", "pick", "best_place", "price_check", "other_restaurant", "goes_with_cart", "keep", "every", "asked_allergens", "asked_diet",
                 "recommendation_requested", "unread", "one_of", "only", "definite", "exactly", "taste", "min_rating", "options", "side_topic", "what_if",
                 "which_order"):
        setattr(merged, name, getattr(rules, name))
    # Both read these. After a clear command the rules' value wins, otherwise it only fills gaps.
    for name in ("dish_query", "quantity", "other_items", "cuisine", "meal_type", "spice", "qualities",
                 "restaurant_name", "target_reference", "compare", "option_index"):
        value = getattr(rules, name)
        if value and (rules.certain or not getattr(merged, name)):
            setattr(merged, name, value)
    if rules.intent == "recommend" and not rules.certain:  # "something crunchy": nobody named a dish, so a list is the answer
        if merged.dish_query and words_of(merged.dish_query) <= words_of(" ".join(rules.unread)) | _ANY_FOOD:
            merged.dish_query = None
        merged.intent = "browse" if merged.dish_query else "recommend"
    if merged.intent == "recommend" and any(getattr(merged, name) != getattr(rules, name) for name in ("cuisine", "meal_type", "spice", "qualities")):
        merged.unread = []  # the model explained these words with something the menus know
    if merged.dish_query and not rules.cuisine:
        merged.cuisine = None  # the model's guess of the cuisine would hide this dish at restaurants of another one
    if rules.exact_dish:  # the catalogue's own name beats the model's wording of it
        merged.dish_query, merged.exact_dish = rules.dish_query, True
    merged.same_restaurant = rules.same_restaurant or llm_intent.same_restaurant
    if merged.intent in ("change_quantity", "remove_item", "swap_item", "refine") and rules.certain:
        # An edit names its dish through the rules; a dish only the model saw may come from the context.
        merged.dish_query = rules.dish_query
    if merged.intent in ("cancel_order", "track_order") and rules.certain:  # and so does "my dosa order"
        merged.dish_query, merged.other_items, merged.restaurant_name = rules.dish_query, rules.other_items, rules.restaurant_name

    # 3. Limits and restrictions: both readings apply, so they can only get stricter.
    merged.max_total = rules.max_total if rules.limit_wish else _lowest(llm_intent.max_total, rules.max_total)
    merged.max_eta_minutes = _lowest(llm_intent.max_eta_minutes, rules.max_eta_minutes)
    if merged.intent in LOOKS and rules.intent not in LOOKS and not rules.is_question:
        merged.counts_for_order = True  # "the rice is ok, just without peanuts", taken for a question about the rice
    merged.my_allergens = normalize_allergens(llm_intent.my_allergens + rules.my_allergens)
    merged.allergens = normalize_allergens(llm_intent.allergens + rules.allergens + merged.my_allergens)
    merged.my_diet = strictest(llm_intent.my_diet, rules.my_diet)
    merged.diet = strictest(llm_intent.diet, rules.diet, merged.my_diet)
    if merged.is_question and merged.intent in ("ask_info", "ask_price"):
        # "Is it Jain?" asks about a dish. It does not put the user on a Jain diet.
        merged.allergens, merged.diet = list(merged.my_allergens), merged.my_diet
    merged.is_vague = merged.is_vague and not (merged.has_food_signal() or merged.has_hard_constraints())
    return merged
