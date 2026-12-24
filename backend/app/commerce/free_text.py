"""Rules that a client writes into the free search text instead of into the filters.

The text is compared with names. Taken word by word, "noodles without egg" would find Egg Fried Rice, "peanut-free dessert"
would find Peanut Chikki, and "non-veg" would find Veg Thali. So a diet, an allergen or a price limit in the text is read
here and applied as the rule it is. What is left are the words to look for in the names.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.commerce.rules import ALLERGEN_WORDS

# Other spellings and English names of words that stand on the menus. Genie's own reading uses the same table.
SPELLINGS = {
    "idly": "idli", "idlie": "idli", "wada": "vada", "jamoon": "jamun", "biriyani": "biryani", "briyani": "biryani",
    "biriani": "biryani", "panneer": "paneer", "panner": "paneer", "panir": "paneer", "chowmein": "noodle", "nan": "naan",
    "shrimp": "prawn", "chickpea": "chole", "chana": "chole", "channa": "chole", "lentil": "dal", "daal": "dal", "dhal": "dal",
}

# Onion, garlic, fish and sesame are on no allergen list. They are still a rule: see `rules.unverifiable_allergens`.
_FOOD = "|".join(sorted((re.escape(w) for w in (*ALLERGEN_WORDS, "onion", "garlic", "fish", "sesame")), key=len, reverse=True))
_FOODS = rf"(?:{_FOOD})e?s?\b(?:\s*(?:,|/|&|\band\b|\bor\b|\bnor\b)\s*(?:any |no )?(?:{_FOOD})e?s?\b)*"
_WITHOUT = re.compile(
    rf"\b(?:without|no|not|non|minus|excluding|except|avoid(?:ing)?|free (?:of|from)|allerg(?:ic|y) to)[\s-]+(?:any |all )?(?P<after>{_FOODS})|"
    rf"\b(?P<before>{_FOODS})[\s-]*(?:free\b|allerg(?:y|ies|ic)\b|intoleran(?:t|ce)\b)|\b(?P<less>egg)less\b")
_NON_VEG = re.compile(r"\bnon[\s-]*veg(?:etarian)?\b")
_NO_MEAT = re.compile(r"\b(?:no|without|non) meat\b|\bmeat(?:less\b|[\s-]*free\b)")
_VEGAN = re.compile(r"\bvegan\b|\bplant[\s-]*based\b")
_JAIN = re.compile(r"\bjain\b")
_VEG = re.compile(r"\b(?:(?:pure(?:ly)?|strict(?:ly)?|only) )?(?:veg|vegetarian|veggie)\b(?: only\b)?")
_AT_MOST = re.compile(r"\b(?:under|below|within|less than|not more than|up ?to|at most|max(?:imum)?)\s*(?:rs\.?|inr|₹)?\s*(\d{2,6})\b"
                      r"(?!\s*(?:min|mins|minutes|km|kms)\b)(?:\s*(?:rs|rupees|inr)\b)?")


@dataclass(frozen=True)
class FreeText:
    names: str = ""
    veg_only: bool = False
    jain_only: bool = False
    nonveg_only: bool = False
    vegan: bool = False
    avoid: tuple[str, ...] = ()
    max_price: int | None = None


def read(text: str | None) -> FreeText:
    left = re.sub(r"\s+", " ", (text or "").lower())
    found: dict[str, bool] = {}
    for rule, pattern in (("nonveg_only", _NON_VEG), ("no_meat", _NO_MEAT), ("vegan", _VEGAN), ("jain_only", _JAIN)):
        left, times = pattern.subn(" ", left)
        found[rule] = times > 0
    avoid: list[str] = ["dairy", "egg"] if found["vegan"] else []
    for match in _WITHOUT.finditer(left):
        avoid += re.findall(_FOOD, match["after"] or match["before"] or match["less"])
    left = _WITHOUT.sub(" ", left)
    limits = [int(amount) for amount in _AT_MOST.findall(left)]
    left = _AT_MOST.sub(" ", left)
    veg = _VEG.search(left) is not None
    left = _VEG.sub(lambda word: word[0] if word[0] == "veg" else " ", left)  # "veg" also stands in names: Veg Thali
    return FreeText(names=" ".join(left.split()), veg_only=veg or found["no_meat"] or found["vegan"], jain_only=found["jain_only"],
                    nonveg_only=found["nonveg_only"], vegan=found["vegan"], avoid=tuple(dict.fromkeys(avoid)),
                    max_price=min(limits, default=None))
