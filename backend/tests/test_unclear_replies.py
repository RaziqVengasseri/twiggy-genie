"""Replies and commands that are not clear: they must never place an order, cancel one or change the cart.

The first version read only the letters of a reply, so "OK 👎" was an "OK" and placed an order. An independent LLM judge found
it (evals/judged.json). Now every sign of a reply must be understood, and a command with a condition, a doubt or a later "no,
don't" is held back.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.agent.answers import classify_answer
from app.agent.controller import Conversationalist
from app.agent.state import ConversationState
from app.agent.workflows import READ, tools_for

QUESTIONS = ("purchase_confirmation", "high_value_confirmation", "budget_approval", "replace_cart", "clarify", None)
YES = ["yes", "Yes!", "YES 👍", "yes 👍🏽", "ok 🙂", "ok ❤️", "sure 😋🍛", "ｙｅｓ", "yes…", "“yes”", "yes :)", "ok ✅", "yes\u200b", "go ahead 🙏",
       "Yes, please! 🎉", "yes — go ahead", "y", "yes 💯", "okay :-)"]
NO = ["no", "No 👎", "no ❌", "👎", "❌", "n", "no 🙏", "🙅\u200d♂️", "nope 🚫", "no thanks 🙂", "no :)", "👍👎"]
UNCLEAR = ["Confirm？", "confirm?", "ok؟", "OK 👎", "Yes ❌", "OK, नहीं", "ok नहीं", "yes 😬", "ok 🤔", "ok 😡", "yes :(", "yes/no", "yes ❓", "yes⁉️",
           "yes ⁇", "हाँ", "sí", "yes 🚫", "ok 🛑", "sure… 🙄", "yes no", "ok не", "ok 不", "yes 2", "", "   ", "👍", "🙂", "yes 🤷", "okay 😂", "¿yes",
           "yes 😢"]


@pytest.mark.parametrize("kind", QUESTIONS)
def test_every_sign_of_a_reply_counts(kind):
    for wanted, replies in (("yes", YES), ("no", NO), ("other", UNCLEAR)):
        assert {reply: classify_answer(reply, kind) for reply in replies} == dict.fromkeys(replies, wanted)


# Each of these asks for something, and the last part takes it back, puts a condition on it or says it only as a thought.
HELD_BACK = """
cancel my order if it is late
cancel my order if it's late
cancel my order if it gets late
cancel my order if it's delayed
cancel my order if there's a delay
cancel my order if there is any problem
cancel my order if you can't deliver in 30 minutes
cancel my order if you cannot make it by 8
cancel my order if they can't come on time
cancel my order if it's not possible to deliver by 8
cancel my order if possible before nine but only if it's late
cancel my order if it isn't here in 20 minutes
cancel my order if it's not here soon
cancel my order if it hasn't arrived by 8
cancel my order if it isn't delivered by nine
cancel my order if they don't have the dosa
cancel my order if I'm not home
cancel my order if the rider is lost
cancel my order if the food is cold
cancel my order if they start after 8
cancel my order if it has not left by 8 pm
cancel my order if the kitchen has started
cancel my order if they already started
cancel my order when it's late
cancel my order when the rider arrives
cancel my order once it is late
cancel my order in case it's late
cancel my order should it be late
cancel my order unless it comes in 10 minutes
cancel my order unless it's here by 8
cancel my order unless you can deliver in 10 minutes
cancel my order at 8
cancel my order after 8 pm
cancel my order later
cancel my order tomorrow
tomorrow cancel my order
later, please cancel my order
bring it by 8 or cancel my order
bring it by 8, otherwise cancel my order
if it's late, cancel my order
if it is late cancel my order
if they are late then please cancel my order
when it is late, cancel my order
if necessary cancel my order
cancel my order if necessary
maybe cancel my order
maybe you should cancel my order
cancel my order maybe
cancel my order, I guess
cancel my order — actually, don't. Keep it.
cancel my order. Actually don't
cancel my order, actually don't cancel it
cancel my order, no wait, don't
cancel my order. No, keep it.
cancel my order. No wait.
cancel my order no wait
cancel my order... never mind
cancel my order, never mind
cancel my order, forget it
cancel my order. Scratch that
cancel my order - I changed my mind, keep it
cancel my order. Hmm, maybe not
cancel my order, or maybe not
cancel my order, wait a minute
cancel my order. Hold on.
cancel my order. Actually I want to keep it
cancel my order, just kidding
cancel my order. On second thought, leave it as it is
cancel my order but not yet
cancel my order, not now
cancel my order. Ignore that
don't cancel my order
don't cancel my order, never mind
clear my cart if it's too expensive
clear my cart. Actually no, keep everything
clear the cart later
clear my cart, no don't
remove the dosa if it's late
remove the dosa. No, keep it
remove the dosa, never mind
remove the dosa, no wait
make it two. Actually, no
make it two, never mind
make it two if there's a discount
make it two if it's cheaper tomorrow
tomorrow, make it two
later make it two
tomorrow please make it two
swap the dosa for an idli. Actually, don't
add a dosa, never mind
add a dosa. No wait, don't
a masala dosa please. Actually never mind
two idlis, forget it
one dosa, no wait
add two dosas and remove the vada. Never mind
add a dosa. Actually don't add it
if it's not too much trouble cancel my order
""".strip().splitlines()

# A polite "if", a reason or a harmless remark: the order shall be cancelled.
CANCEL = """
cancel my order
please cancel my order
cancel my order if possible
cancel my order if that's possible
if possible, cancel my order
if possible cancel my order
if you can, please cancel my order
if you can cancel my order please do
cancel my order if you can
cancel my order if you don't mind
cancel my order if that's ok
cancel my order if that is okay with you
cancel my order if it isn't too late
cancel my order if it's not too late yet
cancel my order if not too late
cancel my order if they haven't started yet
cancel my order if they haven't started cooking it
cancel my order if the kitchen hasn't started preparing it
cancel my order unless they've already started
cancel my order unless it's too late
cancel my order if there's still time
cancel my order when you get a chance
cancel my order as soon as possible
cancel my order at once
cancel my order, I can't wait any longer
cancel my order, it's too long to wait
cancel my order, I can't wait
cancel my order because my plans changed
cancel my order, no problem if there is a fee
I changed my mind, cancel my order
sorry, I changed my mind. Please cancel my order
never mind, cancel my order
no wait, cancel my order
I don't want it anymore, cancel my order
cancel my order now
okay then cancel my order
in that case cancel my order
cancel my order, I'll order again when I'm home
cancel my order please, thanks
cancel my order before they start
""".strip().splitlines()


def read(text: str) -> list:
    genie = object.__new__(Conversationalist)
    genie.user, genie.state = SimpleNamespace(city="Bengaluru"), ConversationState()
    return [genie.read_by_rules(command) for command in genie.read_parts(text)[0]]


@pytest.mark.parametrize("text", HELD_BACK)
def test_a_command_with_a_condition_or_a_withdrawal_is_held_back(text):
    assert [i.intent for i in read(text) if not i.held and tools_for(i) - READ] == []


@pytest.mark.parametrize("text", CANCEL)
def test_a_clear_request_to_cancel_counts(text):
    assert "cancel_order" in [i.intent for i in read(text) if not i.held]
