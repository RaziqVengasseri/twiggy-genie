"""An allergy must never get lost because of the words somebody uses, and must never be invented either.

Genie, profiles and MCP clients share one word table (commerce/rules.py). These sentences come from asking Genie the same thing
in more than a hundred ways: before the fixes, 46 of them were lost, kept for one order only, or read as an order for the food.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.agent.parser import extract_with_rules
from app.commerce.rules import dish_violations, normalize_allergens, unverifiable_note
from tests.test_mcp import _eval_token, app, connect  # noqa: F401 - app is a fixture

DATA = Path(__file__).parent.parent / "data"
DISHES = sorted({d["name"].split(" (")[0] for d in json.loads((DATA / "dishes.json").read_text(encoding="utf-8"))})
PLACES = [r["name"] for r in json.loads((DATA / "restaurants.json").read_text(encoding="utf-8"))]

ABOUT_THE_PERSON = {  # menu labels: sentences. All of them count for the whole chat.
    "peanut": """
        I'm allergic to peanuts | I am severely allergic to peanuts | I have a peanut allergy | peanut allergy | allergic: peanuts | alergic to peanuts | peanut alergy
        my son is allergic to peanuts | please add peanuts to my allergy list | don't forget my peanut allergy | peanuts could kill me | peanuts give me hives
        I must avoid peanuts | I'm allergic, so no peanuts | allergic 2 peanuts | I'm allergic to penuts | anaphylactic to peanuts | groundnut allergy | I'm allergic to moongfali""",
    "tree_nut": "I just found out I'm allergic to almonds | I'm deathly allergic to cashews | I'm allergic to kaju | I'm allergic to badam",
    "peanut tree_nut": """
        im allergic to nuts | I have a severe nut allergy | nut allergy here | I suffer from a nut allergy | remember I can't have nuts | I'm not allowed to eat nuts
        I break out in hives from nuts | nuts are dangerous for me | nuts are a no-go for me | no nuts for me, I'm allergic | make sure there are no nuts, I'm allergic
        I'm allergik to nuts | is it safe? I'm allergic to nuts | I carry an epipen for nuts""",
    "dairy": """
        i am allergic to milk | allergies: dairy | my allergy is dairy | we can't have dairy | my daughter has a milk allergy | my friend is lactose intolerant
        lactose intolerant | I'm lactose-intolerant | I'm intolerant to dairy | I have an intolerance to lactose | I have a dairy intolerance | add dairy to my allergies
        milk makes me sick | I need to stay away from dairy | the doctor said no dairy | I should not have milk | I don't tolerate milk | I don't do dairy
        no dairy, allergic | cheese triggers my migraine | doodh se allergy hai | order a masala dosa, my kid is allergic to dairy""",
    "egg": """
        I've got an egg allergy | I can't eat eggs | someone at the table is allergic to eggs | put egg on my allergy list | remember my egg allergy | update my allergies: egg
        I developed an allergy to eggs | I get sick from eggs | eggs don't agree with me | I'm not supposed to eat eggs | I don't eat eggs | I never eat eggs""",
    "gluten": """
        allergy: gluten | I cannot have gluten | I can not eat wheat | my wife can't eat gluten | I am gluten intolerant | I have coeliac disease | I'm celiac
        save my allergy: gluten | add gluten as an allergy | I have to avoid gluten | doctor told me to avoid gluten | I shouldn't eat wheat
        I'm hungry and allergic to gluten | I'm sensitive to gluten | gluten sensitivity | I have a gluten sensitivity""",
    "soy": "I'm also allergic to soy | note that I'm allergic to soy | new allergy: soy | a dosa but remember I'm allergic to soy",
    "shellfish": "I have an allergy to shellfish | one of us is allergic to prawns | I react badly to shellfish | shellfish sends me to hospital",
    "dairy peanut": "Allergens: peanut, dairy | set my allergies to peanut and dairy",
    "dairy egg": "my allergies are eggs and milk | allergic to eggs and dairy, order an idli",
    "peanut soy": "my allergies: peanuts, soy",
    "gluten soy": "my allergy list: gluten, soy",
    "dairy egg peanut tree_nut": "I'm allergic to nuts, dairy and eggs",
}
SENTENCES = [(text.strip(), labels.split()) for labels, block in ABOUT_THE_PERSON.items()
             for line in block.strip().splitlines() for text in line.split("|")]


@pytest.mark.parametrize(("text", "labels"), SENTENCES)
def test_an_allergy_is_kept_for_the_whole_chat(text, labels):
    assert sorted(extract_with_rules(text, DISHES, PLACES).my_allergens) == labels


@pytest.mark.parametrize("text", [
    "I am not allergic to peanuts", "are you allergic to nuts?", "is anyone allergic to nuts?", "what allergies do I have?", "does it have nuts?",
    "a paneer tikka with extra cheese", "I love peanuts", "add a peanut chikki", "add a butter chicken to the cart", "any desserts without nuts?",
])
def test_these_are_not_allergies(text):
    assert extract_with_rules(text, DISHES, PLACES).my_allergens == []


@pytest.mark.parametrize(("text", "food"), [
    ("I'm allergic to sesame", "sesame"), ("I have a mushroom allergy", "mushroom"), ("I have a fish allergy", "fish"), ("add mustard to my allergies", "mustard"),
    ("I'm allergic to chicken", "chicken"),
])
def test_an_allergy_that_no_menu_lists_is_no_order(text, food):
    read = extract_with_rules(text, DISHES, PLACES)
    assert read.intent == "set_preferences" and food in read.unchecked and not read.dish_query


def test_words_and_labels():
    assert normalize_allergens(["Cashews", "tree-nut", "Ground Nut", "curd", "NONE", "", "Sesame "]) == ["tree_nut", "ground nut", "dairy", "sesame"]
    assert normalize_allergens(["seafood"]) == ["shellfish", "fish"] and normalize_allergens(["Groundnuts"]) == ["peanut"]
    assert unverifiable_note(["peanut"]) is None and "sesame or fish" in (unverifiable_note(["peanut", "sesame", "fish"]) or "")


def test_the_name_tells_what_no_menu_lists():
    fish_fry = {"name": "Fish Fry (Large)", "diet": "nonveg", "veg_type": "nonveg", "jain_friendly": False, "allergens": []}
    assert [v.message for v in dish_violations(**fish_fry, user_allergens=["fish"])] == ["contains fish"]
    assert dish_violations(**fish_fry, user_allergens=["sesame", "peanut", "-"]) == []


@pytest.mark.anyio
async def test_other_assistants_get_the_same_protection(app):  # noqa: F811
    """A profile with "fish" and "cashews": the first is on no menu, the second has another name there."""
    here = {r["id"] for r in json.loads((DATA / "restaurants.json").read_text(encoding="utf-8")) if r["city"] == "Delhi" and r["is_open"]}
    dishes = [d for d in json.loads((DATA / "dishes.json").read_text(encoding="utf-8")) if d["restaurant_id"] in here]
    fish_fry, nutty = next(d for d in dishes if d["name"].startswith("Fish Fry")), next(d for d in dishes if "tree_nut" in d["allergens"])
    async with connect(_eval_token(app, city="Delhi", diet="nonveg", allergens=["fish", "cashews", "none"], budget=900), app) as client:
        for dish in (fish_fry, nutty):
            refused = await client.call("add_to_cart", {"dish_id": dish["id"]})
            assert refused.error_code == "ALLERGEN_VIOLATION", refused
        found = await client.call("search_restaurants", {"query": "fish fry", "limit": 20})
        shown = [d["name"] for match in found.data["results"] for d in match["dishes"]]
        assert not any("Fish" in name for name in shown) and "do not list fish" in found.data["note"]
        menu = await client.call("get_menu", {"restaurant_id": fish_fry["restaurant_id"]})
        assert "do not list fish" in menu.data["note"]
        assert next(d for d in menu.data["dishes"] if d["id"] == fish_fry["id"])["allowed_for_user"] is False
        safe = next(d for match in (await client.call("search_restaurants", {"max_price": 400})).data["results"] for d in match["dishes"])
        assert (await client.call("add_to_cart", {"dish_id": safe["id"]})).data["status"] == "applied"
        assert "do not list fish" in (await client.call("preview_order")).data["note"]  # said once more before the user agrees
        assert "fish or sesame" in (await client.call("search_restaurants", {"exclude_allergens": ["sesame"]})).data["note"]
