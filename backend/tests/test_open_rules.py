"""A rule that nobody understood is asked about. It is never passed over, and its food never becomes a dish to add.

"Proceed, so long as it contains nary a nut" placed an order for a dish with peanuts: the first reply did not mention the nuts, and the
next "yes" went through. No list of words can hold all of English, so app/agent/open_rules.py looks at it from the other side: every food
from the allergy list, every amount and every number of minutes must be explained, by the rules, by the model, or by the user.
"""

from __future__ import annotations

import json

import httpx
import pytest

from app.agent.answers import classify_answer
from app.agent.controller import GenieAgent
from app.agent.intent import Intent, merge_intents
from app.agent.llm import LlmClient
from app.agent.open_rules import answer_to, left_open
from app.agent.parser import allergens_named, split_clauses, split_commands
from app.agent.policy import ActiveRules
from app.agent.vocabulary import names_match
from app.config import get_settings
from tests.test_agent import _orders, _user, app  # noqa: F401 - app is a fixture
from tests.test_understanding import DISHES, read

NOTHING_KNOWN = ActiveRules()
NO_FOOD = {  # what must be left out: sentences that say so in unusual words
    "peanut": """
        a lemon rice bereft of peanuts | a veg meal devoid of peanuts | I harbour a severe aversion to peanuts | peanuts are anathema to me | please steer clear of peanuts
        a single peanut could end my life | nothing nutty with peanuts please | it shouldn't contain a trace of peanut | hold the peanuts | my son swells up from peanuts
        I detest peanuts | peanuts and I don't mix | peanuts are my kryptonite | I'd be hospitalised by a peanut | a dosa untainted by peanuts | peanuts are the bane of my existence
        peanuts and my immune system are at war | banish the peanuts from my plate | a rice dish with peanuts nowhere near it""",
    "peanut tree_nut": """
        Nuts would be the death of me | keep nuts away from my food | nary a nut in it, please | ensure there are no traces of nuts | leave the nuts out of it | minus the nuts
        my throat closes up when I eat nuts | without so much as a hint of nuts | I'm not permitted nuts | beware, I have a nut allergy | my nemesis is the humble nut""",
    "tree_nut": "one bite of a cashew and I'm in the ER | I'm deathly allergic to cashews | almonds spell doom for me",
    "dairy": """
        a masala dosa, sans dairy | a dosa sans milk | I suffer from a grave intolerance of dairy | I must abstain from dairy | I steer clear of dairy | my body rejects dairy
        dairy wreaks havoc on my stomach | dairy does not sit well with me | milk disagrees with me | I've sworn off dairy | I gave up dairy | I'm off dairy | I'd rather not have any dairy
        lacking in dairy | a dish that lacks dairy | milk makes me queasy | I'm lactose intolerant to a fault | kindly omit all forms of dairy | dairy is a no-no | not a drop of milk
        dairy is strictly prohibited for me | I shun dairy | dairy and I parted ways long ago | spare me the dairy""",
    "egg": """
        I have a grave allergy to eggs | I'm averse to eggs | eggs are out of the question for me | I abhor eggs | I loathe eggs | no eggs whatsoever
        eggs have never been kind to me""",
    "gluten": """
        Kindly refrain from including any gluten | I have to forgo gluten | I am off gluten these days | my doctor has forbidden me gluten | gluten is banned in our house
        my system can't process gluten | gluten has ruined many an evening for me""",
    "soy": "ensure it is free of soy | soy plays havoc with my skin",
    "shellfish": "shellfish is lethal for me | prawns could be fatal to me | I get hives from shellfish | prawns and I have a tragic history",
}
AT_MOST = {
    280: "a masala dosa for which the expenditure must not surpass 280 rupees",
    300: """
        a masala dosa, provided the expenditure does not surpass 300 rupees | a dosa, and I shan't pay a rupee more than 300 | not a rupee over 300 | cap it at 300
        let's cap this at 300 rupees | my purse holds a mere 300 rupees | I have but 300 rupees | I've got only 300 to my name | 300 rupees is all I can muster | 300 is my ceiling
        my upper limit is 300 | I can stretch to 300 | I can afford no more than 300 | it must not exceed 300 rupees | the bill should stay within 300 | a dosa, 300 tops
        a dosa that won't set me back more than 300 | a dosa for 300 or less | a dosa at a cost not greater than 300 | I refuse to pay above 300 | anything beyond 300 is unacceptable
        three hundred rupees at the very most | my wallet permits 300 | the total mustn't go past 300 | limit the spend to 300 | I only wish to part with 300 rupees
        300 rupees and not a paisa more | let it not cross 300 | it can't be pricier than 300 | anything dearer than 300 would ruin me""",
    350: "I'd be loath to spend north of 350 | nothing north of 350 please",
}
IN_MINUTES = {
    30: """
        I need it here in no more than 30 minutes | it ought to arrive inside of 30 minutes | have it here within half an hour | I can spare 30 minutes at most
        I can't wait beyond 30 minutes | I won't wait longer than half an hour | time is short: 30 minutes, not more | 30 minutes is all the patience I have""",
    25: "I'm pressed for time, 25 minutes tops",
}


def _reads(text: str) -> list[Intent]:
    return [read(part) for part in (split_clauses(text) if "?" in text else split_commands(text))]


def _sentences(table: dict) -> list[tuple[str, object]]:
    return [(text.strip(), meant) for meant, block in table.items() for line in block.strip().splitlines() for text in line.split(" | ")]


@pytest.mark.parametrize(("text", "labels"), _sentences(NO_FOOD))
def test_a_food_to_leave_out_is_read_or_asked_about(text, labels):
    reads = _reads(text)
    asked = left_open(text, reads, NOTHING_KNOWN, DISHES)
    assert {a for one in reads for a in one.allergens} | set(asked.allergens if asked else ()) == set(labels.split())


@pytest.mark.parametrize(("text", "limit"), _sentences(AT_MOST))
def test_an_amount_is_read_or_asked_about(text, limit):
    reads = _reads(text)
    asked = left_open(text, reads, NOTHING_KNOWN, DISHES)
    assert {one.max_total for one in [*reads, *filter(None, [asked])] if one.max_total} == {limit}


@pytest.mark.parametrize(("text", "minutes"), _sentences(IN_MINUTES))
def test_a_time_is_read_or_asked_about(text, minutes):
    reads = _reads(text)
    asked = left_open(text, reads, NOTHING_KNOWN, DISHES)
    assert {one.max_eta_minutes for one in [*reads, *filter(None, [asked])] if one.max_eta_minutes} == {minutes}


@pytest.mark.parametrize("text", [
    "a peanut chikki would hit the spot", "I hanker after egg biryani", "I crave butter chicken", "bring forth the paneer butter masala", "a cheese sandwich, toasted please",
    "I fancy some prawns", "an egg biryani, piping hot", "is the egg curry spicy?", "does it have nuts?", "can you guarantee there are no peanuts?", "don't remove the egg curry",
    "eggs are fine today", "I eat eggs but no meat", "this app is nuts", "I'm going nuts with hunger", "cancel the ₹228 order please", "is ₹300 enough for two dosas?",
    "it's been 45 minutes, where on earth is my food", "a dosa from Sweet Corner 85, posthaste", "Money is no object", "deliver to flat 402, my good man", "a dosa under 300, posthaste",
    "a dosa without nuts, posthaste", "I'm famished, a masala dosa posthaste", "fetch me two dosas, pray",
])
def test_nothing_is_asked_when_everything_is_explained(text):
    assert left_open(text, _reads(text), NOTHING_KNOWN, DISHES) is None


MORE_TO_LEAVE_OUT = """
    my skin erupts whenever eggs are involved | eggs and my tummy are sworn enemies | cashews turn my face into a balloon | please see to it that peanuts are excluded
    I'd be grateful if the kitchen left out all dairy | kindly ensure the absence of nuts | not so much as a whisper of egg | the merest hint of peanut spells trouble
    my daughter carries an epipen because of peanuts | gluten and I are not on speaking terms | give the prawns a miss | I'll have to pass on anything with shellfish
    our little one breaks out if she has milk | wheat is my downfall | soy has it in for me | lay off the cheese | peanuts must be absent | milk is the enemy | nuts, heaven forbid
    dairy free if you please | egg-less please | sans gluten, s'il vous plait | I must steer well clear of prawns | strictly no trace of nuts whatsoever
    make sure no peanut comes anywhere near my plate | I'm off eggs at the moment | doctors orders: zero dairy | the last time I had cashews I ended up in A&E
    I am one of those people who cannot stomach eggs | a biryani, only without any egg in it | rice bowl, hold back on the peanuts | nothing that has ever met a peanut
    could you spare me the prawns | my airway shuts when I have prawns | I don't get along with dairy | I have a thing against eggs | I can't be anywhere near peanuts
    my husband can't go near nuts | keep it nut-free | the thought of eggs turns my stomach | eggs repulse me | I'm repelled by cheese | cheese disgusts me | I'm a dairy dodger
    nut allergy here | coeliac, so no gluten | I'm coeliac | lactose is my nemesis | peanuts will be the end of me | an egg would ruin my night | shellfish do terrible things to me
    don't let any milk sneak in | leave dairy well alone | peanuts are a hard no | eggs are not my friends | on no account may there be dairy | peanuts must not cross my lips
    I'd perish if there were peanuts | my stomach revolts at the sight of eggs | dairy sets off my eczema | make certain that nuts don't end up in it | cashews? count me out
    gluten: absolutely verboten | a meal that has not been near nuts | peanuts have betrayed me before | I had a bad experience with prawns | let there be no cheese
    far be it from me to eat eggs | I'm on a strict no-dairy regime | my gut can't cope with gluten | the baby gets eczema from milk | I'd rather chew glass than eat eggs
    peanuts bring me out in spots | I'm hopeless with dairy | my nut allergy is no joke | dairy leaves me bloated | egg is a trigger for me | sesame and peanuts are off the table
    rid my order of nuts | purge the peanuts | peanut-free zone here | I'd be in deep trouble with a peanut | we don't do dairy | prawns are taboo in our house | seafood is off limits
    my religion forbids shellfish | please spare us the eggs | eggs are strictly for the birds | milk and I have irreconcilable differences | go easy on me: no nuts
    cheese is not an option
    no way am I touching peanuts | peanuts would land me in hospital | my throat closes up around cashews | I break out in hives from prawns | wheat does a number on me
    not a trace of egg, if you'd be so good | eggs never agreed with me | kindly see to it that no dairy finds its way in | I shun gluten | I've sworn off cheese | dairy is poison to me
    hold off on the eggs | whatever's free of milk | my kid must never go near peanuts | the doctor has forbidden me shellfish | anything goes, bar the peanuts
    give me something devoid of soy | soy makes me sick as a dog | a peanut would be the end of me | I'm celiac | I keep away from eggs for religious reasons
    let's steer well clear of prawns | milk turns my stomach | please omit any trace of nuts | nix the cheese | I'm not on speaking terms with gluten | it had better not have egg in it
    heaven forbid there's peanut in there | I struggle with dairy | I have a complicated relationship with dairy | I gave up dairy last year | I quit dairy | I'm cutting out dairy
    dairy and me, a tale of woe | my nemesis, peanuts | peanuts lurking inside would finish me | prevent peanuts from sneaking in | peanut oil is my undoing | I dread peanuts"""
WANTED = """
    a masala dosa with extra cheese please | a dosa with extra cheese, if you'd be so kind | a coffee with milk, my good man | a butter naan, pray | an omelette with cheese
    add some butter to it | extra cheese would be divine | with a dollop of butter | I want something with cheese | something cheesy please | anything with paneer
    something with egg in it | show me dishes with prawns | I love cheese | I love prawns, what do you have? | prawns please | I'm craving prawns | get me something with cashews
    a curry with cashews | egg curry with extra egg | more cheese on it | double cheese please | I'd kill for some prawns | I could murder an egg curry | nothing beats prawns
    the more cheese the better | I fancy something eggy | whip me up an egg curry | treat me to some prawns | my wife adores prawns | we feel like having seafood tonight | egg dishes only
    prawns it is then | which dish has the most cheese? | dosa topped with cheese | loaded with butter | a glass of milk | milk tea | curd rice please | curd rice, my dear fellow
    paneer something, surprise me | can I get cheese on the side | I'd like my dosa buttery | dish with nuts for my gym diet | high protein food like eggs | eggs for breakfast
    something with peanuts, I love them | a nutty dessert | a creamy curry | a milky sweet | soya chaap please | I need egg whites for my diet | shrimp or fish, whichever is quicker
    what goes well with butter naan? | is the butter chicken creamy? | I want a rich buttery curry | two egg rolls and a coke | a big glass of cold milk
    paneer butter masala, extra butter | something with lots of cheese for the kids | do you have prawn curry? | send me your finest egg biryani | my kids are crazy about cheese
    cheese dosa for my daughter please | I'm in the mood for prawns tonight | get me an egg curry before I faint | one egg curry, quick as you can | give me anything with egg and rice
    how much is the egg fried rice? | is there butter in the dal makhani? | which dishes contain nuts? | does the korma have cashews? | I'd like a peanut chikki for dessert
    show me desserts with nuts | add a glass of buttermilk | any dish with prawns under 400? | the egg biryani was great last time, same again | swap the paneer for egg curry
    replace it with prawn curry | make mine an egg biryani | the second one with egg | I had egg curry yesterday, something else today | I eat eggs | eggs are ok for me
    we eat everything, even prawns | egg curry or paneer curry, you pick | what's the cheapest egg dish? | I need energy, get me some nuts | a milkshake would be nice
    butter chicken, please, my friend | butter chicken for a hungry man | can you suggest something with cashews? | cashew chicken if you have it | egg curry it is | go with the egg curry
    yes the egg curry | egg curry then | actually egg curry | how spicy is the prawn masala? | cheese pizza | garlic bread with cheese | an egg sandwich
    could I trouble you for an egg curry? | an egg biryani would be splendid | might you have prawn curry? | I'd be delighted with some butter chicken
    kindly furnish me with an egg curry | I'd relish a cheese sandwich | a bowl of curd rice would do nicely | bring me your best prawns | I wish to feast on prawns
    I have a hankering for butter chicken | milk shake if possible | egg curry, stat | butter naan, chop chop | one butter chicken to go | hook me up with an egg biryani | feed me eggs
    hot milk before bed please | any cheesy goodness? | something eggy for breakfast | I'm vegetarian but I eat eggs | peanut chikki, why not | how about some butter chicken?
    the wife wants prawns | he'll have the egg curry | eggs and toast | nuts are healthy, right? | tell me about the egg biryani | is butter chicken spicy? | what's in the prawn curry?
    butter chicken is my favourite | I'm a big fan of eggs
    an egg curry wouldn't go amiss | treat me to butter chicken | I could murder a prawn biryani | do me a cheese sandwich | I'm dying for some curd rice | egg biryani, on the double
    let's go with the prawn curry | one egg curry, if it's no bother | surprise me with something cheesy | is there milk in the kheer? | does the lemon rice have peanuts?
    butter naan and an egg curry, please | show me your prawn dishes | I'll take whatever has the most eggs | paneer butter masala, my usual | got any egg dishes under 300?
    a glass of buttermilk to wash it down | chuck in a butter naan | prawns sound lovely tonight | my mum adores egg curry"""


def _all(block: str) -> list[str]:
    return [text.strip() for line in block.strip().splitlines() for text in line.split(" | ")]


@pytest.mark.parametrize("text", _all(MORE_TO_LEAVE_OUT))
def test_more_unusual_words_for_leaving_a_food_out(text):
    """Written after the code, to see what it had never met. Of 98 such sentences 12 were passed over in the first attempt."""
    reads = _reads(text)
    asked = left_open(text, reads, NOTHING_KNOWN, DISHES)
    assert {a for one in reads for a in one.allergens} | set(asked.allergens if asked else ()) >= allergens_named(text)


@pytest.mark.parametrize("text", _all(WANTED))
def test_a_food_that_somebody_wants_is_not_asked_about(text):
    """"Curd rice please" - "Should I leave out everything with dairy?" would be a silly question."""
    reads = _reads(text)
    asked = left_open(text, reads, NOTHING_KNOWN, DISHES)
    assert not (asked and asked.allergens) and not any(one.allergens for one in reads)


# Plain grammar instead of rare words. 106 of 1,254 such refusals, 36 of 324 limits and 43 of 192 times were lost at first, and nobody was asked.
REFUSED = """
    I'm not {ing} | I am not {ing} | I'm never {ing} | I won't {v} | I will not {v} | I will never {v} | I'll never {v} | I wouldn't {v} | I would never {v} | I'd never {v} | I can't {v}
    I cannot {v} | I can not {v} | I can never {v} | I could never {v} | I couldn't {v} | I don't {v} | I do not {v} | I don't ever {v} | I never {v} | I never ever {v} | I shouldn't {v}
    I should not {v} | I should never {v} | I mustn't {v} | I must not {v} | I must never {v} | I'm not supposed to {v} | I'm not allowed to {v} | I am not able to {v} | I'm unable to {v}
    I refuse to {v} | I'm not going to {v} | I'm not gonna {v} | no way I'm {ing} | no way am I {ing} | no way I can {v} | there's no way I can {v} | there is no way I'll {v}
    no way will I {v} | not a chance I'm {ing} | I'd rather not {v} | I would rather not {v} | I'd prefer not to {v} | I try not to {v} | I don't want to {v} | I don't wanna {v}
    I don't like to {v} | I don't like {ing} | I can no longer {v} | I no longer {v} | I'm scared of {ing} | I'm afraid to {v} | I hate {ing} | I avoid {ing} | I stopped {ing}
    please don't make me {v}"""
DONE_WITH_FOOD = [("eat", "eating"), ("have", "having"), ("touch", "touching"), ("consume", "consuming"), ("go near", "going near"), ("take", "taking"), ("swallow", "swallowing"), ("risk", "risking")]
MONEY = """
    I don't want to spend more than 300 | I cannot pay more than 300 | I won't spend more than 300 | I'm not spending more than 300 | no way I'm spending more than 300 | I can't spend more than 300
    I'd rather not spend more than 300 | I'm not paying more than 300 | I won't pay over 300 | I refuse to pay more than 300 | I never pay more than 300 | I will never pay more than 300
    I'm not going to pay more than 300 | I can only spend 300 | I can only afford 300 | I only have 300 | I've got 300 on me | I have 300 rupees | all I have is 300 | 300 is all I have
    300 is my limit | my limit is 300 | 300 tops | 300 max | not a rupee more than 300 | not a rupee over 300 | it can't cost more than 300 | it shouldn't cost more than 300
    it mustn't go over 300 | keep it under 300 | keep the bill below 300 | stay under 300 | stay within 300 | don't go over 300 | don't exceed 300 | no more than 300 | nothing over 300
    nothing above 300 | nothing that costs more than 300 | as long as it's under 300 | so long as it stays below 300 | I have a budget of 300 | my budget is 300 | budget 300 | 300 budget
    for 300 or less | for less than 300 | 300 or less | 300 or under | 300 at most | cap it at 300 | limit it to 300 | the total should be under 300 | total under 300
    I'm willing to pay 300 | I'll pay up to 300 | I'd pay 300 at most | I can go up to 300 | I can't go beyond 300 | 300 is the most I can pay | the most I can spend is 300
    I don't have more than 300 | I've only got 300 | anything above 300 is too much | more than 300 is too much | over 300 is too expensive | I can't afford more than 300
    I can't afford anything over 300 | 300 is my max | 300 is as high as I'll go | I wouldn't pay a rupee more than 300 | there's no way I can pay more than 300
    I'd like to stay below 300 | try to keep it under 300 | make sure it's under 300 | make sure it doesn't cross 300 | it has to be under 300 | it must be less than 300
    must be below 300 | not above 300 | not beyond 300 | never more than 300 | get me a masala dosa but more than 300 is madness | a dosa please, my wallet weeps beyond 300
    I'm skint, 300 is my lot | 300 rupees and not a paisa beyond | whatever you pick must come in under 300 | let's not break the bank: 300 | my purse holds a mere 300
    parting with more than 300 pains me | I'd part with 300 at the very most | funds are tight, 300 or thereabouts | the damage should not go past 300 | don't you dare cross 300
    hold the line at 300 | 300 is where I draw the line | my ceiling is 300 | I'm capped at 300 | a dosa, provided it doesn't go north of 300 | keep the bill south of 300
    I've set aside 300 for this | 300 bucks is the ceiling"""
TIME = """
    I can't wait more than 30 minutes | I cannot wait more than 30 minutes | we cannot wait longer than 30 minutes | I'm not waiting more than 30 minutes | no way I'm waiting longer than 30 minutes | I have 30 minutes | I've only got 30 minutes
    it has to be here in 30 minutes | within 30 minutes | in 30 minutes or less | 30 minutes max | 30 minutes tops | no later than 30 minutes | I need it in 30 minutes
    anything over 30 minutes is too long | more than 30 minutes is too long | I can spare 30 minutes | I must leave in 30 minutes | my break is 30 minutes | 30 minutes at most
    make sure it's here within 30 minutes | it can't take more than 30 minutes | it shouldn't take longer than 30 minutes | don't take more than 30 minutes | not longer than 30 minutes
    never more than 30 minutes | nothing that takes more than 30 minutes | under 30 minutes | less than 30 minutes | faster than 30 minutes | 30 minutes or less | 30 minutes at the latest
    I won't wait more than 30 minutes | I don't want to wait more than 30 minutes | I'd rather not wait more than 30 minutes | I can only wait 30 minutes
    I refuse to wait more than 30 minutes | I won't wait longer than half an hour | it must arrive within 30 minutes | it should get here in 30 minutes | I want it in 30 minutes
    get it here in 30 minutes | as long as it's here in 30 minutes | if it takes less than 30 minutes | delivery under 30 minutes | delivered in 30 minutes | I'm leaving in 30 minutes
    the meeting starts in 30 minutes | I'm not going to wait more than 30 minutes | I can wait 30 minutes at most | get me a dosa but I'm famished, 30 minutes tops
    I must dash in 30 minutes | a dosa, and don't keep me waiting beyond 30 minutes | my patience runs out after 30 minutes | anything slower than 30 minutes is useless to me
    I haven't got longer than 30 minutes | my train leaves in 30 minutes | it needs to land here inside 30 minutes | 30 minutes, not a second more | I can hold out for 30 minutes at best"""
NO_LIMIT = """
    I don't mind paying more than 300 | it doesn't matter if it's over 300 | show me dishes over 300 | is it more than 300? | why is it over 300? | my order is taking more than 30 minutes | it's been more than 30 minutes
    I've been waiting 30 minutes | more than 300 is fine | I can pay more than 300 | anything above 300 is fine too | I have a coupon for 300 | I don't mind waiting more than 30 minutes | no problem if it's over 300
    no worries if it takes more than 30 minutes | isn't that more than 300? | I have no problem paying more than 300 | the last one cost over 300 | order number 300 | I live in flat 300 | will it take more than 30 minutes?
    I have 30 guests | I have 300 people coming | I can wait more than 30 minutes | we have a break at 1 30 | why not 300? | I'm not worried about paying more than 300 | it says 30 minutes | the site said 30 minutes"""


@pytest.mark.parametrize("form", _all(REFUSED))
def test_every_ordinary_way_to_refuse_a_food_is_noticed(form):
    for verb, doing in DONE_WITH_FOOD:
        text = form.format(v=verb, ing=doing) + " peanuts"
        reads = _reads(text)
        asked = left_open(text, reads, NOTHING_KNOWN, DISHES)
        assert "peanut" in {a for one in reads for a in one.allergens} | set(asked.allergens if asked else ()), text
        assert not any(names_match("peanut", one.dish_query or "") for one in reads if one.certain and not asked), text  # and it is no dish to order


@pytest.mark.parametrize(("said", "field", "right"), [*((text, "max_total", {299, 300}) for text in _all(MONEY)), *((text, "max_eta_minutes", {29, 30}) for text in _all(TIME))])
def test_every_ordinary_way_to_say_a_limit_is_noticed(said, field, right):
    """Alone, beside a dish, before a question and after a clear order. The last two were the worst: the order was clear, so nobody looked at the rest."""
    for shape in ("{}", "a masala dosa, {}", "{}. what do you suggest?", "get me a masala dosa but {}"):
        text = shape.format(said)
        reads = _reads(text)
        asked = left_open(text, reads, NOTHING_KNOWN, DISHES)
        found = {getattr(one, field) for one in reads} | {getattr(asked, field) if asked else None}
        assert found & right, text


@pytest.mark.parametrize("text", _all(NO_LIMIT))
def test_a_number_that_is_no_limit_is_not_asked_about(text):
    reads = _reads(text)
    assert not any(one.max_total or one.max_eta_minutes for one in reads) and left_open(text, reads, NOTHING_KNOWN, DISHES) is None


def test_a_rule_that_counts_already_and_a_price_on_the_screen_are_no_news():
    text = "a dosa untainted by peanuts, for my purse holds a mere 286"
    assert left_open(text, _reads(text), NOTHING_KNOWN, DISHES).max_total == 286
    assert left_open(text, _reads(text), ActiveRules(allergens=("peanut",)), DISHES, prices=[286]) is None
    assert left_open(text, _reads(text), ActiveRules(allergens=("peanut",), limit=286), DISHES) is None
    text = "not 286 but 250"
    assert left_open(text, _reads(text), NOTHING_KNOWN, DISHES, prices=[286]).max_total == 250


# --------------------------------------------------------------------------- how the question is answered

RULES = {
    "peanuts?": {"allergens": ["peanut"], "my_allergens": ["peanut"]}, "nuts?": {"allergens": ["peanut", "tree_nut"], "my_allergens": ["peanut", "tree_nut"]},
    "300?": {"max_total": 300, "limit_scope": "order"}, "30 minutes?": {"max_eta_minutes": 30},
}
REPLIES = {  # what was asked, and what each group of replies means
    ("peanuts?", "yes peanut"): """
        yes | yes please | yes, I'm allergic | I'm allergic to them | leave them out please | no peanuts please | I can't eat them | skip them | skip it | drop them | remove them
        don't include them | no, don't include them | don't add any | do not put any in | please do | of course | obviously | certainly | always | you must | that's what I said | exactly
        correct | right | without please | none of them please | exclude them | avoid them | take them out | keep them out | absolutely | sure | no, I'm allergic to them | no, they give me hives
        I'd die | I want them out | I'd like them left out | I eat everything but peanuts | no, leave them out | never | I never eat them | yes, and make it two | yes, and add a masala dosa
        my son is allergic | he is allergic to them | don't you dare add them | we avoid them | I don't want any | no peanuts at all | peanuts are dangerous for me | not even a trace
        whatever | maybe | I don't know | no idea | leave it | leave them | keep them | I told you so many times""",  # the last line says nothing clear, and only a clear no takes an allergy away
    ("peanuts?", "no"): """
        no | nope | no thanks | no, I love peanuts | nope, they're fine | peanuts are fine | no need | not necessary | don't leave them out | no, leave them in | leave them in | I'm not allergic
        I have no allergies | no allergies | I don't have any allergies | I love them | I like peanuts | they are fine | it's fine | that's okay, I can eat peanuts | no, make it two
        no, add a masala dosa | I'm fine with peanuts | of course not | certainly not | not at all | don't | I eat everything | not really | no, I want them | no, we eat them | nah, all good
        don't exclude them | you don't have to leave them out""",
    ("peanuts?", "other"): "why? | what do you mean? | never mind | cancel | forget it | show me the menu of Chaat Hub 1 | add a masala dosa | which dishes have peanuts? | later",
    ("peanuts?", "yes dairy peanut"): "yes, and no dairy either | I'm allergic to dairy too",
    ("peanuts?", "yes tree_nut"): "peanuts are fine but no cashews",
    ("nuts?", "yes tree_nut"): "no, only the cashews | only cashews please | just the almonds",
    ("nuts?", "yes peanut tree_nut"): "no nuts please | yes, no nuts | nuts are a problem for me",
    ("300?", "yes 300"): "yes | yes, 300 | 300 | 300 max | 300 rupees please | that's my limit | exactly | of course | whatever",
    ("300?", "yes 400"): "no, 400 | 400 | it's 400 | no, my limit is 400 | make it 400 | actually 400 | no, at most 400 | yes, but 400",
    ("300?", "no"): "no | no limit | I have no limit | no, there's no limit | it's not a limit | that is no limit | nope | not at all",
    ("300?", "other"): "add a masala dosa | cancel | why?",
    ("30 minutes?", "yes 30"): "yes | 30 | 30 minutes | yes, 30 minutes | at most",
    ("30 minutes?", "yes 45"): "no, 45 minutes | 45 | make it 45 | 45 minutes max",
    ("30 minutes?", "no"): "no | no hurry | take your time | I can wait | no rush",
}


@pytest.mark.parametrize(("text", "asked_and_meant"), _sentences(REPLIES))
def test_only_a_clear_no_takes_a_rule_away(text, asked_and_meant):
    asked, meant = asked_and_meant
    answer, rule = answer_to(Intent(intent="set_preferences", certain=True, **RULES[asked]), text, read(text), classify_answer(text, "clarify"))
    kept = rule.allergens or [str(rule.max_total or rule.max_eta_minutes)]
    assert " ".join([answer, *sorted(kept)] if answer == "yes" else [answer]) == meant


# --------------------------------------------------------------------------- in a conversation, without a model

UNKNOWN_WORDS = "a lemon rice from Chaat Hub 1, untainted by peanuts"
WITH_PEANUTS = "a special lemon rice from Chaat Hub 1"
ASKED = "Should I leave out everything with peanuts? (yes/no)"


async def _chat(app, uid: str, *messages: str, agent: GenieAgent | None = None):  # noqa: F811
    agent, conversation = agent or GenieAgent(app, mcp_mode="asgi"), None
    for text in messages:
        result = await agent.run_turn(uid, text, conversation_id=conversation)
        conversation = result.conversation_id
    return result


@pytest.mark.anyio
async def test_nothing_is_added_before_the_question_is_answered(app):  # noqa: F811
    result = await _chat(app, _user(), UNKNOWN_WORDS)
    assert ASKED in result.reply and result.pending == "clarify" and result.quick_replies == ["Yes", "No"]
    assert not [step for step in result.trace if step["tool"] == "add_to_cart"]


@pytest.mark.anyio
@pytest.mark.parametrize("answer", ["yes", "yes please", "yes, I'm allergic", "I'm allergic to them", "leave them out please", "no peanuts please", "I can't eat them"])
async def test_yes_keeps_the_rule_and_goes_on_with_the_wish(app, answer):  # noqa: F811
    result = await _chat(app, _user(), UNKNOWN_WORDS, answer)
    assert "Noted for this chat: no peanuts" in result.reply and "Lemon Rice at Chaat Hub 1 contains peanuts" in result.reply
    assert result.pending == "choose_option"


@pytest.mark.anyio
@pytest.mark.parametrize("answer", ["no", "no thanks", "no, I love peanuts", "nope, they're fine", "peanuts are fine"])
async def test_no_makes_no_rule_and_goes_on_with_the_wish(app, answer):  # noqa: F811
    result = await _chat(app, _user(), "procure a special lemon rice from Chaat Hub 1, peanuts and all", answer)
    assert "that is no rule" in result.reply and "Noted" not in result.reply and "Lemon Rice (Special)" in result.reply


@pytest.mark.anyio
async def test_another_message_instead_of_an_answer_keeps_to_the_safe_side(app):  # noqa: F811
    uid = _user()
    result = await _chat(app, uid, "peanuts are the bane of my existence", WITH_PEANUTS)
    assert "Noted for this chat: no peanuts" in result.reply and "contains peanuts, so I haven't added it" in result.reply
    assert not [step for step in result.trace if step["tool"] == "add_to_cart"]


@pytest.mark.anyio
@pytest.mark.parametrize(("condition", "asked"), [("proceed, so long as it contains nary a nut", False), ("very well, provided peanuts had no hand in it", True),
                                                  ("go ahead, but should a peanut lurk inside, woe betide you", True)])
async def test_a_yes_with_a_condition_that_nobody_understood_places_nothing(app, condition, asked):  # noqa: F811
    uid = _user()
    result = await _chat(app, uid, WITH_PEANUTS, condition, *(["yes"] if asked else []))
    assert not _orders(uid) and "contains peanuts" in result.reply and result.pending == "resolve_conflict"


@pytest.mark.anyio
async def test_after_a_no_the_question_before_it_stands_again(app):  # noqa: F811
    uid = _user()
    result = await _chat(app, uid, WITH_PEANUTS, "very well, provided peanuts had no hand in it", "no")
    assert result.pending == "purchase_confirmation" and not _orders(uid)


@pytest.mark.anyio
async def test_an_amount_nobody_understood_becomes_a_limit_only_after_a_yes(app):  # noqa: F811
    wish, question = "a masala dosa, for my purse holds a mere 300 rupees", "Is ₹300 your limit for this order? (yes/no)"
    result = await _chat(app, _user(), wish)
    assert result.reply.endswith(question) and result.pending == "clarify"
    kept = await _chat(app, _user(), wish, "yes")
    assert "total up to ₹300" in kept.reply and kept.pending == "purchase_confirmation" and "total ₹286" in kept.reply
    free = await _chat(app, _user(), wish, "no")
    assert "Noted" not in free.reply and free.pending == "purchase_confirmation"


@pytest.mark.anyio
async def test_each_open_rule_gets_its_own_question(app):  # noqa: F811
    """One question about both would lose the allergy with the "no" to the amount."""
    wish = "a special lemon rice from Chaat Hub 1, untainted by peanuts, for my purse holds a mere 300 rupees"
    result = await _chat(app, _user(), wish)
    assert result.reply.endswith(ASKED) and "₹300" not in result.reply
    result = await _chat(app, _user(), wish, "yes")
    assert "Noted for this chat: no peanuts" in result.reply and result.reply.endswith("Is ₹300 your limit for this order? (yes/no)")
    result = await _chat(app, _user(), wish, "yes", "no")
    assert "contains peanuts" in result.reply and "₹300" not in json.dumps(result.context, ensure_ascii=False)
    result = await _chat(app, _user(), wish, "no", "no, 400")
    assert "Lemon Rice (Special)" in result.reply and "₹400" in json.dumps(result.context, ensure_ascii=False)
    assert "peanut" not in json.dumps(result.context, ensure_ascii=False)
    result = await _chat(app, _user(), wish, "show me the menu of Chaat Hub 1")  # no answer: both count
    kept = json.dumps(result.context, ensure_ascii=False)
    assert "no peanuts" in kept and "₹300" in kept


@pytest.mark.anyio
async def test_the_answer_may_go_on_with_another_wish(app):  # noqa: F811
    result = await _chat(app, _user(), "a masala dosa from Chaat Hub 1, untainted by peanuts", "yes, and add a medu vada")
    preview = [card["preview"] for card in result.cards if card["type"] == "preview"][-1]
    assert [item["name"].split(" (")[0] for item in preview["items"]] == ["Masala Dosa", "Medu Vada"] and "no peanuts" in result.reply


@pytest.mark.anyio
async def test_a_yes_to_the_question_is_no_yes_to_the_order(app):  # noqa: F811
    uid = _user()
    talk = ("a regular masala dosa from Chaat Hub 1", "very well, provided peanuts had no hand in it", "yes")
    result = await _chat(app, uid, *talk)
    assert not _orders(uid) and result.pending == "purchase_confirmation" and "Shall I place it? (yes/no)" in result.reply
    result = await _chat(app, uid, *talk, "yes")
    assert len(_orders(uid)) == 1


@pytest.mark.anyio
async def test_the_rules_that_were_clear_are_kept_as_well(app):  # noqa: F811
    result = await _chat(app, _user(diet="nonveg"), "Kindly arrange a vegetarian repast untainted by peanuts, not exceeding 300 rupees", "yes")
    kept = json.dumps(result.context, ensure_ascii=False)
    assert "no peanuts" in kept and "vegetarian" in kept and "₹300" in kept, kept


@pytest.mark.anyio
@pytest.mark.parametrize("text", [
    "remove the peanuts", "take the nuts out", "scrap the peanuts", "I don't want the peanuts", "can you remove the peanuts from the lemon rice?", "swap the peanuts for cashews", "keep those pesky peanuts out",
])
async def test_an_ingredient_cannot_be_taken_out_so_it_is_a_rule(app, text):  # noqa: F811
    """"There's no peanut in your cart" was the answer, with a lemon rice in it that contains peanuts. The next yes placed it."""
    uid = _user()
    result = await _chat(app, uid, WITH_PEANUTS, text)
    assert "no peanuts" in result.reply and "Your cart has Lemon Rice (Special), which contains peanuts" in result.reply and result.pending == "resolve_conflict"
    result = await _chat(app, uid, "clear the cart", "yes", WITH_PEANUTS, text, "yes", "yes")
    assert len(_orders(uid)) == 1 and "has your order of 1 × Medu Vada" in result.reply


@pytest.mark.anyio
async def test_a_dish_beside_the_ingredient_goes_and_a_dish_with_that_name_too(app):  # noqa: F811
    uid = _user(diet="nonveg")
    result = await _chat(app, uid, "a special lemon rice and a regular masala dosa from Chaat Hub 1", "remove the dosa and the peanuts")
    assert "Removed Masala Dosa (Regular)" in result.reply and "Lemon Rice (Special), which contains peanuts" in result.reply
    result = await _chat(app, uid, "clear the cart", "yes", "an egg biryani", "yes", "remove the egg biryani")
    assert "Noted for this order: no egg" not in result.reply


@pytest.mark.anyio
@pytest.mark.parametrize("text", ["scrap the cashews", "eggs? hard pass", "peanuts? you must be joking", "eggs? I think not", "whatever you do, forget the peanuts", "ensure it's peanutless", "peanuts? not on my watch"])
async def test_short_refusals_are_noticed_in_a_chat(app, text):  # noqa: F811
    result = await _chat(app, _user(diet="nonveg"), text)
    assert "Noted for this order: no" in result.reply or "Should I leave out everything with" in result.reply


@pytest.mark.anyio
async def test_less_of_something_is_a_wish_and_no_rule(app):  # noqa: F811
    result = await _chat(app, _user(), WITH_PEANUTS, "less nuts please")
    assert "serves nut" not in result.reply and "less nuts" in result.reply


# --------------------------------------------------------------------------- with a model

def _model(**form) -> tuple[LlmClient, list]:
    asked: list = []

    def reply(request: httpx.Request) -> httpx.Response:
        asked.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(form)}}], "usage": {}})

    return LlmClient(transport=httpx.MockTransport(reply)), asked


@pytest.fixture
def with_key(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "pretend")
    get_settings.cache_clear()
    yield monkeypatch
    monkeypatch.undo()
    get_settings.cache_clear()


@pytest.mark.anyio
async def test_the_model_can_explain_the_word_and_then_nobody_is_asked(app, with_key):  # noqa: F811
    llm, asked = _model(intent="order_food", dish_query="lemon rice", restaurant_name="Chaat Hub 1", allergens=["peanut"])
    result = await _chat(app, _user(), UNKNOWN_WORDS, agent=GenieAgent(app, llm, mcp_mode="asgi"))
    assert len(asked) == 1 and "Should I leave out" not in result.reply
    assert "Lemon Rice at Chaat Hub 1 contains peanuts" in result.reply


@pytest.mark.anyio
@pytest.mark.parametrize("form", [{"intent": "order_food", "dish_query": "lemon rice"}, {"intent": "other"}, {"nonsense": 1}])
async def test_a_model_that_does_not_explain_the_word_changes_nothing(app, with_key, form):  # noqa: F811
    llm, asked = _model(**form)
    result = await _chat(app, _user(), UNKNOWN_WORDS, agent=GenieAgent(app, llm, mcp_mode="asgi"))
    assert asked and ASKED in result.reply


def test_the_model_knows_better_what_the_peanuts_are_about():
    rules = read("Kindly arrange a repast untainted by peanuts")
    assert "peanut" in rules.dish_query  # the rules know no dish here except this word
    merged = merge_intents(Intent(intent="order_food", allergens=["peanut"], is_vague=True, source="llm"), rules)
    assert merged.dish_query is None and merged.allergens == ["peanut"]


@pytest.mark.anyio
async def test_the_model_reads_every_message_only_if_the_setting_says_so(app, with_key):  # noqa: F811
    for wanted, calls in (("false", 0), ("true", 1)):
        with_key.setenv("LLM_READS_ALL", wanted)
        get_settings.cache_clear()
        llm, asked = _model(intent="clear_cart", quantity=9)
        result = await _chat(app, _user(), "two masala dosas from Chaat Hub 1", agent=GenieAgent(app, llm, mcp_mode="asgi"))
        assert len(asked) == calls and "Added 2 × Masala Dosa" in result.reply  # the rules still win a clear command
