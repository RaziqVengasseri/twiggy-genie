"""Guardrails as plain, deterministic functions.

These are the safety rules the brief says must live in code, not in a prompt:
- a dish must fit the user's diet,
- a dish must not contain any of the user's allergens.
Every cart change, every preview and every placement calls `dish_violations`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

DIETS = ("veg", "eggetarian", "nonveg", "jain")
VEG_TYPES = ("veg", "egg", "nonveg")
KNOWN_ALLERGENS = ("dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut")

STRICTNESS = {"jain": 3, "veg": 2, "eggetarian": 1, "nonveg": 0}  # each one allows everything the one before allows

_DIET_ALIASES = {
    "veg": "veg",
    "vegetarian": "veg",
    "pure veg": "veg",
    "eggetarian": "eggetarian",
    "eggitarian": "eggetarian",
    "ovo-vegetarian": "eggetarian",
    "nonveg": "nonveg",
    "non-veg": "nonveg",
    "non veg": "nonveg",
    "non-vegetarian": "nonveg",
    "jain": "jain",
}

# What people write -> the label on the menus, in the singular. An allergy must never get lost because of its wording, so
# profiles, MCP clients and Genie's own reading all use this one table.
_WORDS_FOR = {
    ("peanut",): "peanut, groundnut, moongfali, mungfali, moongphali, mungphali",
    ("tree_nut",): "tree nut, treenut, cashew, almond, walnut, pistachio, hazelnut, pecan, macadamia, kaju, badam, akhrot, pista",
    ("peanut", "tree_nut"): "nut",
    ("dairy",): "dairy, milk, lactose, casein, whey, cheese, butter, cream, curd, yogurt, yoghurt, ghee, paneer, doodh, dahi, makhan, malai",
    ("egg",): "egg, anda",
    ("gluten",): "gluten, wheat, maida, atta, suji, barley, rye, semolina, bread, pasta, flour, celiac, coeliac",
    ("soy",): "soy, soya, soybean, soya bean, soy sauce, tofu",
    ("shellfish",): "shellfish, crustacean, prawn, shrimp, crab, lobster, jhinga",
    ("shellfish", "fish"): "seafood",  # no menu lists "fish", so the names of the dishes have to tell
}
ALLERGEN_WORDS: dict[str, tuple[str, ...]] = {word: labels for labels, words in _WORDS_FOR.items() for word in words.split(", ")}
_NO_ALLERGY = {"", "none", "no", "nil", "na", "n/a", "nothing"}


def normalize_diet(value: str | None) -> str | None:
    if value is None:
        return None
    return _DIET_ALIASES.get(value.strip().lower())


def strictest(*diets: str | None) -> str | None:
    known = [d for d in diets if d]
    return max(known, key=lambda d: STRICTNESS[d]) if known else None


def normalize_allergens(values: list[str] | None) -> list[str]:
    """Map the user's words to the labels on the menus. An unknown word ("sesame") is kept: see `unverifiable_allergens`."""
    result: list[str] = []
    for raw in values or []:
        word = re.sub(r"[\s_-]+", " ", raw.strip().lower())
        if word not in _NO_ALLERGY:
            result += ALLERGEN_WORDS.get(word) or ALLERGEN_WORDS.get(word.removesuffix("s")) or (word,)
    return list(dict.fromkeys(result))


def unverifiable_allergens(allergens: list[str]) -> list[str]:
    """Allergens that no menu lists. Only the name of a dish can show them, so the user has to be told."""
    return [a for a in allergens if a not in KNOWN_ALLERGENS]


def unverifiable_note(allergens: list[str]) -> str | None:
    unknown = unverifiable_allergens(allergens)
    if not unknown:
        return None
    return (f"The menus do not list {' or '.join(unknown)}. Dishes with that word in their name are left out, but no other dish can be "
            "checked for it. Tell the user this before they order.")


def diet_allows(diet: str, veg_type: str, jain_friendly: bool) -> bool:
    if diet == "nonveg":
        return True
    if diet == "eggetarian":
        return veg_type in ("veg", "egg")
    if diet == "veg":
        return veg_type == "veg"
    if diet == "jain":
        return veg_type == "veg" and jain_friendly
    return False  # unknown diet: refuse rather than guess


def dish_allergens(veg_type: str, allergens: list[str]) -> set[str]:
    """A dish's allergens. Egg dishes count as containing egg even if the label were missing."""
    found = set(allergens or [])
    if veg_type == "egg":
        found.add("egg")
    return found


def _words(text: str) -> set[str]:
    return {word.removesuffix("s") for word in re.findall(r"[a-z]+", text.lower())}


def allergens_in_dish(*, name: str, veg_type: str, allergens: list[str], user_allergens: list[str]) -> list[str]:
    """Which of the user's allergens this dish has: by its label or, for one that no menu lists, by its name (Fish Fry)."""
    listed, named = dish_allergens(veg_type, allergens), _words(name)
    return sorted(a for a in set(user_allergens) if a in listed or a not in KNOWN_ALLERGENS and _words(a) and _words(a) <= named)


@dataclass(frozen=True)
class Violation:
    code: str  # DIET_VIOLATION | ALLERGEN_VIOLATION
    message: str


def against_the_diet(veg_type: str) -> str:
    """What stands against a stricter diet, in plain words: a brownie looks vegetarian, but it contains egg."""
    return {"nonveg": "contains meat or seafood", "egg": "contains egg"}.get(veg_type, "not Jain-friendly")


def dish_violations(
    *, name: str, diet: str, user_allergens: list[str], veg_type: str, jain_friendly: bool, allergens: list[str]
) -> list[Violation]:
    violations: list[Violation] = []
    if not diet_allows(diet, veg_type, jain_friendly):
        if diet == "jain" and veg_type == "veg":
            violations.append(Violation("DIET_VIOLATION", "not Jain-friendly"))
        else:
            violations.append(Violation("DIET_VIOLATION", f"{veg_type} dish does not fit a {diet} diet"))
    clash = allergens_in_dish(name=name, veg_type=veg_type, allergens=allergens, user_allergens=user_allergens)
    if clash:
        violations.append(Violation("ALLERGEN_VIOLATION", "contains " + ", ".join(clash)))
    return violations
