"""Guardrails as plain, deterministic functions.

These are the safety rules the brief says must live in code, not in a prompt:
- a dish must fit the user's diet,
- a dish must not contain any of the user's allergens.
Every cart change, every preview and every placement calls `dish_violations`.
"""

from __future__ import annotations

from dataclasses import dataclass

DIETS = ("veg", "eggetarian", "nonveg", "jain")
VEG_TYPES = ("veg", "egg", "nonveg")
KNOWN_ALLERGENS = ("dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut")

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

_ALLERGEN_ALIASES = {
    "peanut": ["peanut"],
    "peanuts": ["peanut"],
    "groundnut": ["peanut"],
    "groundnuts": ["peanut"],
    "tree_nut": ["tree_nut"],
    "tree nut": ["tree_nut"],
    "tree nuts": ["tree_nut"],
    "treenut": ["tree_nut"],
    "cashew": ["tree_nut"],
    "almond": ["tree_nut"],
    "nuts": ["peanut", "tree_nut"],
    "nut": ["peanut", "tree_nut"],
    "dairy": ["dairy"],
    "milk": ["dairy"],
    "lactose": ["dairy"],
    "egg": ["egg"],
    "eggs": ["egg"],
    "gluten": ["gluten"],
    "wheat": ["gluten"],
    "soy": ["soy"],
    "soya": ["soy"],
    "shellfish": ["shellfish"],
    "prawn": ["shellfish"],
    "prawns": ["shellfish"],
    "shrimp": ["shellfish"],
    "crab": ["shellfish"],
}


def normalize_diet(value: str | None) -> str | None:
    if value is None:
        return None
    return _DIET_ALIASES.get(value.strip().lower())


def normalize_allergens(values: list[str] | None) -> list[str]:
    """Map user words to the dataset's allergen names. Unknown words are kept as-is (lowercase) so
    the profile records them, but only the seven known allergens can be checked against dishes."""
    result: list[str] = []
    for raw in values or []:
        key = raw.strip().lower().replace("-", " ")
        mapped = _ALLERGEN_ALIASES.get(key) or _ALLERGEN_ALIASES.get(key.replace(" ", "_")) or [key]
        for item in mapped:
            if item and item not in result:
                result.append(item)
    return result


def unverifiable_allergens(allergens: list[str]) -> list[str]:
    return [a for a in allergens if a not in KNOWN_ALLERGENS]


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


@dataclass(frozen=True)
class Violation:
    code: str  # DIET_VIOLATION | ALLERGEN_VIOLATION
    message: str


def dish_violations(
    *, diet: str, user_allergens: list[str], veg_type: str, jain_friendly: bool, allergens: list[str]
) -> list[Violation]:
    violations: list[Violation] = []
    if not diet_allows(diet, veg_type, jain_friendly):
        if diet == "jain" and veg_type == "veg":
            violations.append(Violation("DIET_VIOLATION", "not Jain-friendly"))
        else:
            violations.append(Violation("DIET_VIOLATION", f"{veg_type} dish does not fit a {diet} diet"))
    clash = sorted(dish_allergens(veg_type, allergens) & set(user_allergens or []))
    if clash:
        violations.append(Violation("ALLERGEN_VIOLATION", "contains " + ", ".join(clash)))
    return violations
