"""Reading a "yes" or a "no".

This is the most safety-critical language decision in Genie, so plain code makes it, never the model.
A reply counts only when the WHOLE message is made of known yes (or no) phrases plus polite filler:

    "yes please, go ahead"   -> yes
    "Is that correct?"       -> other   (a question is never consent)
    "yes, but make it two"   -> other   (a new instruction, not consent)

What counts also depends on the question being answered: "place the order" answers a purchase question, but on
its own it does not approve a higher budget.
"""

from __future__ import annotations

import re
from typing import Literal

Answer = Literal["yes", "no", "other"]

_FILLER = (
    "please", "pls", "thanks", "thank you", "genie", "ji", "now", "then", "just", "so", "and", "well", "oh",
    "for this order", "for this order only", "this time", "for now", "actually", "sorry",
)
_YES = (
    "yes", "yeah", "yep", "yup", "yea", "ya", "y", "haan", "sure", "ok", "okay", "alright", "all right", "fine",
    "absolutely", "definitely", "certainly", "of course", "go ahead", "go for it", "do it", "do that", "proceed",
    "sounds good", "looks good", "that's fine", "that is fine", "that's ok", "that's okay", "correct",
    "that's correct", "that is correct", "that's right", "agreed", "i agree", "confirm", "confirmed", "i confirm",
    "confirm it", "confirm that", "confirm this", "i'm sure", "i am sure",
)
_NO = (
    "no", "nope", "nah", "no thanks", "no thank you", "not now", "not yet", "not really", "don't", "dont", "do not",
    "don't do it", "do not do it", "don't do that", "stop", "cancel", "cancel it", "cancel that", "cancel this",
    "never mind", "nevermind", "leave it", "skip", "skip it", "skip that", "forget it", "forget that", "wait",
    "hold on", "later", "maybe later", "decline", "i decline", "reject",
)
_PURCHASE_YES = (
    "place it", "place the order", "place my order", "place order", "place this order", "order it", "order that",
    "order this", "order now", "book it", "buy it", "confirm the order", "confirm my order", "confirm order",
)
_PURCHASE_NO = (
    "don't place it", "do not place it", "don't place the order", "do not place the order", "don't order",
    "don't order it", "do not order", "do not order it", "cancel the order", "cancel my order", "cancel order",
    "cancel this order",
)
_APPROVE_YES = ("approve", "approved", "i approve", "approve it", "approve that", "approve this", "approve the amount",
                "approve this amount", "approve the budget", "approve the total")
_REPLACE_YES = ("replace it", "replace them", "replace the cart", "replace my cart", "swap it", "swap them", "switch",
                "switch it")
_TAKE_YES = ("add it", "add that", "add this", "add one", "i'll take it", "i'll take that", "i'll have it",
             "i'll have that", "that one", "this one", "take it", "get it")

# Which extra phrases are a yes to which question. High-value orders ask about placing the same order again.
_YES_BY_KIND = {
    "purchase_confirmation": _PURCHASE_YES + _APPROVE_YES,
    "high_value_confirmation": _PURCHASE_YES + _APPROVE_YES,
    "budget_approval": _APPROVE_YES,
    "replace_cart": _REPLACE_YES,
    "resolve_conflict": _REPLACE_YES,
    "choose_option": _TAKE_YES,
}
_NO_BY_KIND = {"purchase_confirmation": _PURCHASE_NO, "high_value_confirmation": _PURCHASE_NO,
               "budget_approval": _PURCHASE_NO}


def _clean(text: str) -> str:
    low = text.lower().replace("’", "'").replace("‘", "'")
    low = re.sub(r"(?<=\d),(?=\d)", "", low)  # 2,058 -> 2058
    return re.sub(r"[^a-z0-9'₹?]+", " ", low).strip()


def _amount_removed(low: str, amount: int | None) -> str:
    """"approve ₹686" is a yes only when ₹686 is the amount we asked about."""
    if not amount:
        return low
    return re.sub(rf"(?:₹|\brs|\binr)?\s*\b{amount}\b(?:\s*rupees)?", " ", low)


def classify_answer(text: str, kind: str | None = None, amount: int | None = None) -> Answer:
    """Read a reply to the pending question of this `kind`. Anything unclear is "other", never a yes."""
    if not text or "?" in text:
        return "other"
    words = _amount_removed(_clean(text), amount).split()
    if not words or len(words) > 14:
        return "other"
    phrases = {p: "yes" for p in _YES + _YES_BY_KIND.get(kind or "", ())}
    phrases |= {p: "no" for p in _NO + _NO_BY_KIND.get(kind or "", ())}
    phrases |= {p: "filler" for p in _FILLER}
    if kind == "budget_approval":  # "yes, place the order": the yes approves the budget, nothing more
        phrases |= {p: "filler" for p in _PURCHASE_YES}
    longest = max(len(p.split()) for p in phrases)

    found: set[str] = set()
    position = 0
    while position < len(words):
        for size in range(min(longest, len(words) - position), 0, -1):
            meaning = phrases.get(" ".join(words[position:position + size]))
            if meaning:
                found.add(meaning)
                position += size
                break
        else:
            return "other"  # one unknown word is enough: this message says something more than yes or no
    if "yes" in found and "no" in found:
        return "other"
    return "yes" if "yes" in found else "no" if "no" in found else "other"
