"""Reading a "yes" or a "no".

This is the most safety-critical language decision in Genie, so plain code makes it, never the model.
A reply counts only when the WHOLE message is made of known yes (or no) phrases plus polite filler:

    "yes please, go ahead"   -> yes
    "Is that correct?"       -> other   (a question is never consent)
    "yes, but make it two"   -> other   (a new instruction, not consent)
    "don't cancel it"        -> other   (the opposite of a no is not a no)

What counts also depends on the question being answered: "place the order" answers a purchase question, but on
its own it does not approve a higher budget.
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Literal

Answer = Literal["yes", "no", "other"]

_FILLER = (
    "please", "pls", "thanks", "thank you", "genie", "ji", "now", "then", "just", "so", "and", "well", "oh",
    "why not", "i said", "it's fine", "it is fine", "to me", "by me", "with me", "for me", "for this order", "for this order only", "this time", "for now", "actually", "sorry", "yet", "any more", "anymore", "after all",
)
_YES = (
    "yes", "yeah", "yep", "yup", "yea", "ya", "y", "haan", "sure", "ok", "okay", "alright", "all right", "fine",
    "absolutely", "definitely", "certainly", "of course", "go ahead", "go for it", "do it", "do that", "proceed",
    *(f"{verb} {word}" for verb in ("sounds", "looks", "that sounds", "that looks", "it looks", "it sounds")
      for word in ("good", "great", "perfect", "fine", "right", "correct", "ok", "okay")),
    "let's do it", "please do", "i do", "that's fine", "that is fine", "that's ok", "that's okay", "correct",
    "that's correct", "that is correct", "that's right", "agreed", "i agree", "confirm", "confirmed", "i confirm",
    "confirm it", "confirm that", "confirm this", "i'm sure", "i am sure",
)
_NO = (
    "no", "nope", "nah", "no thanks", "no thank you", "not now", "not yet", "not really", "don't", "dont", "do not", "i don't", "i do not",
    "stop", "cancel", "cancel it", "cancel that", "cancel this",
    "never mind", "nevermind", "leave it", "skip", "skip it", "skip that", "forget it", "forget that", "wait",
    "hold on", "later", "maybe later", "decline", "i decline", "reject",
)
_PURCHASE_YES = (
    "place it", "place the order", "place my order", "place order", "place this order", "order it", "order that",
    "order this", "order now", "book it", "buy it", "confirm the order", "confirm my order", "confirm order",
)
_PURCHASE_NO = ("cancel the order", "cancel my order", "cancel order", "cancel this order")
_APPROVE_YES = ("approve", "approved", "i approve", "approve it", "approve that", "approve this", "approve the amount",
                "approve this amount", "approve the budget", "approve the total")
_REPLACE_YES = ("replace it", "replace them", "replace the cart", "replace my cart", "swap it", "swap them", "switch",
                "switch it")
_TAKE_YES = ("add it", "add that", "add this", "add one", "i'll take it", "i'll take that", "i'll have it",
             "i'll have that", "that one", "this one", "take it", "get it")
# "Keep it", "leave my cart as it is": a no to every question that wants to change the cart. After "Shall I place it?" it is unclear.
_AS_IT_IS = tuple(f"{verb} {what}{how}" for verb in ("keep", "leave")
                  for what in ("it", "this", "that", "the cart", "my cart", "the order", "my order", "everything")
                  for how in ("", " as it is", " as is", " like that", " like this", " that way", " the way it is", " unchanged"))
# "Don't" turns a phrase around. "Don't place it" is a no. "Don't cancel it" is the opposite of a no, and that is no answer either.
_DONT = ("don't", "do not", "never", "no need to", "i don't want to", "i do not want to", "i don't want you to", "i'd rather not", "i would rather not")
_CAN_BE_REFUSED = {"go", "do", "proceed", "confirm", "place", "order", "book", "buy", "approve", "replace", "swap", "switch", "add", "take", "get", "checkout", "check"}
_CAN_BE_KEPT = {"stop", "cancel", "skip", "leave", "forget", "wait", "hold", "decline", "reject"}
_CHECKOUT = ("checkout", "check out", "checkout now", "order", "buy it", "order anything", "order it")
_CART = ("it", "this", "that", "them", "anything", "everything", "the cart", "my cart", "the order", "my order")
_HANDS_OFF = tuple(f"{verb} {what}" for verb in ("change", "touch", "remove", "replace", "clear", "empty", "swap") for what in _CART)
_NOT_WANTED = ("not interested", "i changed my mind", "i've changed my mind", "i have changed my mind",
               *(f"i {dont} {verb} {what}" for dont in ("don't", "do not", "no longer") for verb in ("want", "need") for what in _CART[:4]))

# Which extra phrases are a yes to which question. High-value orders ask about placing the same order again.
_YES_BY_KIND = {
    "purchase_confirmation": _PURCHASE_YES + _APPROVE_YES,
    "high_value_confirmation": _PURCHASE_YES + _APPROVE_YES,
    "budget_approval": _APPROVE_YES,
    "replace_cart": _REPLACE_YES,
    "resolve_conflict": _REPLACE_YES,
    "choose_option": _TAKE_YES,
}
_NO_BY_KIND = {"purchase_confirmation": _PURCHASE_NO + _NOT_WANTED, "high_value_confirmation": _PURCHASE_NO + _NOT_WANTED,
               "budget_approval": _PURCHASE_NO + _NOT_WANTED, "replace_cart": _AS_IT_IS, "resolve_conflict": _AS_IT_IS,
               "choose_option": _AS_IT_IS + _NOT_WANTED, "limit": _AS_IT_IS}
_KEEPS_THE_CART = ("replace_cart", "resolve_conflict", "choose_option", "limit")  # "don't change it" answers these


@lru_cache(maxsize=16)
def _phrases(kind: str | None) -> dict[str, str]:
    """Every phrase that means something as an answer to this kind of question."""
    yes, no = _YES + _YES_BY_KIND.get(kind or "", ()), _NO + _NO_BY_KIND.get(kind or "", ())
    phrases = {p: "yes" for p in yes} | {p: "no" for p in no} | {p: "filler" for p in _FILLER}
    if kind == "budget_approval":  # "yes, place the order": the yes approves the budget, nothing more
        phrases |= {p: "filler" for p in _PURCHASE_YES}
    for dont in _DONT:
        phrases |= {f"{dont} {p}": "no" for p in (*yes, *_PURCHASE_YES, *_CHECKOUT) if p.split()[0] in _CAN_BE_REFUSED}
        phrases |= {f"{dont} {p}": "unclear" for p in (*no, *_PURCHASE_NO) if p.split()[0] in _CAN_BE_KEPT}
        phrases |= {f"{dont} {p}": "no" if kind in _KEEPS_THE_CART else "unclear" for p in _HANDS_OFF}
    phrases |= {p: "no" if kind in _KEEPS_THE_CART else "unclear" for p in ("no change", "no changes")}
    return phrases


_STRETCHED = re.compile(r"\b(yes|yeah|yep|yup|yea|ya|sure|ok|okay|no|nope|nah|please|fine)(?<=([a-z]))\2+\b")  # "yesss", "okkk", "nooo"


def _clean(text: str) -> str:
    low = _STRETCHED.sub(r"\1", text.lower().replace("’", "'").replace("‘", "'"))
    low = re.sub(r"\bdont\b", "don't", re.sub(r"(?<=\d),(?=\d)", "", low))  # 2,058 -> 2058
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
    phrases = _phrases(kind)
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
    if "unclear" in found:
        return "other"
    if "yes" in found and "no" in found:
        return "no" if kind == "limit" else "other"  # "yes, keep it": only this question offers it, and a yes means nothing there
    return "yes" if "yes" in found else "no" if "no" in found else "other"
