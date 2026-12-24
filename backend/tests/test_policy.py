"""Memory with lifetimes, the rules that apply right now, and which tools each workflow may use. No model, no network."""

from __future__ import annotations

from typing import get_args

import pytest

from app.agent.controller import Conversationalist
from app.agent.intent import READ_ONLY_INTENTS, Intent, IntentName
from app.agent.policy import active_rules, comparison, context_view, earlier_wishes, meets, search_filters, wish_words
from app.agent.state import ConversationState, OrderMemory, Pending, PendingKind
from app.agent.turn import ToolNotAllowed
from app.agent.workflows import ANSWER_TOOLS, READ, WORKFLOWS, tools_for
from app.commerce.context import UserContext

CHANGING = {"add_to_cart", "edit_cart", "place_order", "cancel_order"}
DOSA = {"name": "Masala Dosa", "cuisine": "South Indian", "veg_type": "veg", "jain_friendly": False, "allergens": []}
PANEER = {"name": "Paneer Butter Masala", "cuisine": "North Indian", "veg_type": "veg", "jain_friendly": True, "allergens": ["dairy"]}
EGG = {"name": "Egg Fried Rice", "cuisine": "Chinese", "veg_type": "egg", "jain_friendly": False, "allergens": ["soy"]}


def _user(diet: str = "veg", allergens: tuple[str, ...] = (), budget: int | None = 500) -> UserContext:
    return UserContext("u1", "Bengaluru", diet, allergens, budget, 12.9, 77.6, "12 MG Road")


def _turn(user: UserContext | None = None, state: ConversationState | None = None) -> Conversationalist:
    return Conversationalist(None, user or _user(), state or ConversationState(), "c1", None)  # type: ignore[arg-type]


# --------------------------------------------------------------------------- wishes keep counting

SPICY_DOSA = {"name": "Masala Dosa", "price": 343, "spice_level": 3, "eta_minutes": 39, "restaurant_id": "R001"}
MILD_DOSA = {"name": "Masala Dosa", "price": 286, "spice_level": 1, "eta_minutes": 52, "restaurant_id": "R001"}


def test_a_comparison_is_measured_from_the_dish_it_was_said_about():
    wish = comparison(SPICY_DOSA, "cheaper", "less_spicy")
    assert wish == {"price_below": 343, "spice_below": 3}
    assert meets(MILD_DOSA, wish) and not meets(SPICY_DOSA, wish)
    assert wish_words(wish) == ["cheaper than ₹343", "less spicy than level 3"]
    assert comparison(SPICY_DOSA, "faster", None, same_restaurant=True) == {"minutes_below": 39, "restaurant": "R001"}
    elsewhere = comparison(SPICY_DOSA, None, None, other_restaurant=True, left=["R007"])
    assert elsewhere == {"restaurant_not": ["R007", "R001"]}  # "somewhere else" twice must not lead back to the first place
    assert not meets(MILD_DOSA, elsewhere) and meets(dict(MILD_DOSA, restaurant_id="R085"), elsewhere)


def test_an_earlier_wish_counts_while_the_dish_on_the_table_meets_it():
    order = OrderMemory(request={"spice": "spicy"}, compared={"price_below": 343})
    assert earlier_wishes(order, MILD_DOSA) == {"price_below": 343}  # the user took a mild dish, so "spicy" is over
    assert earlier_wishes(order, SPICY_DOSA) == {"spice": "spicy"}  # and took one that is not cheaper, so that is over
    assert earlier_wishes(order, dict(SPICY_DOSA, price=300), {"spice_below": 3}) == {"price_below": 343}  # the newest spice wish wins
    stay = OrderMemory(compared={"restaurant": "R001"})
    assert earlier_wishes(stay, SPICY_DOSA) == {"restaurant": "R001"}
    assert earlier_wishes(stay, SPICY_DOSA, {"restaurant_not": ["R001"]}) == {}  # "from another restaurant" replaces "from the same one"


def test_choosing_a_dish_ends_the_wishes_it_does_not_meet():
    turn = _turn()
    turn.state.order = OrderMemory(request={"dish_query": "dosa", "spice": "spicy", "diet": "nonveg"}, compared={"price_below": 300, "minutes_below": 45})
    assert context_view(turn.user, turn.state)["wishes"] == ["non-veg", "spicy", "cheaper than ₹300", "faster than 45 minutes"]
    turn.focus_on(dict(MILD_DOSA, restaurant_name="Chaat Hub 1"), "offered")
    assert turn.state.order.compared == {"price_below": 300, "minutes_below": 45}  # only shown, not chosen
    turn.focus_on(dict(MILD_DOSA, restaurant_name="Chaat Hub 1"), "cart")  # mild, ₹286, 52 minutes
    assert context_view(turn.user, turn.state)["wishes"] == ["non-veg", "cheaper than ₹300"]
    assert turn.state.order.request == {"dish_query": "dosa", "diet": "nonveg"}


def test_the_catalogue_is_asked_for_exactly_what_was_wished():
    """Filtering the search's short answer afterwards would miss dishes, so the search has to filter."""
    assert search_filters({"price_below": 343, "minutes_below": 39, "spice_below": 3}) == {
        "max_price": 342, "max_eta_minutes": 38, "max_spice": 2}
    assert search_filters({"spice_above": 2, "price_upto": 200, "price_below": 150}) == {"min_spice": 3, "max_price": 149}
    assert search_filters({"spice": "medium"}) == {"min_spice": 2, "max_spice": 3}
    assert search_filters({"spice_below": 0}) is None  # nothing can be milder than level 0, so there is nothing to ask


def test_a_new_food_request_ends_the_old_comparisons():
    order = OrderMemory(request={"dish_query": "dosa"}, compared={"price_below": 343})
    order.ask_for({"dish_query": "dosa"})
    assert order.compared == {"price_below": 343}
    order.ask_for({"dish_query": "lassi"})
    assert order.compared == {} and order.request == {"dish_query": "lassi"}


# --------------------------------------------------------------------------- rules only add up


def test_profile_chat_and_order_rules_are_combined():
    state = ConversationState()
    state.chat.allergens, state.order.allergens = ["gluten"], ["soy"]
    state.chat.diet, state.order.limit, state.order.avoid = "jain", 300, ["paneer"]
    rules = active_rules(_user(allergens=("peanut",)), state)
    assert rules.allergens == ("peanut", "gluten", "soy") and rules.diets == ("veg", "jain")
    assert rules.problems(DOSA) == ["isn't Jain-friendly"]
    assert rules.problems(PANEER) == ["has paneer"]
    assert rules.in_words() == ["vegetarian", "Jain", "no peanuts, gluten or soy", "no paneer", "total up to ₹300"]


def _remember(turn, intent):
    turn.remember_rules(intent)
    turn.remember_tastes(intent)


def test_vegan_is_vegetarian_without_dairy_and_egg_and_adds_up_with_jain():
    turn = _turn(_user(diet="nonveg"))
    _remember(turn, Intent(intent="set_preferences", diet="vegan", my_diet="vegan"))
    assert turn.rules.allows(DOSA) and turn.rules.problems(PANEER) == ["contains dairy"] and not turn.rules.allows(EGG)
    _remember(turn, Intent(intent="set_preferences", diet="jain", my_diet="jain"))
    assert turn.state.chat.diet == "jain" and turn.rules.problems(PANEER) == ["contains dairy"]  # once forgotten here


def test_facts_about_the_same_person_join_to_the_stricter_diet():
    joined = Intent(intent="set_preferences", diet="jain", my_diet="jain").joined([Intent(intent="set_preferences", diet="veg", my_diet="veg")])
    assert joined.my_diet == joined.diet == "jain"


@pytest.mark.parametrize("looser", ["nonveg", "eggetarian", "veg"])
def test_a_chat_cannot_make_the_diet_looser(looser):
    turn = _turn(_user(diet="jain"))
    _remember(turn, Intent(intent="order_food", diet=looser, my_diet=looser))
    assert "jain" in turn.rules.diets and not turn.rules.allows(DOSA)


def test_a_second_diet_in_the_same_chat_keeps_the_stricter_one():
    turn = _turn(_user(diet="nonveg"))
    _remember(turn, Intent(my_diet="jain", diet="jain"))
    _remember(turn, Intent(my_diet="veg", diet="veg"))
    assert turn.state.chat.diet == "jain"


# --------------------------------------------------------------------------- a rule that arrives after the question


def _waiting(kind: str, **data) -> Pending:
    return Pending(kind=kind, question="?", data=data)


@pytest.mark.parametrize("waiting", [
    _waiting("purchase_confirmation", items=[DOSA, PANEER], total=700),
    _waiting("high_value_confirmation", items=[PANEER], total=2500),
    _waiting("budget_approval", option=PANEER, dish=PANEER, amount=700),
    _waiting("replace_cart", option=dict(PANEER, price=300), quantity=2),
    _waiting("resolve_conflict", dish=PANEER),
    _waiting("choose_option", options=[DOSA, PANEER]),
    _waiting("clarify", slot="limit", dish=PANEER),
], ids=lambda waiting: waiting.kind)
def test_a_new_allergy_makes_every_kind_of_question_outdated(waiting):
    turn = _turn()
    assert not turn.outdated(waiting)
    turn.note_rules([Intent(intent="ask_info", my_allergens=["dairy"], allergens=["dairy"])], [])
    assert turn.outdated(waiting) and turn.new_rules


@pytest.mark.parametrize(("waiting", "total"), [
    (_waiting("purchase_confirmation", items=[DOSA], total=343), 343),
    (_waiting("high_value_confirmation", items=[DOSA], total=2500), 2500),
    (_waiting("budget_approval", option=DOSA, amount=600), 600),
    (_waiting("replace_cart", option=dict(DOSA, price=200), quantity=3), 600),
], ids=lambda value: getattr(value, "kind", ""))
def test_a_new_limit_makes_a_question_outdated_only_if_the_total_is_above_it(waiting, total):
    turn = _turn()
    turn.note_rules([], [Intent(intent="set_preferences", max_total=total, limit_scope="order")])
    assert waiting.total == total and not turn.outdated(waiting)
    turn.note_rules([], [Intent(intent="set_preferences", max_total=total - 1, limit_scope="order")])
    assert turn.outdated(waiting)


def test_new_rules_are_confirmed_once():
    turn = _turn()
    fact = Intent(intent="set_preferences", my_allergens=["dairy"], allergens=["dairy"], max_total=300, unchecked=["sesame"])
    turn.note_rules([], [fact])
    turn.confirm_noted(fact)
    assert turn.reply_text.count("no dairy") == 1 and turn.reply_text.count("total up to ₹300") == 1
    assert turn.reply_text.count("sesame") == 1


async def _refuse_every_tool(*_args):
    raise AssertionError("no tool may be called")


@pytest.mark.anyio
async def test_neither_door_into_the_cart_accepts_a_dish_that_breaks_a_rule(monkeypatch):
    turn = _turn(_user(allergens=("dairy",)))
    monkeypatch.setattr(turn, "call", _refuse_every_tool)
    dish = PANEER | {"dish_id": "D1", "price": 300, "restaurant_id": "R1", "restaurant_name": "Here"}
    await turn.add(dish, 1, preview=True)
    await turn.edit({"action": "replace", "dish_id": "D2", "new_dish_id": "D1"}, "Swapped.", dish)
    assert turn.reply_text.count("contains dairy") == 2 and "Swapped" not in turn.reply_text


# --------------------------------------------------------------------------- lifetimes


def test_facts_about_the_person_outlive_the_order():
    turn = _turn()
    _remember(turn, Intent(intent="order_food", my_allergens=["peanut"], allergens=["peanut", "soy"], avoid_dishes=["mushroom"]))
    assert turn.state.chat.allergens == ["peanut"]  # "I'm allergic to peanuts"
    assert turn.state.order.allergens == ["soy"] and turn.state.order.avoid == ["mushroom"]  # "without soy, no mushroom"
    turn.state.order.limit, turn.state.order.approved_budget = 300, 900
    turn.state.forget_order()
    assert turn.state.order.is_empty() and turn.state.order.approved_budget is None
    assert turn.state.chat.allergens == ["peanut"]


def test_a_question_is_not_remembered_as_a_wish():
    turn = _turn()
    _remember(turn, Intent(intent="ask_info", allergens=["dairy"], diet="jain"))  # "is it dairy free?"
    assert turn.state.order.is_empty()


def test_a_taste_ends_when_the_user_asks_for_that_food_but_an_allergy_does_not():
    turn = _turn()
    _remember(turn, Intent(intent="order_food", avoid_dishes=["paneer"], my_allergens=["dairy"], allergens=["dairy"]))
    _remember(turn, Intent(intent="order_food", dish_query="paneer butter masala"))
    assert turn.state.order.avoid == [] and turn.rules.problems(PANEER) == ["contains dairy"]


def test_context_view_groups_what_is_remembered_by_lifetime():
    state = ConversationState()
    state.chat.allergens, state.chat.unchecked, state.order.limit = ["peanut"], ["sesame"], 300
    view = context_view(_user(allergens=("dairy",)), state)
    assert view["saved"] == {"diet": "veg", "allergens": ["dairy"], "default_budget": 500, "city": "Bengaluru"}
    assert view["chat"] == ["no peanuts", "sesame (not listed on menus)"] and view["order"] == ["total up to ₹300"]


def test_unreadable_saved_state_starts_clean():
    from app.agent.state import read_state
    from app.models import Conversation

    assert read_state(Conversation(user_id="u1", state={"pending": {"kind": "from an old version"}})) == ConversationState()


# --------------------------------------------------------------------------- workflows and permissions


def test_every_intent_has_one_workflow_that_exists():
    assert set(WORKFLOWS) == set(get_args(IntentName))
    assert all(callable(getattr(Conversationalist, w.step, None)) for w in WORKFLOWS.values())
    assert set(ANSWER_TOOLS) == set(get_args(PendingKind))


def test_no_message_workflow_can_place_an_order():
    assert not any("place_order" in w.tools for w in WORKFLOWS.values())
    assert {kind for kind, tools in ANSWER_TOOLS.items() if "place_order" in tools} == {"purchase_confirmation", "high_value_confirmation"}


def test_looking_never_changes_anything():
    assert all(not WORKFLOWS[name].tools & CHANGING for name in READ_ONLY_INTENTS)
    assert all(tools_for(Intent(intent=name, is_question=True)) <= READ for name in WORKFLOWS)


def test_only_the_cancel_workflow_can_cancel():
    assert [name for name, w in WORKFLOWS.items() if "cancel_order" in w.tools] == ["cancel_order"]


@pytest.mark.anyio
async def test_a_tool_outside_the_workflow_is_refused_in_code():
    turn = _turn()
    turn.allowed = tools_for(Intent(intent="ask_price"))
    with pytest.raises(ToolNotAllowed):
        await turn.call("add_to_cart", {"dish_id": "D0001"})


def test_buttons_are_offered_only_where_yes_and_no_make_sense():
    assert Pending(kind="replace_cart").quick_replies([]) == ["Yes", "No"]
    assert Pending(kind="clarify", data={"slot": "target", "choices": ["Idli", "Dosa"]}).quick_replies([]) == ["Idli", "Dosa"]
    assert Pending(kind="clarify", data={"slot": "quantity"}).quick_replies([]) == []


def test_a_card_has_its_own_buttons_and_a_repeated_question_gets_plain_ones():
    asked = Pending(kind="purchase_confirmation")
    assert asked.quick_replies([{"type": "preview"}]) == [] and asked.quick_replies([]) == ["Yes", "No"]
    listed = Pending(kind="choose_option", data={"options": [DOSA, PANEER, EGG]})
    assert listed.quick_replies([{"type": "options"}]) == [] and listed.quick_replies([]) == ["1", "2", "3"]
    assert Pending(kind="choose_option", data={"options": [DOSA]}).quick_replies([]) == ["Yes", "No"]
