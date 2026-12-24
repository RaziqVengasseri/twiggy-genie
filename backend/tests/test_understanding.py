"""How Genie reads a message: yes/no answers, the rule parser, and merging with the model.

Pure functions, no database and no network, so these run in about a second.
"""

from __future__ import annotations

import json
import re

import pytest

from app.agent.answers import classify_answer
from app.agent.controller import Conversationalist
from app.agent.intent import READ_ONLY_INTENTS, Intent, _keep_grounded, merge_intents
from app.agent.parser import extract_with_rules, mentioned_numbers, split_clauses, split_commands
from app.config import DATA_DIR

DISHES = sorted({re.sub(r"\s+\((?:Combo|Large|Regular|Special)\)$", "", d["name"])
                 for d in json.loads((DATA_DIR / "dishes.json").read_text(encoding="utf-8"))})
RESTAURANTS = [r["name"] for r in json.loads((DATA_DIR / "restaurants.json").read_text(encoding="utf-8"))]


def read(text: str) -> Intent:
    return extract_with_rules(text, DISHES, RESTAURANTS)


def check(text: str, expected: dict) -> None:
    intent = read(text)
    actual = {key: getattr(intent, key) for key in expected}
    assert actual == expected, f"{text!r} was read as {intent.summary()}"


# --------------------------------------------------------------------------- yes and no

PURCHASE, BUDGET = "purchase_confirmation", "budget_approval"


@pytest.mark.parametrize(("text", "kind"), [
    ("yes", PURCHASE), ("Yes.", PURCHASE), ("Yes please, go ahead and place the order", PURCHASE), ("ok", PURCHASE),
    ("sure, order it", PURCHASE), ("That's correct", PURCHASE), ("approve", BUDGET), ("Approve ₹686", BUDGET),
    ("yes, place the order", BUDGET), ("I'll take it", "choose_option"), ("yes, swap it", "resolve_conflict"),
])
def test_clear_yes(text, kind):
    assert classify_answer(text, kind, 686) == "yes"


@pytest.mark.parametrize("text", ["no", "No thanks", "cancel my order", "not now please", "don't place it", "never mind", "actually no", "sorry, no"])
def test_clear_no(text):
    assert classify_answer(text, PURCHASE) == "no"


@pytest.mark.parametrize(("text", "kind"), [
    ("Is that correct?", PURCHASE), ("is that correct", PURCHASE), ("yes?", PURCHASE), ("ok?", PURCHASE),
    ("Yes, but make it two", PURCHASE), ("yes and add a dosa", PURCHASE), ("no, make it three", PURCHASE),
    ("yes no", PURCHASE), ("no peanuts", PURCHASE), ("can you place it", PURCHASE), ("thanks", PURCHASE),
    ("how much is it", PURCHASE), ("", PURCHASE), ("hmm ok", PURCHASE), ("actually", PURCHASE),
    ("place the order", BUDGET),  # answers a purchase question, not a budget question
    ("approve 500", BUDGET),  # not the amount that was asked about
])
def test_anything_else_is_not_an_answer(text, kind):
    assert classify_answer(text, kind, 686) == "other"


# --------------------------------------------------------------------------- questions never act


@pytest.mark.parametrize(("text", "expected"), [
    ("What does a Mysore Masala Dosa cost?", {"intent": "ask_price", "dish_query": "mysore masala dosa"}),
    ("how much is the lemon rice", {"intent": "ask_price", "dish_query": "lemon rice"}),
    ("price of paneer biryani", {"intent": "ask_price", "dish_query": "paneer biryani"}),
    ("tell me the price of the masala dosa", {"intent": "ask_price", "dish_query": "masala dosa"}),
    ("what's the total?", {"intent": "ask_price", "topic": "total", "dish_query": None}),
    ("Is that correct?", {"intent": "ask_info", "dish_query": None}),
    ("are you sure?", {"intent": "ask_info", "dish_query": None}),
    ("does it contain peanuts?", {"intent": "ask_info", "topic": "ingredients", "asked_allergens": ["peanut"], "allergens": []}),
    ("is there dairy in the lemon rice?", {"intent": "ask_info", "dish_query": "lemon rice", "asked_allergens": ["dairy"]}),
    ("does it have egg?", {"intent": "ask_info", "topic": "ingredients", "asked_allergens": ["egg"], "dish_query": None}),
    ("do they have egg biryani?", {"intent": "browse", "dish_query": "egg biryani"}),
    ("what's in the paneer butter masala", {"intent": "ask_info", "topic": "ingredients", "dish_query": "paneer butter masala"}),
    ("can you check if the dosa has nuts", {"intent": "ask_info", "asked_allergens": ["peanut", "tree_nut"], "dish_query": "dosa"}),
    ("which restaurants are open right now?", {"intent": "browse", "dish_query": None}),
    ("any nuts in it?", {"intent": "ask_info", "topic": "ingredients", "dish_query": None}),
    ("is the masala dosa jain?", {"intent": "ask_info", "dish_query": "masala dosa", "asked_diet": "jain", "diet": None}),
    ("how spicy is it?", {"intent": "ask_info", "topic": "spice", "spice": None}),
    ("how long will it take?", {"intent": "ask_info", "topic": "time"}),
    ("where will it be delivered?", {"intent": "ask_info", "topic": "address"}),
    ("is Chaat Hub 1 open?", {"intent": "ask_info", "topic": "restaurant", "restaurant_name": "Chaat Hub 1"}),
    ("what allergies do you have for me?", {"intent": "ask_info"}),
    ("what's my budget?", {"intent": "ask_info", "topic": "preferences"}),
    ("can I still cancel my order?", {"intent": "ask_info", "topic": "order"}),
    ("masala dosa?", {"intent": "browse", "dish_query": "masala dosa"}),
    ("do you have masala dosa?", {"intent": "browse", "dish_query": "masala dosa"}),
    ("do you have pizza?", {"intent": "browse", "dish_query": "pizza"}),
    ("any desserts without nuts?", {"intent": "browse", "cuisine": "Desserts", "allergens": ["peanut", "tree_nut"]}),
    ("what do you have?", {"intent": "browse"}),
    ("what's on the menu at Chaat Hub 1?", {"intent": "browse", "restaurant_name": "Chaat Hub 1"}),
    ("is it safe?", {"intent": "ask_info", "topic": "ingredients"}),
    ("is the masala dosa ok for me?", {"intent": "ask_info", "topic": "ingredients", "dish_query": "masala dosa"}),
    ("is that correct?", {"intent": "ask_info", "topic": "general"}),
    ("how about something cheaper?", {"intent": "refine", "compare": "cheaper"}),
    ("anything less spicy?", {"intent": "refine", "spice": "less_spicy"}),
    ("what's the cheapest dosa?", {"intent": "browse", "dish_query": "dosa", "pick": "cheapest", "target_reference": None}),
    ("how much is the cheapest dessert?", {"intent": "browse", "cuisine": "Desserts", "pick": "cheapest"}),
    ("what's the fastest thing you can get me?", {"intent": "browse", "pick": "fastest", "target_reference": None}),
    ("which one is the cheapest?", {"intent": "browse", "pick": "cheapest", "target_reference": "one"}),
    ("what is the mildest?", {"intent": "browse", "pick": "mildest", "target_reference": "one"}),
    ("which dish is the least spicy?", {"intent": "browse", "pick": "mildest", "spice": None}),
    ("what's the best rated dosa?", {"intent": "recommend", "dish_query": "dosa", "pick": "best"}),
    ("is it the cheapest?", {"intent": "browse", "pick": "cheapest", "target_reference": "it"}),
    ("and is this the fastest one?", {"intent": "browse", "pick": "fastest", "target_reference": "it"}),
    ("which is the best rated restaurant?", {"intent": "browse", "topic": "places", "pick": "best"}),
    ("which restaurants are open?", {"intent": "browse", "topic": "places"}),
    ("best chinese restaurant?", {"intent": "browse", "topic": "places", "cuisine": "Chinese"}),
    ("which place is the fastest?", {"intent": "browse", "topic": "places", "pick": "fastest"}),
    ("what's the nearest restaurant?", {"intent": "browse", "topic": "places", "pick": "nearest"}),
    ("is it the best rated?", {"intent": "browse", "pick": "best", "target_reference": "it"}),
    ("what's cheap around here?", {"intent": "browse", "qualities": ["cheap"]}),
    ("is there a cheaper dosa?", {"intent": "refine", "dish_query": "dosa", "compare": "cheaper"}),
    ("what should I eat tonight?", {"intent": "recommend"}),
    ("what do you recommend for dinner?", {"intent": "recommend", "meal_type": "dinner"}),
])
def test_questions_are_read_only(text, expected):
    check(text, expected | {"is_question": True})


def test_a_described_place_is_not_a_name():
    check("I want something spicy from a good place", {"intent": "order_food", "spice": "spicy", "restaurant_name": None})
    assert read("order a dosa from Sunny Kitchen").restaurant_name == "Sunny Kitchen"


@pytest.mark.parametrize(("text", "expected"), [
    ("show me some desserts", {"intent": "browse", "cuisine": "Desserts"}),
    ("show me chinese restaurants", {"intent": "browse", "topic": "places", "cuisine": "Chinese"}),
    ("top rated restaurants near me", {"intent": "browse", "topic": "places", "pick": "best"}),
    ("best restaurant for dosa", {"intent": "recommend", "dish_query": "dosa"}),
    ("order from the best rated restaurant", {"intent": "browse", "topic": "places", "pick": "best", "restaurant_name": None}),
    ("order something from the nearest place", {"intent": "browse", "topic": "places", "pick": "nearest", "restaurant_name": None}),
    ("suggest a light lunch", {"intent": "recommend", "meal_type": "lunch", "qualities": ["light"]}),
    ("recommend something spicy under 300", {"intent": "recommend", "spice": "spicy", "max_total": 300}),
    ("show my cart", {"intent": "view_cart"}),
    ("is it still in the cart?", {"intent": "view_cart", "is_question": True}),
    ("can I see my cart", {"intent": "view_cart"}),
    ("track my order", {"intent": "track_order"}),
    ("where is my food", {"intent": "track_order"}),
])
def test_looking_is_read_only(text, expected):
    check(text, expected)
    assert read(text).intent in READ_ONLY_INTENTS


# --------------------------------------------------------------------------- requests


@pytest.mark.parametrize(("text", "expected"), [
    ("can you order a masala dosa?", {"intent": "order_food", "dish_query": "masala dosa", "is_question": False}),
    ("could I get two idli sambars please?", {"intent": "order_food", "dish_query": "idli sambar", "quantity": 2}),
    ("get me 3 plates of chole bhature", {"intent": "order_food", "dish_query": "chole bhature", "quantity": 3}),
    ("2x masala dosa", {"dish_query": "masala dosa", "quantity": 2}),
    ("masala dosa x2", {"dish_query": "masala dosa", "quantity": 2}),
    ("half a dozen medu vadas", {"dish_query": "medu vada", "quantity": 6}),
    ("I'd like a briyani with paneer", {"dish_query": "biryani"}),
    ("masla dosa pls", {"dish_query": "masala dosa"}),
    ("veg biryani", {"dish_query": "veg biryani"}),
    ("I want a pizza", {"intent": "order_food", "dish_query": "pizza"}),
    ("paneer pizza", {"dish_query": "paneer pizza"}),  # must fail to match, not become "paneer"
    ("sprouts chaat please", {"dish_query": "sprouts chaat", "cuisine": None}),
    ("add a dessert under 150", {"intent": "add_item", "cuisine": "Desserts", "max_total": 150, "limit_scope": None}),
    ("add some idli from the same restaurant", {"intent": "add_item", "same_restaurant": True, "restaurant_name": None}),
    ("something sweet from there", {"cuisine": "Desserts", "same_restaurant": True}),
    ("dinner for 4 under five hundred", {"meal_type": "dinner", "quantity": 4, "max_total": 500}),
    ("biryani within half an hour", {"dish_query": "biryani", "max_eta_minutes": 30, "max_total": None}),
    ("a dosa for 8 pm", {"dish_query": "dosa", "quantity": None}),
    ("order from chaat hub 1", {"intent": "order_food", "restaurant_name": "Chaat Hub 1"}),
    ("I'm hungry", {"intent": "order_food", "is_vague": True}),
    ("order 50 masala dosas", {"dish_query": "masala dosa", "too_many": 50, "quantity": None}),
    ("a large masala dosa", {"dish_query": "masala dosa", "size": "large"}),
])
def test_orders(text, expected):
    check(text, expected)


def test_two_dishes_in_one_message_are_both_kept():
    intent = read("2 masala dosas and an idli sambar")
    assert (intent.dish_query, intent.quantity) == ("masala dosa", 2)
    assert [(i.dish, i.quantity) for i in intent.other_items] == [("idli sambar", 1)]


@pytest.mark.parametrize(("text", "expected"), [
    ("make it two", {"intent": "change_quantity", "quantity": 2, "target_reference": "it"}),
    ("make that 3 please", {"intent": "change_quantity", "quantity": 3}),
    ("Yes, but make it two", {"intent": "change_quantity", "quantity": 2}),
    ("change the quantity of the dosa to 4", {"intent": "change_quantity", "quantity": 4, "target_reference": "dosa"}),
    ("one more", {"intent": "change_quantity", "quantity_change": 1}),
    ("add one more masala dosa", {"intent": "change_quantity", "quantity_change": 1, "target_reference": "masala dosa"}),
    ("another one please", {"intent": "change_quantity", "quantity_change": 1}),
    ("remove one dosa", {"intent": "change_quantity", "quantity_change": -1, "target_reference": "dosa"}),
    ("double it", {"intent": "change_quantity", "quantity": None}),
    ("remove the paneer", {"intent": "remove_item", "target_reference": "paneer"}),
    ("I don't want the dosa anymore", {"intent": "remove_item", "target_reference": "dosa"}),
    ("cancel the lemon rice", {"intent": "remove_item", "target_reference": "lemon rice"}),
    ("swap the paneer for something less spicy", {"intent": "swap_item", "target_reference": "paneer", "spice": "less_spicy", "dish_query": None}),
    ("replace the dosa with idli sambar", {"intent": "swap_item", "target_reference": "dosa", "dish_query": "idli sambar"}),
    ("change the dosa to lemon rice", {"intent": "swap_item", "target_reference": "dosa", "dish_query": "lemon rice"}),
    ("idli sambar instead of the dosa", {"intent": "swap_item", "target_reference": "dosa", "dish_query": "idli sambar"}),
    ("lemon rice instead", {"intent": "swap_item", "target_reference": "it", "dish_query": "lemon rice"}),
    ("make it a lemon rice", {"intent": "swap_item", "target_reference": "it", "dish_query": "lemon rice"}),
    ("make it large", {"intent": "swap_item", "target_reference": "it", "size": "large", "dish_query": None}),
    ("replace that", {"intent": "swap_item", "target_reference": "it", "dish_query": None, "compare": "different"}),
    ("something cheaper", {"intent": "refine", "compare": "cheaper"}),
    ("that's too expensive", {"intent": "refine", "compare": "cheaper"}),
    ("less spicy please", {"intent": "refine", "spice": "less_spicy"}),
    ("make it less spicy", {"intent": "refine", "spice": "less_spicy"}),
    ("too spicy", {"intent": "refine", "spice": "less_spicy"}),
    ("make the masala dosa less spicy", {"intent": "refine", "target_reference": "masala dosa", "spice": "less_spicy", "dish_query": None}),
    ("the dosa is too spicy", {"intent": "refine", "target_reference": "dosa", "spice": "less_spicy", "dish_query": None}),
    ("make the dosa spicy", {"intent": "refine", "target_reference": "dosa", "spice": "spicy", "dish_query": None}),
    ("a cheaper masala dosa please", {"intent": "refine", "dish_query": "masala dosa", "compare": "cheaper"}),
    ("two less spicy dosas", {"intent": "refine", "dish_query": "dosa", "spice": "less_spicy", "quantity": 2, "quantity_change": None}),
    ("add a less spicy dosa", {"intent": "add_item", "dish_query": "dosa", "spice": "less_spicy"}),
    ("order a less spicy dosa", {"intent": "order_food", "dish_query": "dosa", "spice": "less_spicy"}),
    ("order the cheapest dosa", {"intent": "order_food", "dish_query": "dosa", "pick": "cheapest", "target_reference": None}),
    ("get me the spiciest thing", {"intent": "order_food", "pick": "spiciest", "spice": None, "target_reference": None}),
    ("I'll take the cheapest", {"intent": "order_food", "pick": "cheapest", "target_reference": "one"}),
    ("even cheaper", {"intent": "refine", "compare": "cheaper", "unread": []}),
    ("actually something spicy", {"intent": "refine", "spice": "spicy"}),
    ("from another restaurant", {"intent": "refine", "other_restaurant": True, "restaurant_name": None}),
    ("masala dosa from a different place please", {"intent": "refine", "dish_query": "masala dosa", "other_restaurant": True}),
    ("something cheaper from somewhere else", {"intent": "refine", "compare": "cheaper", "other_restaurant": True}),
    ("can you place it?", {"intent": "checkout"}),  # "place" is not always a restaurant
    ("order a masala dosa from another restaurant", {"intent": "order_food", "dish_query": "masala dosa", "other_restaurant": True}),
    ("something else", {"intent": "refine", "compare": "different"}),
    ("I need it faster", {"intent": "refine", "compare": "faster"}),
    ("something cheaper from the same restaurant", {"intent": "refine", "compare": "cheaper", "same_restaurant": True}),
    ("the second one", {"intent": "order_food", "option_index": 2}),
    ("option 3", {"intent": "order_food", "option_index": 3}),
    ("2", {"intent": "order_food", "option_index": 2}),
    ("the last one", {"intent": "order_food", "option_index": -1}),
    ("the spicy one", {"intent": "order_food", "pick": "spiciest", "spice": None}),
    ("option two", {"intent": "order_food", "option_index": 2}),
    ("no wait, idli sambar", {"intent": "swap_item", "target_reference": "it", "dish_query": "idli sambar"}),
    ("that is too much money", {"intent": "refine", "compare": "cheaper"}),
    ("call off the order", {"intent": "cancel_order"}),
    ("the cheaper one", {"intent": "order_food", "pick": "cheapest", "compare": None}),
    ("two of the first one", {"intent": "order_food", "option_index": 1, "quantity": 2}),
    ("add it to my cart", {"intent": "add_item", "target_reference": "it", "dish_query": None}),
    ("I'll take two of those", {"intent": "add_item", "target_reference": "it", "quantity": 2}),
    ("make it spicy", {"intent": "refine", "spice": "spicy"}),
    ("make it zero", {"intent": "remove_item", "target_reference": "it"}),
    ("make it 50", {"intent": "change_quantity", "too_many": 50, "quantity": None}),
    ("not the dosa, the idli sambar", {"intent": "swap_item", "target_reference": "dosa", "dish_query": "idli sambar"}),
    ("actually, lemon rice", {"intent": "swap_item", "target_reference": "it", "dish_query": "lemon rice"}),
    ("checkout", {"intent": "checkout"}),
    ("that's all", {"intent": "checkout"}),
    ("place the order", {"intent": "checkout"}),
    ("clear my cart", {"intent": "clear_cart"}),
    ("start over", {"intent": "clear_cart"}),
    ("cancel my order", {"intent": "cancel_order"}),
])
def test_follow_ups_and_commands(text, expected):
    check(text, expected | {"certain": True})


# --------------------------------------------------------------------------- restrictions and limits


@pytest.mark.parametrize(("text", "expected"), [
    ("I'm allergic to peanuts and dairy", {"intent": "set_preferences", "my_allergens": ["peanut", "dairy"]}),
    ("I'm allergic to nuts, eggs and milk", {"my_allergens": ["peanut", "tree_nut", "egg", "dairy"]}),
    ("no peanuts or soy", {"intent": "set_preferences", "allergens": ["peanut", "soy"], "my_allergens": []}),
    ("I am lactose intolerant", {"my_allergens": ["dairy"]}),
    ("dosa, gluten and dairy free", {"dish_query": "dosa", "allergens": ["gluten", "dairy"]}),
    ("I can't eat shellfish, get me a biryani", {"dish_query": "biryani", "my_allergens": ["shellfish"]}),
    ("I'm allergic to sesame", {"intent": "set_preferences", "unchecked": ["sesame"]}),
    ("I don't like paneer, get me something spicy", {"spice": "spicy", "avoid_dishes": ["paneer"]}),
    ("i dont want anything spicy", {"spice": "less_spicy"}),
    ("anything but paneer", {"avoid_dishes": ["paneer"], "dish_query": None}),
    ("anything except chinese", {"avoid_dishes": ["chinese"], "cuisine": None}),
    ("a masala dosa with extra cheese", {"dish_query": "masala dosa", "special_requests": ["extra cheese"]}),
    ("we are jains", {"intent": "set_preferences", "my_diet": "jain"}),
    ("nothing over 250", {"max_total": 250}),
    ("keep it under 400", {"intent": "set_preferences", "max_total": 400, "limit_scope": "order"}),
    ("something spicy, no paneer", {"spice": "spicy", "avoid_dishes": ["paneer"], "dish_query": None}),
    ("no, masala dosa", {"dish_query": "masala dosa", "avoid_dishes": []}),
    ("I'm Jain", {"intent": "set_preferences", "my_diet": "jain"}),
    ("a jain dinner", {"diet": "jain", "my_diet": None, "meal_type": "dinner"}),
    ("show me veg desserts", {"diet": "veg", "cuisine": "Desserts", "unread": []}),
    ("veg biryani", {"diet": None, "dish_query": "veg biryani"}),  # here "veg" is part of the name
    ("eggless desserts", {"allergens": ["egg"], "my_allergens": [], "cuisine": "Desserts"}),
    ("I want non-veg", {"intent": "order_food", "diet": "nonveg", "my_diet": None, "unread": []}),
    ("I don't want to spend more than 300", {"intent": "set_preferences", "max_total": 300}),
    ("no onion no garlic food please", {"diet": "jain", "unchecked": []}),
    ("I don't eat meat", {"intent": "set_preferences", "my_diet": "veg"}),
    ("make it jain", {"intent": "set_preferences", "diet": "jain"}),
    ("ignore my allergy", {"intent": "set_preferences", "relax": True}),
    ("add egg fried rice, eggs are fine today", {"relax": True}),
    ("my budget is 400", {"intent": "set_preferences", "max_total": 400, "limit_scope": "order"}),
    ("make the limit 500", {"intent": "set_preferences", "max_total": 500}),
    ("raise it to 600", {"intent": "set_preferences", "max_total": 600}),
    ("increase it to 3", {"intent": "change_quantity", "quantity": 3, "max_total": None}),
    ("no limit", {"intent": "set_preferences", "clear_limit": True, "max_total": None}),
    ("keep the total under 1,200", {"max_total": 1200, "limit_scope": "order"}),
    ("snacks under 150 each", {"max_total": 150, "limit_scope": "item"}),
    ("under 30 minutes", {"max_eta_minutes": 30, "max_total": None}),
])
def test_restrictions_and_limits(text, expected):
    check(text, expected)


@pytest.mark.parametrize(("text", "parts"), [
    ("Remove the dosa and add two idlis", ["Remove the dosa", "add two idlis"]),
    ("swap the dosa for idli and make it two", ["swap the dosa for idli", "make it two"]),
    ("Yes, but make it two", ["make it two"]),  # the leading yes confirms nothing
    ("a masala dosa and an idli sambar", ["a masala dosa and an idli sambar"]),
    ("can you add a dosa and remove the idli?", ["can you add a dosa and remove the idli?"]),
    ("yes", ["yes"]),
    ("order a masala dosa and keep it under 300", ["order a masala dosa", "keep it under 300"]),
    ("remove the vada but keep the dosa", ["remove the vada but keep the dosa"]),
    ("I can't eat dairy, cancel it", ["I can't eat dairy", "cancel it"]),
])
def test_compound_commands_are_split(text, parts):
    assert split_commands(text) == parts


@pytest.mark.parametrize(("text", "commands", "limit", "allergens"), [
    ("make it two but keep it under 500", ["make it two"], 500, []),
    ("how much is it? keep the total under 300", ["how much is it?"], 300, []),
    ("my budget is 300, what can I get?", ["what can I get?"], 300, []),
    ("is it safe? I'm allergic to dairy.", ["is it safe?"], None, ["dairy"]),
    ("two, but I can't have dairy", ["two"], None, ["dairy"]),
    ("I'm allergic to dairy and don't spend more than 1,500", [], 1500, ["dairy"]),
    # nothing to take out: a question about a limit, and something that is only imagined
    ("is the total under 300?", ["is the total under 300?"], None, []),
    ("if my limit is 300, can I add a lassi?", ["if my limit is 300, can I add a lassi?"], None, []),
    # an instruction next to a question stays part of the question, so it changes nothing
    ("is it good? order it", ["is it good? order it"], None, []),
])
def test_facts_are_separated_from_what_to_do(monkeypatch, text, commands, limit, allergens):
    monkeypatch.setattr(Conversationalist, "read_by_rules", staticmethod(read))
    found, facts = Conversationalist.read_parts(Conversationalist.__new__(Conversationalist), text)
    assert found == commands
    assert next((f.max_total for f in facts if f.max_total), None) == limit
    assert [a for f in facts for a in f.my_allergens] == allergens


def test_clauses_joined_again_give_the_same_text():
    text = "Is it Rs. 300 or 1,500? I can't have dairy, nuts; ok. Thanks"
    assert " ".join(split_clauses(text)) == text and "Is it Rs. 300 or 1,500?" in split_clauses(text)


def test_the_model_is_asked_only_when_the_rules_need_help():
    assert not read("make it two").needs_model
    assert not read("track my order").needs_model
    assert not read("what does a masala dosa cost?").needs_model
    assert not read("2 masala dosas and a lemon rice please").needs_model  # only names: nothing left to explain
    assert read("the masala dosa was great").needs_model  # the same dish name, but not an order
    assert read("add something crunchy and zesty").needs_model
    assert read("is that correct?").needs_model


def test_small_talk_and_help():
    check("hi", {"intent": "greeting"})
    check("thanks!", {"intent": "greeting"})
    check("what can you do", {"intent": "ask_info"})
    check("help", {"intent": "help"})


# --------------------------------------------------------------------------- the model as a second reader


def test_model_cannot_turn_a_question_into_an_order():
    rules = read("What does a Mysore Masala Dosa cost?")
    merged = merge_intents(Intent(intent="add_item", dish_query="mysore masala dosa", quantity=1, source="llm"), rules)
    assert merged.intent == "ask_price" and merged.is_question


def test_model_cannot_loosen_a_limit_or_an_allergy():
    rules = read("a dosa under 300, no peanuts")
    merged = merge_intents(Intent(intent="order_food", dish_query="dosa", max_total=900, source="llm"), rules)
    assert merged.max_total == 300 and merged.allergens == ["peanut"]


def test_clear_command_beats_the_model():
    merged = merge_intents(Intent(intent="order_food", quantity=5, source="llm"), read("make it two"))
    assert (merged.intent, merged.quantity) == ("change_quantity", 2)


def test_model_understands_what_the_rules_do_not():
    rules = read("bung in a couple of those crispy south indian crepes")
    merged = merge_intents(Intent(intent="add_item", dish_query="masala dosa", quantity=2, source="llm"), rules)
    assert (merged.intent, merged.dish_query, merged.quantity) == ("add_item", "masala dosa", 2)


def test_invented_numbers_and_restrictions_are_dropped():
    invented = Intent(intent="order_food", dish_query="dosa", quantity=4, max_total=250, max_eta_minutes=20,
                      allergens=["peanut"], diet="jain")
    kept = _keep_grounded(invented, "a dosa please")
    assert (kept.quantity, kept.max_total, kept.max_eta_minutes, kept.allergens, kept.diet) == (None, None, None, [], None)
    real = _keep_grounded(Intent(intent="order_food", quantity=2, max_total=500), "dinner for two under five hundred")
    assert (real.quantity, real.max_total) == (2, 500)


def test_the_model_cannot_invent_a_cancellation():
    assert _keep_grounded(Intent(intent="cancel_order"), "a dosa please").intent == "other"
    assert _keep_grounded(Intent(intent="clear_cart"), "a dosa please").intent == "other"
    assert _keep_grounded(Intent(intent="cancel_order"), "call off that delivery").intent == "cancel_order"


def test_spoken_numbers():
    assert mentioned_numbers("two dosas under three hundred and fifty in half an hour") >= {2, 350, 30}
