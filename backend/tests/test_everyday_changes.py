"""Everyday English for changing an order: swaps, more or less of a dish, a dish that goes, an ingredient that must not be in it.

"Instead of the dosa, a lemon rice" brought an idli, "skip the butter chicken" was read as "no dairy", and "a lemon rice with the peanuts
removed" lost the peanuts. The sentences below were written without looking at the code first. They are judged by what is in the cart
afterwards, without a model: app/agent/parser.py brings them to the few forms that it knows ("swap", "make it", "remove", "without").
"""

from __future__ import annotations

import pytest

from app.agent.controller import GenieAgent
from app.agent.intent import Intent
from app.agent.open_rules import left_open
from app.agent.parser import portions_meant, split_clauses, split_commands
from app.agent.policy import ActiveRules
from app.agent.vocabulary import base_name
from app.commerce.cart import view_cart
from app.db import session_scope
from tests.test_agent import _user, app  # noqa: F401 - app is a fixture
from tests.test_understanding import DISHES, read

CHANGES = {  # the first message, and what the cart must hold after the second one
    ("a masala dosa from Chaat Hub 1", "2 masala dosa"): """
        make it two | make that 2 | double it | one more of the same | add another one | two of them please | I need two | actually two | bump it up to two | up it to two | increase it to 2
        change the quantity to 2 | set the quantity to 2 | let's have two | make it a couple | I'd like two instead of one | we need two portions | one more please | another one please
        can you make it two? | could I get two of those? | twice that | make it 2 plates | get me one extra | two dosas, not one | I said two | sorry, two | oops, I meant two
        no wait, make it two | add one more masala dosa | one more masala dosa | another masala dosa | an extra masala dosa | 2 masala dosas instead of 1 | times two | x2 | 2x
        a second one please | let's double that | make them two | I want a pair of those | we'll take two | give me two of those | on second thoughts, two | could you double the order?
        two would be better | make mine a double | I'd need two of these | go for two | get two instead | two plates please | two servings please | can you up that to two? | let's go with two
        please change that to two | I think two is better | one isn't enough, make it two | one won't do, get two | add one | plus one more | order one more of those | I'd like another
        one more plate | let's get another one | one more dosa for my friend | could you add one more? | can I have one more? | we want one more | my friend wants one too
        actually make that a pair | increase by one | add 1 more to it | two dosas please | I want 2 dosas | double up | make it a double portion | I'll go with two | get me two of them
        I'd say two | we'll need two | bring two | let me have two of those | I want one more of those | add one extra | one additional please | get one more of the same | and one more
        2 nos please | quantity 2 | qty 2 | the quantity should be 2 | two pieces please | change quantity to two | make it 2x | I'd like to have two""",
    ("three masala dosa from Chaat Hub 1", "2 masala dosa"): """
        reduce it to two | cut it down to two | only two | just two | one less | one fewer | remove one | take one off | drop one | take away one | make it two only | I only need two
        two is enough | two will do | bring it down to two | lower it to two | minus one | knock one off | lose one of them | two instead of three | not three, two | two not three
        get rid of one | one of them can go | we only need two | that's one too many | decrease by one | subtract one | go down to two | make it 2 instead | reduce by 1 | I meant two, not three
        two are plenty | scale it down to two | drop it to two | take one of them out | make it just two | could you make it two? | can you cut one? | please take one away | let's do two
        we want one less | can we do one less? | two dosas are enough | only two dosas please | two dosas only | I want two dosas, not three | cancel one | cancel one of them | delete one
        lower the number to two | decrease it to two | three is too many, make it two | three is one too many | skip one | I'd like one less | drop one dosa | remove one dosa
        remove one of the dosas | one dosa less | take one dosa off | cut the dosas to two | keep only two | keep two | leave only two | leave two | make it only two | just two will do
        just make it two | take off one | minus 1 | -1 | one too many | one less please | I want one less | one fewer please | let's cut it to two | can you reduce it to two?
        could you remove one? | please remove one dosa | two instead please | change 3 to 2 | from three to two | not 3 but 2""",
    ("a masala dosa and a lemon rice from Chaat Hub 1", "1 lemon rice"): """
        remove the dosa | take the dosa out | no dosa | I don't want the dosa anymore | drop the dosa | lose the dosa | get rid of the dosa | skip the dosa | forget the dosa | scratch the dosa
        only the lemon rice | just the lemon rice please | keep only the lemon rice | everything but the dosa | delete the dosa | cancel the dosa | without the dosa | leave out the dosa
        the dosa can go | ditch the dosa | I'll pass on the dosa | hold the dosa | not the dosa | on second thought, no dosa | let's drop the dosa | minus the dosa | the lemon rice only
        take off the dosa | can you remove the dosa? | could you take the dosa out? | I'd like to remove the dosa | please remove dosa | dosa out | eliminate the dosa | strike the dosa
        exclude the dosa | nix the dosa | axe the dosa | bin the dosa | we don't need the dosa | the dosa isn't needed | the dosa is not needed anymore | my friend doesn't want the dosa
        do away with the dosa | omit the dosa | strike the dosa off the list | leave the dosa out of it | I've gone off the dosa | I'd rather skip the dosa | kill the dosa | the dosa has to go
        take that dosa off my order | actually I don't need the dosa | let's not have the dosa | we can do without the dosa | cross off the dosa | cross the dosa off
        I no longer want the dosa | the dosa is one too many | pull the dosa | please take away the dosa | could the dosa be removed? | I want the dosa gone | I want to get rid of the dosa
        please drop the masala dosa | no masala dosa please | remove masala dosa | take off masala dosa | take the masala dosa off please | I don't need the masala dosa
        we won't need the masala dosa | cancel masala dosa | the dosa should go | I don't want dosa | don't want the dosa | scrap that dosa | ok lose the dosa | get the dosa out of my cart
        remove the dosa from my order | delete masala dosa from cart | could you drop the dosa? | would you remove the dosa please? | can we lose the dosa? | can you cancel the dosa?
        leave only the lemon rice | keep the lemon rice, lose the dosa | keep the rice, drop the dosa | the lemon rice is enough | I'll just have the lemon rice | I'll only take the lemon rice
        lemon rice only please | just lemon rice | I only want the lemon rice | the lemon rice stays, the dosa goes | the dosa goes | sorry, no dosa | the dosa was a mistake
        I added the dosa by mistake | never mind the dosa | that dosa, take it out | about the dosa: remove it | as for the dosa, drop it | uncheck the dosa | withdraw the dosa
        the dosa is off | cancel that dosa | I'm good without the dosa | no need for the dosa | forget about the dosa | let the dosa go | I've changed my mind about the dosa
        I decided against the dosa | take the masala dosa out of the order | drop the masala dosa from my cart | could you please delete the dosa? | you can remove the dosa
        I'd like the dosa removed | I want the dosa removed | the dosa should be removed | please have the dosa removed | remove only the dosa | just remove the dosa | just the rice
        only rice please | only keep the lemon rice | I just want the lemon rice | the rice alone | lemon rice alone please | hold off on the dosa | no thanks to the dosa
        not feeling the dosa anymore""",
    ("a masala dosa from Chaat Hub 1", "1 masala dosa, 1 lemon rice"): """
        also a lemon rice | add a lemon rice | and a lemon rice | plus a lemon rice | throw in a lemon rice | a lemon rice too | a lemon rice as well | chuck in a lemon rice
        along with a lemon rice | with a lemon rice | I'd also like a lemon rice | can I also get a lemon rice? | include a lemon rice | toss in a lemon rice | a lemon rice on top of that
        pop a lemon rice in there | my friend wants a lemon rice | get a lemon rice for my wife too | let's add a lemon rice | don't forget a lemon rice | I forgot the lemon rice
        a lemon rice to go with it | one lemon rice in addition | additionally a lemon rice | tack on a lemon rice | could you add a lemon rice? | and get me a lemon rice | oh and a lemon rice
        while you're at it, add a lemon rice | also get my kid a lemon rice | stick a lemon rice on there | a lemon rice alongside | a side of lemon rice | one lemon rice for my brother
        let me also have a lemon rice | we'll also need a lemon rice | would you add a lemon rice please? | put a lemon rice in the cart | I'd love a lemon rice with that
        I want a lemon rice as well | get a lemon rice too please | lemon rice also | also lemon rice | and also a lemon rice | add lemon rice | add one lemon rice | add in a lemon rice
        could you also add a lemon rice? | can you throw in a lemon rice? | and one lemon rice please | then a lemon rice | next, a lemon rice | let's get a lemon rice too
        I'll take a lemon rice as well | I'll also have the lemon rice | we want a lemon rice with it | give me also a lemon rice | make that a dosa and a lemon rice
        add the lemon rice as well | please also include one lemon rice | my wife will have a lemon rice | a lemon rice for her | and for my son a lemon rice | bring a lemon rice too
        with that, a lemon rice | a lemon rice also please | besides, a lemon rice | one lemon rice as well please | add to that a lemon rice | I need a lemon rice too | also want a lemon rice
        also one lemon rice | on top of that a lemon rice | can we add a lemon rice? | I'd like to add a lemon rice | please put in a lemon rice | get us a lemon rice too
        my son will have the lemon rice | plus one lemon rice | & a lemon rice | a lemon rice in addition | I also need a lemon rice | let me add a lemon rice""",
    ("a masala dosa and a lemon rice from Chaat Hub 1", "2 masala dosa, 1 lemon rice"): """
        two dosas and keep the lemon rice | make the dosa two | two of the dosa | double the dosa | one more dosa | another dosa please | bump the dosa up to two | I want two dosas
        make it two dosas | increase the dosa to 2 | the dosa twice please | up the dosas to two | change the dosa to two | I want one more dosa | can I get another dosa?
        make the masala dosa two | make the dosas two | two masala dosas please | add one more dosa | add another masala dosa | let's have two dosas | please double the masala dosa | dosa x2
        2x dosa | 2 dosas and 1 lemon rice | two dosas, one lemon rice | one extra dosa | the dosa should be two | make the dosa a double | two of the dosas please | 2 of the dosa
        dosa quantity 2 | change the dosa quantity to 2 | I'd like two dosas | another one of the dosa""",
    ("a masala dosa and a lemon rice from Chaat Hub 1", "1 masala dosa, 2 lemon rice"): """
        make the lemon rice two | two of the lemon rice | double the lemon rice | one more lemon rice | another lemon rice please | increase the lemon rice to 2 | two lemon rice please
        can we have two lemon rice?""",
    ("a masala dosa and a lemon rice from Chaat Hub 1", ""): """
        clear the cart | start over | empty my cart | remove everything | scrap everything | let's start from scratch | forget everything | cancel everything | wipe the cart
        get rid of everything | start fresh | delete all | clear it all | throw it all out | dump the cart | remove both | take everything out | reset my cart | remove all | remove all items
        delete everything | cancel all of it | empty it | empty the basket | I want to start over | let's start over | let's begin again | take everything off | get rid of it all
        remove both dishes | clear out the cart | clear my order | clear everything | empty everything | cancel the whole cart | please empty the cart | can you clear the cart? | wipe it
        remove the lot | drop everything | start again | bin the lot | clear cart | empty cart | delete my cart | discard the cart | discard everything""",
    ("a masala dosa and a lemon rice from Chaat Hub 1", "2 masala dosa, 2 lemon rice"): """
        double everything | make both two | two of each | two of both | make it two each | double both | two each | double all of it | make them all two | make each two | I want two of each""",
}


def _reads(text: str) -> list[Intent]:
    return [read(part) for part in (split_clauses(text) if "?" in text else split_commands(text))]


def _all(block: str) -> list[str]:
    return [text.strip() for line in block.strip().splitlines() for text in line.split(" | ")]


async def _chat(app, *messages: str) -> tuple[str, str]:  # noqa: F811
    """What is in the cart after these messages, and the last reply."""
    agent, chat, uid, reply = GenieAgent(app, mcp_mode="asgi"), None, _user(budget=5000), ""
    for text in messages:
        result = await agent.run_turn(uid, text, conversation_id=chat)
        chat, reply = result.conversation_id, result.reply
    with session_scope() as session:
        lines = sorted(((base_name(line.name).lower(), line.quantity) for line in view_cart(session, uid).items), reverse=True)
    return ", ".join(f"{quantity} {name}" for name, quantity in lines), reply


@pytest.mark.anyio
@pytest.mark.parametrize(("first", "text", "cart"), [(first, text, cart) for (first, cart), block in CHANGES.items() for text in _all(block)])
async def test_everyday_ways_to_change_the_cart(app, first, text, cart):  # noqa: F811
    there, reply = await _chat(app, first, text)
    assert there == cart, reply


# ------------------------------------------------------------------- one dish for another

SWAPS = """
    instead of the {o}, a {n} | instead of the {o} get me a {n} | instead of the {o}, get me a {n} please | instead of the {o} I want a {n} | instead of the {o} I'd like the {n}
    instead of the {o}, I'll have a {n} | instead of the {o} can I have a {n}? | instead of the {o}, could you add a {n}? | rather than the {o}, a {n}
    rather than the {o}, I'd prefer a {n} | in place of the {o}, a {n} please | in place of the {o} give me a {n} | in lieu of the {o}, a {n} | actually, instead of the {o}, a {n}
    ok, instead of the {o} make it a {n} | instead of my {o}, two {n} | get me a {n} instead of the {o} | a {n} instead of the {o} | a {n} in place of the {o}
    I'd rather have a {n} than the {o} | I want a {n} rather than the {o} | give me the {n} in place of the {o} | make the {o} a {n} | change the {o} to a {n} | replace the {o} with a {n}
    switch the {o} to a {n} | swap the {o} for a {n} | trade the {o} for a {n} | exchange the {o} for a {n} | not the {o}, the {n} | I'd prefer a {n} over the {o} | a {n} in lieu of the {o}
    substitute a {n} for the {o} | substitute the {o} with a {n} | turn the {o} into a {n} | let's do a {n} instead of the {o} | drop the {o} and get a {n} instead
    remove the {o} and add a {n} | cancel the {o}, a {n} instead | scrap the {o}, get me a {n} | I changed my mind, a {n} instead of the {o} | no {o}, a {n} instead | the {o} out, a {n} in
    how about a {n} instead of the {o}? | could we do a {n} instead of the {o}? | can I switch the {o} for a {n}? | can I get a {n} rather than the {o}?"""
PAIRS = [("masala dosa", "lemon rice"), ("butter chicken", "prawn curry"), ("egg biryani", "veg dum biryani")]


@pytest.mark.parametrize("form", _all(SWAPS))
def test_everyday_ways_to_swap_a_dish(form):
    """Of these 47 forms the code before knew 15 for certain, and it misread 20: it dropped the new dish, or it kept both."""
    for old, new in PAIRS:
        reads = _reads(form.format(o=old, n=new))
        swapped = any(r.intent == "swap_item" and (r.dish_query, r.target_reference) == (new, old) for r in reads)
        gone = any(r.intent == "remove_item" and r.target_reference == old or old in r.avoid_dishes for r in reads)
        added = any(r.dish_query == new and r.intent in ("add_item", "order_food") for r in reads)
        assert (swapped or gone and added) and not any(r.allergens for r in reads), [r.model_dump(exclude_defaults=True) for r in reads]


# ------------------------------------------------------------------- a dish without an ingredient

WITHOUT = """
    without {f} | without any {f} | without the {f} | w/o {f} | sans {f} | minus the {f} | minus {f} | no {f} | with no {f} | with zero {f} | but no {f} | but without {f} | and no {f}
    but not with {f} | not with {f} | excluding {f} | excluding the {f} | except the {f} | but hold the {f} | hold the {f} | skip the {f} | leave out the {f} | leave the {f} out
    and leave out the {f} | but leave the {f} out | leave off the {f} | leave the {f} off | cut the {f} | cut out the {f} | drop the {f} | lose the {f} | ditch the {f} | omit the {f}
    avoid {f} | take out the {f} | take the {f} out | and take the {f} out | take off the {f} | remove the {f} | and remove the {f} | but remove the {f} | with the {f} removed
    with {f} removed | with the {f} left out | with {f} left out | with the {f} taken out | with the {f} omitted | with {f} omitted | with the {f} excluded | with the {f} left off
    with all {f} removed | with all the {f} taken out | {f} removed | {f} omitted | {f} left out | {f} excluded | and the {f} removed | and the {f} left out | but the {f} left out
    but with the {f} removed | with the {f} kept out | with the {f} to be left out | with any {f} removed | free of {f} | free from {f} | that is free of {f} | which is free from {f}
    that has no {f} | that doesn't have {f} | that does not have any {f} | that doesn't contain {f} | that contains no {f} | which contains no {f} | which does not contain {f}
    not containing {f} | containing no {f} | having no {f} | made without {f} | cooked without {f} | prepared without {f} | not made with {f} | that isn't made with {f}
    that has the {f} removed | that has had the {f} taken out | where the {f} are left out | and make sure there are no {f} | and make sure it has no {f} | and make sure it doesn't have {f}
    and make sure the {f} are left out | and see that the {f} are removed | make it without {f} | and I want it without {f} | and I want the {f} removed | and I'd like the {f} left out
    and please have the {f} removed | and have them leave out the {f} | and tell them to leave out the {f} | and ask them to remove the {f} | and ask them not to add {f}
    and ask them not to put {f} | but don't add {f} | but don't put {f} in it | but don't include {f} | don't add any {f} | and please don't use {f} | but I don't want the {f}
    but I don't want {f} in it | but not the {f} | as long as there are no {f} | as long as it has no {f} | as long as it doesn't have {f} | provided it has no {f} | if it has no {f}
    if it doesn't contain {f} | if it doesn't have {f} | if there are no {f} in it | only if it has no {f} | so long as it's free of {f} | unless it has {f} | unless it contains {f}
    unless there are {f} in it | unless it's made with {f} | but I can't have {f} | but I can't eat {f} | but I'm allergic to {f} | and I'm allergic to {f} | I'm allergic to {f}
    I have a {s} allergy | but I have a {s} allergy | and nothing with {f} | but nothing with {f} | {s}-free | {s} free | {s} free please | and it must be {s}-free
    and it should not have {f} | and it must not contain {f} | it must not have {f} | it shouldn't contain {f} | there should be no {f} | there must be no {f} in it
    there shouldn't be any {f} in it | {f} should be left out | the {f} should be removed | {f} must be avoided"""
WITHOUT_TOO = """
    without {f}, a lemon rice | no {f} please, one lemon rice | a {s}-free lemon rice | a {s} free lemon rice please | leave out the {f} and get me a lemon rice
    skip the {f}, get me a lemon rice | hold the {f} on my lemon rice | I don't want {f} in my lemon rice | don't put {f} in my lemon rice | leave the {f} out of my lemon rice
    leave the {f} off my lemon rice | keep the {f} out of my lemon rice | with no {f}, a lemon rice | minus the {f}, I'd like a lemon rice | order a lemon rice but keep it {s} free
    keep it {s}-free: a lemon rice | make my lemon rice without {f} | make my lemon rice {s}-free | can I have a lemon rice without {f} | can I get a lemon rice with no {f}?
    could I have the lemon rice minus the {f}? | I'll have the lemon rice but not the {f} | can I get a lemon rice with the {f} removed? | could you leave out the {f} in the lemon rice?
    can you make the lemon rice without {f}? | is there a lemon rice without {f}? | do you have lemon rice with the {f} left out? | can the {f} be left out of the lemon rice?
    I want the {f} removed from the lemon rice | one lemon rice, and nothing with {f} | give me a lemon rice, the {f} must go | a lemon rice. No {f}. | a lemon rice. Leave out the {f}.
    a lemon rice! remove the {f}! | a lemon rice; without the {f} | a lemon rice (no {f}) | a lemon rice (without {f}, please) | a lemon rice - no {f} | a lemon rice - hold the {f}
    a lemon rice, {f} not included | a lemon rice, {f} not wanted | a lemon rice, not a single {s} | a lemon rice, zero {f} | I need a lemon rice that's {s} free | a lemon rice w/o {f}
    a lemon rice w/out {f} | a lemon rice W/O {f}"""
WITH = """
    a lemon rice, don't leave out the peanuts | a lemon rice and don't remove the peanuts | I don't want the peanuts removed | a lemon rice with the peanuts left in
    why were the eggs left out? | a dosa and an egg curry | a masala dosa and drop the cheese sandwich | a masala dosa with peanuts on the side | a masala dosa with extra cheese
    a curry with eggs | add an egg curry and remove the masala dosa | a lemon rice with all the peanuts you have | a lemon rice and keep the peanuts | a lemon rice, leave the peanuts in
    butter chicken with the butter naan | an egg curry and take out the masala dosa | swap the egg curry for a lemon rice | a lemon rice with lots of peanuts
    a masala dosa, skip the egg curry | don't skip the cheese | skip the butter naan"""
TAKEN_AWAY = ["left out", "removed", "taken out", "omitted", "excluded", "missing", "absent", "banned", "banished", "off", "gone", "picked out", "skipped", "avoided", "eliminated", "kept out", "held back", "replaced", "deleted", "withheld", "stripped out", "left off", "evicted", "scraped off", "nowhere in sight", "kept well away", "dispensed with", "struck off", "wiped out", "forgotten", "ruled out", "kept at bay", "thrown out", "fished out", "sieved out", "subtracted"]


@pytest.mark.parametrize("form", _all(WITHOUT))
def test_everyday_ways_to_order_a_dish_without_something(form):
    for shape in ("a lemon rice {}", "a lemon rice from Chaat Hub 1 {}", "I want a lemon rice {} please", "2 lemon rice, {}"):
        for food, one in (("peanuts", "peanut"), ("eggs", "egg")):
            reads = _reads(shape.format(form.format(f=food, s=one)))
            assert any(one in r.allergens for r in reads), shape
            assert any(r.dish_query == "lemon rice" and not r.other_items for r in reads), shape


def _left_out(text: str) -> set[str]:
    reads = _reads(text)
    asked = left_open(text, reads, ActiveRules(), DISHES)
    return {a for r in reads for a in (*r.allergens, *r.asked_allergens)} | set(asked.allergens if asked else ())


@pytest.mark.parametrize("form", _all(WITHOUT_TOO))
def test_the_ingredient_may_come_first(form):
    for food, one in (("peanuts", "peanut"), ("eggs", "egg")):
        text = form.format(f=food, s=one)
        assert one in _left_out(text) or any(r.intent == "remove_item" and r.target_reference == one for r in _reads(text)), text


@pytest.mark.parametrize("word", TAKEN_AWAY)
def test_an_ingredient_that_is_gone_is_never_a_dish(word):
    """"With the peanuts evicted" was read as a dish called "peanut evicted", and nobody heard of the peanuts again."""
    for shape in ("a lemon rice with the {} {}", "a lemon rice with all {} {}", "lemon rice, {} {}", "a lemon rice and the {} {}"):
        for food, one in (("peanuts", "peanut"), ("eggs", "egg")):
            assert one in _left_out(shape.format(food, word)), shape


@pytest.mark.parametrize("text", _all(WITH))
def test_what_somebody_wants_makes_no_rule(text):
    assert not any(r.allergens for r in _reads(text))


# ------------------------------------------------------------------- a dish that is named after an ingredient

NAMED_AFTER_IT = ["butter chicken", "chilli paneer", "crab masala", "egg biryani", "egg fried rice", "kadai paneer", "paneer biryani", "paneer butter masala", "paneer tikka salad", "peanut chikki", "prawn curry"]
THAT_DISH_GOES = """
    skip the {d} | leave out the {d} | hold the {d} | omit the {d} | exclude the {d} | remove the {d} | drop the {d} | cancel the {d} | scrap the {d} | take out the {d} | take the {d} out
    leave the {d} out | leave the {d} off | forget the {d} | I don't want the {d} | I don't want the {d} anymore | actually, skip the {d} | skip the {d} please | skip my {d}
    without the {d} | not the {d} | no {d} | no {d} please | everything except the {d} | anything but the {d} | all but the {d} | minus the {d} | let's skip the {d} | I'll skip the {d}
    we can skip the {d} | please leave out the {d} | don't add the {d} | don't include the {d} | don't order the {d} | I'd rather not have the {d} | ditch the {d} | lose the {d} | not {d}
    avoid the {d}"""


@pytest.mark.parametrize("form", _all(THAT_DISH_GOES))
def test_a_dish_that_goes_is_no_rule_about_its_ingredient(form):
    """"Skip the butter chicken" made the rule "no dairy". Only "no egg biryani" stays "a biryani without egg": the menu has others."""
    for dish in NAMED_AFTER_IT:
        reads = _reads(form.format(d=dish))
        if form in ("no {d}", "no {d} please") and dish in ("egg biryani", "egg fried rice", "crab masala"):
            assert reads[0].allergens
            continue
        assert not any(r.allergens or r.unchecked for r in reads), dish
        assert dish in (reads[0].target_reference, *reads[0].avoid_dishes), dish


# ------------------------------------------------------------------- what must stay as it is

@pytest.mark.parametrize(("text", "intent"), [
    ("cancel my last order", "cancel_order"), ("cancel order", "cancel_order"), ("the second one", "order_food"), ("make it 50", "change_quantity"), ("how is the dosa?", "ask_info"),
    ("track the order", "track_order"), ("the dosa is not removed", "leave_as_is"), ("don't remove the dosa", "leave_as_is"),
])
def test_other_sentences_with_these_words_mean_what_they_meant(text, intent):
    assert _reads(text)[0].intent == intent


@pytest.mark.anyio
@pytest.mark.parametrize(("text", "cart"), [
    ("I changed my mind about the dosa, remove it", "1 lemon rice"), ("my friend doesn't want the dosa, make it a medu vada", "1 medu vada, 1 lemon rice"), ("never mind the dosa, make the lemon rice two", None),
    ("leave the dosa", "1 masala dosa, 1 lemon rice"), ("I love the dosa, don't remove it", "1 masala dosa, 1 lemon rice"),
])
async def test_what_follows_belongs_to_the_same_dish(app, text, cart):  # noqa: F811
    """"I changed my mind about the dosa, remove it" took the dosa out, and then "it" was the next dish."""
    there, reply = await _chat(app, "a masala dosa and a lemon rice from Chaat Hub 1", text)
    assert "lemon rice" in there and (cart is None or there == cart), reply


@pytest.mark.parametrize(("text", "now", "number"), [
    ("two for us please", 1, 2), ("I don't need three, two is fine", 3, 2), ("we're only two", 3, 2), ("one for me", 1, None), ("two or three", 1, None), ("200 rupees", 1, None), ("in 20 minutes", 1, None),
    ("the 2nd one", 1, None), ("4.5 stars", 1, None), ("99 of them", 1, None),
])
def test_a_number_that_can_be_portions(text, now, number):
    assert portions_meant(text, now) == number


@pytest.mark.anyio
async def test_a_number_nobody_understood_is_asked_about(app):  # noqa: F811
    """"Two for us please" got "Sorry, I didn't understand that". Now Genie asks, and a yes means the number, never the order."""
    cart, reply = await _chat(app, "a masala dosa from Chaat Hub 1", "two for us please")
    assert cart == "1 masala dosa" and "Do you want 2 × Masala Dosa (Combo)? (yes/no)" in reply
    cart, reply = await _chat(app, "a masala dosa from Chaat Hub 1", "two for us please", "yes")
    assert cart == "2 masala dosa" and "Shall I place it?" in reply
    cart, reply = await _chat(app, "a masala dosa from Chaat Hub 1", "two for us please", "no")
    assert cart == "1 masala dosa" and "Shall I place it?" in reply


@pytest.mark.anyio
async def test_a_remark_does_not_push_a_question_away(app):  # noqa: F811
    """For an hour "I like the masala dosa" got a question of its own, and the lemon rice that the limit had stopped was forgotten. The long
    random conversations found it (`evals/made_up_talks.py`)."""
    cart, reply = await _chat(app, "a masala dosa from Chaat Hub 1", "and add a lemon rice, total under 500", "I like the masala dosa")
    assert cart == "1 masala dosa" and "It's in your cart already" in reply and "a new limit?" in reply
    cart, reply = await _chat(app, "a masala dosa from Chaat Hub 1", "and add a lemon rice, total under 500", "I like the masala dosa", "forget the limit")
    assert cart == "1 masala dosa, 1 lemon rice", reply


@pytest.mark.anyio
async def test_the_peanuts_are_not_lost_in_a_chat(app):  # noqa: F811
    cart, reply = await _chat(app, "a lemon rice from Chaat Hub 1 with the peanuts removed")
    assert not cart and "Noted for this order: no peanuts" in reply and "contains peanuts, so I haven't added it" in reply
