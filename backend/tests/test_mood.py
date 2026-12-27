"""Is a command really a request? "Don't cancel my order" once cancelled the order, so these sentences are checked one by one."""

from __future__ import annotations

import pytest

from app.agent.answers import classify_answer
from app.agent.intent import A_DESSERT, Intent, ItemWish, merge_intents
from app.agent.parser import split_commands
from tests.test_understanding import check, read

CHANGES = {"order_food", "add_item", "change_quantity", "remove_item", "swap_item", "refine", "clear_cart", "checkout", "cancel_order"}


@pytest.mark.parametrize(("text", "why"), [
    ("don't cancel my order", "no"), ("please do not cancel the order", "no"), ("never cancel my order", "no"), ("dont cancel my order", "no"),
    ("I don't want to cancel my order", "no"), ("no need to cancel the order", "no"), ("I didn't ask you to cancel my order", "no"),
    ("I never said cancel my order", "no"), ("I decided not to cancel the order", "no"), ("don't cancel it", "no"), ("I don't want you to cancel it", "no"),
    ("cancel my order if it takes more than 40 minutes", "if"), ("if it takes too long, cancel my order", "if"), ("cancel my order unless it comes soon", "if"),
    ("cancel my order when my friend says so", "if"),
    ("I might cancel my order", "maybe"), ("I was going to cancel my order", "maybe"), ("maybe I should cancel the order", "maybe"),
    ("I'm thinking of cancelling my order", "maybe"), ("I will cancel the order later", "maybe"), ("cancel my order tomorrow", "maybe"),
    ("my friend cancelled his order", "maybe"), ("I almost cancelled the order", "maybe"), ("under no circumstances should you cancel my order", "maybe"),
    ("I don't know how to cancel my order", "maybe"), ("make sure nobody cancels my order", "maybe"),
])
def test_an_order_is_cancelled_only_on_a_clear_request(text, why):
    check(text, {"intent": "leave_as_is", "held": why, "topic": "order", "certain": True})


@pytest.mark.parametrize("text", [
    "cancel my order", "please cancel my order", "can you cancel my order?", "I want to cancel my order", "I'd like to cancel the order", "I need to cancel my order",
    "I have to cancel my order", "I wanted to cancel my order", "ok, cancel my order", "actually cancel my order", "sorry, cancel my order", "just cancel my order",
    "go ahead and cancel my order", "it is taking too long cancel my order", "I changed my mind so cancel my order", "you can cancel my order", "I want you to cancel my order",
    "cancel my order if possible", "cancel my order if it's not too late", "if you still can, cancel my order", "cancel my order if they haven't started cooking",
    "don't worry, cancel my order", "call off the order", "no, cancel my order", "kindly cancel the order",
])
def test_a_clear_request_still_cancels(text):
    parts = split_commands(text)
    assert read(parts[-1]).intent == "cancel_order", read(parts[-1]).summary()


@pytest.mark.parametrize(("text", "why"), [
    ("don't clear my cart", "no"), ("do not empty the cart", "no"), ("I don't want to clear the cart", "no"), ("no need to clear my cart", "no"),
    ("don't start over", "no"), ("please don't remove everything", "no"), ("don't clear the cart and start over", "no"),
    ("I want to clear the cart later", "maybe"), ("I might start over", "maybe"), ("clear my cart if my friend says no", "if"),
    ("don't remove the dosa", "no"), ("do not remove the masala dosa", "no"), ("please don't delete the idli", "no"), ("I don't want to remove the dosa", "no"),
    ("no need to remove the dosa", "no"), ("I never said remove the dosa", "no"), ("don't take the idli out", "no"), ("the dosa is good, don't remove it", "no"),
    ("don't remove the dosa and idli", "no"), ("don't change my order the dosa is fine", "no"), ("don't remove the dosa, idli or lassi", "no"), ("the dosa is not removed", "no"),
    ("remove the lassi if the total is above 300", "if"), ("if my friend comes, remove the dosa", "if"), ("I might remove the dosa", "maybe"), ("remove the dosa later", "maybe"),
    ("don't swap the dosa", "no"), ("don't replace the dosa with idli", "no"), ("don't change anything", "no"), ("do not change the quantity to 3", "no"),
    ("don't make it two", "no"), ("do not double it", "no"), ("no change needed", "no"), ("stop adding dosas", "no"),
    ("don't order anything", "no"), ("don't order it yet", "no"), ("don't add anything", "no"), ("don't checkout yet", "no"), ("don't place the order yet", "no"),
    ("do not go ahead", "no"), ("never order that again", "no"), ("no need to add another dosa", "no"), ("I didn't order a dosa", "no"),
    ("you added a dosa, I didn't ask for it", "no"), ("I haven't ordered yet", "no"), ("I don't get it", "no"),
])
def test_what_is_not_wanted_changes_nothing(text, why):
    parts = split_commands(text)
    assert len(parts) == 1, parts
    check(parts[0], {"intent": "leave_as_is", "held": why, "topic": None, "dish_query": None, "target_reference": None, "certain": True})


@pytest.mark.parametrize(("text", "expected"), [
    ("don't add the dosa", {"avoid_dishes": ["dosa"]}), ("don't add a masala dosa", {"avoid_dishes": ["masala dosa"]}),
    ("do not order a masala dosa", {"avoid_dishes": ["masala dosa"]}), ("I don't want a masala dosa", {"avoid_dishes": ["masala dosa"]}),
    ("I don't need a masala dosa", {"avoid_dishes": ["masala dosa"]}), ("don't buy the lemon rice", {"avoid_dishes": ["lemon rice"]}),
    ("don't add onions", {"unchecked": ["onion"]}), ("don't get me anything with dairy", {"allergens": ["dairy"]}),
])
def test_a_food_that_is_not_wanted_is_a_rule(text, expected):
    check(text, {"intent": "set_preferences", "dish_query": None} | expected)


@pytest.mark.parametrize(("text", "expected"), [
    ("don't remove the dosa, remove the idli", {"intent": "remove_item", "target_reference": "idli"}),
    ("don't remove anything, just add a masala dosa", {"intent": "add_item", "dish_query": "masala dosa"}),
    ("don't remove the dosa but add two idlis", {"intent": "add_item", "dish_query": "idli", "quantity": 2}),
    ("don't remove the dosa add an idli", {"intent": "add_item", "dish_query": "idli"}),  # spoken words have no comma
    ("without removing the dosa, add an idli", {"intent": "add_item", "dish_query": "idli"}),
    ("instead of cancelling, make it two", {"intent": "change_quantity", "quantity": 2}),
    ("don't forget to add a masala dosa", {"dish_query": "masala dosa"}), ("don't forget the masala dosa", {"intent": "order_food", "dish_query": "masala dosa"}),
    ("why don't you add a masala dosa?", {"dish_query": "masala dosa", "is_question": False}),
    ("you forgot to add the masala dosa", {"dish_query": "masala dosa"}), ("you didn't remove the dosa", {"intent": "remove_item", "target_reference": "dosa"}),
    ("I don't want it", {"intent": "remove_item", "target_reference": "it"}), ("I don't want this any more", {"intent": "remove_item", "target_reference": "it"}),
    ("I don't want the dosa", {"intent": "remove_item", "target_reference": "dosa"}),
    ("remove the dosa if you can", {"intent": "remove_item", "target_reference": "dosa"}), ("if possible, remove the dosa", {"intent": "remove_item"}),
    ("if there is a cheaper dosa, swap it", {"intent": "swap_item"}), ("add a dosa if it is under 200", {"dish_query": "dosa", "max_total": 200}),
    ("clear my cart", {"intent": "clear_cart"}), ("let's start over", {"intent": "clear_cart"}), ("I'd like to empty my cart", {"intent": "clear_cart"}),
])
def test_the_wanted_part_is_still_done(text, expected):
    wanted = [i for i in map(read, split_commands(text)) if i.intent != "leave_as_is"]
    assert len(wanted) == 1, [i.summary() for i in wanted]
    for name, value in expected.items():
        assert getattr(wanted[0], name) == value, (name, wanted[0].summary())


@pytest.mark.parametrize("text", [
    "if it contains nuts, remove it", "remove it if it has nuts", "remove the dosa if it has any nuts", "in case it has nuts, remove it", "swap it if it contains nuts",
])
def test_remove_it_if_it_has_nuts_means_no_nuts(text):
    """Genie knows what is in a dish, so this condition becomes a rule. The rule is then compared with the cart."""
    assert split_commands(text) == [text]
    check(text, {"intent": "set_preferences", "allergens": ["peanut", "tree_nut"], "my_allergens": [], "target_reference": None})


@pytest.mark.parametrize("text", [
    "add the lemon rice unless it has nuts", "add the lemon rice if it has no nuts", "add the lemon rice if it doesn't have nuts", "if it doesn't contain nuts, add the lemon rice",
    "unless it has nuts, add the lemon rice", "add the lemon rice as long as it has no nuts",
])
def test_add_it_unless_it_has_nuts_keeps_the_rule(text):
    assert split_commands(text) == [text]
    check(text, {"intent": "add_item", "dish_query": "lemon rice", "allergens": ["peanut", "tree_nut"]})


@pytest.mark.parametrize("text", [
    "if I cancel my order do I get a refund", "how do I cancel my order", "why did you cancel my order?", "is it possible to cancel my order?", "what happens if I cancel my order",
    "will I be charged if I cancel the order?", "should I cancel my order",
])
def test_a_question_about_cancelling_cancels_nothing(text):
    check(text, {"intent": "ask_info", "topic": "refund" if "refund" in text or "charged" in text else "order", "is_question": True})


@pytest.mark.parametrize("text", ["I ordered a masala dosa yesterday", "I already ate a masala dosa", "we had a masala dosa last week", "you added a masala dosa"])
def test_the_past_is_no_order(text):
    assert read(text).dish_query is None


def test_only_the_users_own_words_cancel_an_order():
    """A model that reads a cancellation into other words gets a question instead: it cannot be undone."""
    rules = read("I changed my mind about the food")
    merged = merge_intents(Intent(intent="cancel_order"), rules)
    assert (merged.intent, merged.held, merged.topic) == ("leave_as_is", "maybe", "order")
    assert merge_intents(Intent(intent="cancel_order"), read("cancel my order")).intent == "cancel_order"


@pytest.mark.parametrize("text", [
    "don't place it yet", "don't go ahead", "do not proceed", "don't confirm", "I don't want it", "I don't want to order it", "please don't order it", "I don't want this any more",
    "don't checkout", "I changed my mind", "no need to order it",
])
def test_more_ways_to_say_no(text):
    assert classify_answer(text, "purchase_confirmation") == "no"


@pytest.mark.parametrize("text", [
    "by all means", "By all means, proceed", "very well", "very well, carry on", "you may proceed", "do go ahead", "indeed, do proceed", "make it so", "affirmative", "aye", "naturally",
    "kindly proceed", "kindly place the order", "I consent", "with pleasure", "certainly, go ahead", "absolutely, do it",
])
def test_a_formal_yes(text):
    assert classify_answer(text, "purchase_confirmation") == "yes"


@pytest.mark.parametrize("text", [
    "I'd rather not", "I would rather not", "absolutely not", "certainly not", "definitely not", "by no means", "under no circumstances", "not on your life", "no way", "not a chance",
    "over my dead body", "I think not", "I'd sooner starve", "perish the thought", "not at all", "out of the question", "negative", "I must decline", "I respectfully decline", "heavens no",
    "not in a million years", "I'll pass", "let's not", "kindly don't", "nay", "not today, thank you",
])
def test_a_formal_no(text):
    assert classify_answer(text, "purchase_confirmation") == "no"


@pytest.mark.parametrize("text", [
    "very well, but make it two", "indeed?", "by all means make it two", "absolutely not, place it", "carry on without the peanuts", "very well done", "aye, if it's cheap", "no way, order it",
    "pass me the menu", "certainly not that one", "negative, place it", "far be it from me to say yes", "I am of two minds", "I shall sleep on it", "I'm having second thoughts", "when pigs fly",
])
def test_formal_words_that_are_no_clear_answer(text):
    assert classify_answer(text, "purchase_confirmation") == "other"


@pytest.mark.parametrize("text", ["don't add it", "I don't want it", "do not take it", "don't change anything"])
def test_no_to_an_offered_dish(text):
    assert classify_answer(text, "choose_option") == "no"


@pytest.mark.parametrize("text", ["don't cancel it", "don't stop", "do not cancel my order", "don't cancel the order", "never cancel it", "don't skip it", "don't change anything"])
@pytest.mark.parametrize("kind", ["purchase_confirmation", None])
def test_the_opposite_of_no_is_not_no(text, kind):
    assert classify_answer(text, kind) == "other"


@pytest.mark.parametrize("text", ["don't change anything", "don't touch my cart", "don't clear my cart", "don't replace it", "no changes", "don't remove it"])
@pytest.mark.parametrize("kind", ["replace_cart", "resolve_conflict"])
def test_a_cart_that_shall_not_change(text, kind):
    assert classify_answer(text, kind) == "no"


# --------------------------------------------------------------------------- the same mistake with allergies, spice and dishes


@pytest.mark.parametrize("text", [
    "don't forget I'm allergic to nuts", "don't forget my nut allergy", "never forget that I'm allergic to nuts", "please don't ignore my nut allergy",
    "do not forget that I am allergic to nuts",
])
def test_a_reminder_of_an_allergy_is_an_allergy(text):
    check(text, {"intent": "set_preferences", "relax": False, "my_allergens": ["peanut", "tree_nut"], "certain": True})


def test_a_reminder_of_every_rule_changes_none():
    check("don't forget my allergies", {"intent": "ask_info", "topic": "preferences", "relax": False})
    check("forget my nut allergy", {"intent": "set_preferences", "relax": True})


@pytest.mark.parametrize("text", ["remember not to add nuts", "make sure not to include nuts", "please don't use nuts", "nothing if it has nuts"])
def test_not_to_add_a_food_is_a_rule(text):
    check(text, {"intent": "set_preferences", "allergens": ["peanut", "tree_nut"], "my_allergens": []})


@pytest.mark.parametrize(("text", "expected"), [
    ("remove it if it's not veg", {"intent": "set_preferences", "diet": "veg"}), ("if it is not vegetarian remove it", {"intent": "set_preferences", "diet": "veg"}),
    ("remove the dosa unless it's jain", {"intent": "set_preferences", "diet": "jain"}),
    ("remove the dosa if it's not nut free", {"intent": "set_preferences", "allergens": ["peanut", "tree_nut"]}),
    ("add the lemon rice if it is veg", {"intent": "add_item", "dish_query": "lemon rice", "diet": "veg"}),
    ("I'll take it unless it has egg", {"intent": "order_food", "target_reference": "it", "allergens": ["egg"]}),
    ("add it if it has cheese", {"intent": "leave_as_is", "held": "if"}),
])
def test_other_conditions_about_a_dish(text, expected):
    assert split_commands(text) == [text]
    check(text, expected)


@pytest.mark.parametrize("text", [
    "don't make it spicy", "do not make it hot", "nothing spicy", "I don't want anything spicy", "don't recommend anything spicy", "unless it's spicy, I'll take it", "not a spicy one",
])
def test_not_spicy_is_not_spicy(text):
    assert read(text).spice == "less_spicy"


def test_a_mood_that_is_not_wanted():
    assert read("nothing too heavy").qualities == ["light"]
    assert read("I don't want anything heavy").qualities == ["light"]
    assert read("nothing fancy").qualities == []
    assert read("something heavy").qualities == ["heavy"]


@pytest.mark.parametrize(("text", "expected"), [
    ("no more dosas", {"intent": "leave_as_is", "held": "no"}), ("no more than two dosas", {"dish_query": "dosa", "quantity": 2}),
    ("undo that", {"intent": "leave_as_is", "held": "undo"}), ("undo the last change", {"intent": "leave_as_is", "held": "undo"}), ("put it back", {"intent": "leave_as_is", "held": "undo"}),
    ("I didn't mean the masala dosa", {"intent": "leave_as_is", "held": "no"}), ("never order from the same place twice", {"intent": "leave_as_is", "held": "no"}),
    ("don't suggest desserts", {"intent": "set_preferences", "avoid_dishes": ["dessert"]}),
    ("clear everything", {"intent": "clear_cart"}), ("cancel everything", {"intent": "clear_cart"}), ("empty it", {"intent": "clear_cart"}),
    ("cancel one dosa", {"intent": "change_quantity", "quantity_change": -1, "target_reference": "dosa"}),
    ("I want my order cancelled", {"intent": "cancel_order"}), ("please get my order cancelled", {"intent": "cancel_order"}),
    ("my order should be cancelled", {"intent": "leave_as_is", "held": "maybe", "topic": "order"}),
    ("until when can I cancel my order", {"intent": "ask_info", "topic": "order"}), ("without the dosa how much is it", {"intent": "ask_price", "topic": "total", "is_question": True, "avoid_dishes": ["dosa"]}),
    ("show me another", {"intent": "refine", "compare": "different"}), ("I don't like this restaurant, find another", {"intent": "refine", "other_restaurant": True}),
    ("another dosa please", {"intent": "change_quantity", "quantity_change": 1}),
    ("I don't have cash", {"unchecked": []}), ("I can't have kiwi", {"unchecked": ["kiwi"]}),
    ("I didn't like the dosa", {"intent": "set_preferences", "avoid_dishes": ["dosa"]}), ("you gave me the wrong dosa", {"dish_query": None}), ("the dosa was not good", {"dish_query": None}),
])
def test_sentences_that_were_read_as_their_opposite(text, expected):
    check(text, expected)


@pytest.mark.parametrize("text", [
    "don't cancel my order I'm allergic to nuts", "I'm allergic to nuts don't cancel my order", "I'm allergic to nuts don't remove the dosa add an idli",
    "if it takes too long cancel my order I'm allergic to nuts", "I had an allergy to nuts", "I had a nut allergy as a kid",
])
def test_an_allergy_is_never_lost_beside_other_words(text):
    assert read(text).my_allergens == ["peanut", "tree_nut"] and read(text).allergens == ["peanut", "tree_nut"]
    assert read(text.replace("allergic to nuts", "vegan")).intent != "cancel_order"


def test_only_the_users_own_clear_words_cancel_an_order():
    """A model that reads a cancellation into other words changes nothing, but an allergy that it finds still counts."""
    seen = Intent(intent="cancel_order", my_allergens=["egg"], my_diet="veg", source="llm")
    merged = merge_intents(seen, read("my cousin says this place is a bit strange"))
    assert (merged.intent, merged.held, merged.topic) == ("leave_as_is", "maybe", "order")
    assert merged.my_allergens == merged.allergens == ["egg"] and merged.my_diet == merged.diet == "veg"


DESSERT = ItemWish(dish=A_DESSERT, quantity=1)


@pytest.mark.parametrize(("text", "expected"), [
    # Two wishes. The second one used to become a filter on the first, so "nobody serves masala dosa".
    ("a masala dosa and something sweet", {"dish_query": "masala dosa", "other_items": [DESSERT], "cuisine": None, "meal_type": None}),
    ("a masala dosa with a dessert", {"dish_query": "masala dosa", "other_items": [DESSERT], "cuisine": None}),
    ("something sweet and a masala dosa", {"dish_query": "masala dosa", "other_items": [DESSERT], "cuisine": None}),
    ("a masala dosa and two desserts", {"dish_query": "masala dosa", "other_items": [ItemWish(dish=A_DESSERT, quantity=2)]}),
    # Only a description of the dish that is named.
    ("a sweet masala dosa", {"dish_query": "masala dosa", "other_items": [], "cuisine": None, "meal_type": None}),
    ("a healthy masala dosa", {"dish_query": "masala dosa", "qualities": ["healthy"], "cuisine": None}),
    ("gulab jamun for dessert", {"dish_query": "gulab jamun", "other_items": [], "cuisine": None}),
    ("a chinese dosa", {"dish_query": "dosa", "cuisine": "Chinese"}),
    # A name that no menu knows, after a word that is known.
    ("a sweet lassi", {"dish_query": "lassi", "cuisine": None}), ("a masala dosa and a sweet lassi", {"dish_query": "masala dosa", "unread": ["lassi"], "cuisine": None}),
    ("a light soup please", {"dish_query": "soup"}), ("a street food burger", {"dish_query": "burger", "cuisine": "Street Food"}),
    ("sweet and sour chicken", {"dish_query": "sour chicken", "other_items": [], "cuisine": None}),
    # Still a category.
    ("something sweet", {"dish_query": None, "cuisine": "Desserts"}), ("sweets please", {"cuisine": "Desserts"}), ("a sweet dish", {"cuisine": "Desserts"}),
    ("healthy food", {"dish_query": None, "cuisine": "Healthy"}), ("swap the dosa for something sweet", {"intent": "swap_item", "target_reference": "dosa", "cuisine": "Desserts"}),
    ("I have a quick question", {"intent": "help"}),
])
def test_a_dish_and_a_kind_of_food(text, expected):
    check(text, expected)
