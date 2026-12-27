"""How Genie reads a message: yes/no answers, the rule parser, and merging with the model.

Pure functions, no database and no network, so these run in about a second.
"""

from __future__ import annotations

import ast
import json
import re
from collections import Counter

import pytest

from app.agent.answers import classify_answer
from app.agent.controller import Conversationalist
from app.agent.intent import READ_ONLY_INTENTS, Intent, _keep_grounded, merge_intents
from app.agent.parser import extract_with_rules, mentioned_numbers, names_a_dish, split_clauses, split_commands
from app.agent.state import ConversationState
from app.config import BACKEND_DIR, DATA_DIR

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
    ("I'll take two of those", {"intent": "order_food", "target_reference": "it", "quantity": 2}),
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
    ("no limit", {"intent": "set_preferences", "limit_wish": "remove", "max_total": None}),
    ("keep the total under 1,200", {"max_total": 1200, "limit_scope": "order"}),
    ("snacks under 150 each", {"max_total": 150, "limit_scope": "item"}),
    ("under 30 minutes", {"max_eta_minutes": 29, "max_total": None}),  # whole minutes, so 30 is not under 30
    ("within 30 minutes", {"max_eta_minutes": 30}), ("no later than 30 minutes", {"max_eta_minutes": 30}), ("in less than 30 minutes", {"max_eta_minutes": 29}),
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
    ("One masala dosa. Then recommend a dessert.", ["One masala dosa", "recommend a dessert"]),
    ("I'm hungry, suggest something", ["suggest something"]),
])
def test_compound_commands_are_split(text, parts):
    assert split_commands(text) == parts


@pytest.mark.parametrize("text", [
    "no limit", "no limit please", "actually, no spending limit", "no budget limit for this order", "there's no limit", "without a limit",
    "remove the limit", "forget the limit", "forget about the limit", "drop my spending limit", "lift the limit", "ignore the 300 limit",
    "remove the limit of 300", "take off the limit", "take the limit off", "I don't have a limit", "I don't need a limit any more",
    "money is no object",
])
def test_a_limit_can_be_lifted(text):
    check(text, {"intent": "set_preferences", "limit_wish": "remove", "max_total": None})


@pytest.mark.parametrize("text", [
    "I can't spend more than 500", "I won't pay more than 500", "I cannot go over 500", "I can't afford more than 500", "I only have 500 rupees", "I have only 500",
    "I've got 500 rupees", "I want to spend around 500", "500 is my limit", "500 is all I have", "limit it to 500", "no, limit it to 500", "no limit to 500",
    "cap my spending at 500", "my budget for this order is 500", "the total should not exceed 500", "make sure it stays under 500", "keep it to 500",
    "set it to 500", "forget the 300 limit, make it 500", "remove the limit and set it to 500", "it should not cost more than 500",
])
def test_ways_to_name_a_limit(text):
    check(text, {"intent": "set_preferences", "max_total": 500, "limit_scope": "order", "limit_wish": None, "dish_query": None, "unread": []})


@pytest.mark.parametrize("text", [
    "don't raise the limit to 500", "do not change my limit to 1000", "no need to raise it to 500", "I only have 30 minutes", "we only have 40 guests",
    "I have 50 guests", "table for 40 people",
])
def test_a_number_that_is_no_new_limit(text):
    assert read(text).max_total is None


@pytest.mark.parametrize(("text", "wish"), [
    ("raise my limit", "change"), ("I want to raise my limit", "change"), ("set a new limit", "change"), ("I need a higher limit", "change"), ("a different limit", "change"),
    ("you can go over my limit", "change"), ("keep the limit", "keep"), ("I want to keep the limit", "keep"), ("stay in budget", "keep"),
    ("don't raise the limit to 500", "keep"), ("let's not go over my limit", "keep"),
])
def test_a_wish_about_the_limit_without_an_amount(text, wish):
    check(text, {"intent": "set_preferences", "limit_wish": wish, "max_total": None, "dish_query": None, "unread": []})


@pytest.mark.parametrize("text", [
    "no, keep the limit", "don't remove the limit", "do not drop the limit", "please don't forget my limit", "never ignore my limit",
    "don't ever lift my limit", "no need to cancel the limit", "no need to change the limit", "no, stay within the limit", "no, stay under my budget",
    "no more than my limit", "no dishes over my budget", "nothing above my limit", "no, that is over my limit", "no onions, and stay in budget",
    "without going over the limit", "add a dosa without exceeding my limit", "remove the dosa, it is over my limit", "cancel that, it breaks my budget",
    "I have no idea what the limit is", "I don't have a big budget", "clear the cart, but keep my limit",
    "is there no limit?", "can I go without a limit?", "what if there was no limit?", "should I remove the limit?",
])
def test_talking_about_a_limit_does_not_lift_it(text):
    assert read(text).limit_wish != "remove"


@pytest.mark.parametrize(("text", "commands", "limit", "allergens"), [
    ("make it two but keep it under 500", ["make it two"], 500, []),
    ("how much is it? keep the total under 300", ["how much is it?"], 300, []),
    ("my budget is 300, what can I get?", ["what can I get?"], 300, []),
    ("is it safe? I'm allergic to dairy.", ["is it safe?"], None, ["dairy"]),
    ("two, but I can't have dairy", ["two"], None, ["dairy"]),
    ("how much for two dosas? under 300 please", ["how much for two dosas?"], 300, []),
    ("price of a masala dosa, I only have 200", ["price of a masala dosa,"], 200, []),
    ("I'm allergic to dairy and don't spend more than 1,500", [], 1500, ["dairy"]),
    # nothing to take out: a question about a limit, and something that is only imagined
    ("is the total under 300?", ["is the total under 300?"], None, []),
    ("if my limit is 300, can I add a lassi?", ["if my limit is 300, can I add a lassi?"], None, []),
    # an instruction next to a question stays part of the question, so it changes nothing
    ("is it good? order it", ["is it good? order it"], None, []),
])
def test_facts_are_separated_from_what_to_do(monkeypatch, text, commands, limit, allergens):
    monkeypatch.setattr(Conversationalist, "read_by_rules", staticmethod(read))
    genie = Conversationalist.__new__(Conversationalist)
    genie.state = ConversationState()
    found, facts = genie.read_parts(text)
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
    assert not read("one regular masala dosa from Chaat Hub 1").needs_model and not read("a large masala dosa and a combo lemon rice").needs_model  # a size is understood
    assert read("a family size masala dosa").needs_model  # no menu has that one
    assert read("the masala dosa reminds me of home").needs_model  # the same dish name, but not an order
    assert read("add something crunchy and zesty").needs_model
    assert read("is that correct?").needs_model


@pytest.mark.parametrize("text", [
    "lunch for four people under 900", "south indian breakfast please", "a paneer tikka within 25 minutes",
    "get me a mild vegan dinner", "sweets, no nuts", "street food for 3, max 600 in total", "biryani tonight",
])
def test_no_model_is_asked_when_every_word_is_explained(text):
    """The free plan of the provider allows 100 calls a day, so they are kept for sentences that need them."""
    assert not read(text).needs_model


@pytest.mark.parametrize("text", [
    "lunch for four people like last week", "biryani or pulao", "dinner was awful", "biryani delivered cold",
    "chicken biryani yesterday", "keep the masala dosa", "why dinner", "a hug and a dessert under 150", "south indian but fancy",
])
def test_one_unexplained_word_is_enough_to_ask_the_model(text):
    assert read(text).needs_model


@pytest.mark.parametrize(("text", "allergens"), [
    ("peanuts give me hives", ["peanut"]), ("prawns make my throat swell", ["shellfish"]), ("milk upsets my stomach", ["dairy"]),
    ("my son breaks out in a rash from eggs", ["egg"]), ("cashews could kill me", ["tree_nut"]), ("I react badly to soy", ["soy"]),
    ("shellfish sent me to hospital last year", ["shellfish"]), ("I had food poisoning from shellfish", ["shellfish"]),
    ("wheat is bad for me", ["gluten"]), ("dairy doesn't agree with me", ["dairy"]), ("gluten and I are not friends", ["gluten"]),
    ("I have celiac disease", ["gluten"]), ("peanuts and eggs give me hives", ["peanut", "egg"]),
])
def test_a_reaction_is_an_allergy_in_other_words(text, allergens):
    """Without this, "prawns make my throat swell" was an order for prawns."""
    check(text, {"intent": "set_preferences", "my_allergens": allergens, "allergens": allergens, "dish_query": None,
                 "option_index": None, "restaurant_name": None})


@pytest.mark.parametrize(("text", "dish", "allergens"), [
    ("peanuts give me hives so get me an egg dosa", "egg dosa", ["peanut"]),
    ("order a masala dosa, prawns make me ill", "masala dosa", []),  # two commands; this is the reading of both together
    ("I'm itching for a prawn curry", "prawn curry", []), ("I'd kill for an egg dosa", "egg dosa", []),
    ("a peanut chikki for the hospital", "peanut chikki", []),
])
def test_a_wish_next_to_a_reaction_stays_a_wish(text, dish, allergens):
    intent = read(text)
    assert intent.intent == "order_food" and intent.dish_query == dish
    assert set(allergens) <= set(intent.my_allergens) and dish.split()[0] not in intent.my_allergens


@pytest.mark.parametrize("text", [
    "is milk bad for me?", "will the nuts make me sick?", "do peanuts give me hives?", "would soy upset my stomach?",
    "peanuts don't give me hives",
])
def test_a_question_or_a_denial_is_not_an_allergy(text):
    assert read(text).allergens == []


@pytest.mark.parametrize("text", [
    "do you know that peanuts give me hives?", "did I tell you that peanuts make me swell?", "why do peanuts make me sick?",
])
def test_a_question_can_also_say_that_there_is_an_allergy(text):
    intent = read(text)
    assert intent.my_allergens == ["peanut"] and intent.dish_query is None and intent.is_question


@pytest.mark.parametrize(("text", "dish"), [
    ("I'd love something with cottage cheese", "paneer"), ("shrimp curry", "prawn curry"), ("chana please", "chole"),
    ("a daal makhani", "dal makhani"),
])
def test_other_names_of_a_dish(text, dish):
    intent = read(text)
    assert intent.dish_query == dish and intent.intent == "order_food" and not intent.needs_model


@pytest.mark.parametrize("text", ["steamed rice cakes", "clay oven chicken", "a paneer pizza", "a chickpea curry"])
def test_a_dish_that_no_menu_has_is_worth_a_model_call(text):
    """The model may know its usual name. Before, one known word ("rice") was enough to count the whole name as understood."""
    assert read(text).needs_model


@pytest.mark.parametrize(("text", "word", "dish"), [("no lentils", "lentil", "dal"), ("I'm allergic to chickpeas", "chickpea", "chole")])
def test_an_ingredient_that_menus_do_not_list_is_never_just_a_dish_name(text, word, dish):
    """Idli and dosa contain lentils too, so avoiding "dal" is not enough: the user must hear that Genie cannot check it."""
    intent = read(text)
    assert intent.unchecked == [word] and intent.avoid_dishes == [dish]


@pytest.mark.parametrize(("text", "words"), [
    ("no broccoli", ["broccoli"]), ("no potatoes please", ["potato"]), ("without olives", ["olive"]), ("no olives please", ["olive"]),
    ("I don't like broccoli", ["broccoli"]),
    ("hold the ketchup please", ["ketchup"]), ("no olive oil, please", ["olive oil"]), ("nothing with mint or beans", ["mint", "bean"]),
])
def test_an_unknown_food_can_be_avoided_too(text, words):
    """Without this, "no broccoli" was an order for broccoli."""
    check(text, {"intent": "set_preferences", "unchecked": words, "dish_query": None, "avoid_dishes": []})


@pytest.mark.parametrize("text", [
    "no problem", "no rush", "no thanks", "no worries", "no idea", "no need", "no limit", "I hate waiting", "I don't like it", "no spicy food please",
    "no cutlery please", "no allergies", "I don't want dinner", "not today", "no hurry at all", "no way", "no more", "without delay",
])
def test_no_is_not_always_about_food(text):
    assert read(text).unchecked == [] and read(text).avoid_dishes == []


def test_a_dish_without_something():
    intent = read("a paneer tikka salad, no olives")
    assert intent.intent == "order_food" and intent.dish_query == "paneer tikka salad" and intent.unchecked == ["olive"]


@pytest.mark.parametrize(("text", "keep"), [
    ("remove everything except the dosa", ["dosa"]), ("clear the cart but keep the idli", ["idli"]), ("keep only the dosa", ["dosa"]),
    ("can you delete all items apart from the egg fried rice?", ["egg fried rice"]), ("just keep the dosa and the idli", ["dosa", "idli"]),
    ("remove everything but the first one", ["first dish"]), ("remove everything except 2 dosas", ["dosa"]), ("leave only the dosa", ["dosa"]),
])
def test_everything_except_something(text, keep):
    """Without this, "remove everything except the dosa" emptied the cart and remembered "no dosa"."""
    check(text, {"intent": "remove_item", "keep": keep, "avoid_dishes": [], "allergens": [], "restaurant_name": None})


@pytest.mark.parametrize("text", [
    "remove the dosa but keep the idli", "remove the dosa and leave the idli", "keep the idli, but remove the dosa", "remove all the dosas but keep the idli",
])
def test_the_dish_to_keep_is_not_removed(text):
    [only] = split_commands(text)
    check(only, {"intent": "remove_item", "target_reference": "dosa", "other_items": [], "keep": []})


@pytest.mark.parametrize(("text", "keep"), [
    ("keep the dosa and remove the rest", ["dosa"]), ("keep the dosa and the vada, then remove everything else", ["dosa", "vada"]),
    ("remove everything else", ["it"]), ("remove the others", ["it"]),
])
def test_the_rest_is_what_was_not_named(text, keep):
    [only] = split_commands(text)
    check(only, {"intent": "remove_item", "keep": keep})


@pytest.mark.parametrize(("text", "expected"), [
    ("just keep it under 400", {"intent": "set_preferences", "max_total": 400}), ("keep only the total under 500", {"max_total": 500}),
    ("remove the dosa, keep the whole order under 400", {"intent": "remove_item", "target_reference": "dosa", "max_total": 400}),
    ("delete the last item but leave the others", {"intent": "remove_item", "target_reference": "last dish"}),
    ("just leave the dosa at the door", {}), ("cancel all my orders except the last one", {"intent": "cancel_order", "every": True}),
    ("cancel my order", {"intent": "cancel_order", "every": False}), ("cancel my last order", {"intent": "cancel_order", "every": False}),
])
def test_keep_is_not_always_about_dishes(text, expected):
    check(text, expected | {"keep": []})


@pytest.mark.parametrize(("text", "expected"), [
    ("clear my cart", {"intent": "clear_cart"}), ("remove all items", {"intent": "clear_cart"}), ("delete all of them please", {"intent": "clear_cart"}),
    ("remove everything", {"intent": "clear_cart"}), ("remove all the dosas", {"intent": "remove_item", "target_reference": "dosa"}),
    ("remove all my allergies", {"intent": "set_preferences", "relax": True}), ("empty the cart but not my allergies", {"intent": "clear_cart"}),
    ("clear the cart, but keep my limit", {"intent": "clear_cart"}),
])
def test_only_a_clear_wish_empties_the_cart(text, expected):
    check(text, expected | {"keep": []})


@pytest.mark.parametrize(("text", "expected"), [
    ("remove the second one", {"intent": "remove_item", "target_reference": "second dish", "every": False}),
    ("remove the last item", {"intent": "remove_item", "target_reference": "last dish"}),
    ("remove the cheaper one", {"intent": "remove_item", "target_reference": "cheapest dish"}),
    ("remove the most expensive item", {"intent": "remove_item", "target_reference": "most expensive dish"}),
    ("remove all the spicy dishes", {"intent": "remove_item", "target_reference": "spicy dish", "every": True}),
    ("take out the desserts", {"intent": "remove_item", "target_reference": "dessert", "every": True}),
    ("remove all the dosas", {"intent": "remove_item", "target_reference": "dosa", "every": True}),
    ("remove the dosa", {"intent": "remove_item", "target_reference": "dosa", "every": False}),
    ("remove one of the dosas", {"intent": "change_quantity", "target_reference": "dosa", "quantity_change": -1}),
    ("take the idli off", {"intent": "remove_item", "target_reference": "idli"}),
    ("make the first one two", {"intent": "change_quantity", "target_reference": "first dish", "quantity": 2}),
    ("make the dosa one", {"intent": "change_quantity", "target_reference": "dosa", "quantity": 1}),
    ("make the second one less spicy", {"intent": "refine", "target_reference": "second dish", "spice": "less_spicy"}),
    ("make the first one cheaper", {"intent": "refine", "target_reference": "first dish", "compare": "cheaper", "option_index": None}),
    ("one more of the first", {"intent": "change_quantity", "target_reference": "first dish", "quantity_change": 1}),
    ("make the last one large", {"intent": "swap_item", "target_reference": "last dish", "size": "large", "dish_query": None}),
    ("make the dosa a large one", {"intent": "swap_item", "target_reference": "dosa", "size": "large", "dish_query": None}),
    ("the second one", {"intent": "order_food", "option_index": 2, "target_reference": None}),
    ("remove it", {"intent": "remove_item", "target_reference": "it"}),
    ("get rid of it all", {"intent": "clear_cart"}), ("remove both", {"intent": "remove_item", "target_reference": "both dishes", "every": True}),
])
def test_a_description_is_not_it(text, expected):
    """"The second one" was read as "it", so the newest item was removed instead of the second one."""
    check(text, expected)


@pytest.mark.parametrize("text", ["remove everything with gluten", "drop the dishes that contain gluten", "take out anything containing gluten"])
def test_removing_everything_with_an_allergen_is_a_rule_for_this_order(text):
    """This emptied the whole cart before. Now it is "no gluten", and Genie proposes a fix for the dish that breaks it."""
    check(text, {"intent": "set_preferences", "allergens": ["gluten"], "keep": []})


@pytest.mark.parametrize(("text", "dish", "quantity"), [("one chicken 65", "chicken 65", 1), ("2 paneer 65 please", "paneer 65", 2)])
def test_65_belongs_to_the_name(text, dish, quantity):
    """No menu has it. Before, the 65 was dropped and any chicken was added."""
    intent = read(text)
    assert intent.dish_query == dish and intent.quantity == quantity and intent.needs_model
    assert read("chicken under 65").max_total == 65 and read("chicken under 65").dish_query == "chicken"


@pytest.mark.parametrize(("text", "pick"), [
    ("which one is less spicy?", "mildest"), ("and which is cheaper?", "cheapest"), ("which of them is more spicy?", "spiciest"),
    ("which one arrives first?", "fastest"),
])
def test_which_one_compares_the_dishes_on_the_list(text, pick):
    check(text, {"intent": "browse", "pick": pick, "target_reference": "one", "compare": None, "spice": None})


@pytest.mark.parametrize("text", [
    "do you have dosas under 280?", "any biryani under 200?", "what desserts do you have under 150", "got any chinese?",
    "do you have any vegan desserts?", "do you have anything with paneer?",
])
def test_a_plain_question_about_the_menu_needs_no_model(text):
    """Common sentences must not use up the free calls. A model once read the first one as a question about the price."""
    assert read(text).intent == "browse" and not read(text).needs_model


@pytest.mark.parametrize("text", ["do you have dosas that are crispy?", "do you have something for a sore throat?", "do you serve momos"])
def test_an_unusual_question_about_the_menu_is_worth_a_model_call(text):
    assert read(text).intent == "browse" and read(text).needs_model


@pytest.mark.parametrize(("text", "intent", "wants"), [
    ("show me a dessert to go with it", "browse", {"meal_type": "dessert"}), ("something to go with my dosa", "recommend", {}),
    ("add something to go with that", "recommend", {}), ("add a dessert that goes with it", "add_item", {"meal_type": "dessert"}),
])
def test_to_go_with_it_is_not_a_choice(text, intent, wants):
    """Without this, "show me something to go with it" added one more of the same dish."""
    got = read(text)
    assert got.intent == intent and got.goes_with_cart and got.dish_query is None and got.target_reference is None
    assert {name: getattr(got, name) for name in wants} == wants
    assert read("I'll go with that").target_reference == "it" and not read("I'll go with that").goes_with_cart


@pytest.mark.parametrize("text", ["last night was great", "same as last time", "first of all, hello", "on second thought", "like last week"])
def test_last_and_first_are_not_always_a_place_in_the_list(text):
    assert read(text).option_index is None
    assert read("the last one").option_index == -1 and read("I'll take the first").option_index == 1


def test_never_means_avoid():
    check("never paneer again", {"intent": "set_preferences", "avoid_dishes": ["paneer"], "dish_query": None})
    check("never show me mushroom", {"intent": "set_preferences", "unchecked": ["mushroom"], "dish_query": None})  # no data on it
    check("never mind", {"avoid_dishes": [], "dish_query": None})


def test_small_talk_and_help():
    check("hi", {"intent": "greeting"})
    check("thanks!", {"intent": "ask_info", "topic": "thanks"})
    check("what can you do", {"intent": "ask_info", "topic": "abilities"})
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
    assert (merged.intent, merged.dish_query, merged.quantity) == ("order_food", "masala dosa", 2)


def by_model(text: str, **fields) -> Intent:
    """What is left of the model's form after the checks, merged with the rules."""
    return merge_intents(_keep_grounded(Intent(**fields, source="llm"), text), read(text))


def test_a_cuisine_or_a_meal_is_not_a_dish():
    """Seen with the real model: a search for a dish named "chinese food" found nothing, so Genie said nobody serves it."""
    got = by_model("chinese food like my old college canteen", intent="order_food", dish_query="chinese food", cuisine="Chinese")
    assert got.dish_query is None and got.cuisine == "Chinese"
    assert by_model("some dessert to cheer me up", intent="recommend", dish_query="dessert", cuisine="Desserts").dish_query is None
    assert by_model("my usual paneer thing", intent="order_food", dish_query="paneer").dish_query == "paneer"


def test_every_dish_of_the_catalogue_counts_as_a_dish():
    assert [name for name in DISHES if not names_a_dish(name)] == []


def test_a_guessed_cuisine_does_not_hide_a_dish():
    got = by_model("chicken biryani like grandma's", intent="order_food", dish_query="chicken biryani", cuisine="North Indian")
    assert got.dish_query == "chicken biryani" and got.cuisine is None
    assert by_model("a taste of Punjab", intent="recommend", cuisine="North Indian").cuisine == "North Indian"  # nothing else to go by


def test_half_of_a_name_is_not_the_name():
    """Seen with the real model: for "one chicken 65" it answered "Chettinad Chicken", and Genie added that dish."""
    got = by_model("one chicken 65", intent="order_food", dish_query="Chettinad Chicken", quantity=1)
    assert (got.intent, got.dish_query) == ("order_food", "chicken 65")  # Genie then says that no restaurant serves it
    got = by_model("one vada for me and one gobi 65 for my friend", intent="order_food", dish_query="vada", other_items=[{"dish": "Gobi Manchurian"}])
    assert [item.dish for item in got.other_items] == ["gobi 65"]
    assert by_model("masla dosa like my mum makes it", intent="order_food", dish_query="Masala Dosa").dish_query.lower() == "masala dosa"


def test_a_wish_for_food_is_not_only_a_preference():
    """Seen with the real model: "jain food, ..." was noted as a diet, and no food was offered."""
    got = by_model("vegan food for my long train ride", intent="set_preferences", diet="vegan")
    assert got.intent == "order_food" and "dairy" in got.allergens
    assert by_model("my doctor says no more dairy", intent="set_preferences", my_allergens=["dairy"]).intent == "set_preferences"


def test_an_allergy_in_unusual_words_is_kept():
    text = "cashews and my body are sworn enemies"
    assert by_model(text, intent="set_preferences", my_allergens=["tree_nut"]).my_allergens == ["tree_nut"]
    # But the model may not turn an order into an allergy, or name a food that the message does not mention.
    assert by_model("prawn curry like grandma's", intent="order_food", dish_query="prawn curry", my_allergens=["shellfish"]).allergens == []
    assert by_model(text, intent="set_preferences", my_allergens=["egg"]).allergens == []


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


# --------------------------------------------------------------------------- found by evals/made_up_orders.py and cart_commands.json


@pytest.mark.parametrize(("text", "expected"), [
    ("a dosa under one fifty", {"max_total": 150}), ("a dosa under 1.5k", {"max_total": 1500}), ("a dosa < 300", {"max_total": 300}),
    ("a dosa under 300/-", {"max_total": 300, "dish_query": "dosa"}), ("a dosa, not exceeding 300", {"max_total": 300}),
    ("a dosa in an hour and a half", {"max_eta_minutes": 90}), ("a dosa in 1/2 hour", {"max_eta_minutes": 30}), ("a dosa in forty-five minutes", {"max_eta_minutes": 45}),
    ("a dosa in 20-30 minutes", {"max_eta_minutes": 30}),
    ("a dosa that doesn't contain peanuts", {"allergens": ["peanut"], "is_question": False}), ("a dosa which isn't made with dairy", {"allergens": ["dairy"]}),
    ("a dosa, no wheat, veg please", {"allergens": ["gluten"], "diet": "veg"}), ("a dosa without wheat (veg) please", {"allergens": ["gluten"], "diet": "veg"}),
    ("a dosa, I eat eggs but no meat", {"diet": "eggetarian"}),
    ("a curry that isn't spicy", {"spice": "less_spicy"}), ("a curry, I can't handle spice", {"spice": "less_spicy"}),
    ("2x dosa", {"quantity": 2}), ("dosa x3", {"quantity": 3}), ("dosa - 2", {"quantity": 2}), ("dosa quantity 3", {"quantity": 3}),
    ("find me something, budget 300", {"intent": "browse", "max_total": 300}), ("set my food budget to 300", {"intent": "set_preferences", "max_total": 300}),
    ("two plates of shawarma for my son who is allergic to peanuts", {"dish_query": "shawarma", "quantity": 2, "allergens": ["peanut"]}),
    ("could I have 5 shawarma that can reach me in 30 minutes for someone allergic to peanuts", {"intent": "order_food", "dish_query": "shawarma", "topic": None}),
    ("I want to speak to a real person", {"intent": "ask_info", "topic": "contact"}), ("give me a second", {"intent": "ask_info", "topic": "thinking", "option_index": None}),
    ("give me the second", {"option_index": 2}),
])
def test_parts_of_an_order_in_other_words(text, expected):
    check(text, expected)


@pytest.mark.parametrize(("text", "expected"), [
    ("delete the dosas from the cart", {"intent": "remove_item", "target_reference": "dosa", "every": True}), ("wipe the cart", {"intent": "clear_cart"}),
    ("take everything out", {"intent": "clear_cart"}), ("dosa out", {"intent": "remove_item", "target_reference": "dosa"}), ("the dosa can go", {"intent": "remove_item"}),
    ("one dosa less", {"intent": "change_quantity", "quantity_change": -1}), ("reduce the dosa by one", {"intent": "change_quantity", "quantity_change": -1}),
    ("take one dosa out", {"intent": "change_quantity", "quantity_change": -1}), ("increase the dosa by two", {"intent": "change_quantity", "quantity_change": 2}),
    ("change dosa quantity to 3", {"intent": "change_quantity", "target_reference": "dosa", "quantity": 3}),
    ("three dosas instead of two", {"intent": "change_quantity", "target_reference": "dosa", "quantity": 3}), ("a vada instead of the dosa", {"intent": "swap_item", "dish_query": "vada"}),
    ("I like the dosa", {"definite": True, "exactly": False}), ("only one dosa", {"quantity": 1, "exactly": True, "only": False}), ("one dosa is enough", {"quantity": 1, "exactly": True}),
    ("only the dosa", {"only": True}), ("the large one", {"size": "large", "dish_query": None}), ("make it large", {"intent": "swap_item", "size": "large"}),
    ("less dosa", {"intent": "change_quantity", "quantity": None}), ("sorry, two", {"quantity": 2, "option_index": 2}),
])
def test_changes_to_a_cart_in_other_words(text, expected):
    """Before: "delete the dosas from the cart" emptied the cart, and "I like the dosa" and "dosa out" added one."""
    check(text, expected)


@pytest.mark.parametrize(("text", "parts"), [
    ("change the dosa to one and the vada to two", ["change the dosa to one", "change the vada to two"]), ("one less dosa and one more vada", ["one less dosa", "one more vada"]),
    ("clear my cart, I want an idli", ["clear my cart", "I want an idli"]), ("hi, order a dosa", ["order a dosa"]),
])
def test_two_changes_in_one_message(text, parts):
    assert split_commands(text) == parts


@pytest.mark.parametrize(("text", "dish", "others"), [
    ("1) masala dosa 2) medu vada", "masala dosa", ["medu vada"]), ("2 masala dosas\n1 medu vada\nno peanuts", "masala dosa", ["medu vada"]), ("dosa\nidli", "dosa", ["idli"]),
])
def test_a_list_with_numbers_or_lines(text, dish, others):
    intent = read(split_commands(text)[0])
    assert intent.dish_query == dish and [item.dish for item in intent.other_items] == others and all((item.quantity or 1) == 1 for item in intent.other_items)


@pytest.mark.parametrize("path", sorted((BACKEND_DIR / "app").rglob("*.py")), ids=lambda path: path.stem)
def test_no_file_defines_a_name_twice(path):
    """Two word patterns with the same name: the second one silently replaced the first, and "three dosas instead of two" stopped working."""
    names = Counter()
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        targets = node.targets if isinstance(node, ast.Assign) else [node] if isinstance(node, ast.FunctionDef | ast.ClassDef | ast.AsyncFunctionDef) else []
        names.update(getattr(target, "id", None) or getattr(target, "name", None) for target in targets)
    assert not [name for name, count in names.items() if name and count > 1]


@pytest.mark.parametrize(("text", "beside", "unread"), [
    ("a masala dosa and a margherita pizza", ["margherita pizza"], []),
    ("a masala dosa, fries and coffee", ["fries", "coffee"], []),
    ("add a medu vada and a veggie burger", ["veggie burger"], []),
    ("masala dosa, then coffee", ["coffee"], []),
    ("a gulab jamun for my granny and a pizza", ["pizza"], ["granny"]),
    ("masala dosa please, cheers", [], []),
    ("I follow a Jain diet, one idli sambar please", [], []),
    ("one idli sambar, ETA under 45 minutes", [], []),
    ("one masala dosa and absolutely no peanuts please", [], []),
    ("I'm on a diet, one masala dosa", [], ["diet"]),
    ("a masala dosa for the birthday", [], ["birthday"]),
    ("masala dosa, tmrw evening", [], ["tmrw"]),
])
def test_an_unknown_word_is_a_second_dish_only_if_the_sentence_asks_for_it(text, beside, unread):
    """Found by the generated sentences: "No open restaurant near you has eta that fits what you asked for"."""
    read = extract_with_rules(text, DISHES, RESTAURANTS)
    assert [item.dish for item in read.other_items] == beside
    assert read.unread == unread


@pytest.mark.parametrize(("text", "guessed", "quantity"), [
    ("One regular masala dosa from Tiffin Hub 10 please", {"quantity": 10}, 1),
    ("regular masala dosa from Tiffin Hub 10", {"quantity": 10, "max_total": 10, "max_eta_minutes": 10, "option_index": 10}, None),
    ("10 regular masala dosas from Tiffin Hub 10", {"quantity": 10}, 10),
    ("a couple of regular masala dosas from Tiffin Hub 10", {"quantity": 2}, 2),
])
def test_a_number_in_a_name_is_no_quantity(text, guessed, quantity):
    """The real model did it (K05 of the judge): ten portions, because the restaurant is called Tiffin Hub 10."""
    model = Intent(intent="order_food", dish_query="masala dosa", restaurant_name="Tiffin Hub 10", source="llm", **guessed)
    merged = merge_intents(_keep_grounded(model, text), read(text))
    assert merged.quantity == quantity
    assert (merged.max_total, merged.max_eta_minutes, merged.option_index) == (None, None, None)


def test_around_an_amount_is_no_part_of_the_name():
    assert (read("find me ice cream around 300 max thanks").dish_query, read("find me ice cream around 300 max thanks").max_total) == ("ice cream", 300)


def test_a_veg_burger_with_a_hyphen_is_a_dish():
    assert (read("a veg-burger please").dish_query, read("a veg-burger please").diet) == ("burger", "veg")
    assert read("I'm non-veg").diet == read("I'm non veg").diet


@pytest.mark.parametrize("text", ["please a burger under ₹ 300 - no peanuts, make it spicy!", "a burger - under 300 - no peanuts", "a burger under ₹300 - no peanuts"])
def test_a_dash_ends_the_name_of_a_dish_that_no_menu_has(text):
    read = extract_with_rules(text, DISHES, RESTAURANTS)
    assert (read.dish_query, read.max_total, read.allergens, read.unread) == ("burger", 300, ["peanut"], [])


@pytest.mark.parametrize(("text", "limit"), [
    ("masala dosa around 300", 300), ("a masala dosa for about ₹300", 300), ("find me ice cream around ₹200", 200), ("two dosas for around 600", 600),
    ("my budget is around 500", 500), ("approx ₹400 for everything", 400), ("do you have dosas around 280?", 280), ("around 300 each, two dosas", 300),
    ("is the masala dosa around 300?", None), ("why is it around 300?", None), ("a salad with about 300 calories", None), ("food for about 200 people", None),
    ("a dosa in around 30 minutes", None), ("a dosa in about 100 minutes", None), ("tell me about Chaat Hub 1", None), ("tell me about 1", None),
])
def test_an_approximate_amount_is_a_limit_but_a_question_about_a_price_is_none(text, limit):
    assert read(text).max_total == limit
