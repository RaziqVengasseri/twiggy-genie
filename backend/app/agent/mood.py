"""Is a command in a message really a request?

"Cancel my order" is one. These use the same words and are none, so they may not change anything:

    "don't cancel my order"                            no     the opposite is wanted
    "cancel my order if it takes too long"             if     Genie cannot wait for something to happen
    "I might cancel my order", "clear the cart later"  maybe  nothing is decided yet
    "undo that"                                        undo   Genie keeps no earlier version of a cart

The parser looks here before it reads any command. It is the same principle as for a "yes" (answers.py): what changes
something needs clear words, and what cannot be undone needs the clearest ones. For cancelling an order and for emptying the
cart, the words in front of the verb must therefore ask for it. For all other changes it is enough that they do not forbid it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

Why = Literal["no", "if", "maybe", "undo"]
_DONE = r"(?:s|ed|ing)?"
_MAKE_IT = (r"mak(?:e|ing) (?:it|that|this|them|(?:the|my) [a-z ]+?)(?= (?:\d+|one|two|three|four|five|six|double|large|regular|small|big|bigger|"
            r"an? |the )\b)")
_VERB = re.compile(
    rf"\b(?:(?P<cancel>cancel(?:s|l?ed|l?ing)?|call{_DONE} off|abort{_DONE})|"
    rf"(?P<clear>clear{_DONE}|empt(?:y|ies|ied|ying)|start{_DONE} (?:over|again|afresh|fresh|from scratch)|reset(?:s|ting)?)|"
    rf"(?P<edit>remov(?:e|es|ed|ing)|delet(?:e|es|ed|ing)|drop(?:s|ped|ping)?|scrap(?:s|ped|ping)?|discard{_DONE}|get(?:s|ting)? rid of|"
    rf"(?:take|taking|took|throw|throwing) (?:(?:it|that|this|them|the|my|[a-z]+) ){{0,4}}?(?:out|off|away)|swap(?:s|ped|ping)?|replac(?:e|es|ed|ing)|"
    rf"switch(?:es|ed|ing)?|exchang(?:e|ed|ing)|substitut(?:e|ed|ing)|chang(?:e|es|ed|ing)|doubl(?:e|ed|ing)|touch(?:es|ed|ing)?|{_MAKE_IT})|"
    r"(?P<buy>add(?:s|ed|ing)?|order(?:s|ed|ing)?|buy(?:s|ing)?|bought|book(?:ed|ing)?|get(?:ting)?|plac(?:e|ed|ing)|check(?:ing)? ?out|"
    r"proceed(?:ing)?|go(?:ing)? ahead|confirm(?:ed|ing)?|finali[sz](?:e|ed|ing)))\b"
    r"(?! (?:(?:the|my|our|this|that|any|spending|order|price|total) )*(?:limit|budget|cap)\b)")  # limits have their own rules
_PLACED = re.compile(r"[^.!?;]*?\b(?:orders?|delivery)\b|\s*(?:(?:it|that|this|anything|please|yet|now)\b[\s.,!]*)*$")

# "don't", "I don't want you to", "no need to", "I never said": straight in front of the verb.
_REFUSED = re.compile(
    r"\b(?:don't|(?:(?:do|does|did|will|would|should|must) )?(?<!can )(?<!if )not|never|no need|no|needn't|mustn't|shouldn't|won't|wouldn't|(?<!you )didn't|(?<!you )haven't|without|instead of|rather than)"
    r"(?: (?:ever|even|you|me|us|to|that|please|just|yet|actually|really|dare|be|go|and|want(?:ed)?|wish|need|have|like|mean|meant|intend|plan|ask(?:ed)?|"
    r"tell|told|say|said|sure|think|i|we|should|try|start|quite|any|a|order(?:ed)? or|add or|remove or|change or|cancel or|clear or))*\s+$")
_STOP = re.compile(r"\bstop(?: (?:please|just|now))*\s+$")  # "stop adding dosas"
_ASKED_FOR = re.compile(
    r"\b(?:didn't|did not|never) (?:want(?:ed)?|need(?:ed)?|ask(?:ed)? for|request(?:ed)?|choose|chose|pick(?:ed)?|mean|meant) "
    r"(?:it|that|this|them|(?:the|a|an|any|this|that) [a-z ]+)|\bno (?:more|additional)\b(?! (?:than|spic|expensive|onion|garlic))[^,.;!?]*")
_UNDO = re.compile(r"\b(?:undo|revert)\b|\bput (?:it|that|them) back\b|\btake (?:it|that) back\b")
_IF_IT_HAS = re.compile(r"\b(?:if|when|as long as|provided) (?:it|this|that|they|these|those) (?:has|have|contains?|includes?)\b")  # "add it if it has cheese"

# Words that make the verb a request, and words after which it is none ("how to cancel", "I cancel", "he will cancel").
_WISHES = re.compile(
    r"(?:\b(?:want(?:ed)?|need(?:ed)?|like|love|wish|have|prefer|decided|ask(?:ing|ed)?|tell(?:ing)?|told|request(?:ing|ed)?)(?: (?:you|genie))? to|"
    r"\byou (?:can|could|may|should|must|have to|need to|better)|\blet me|\blet's|\blet us)(?: (?:please|just|now|also|quickly))*\s*$")
_PASSIVE_WISH = re.compile(  # "I want my order cancelled"
    r"(?:\b(?:i|we)(?:'d| would)? (?:want|need|like)|(?:^|[,.;!] ?|\bplease )(?:get|have)) (?:my|the|this|that|our) (?:\w+ )?order (?:to be )?$")
_NO_WISH = re.compile(
    r"(?:\b(?:i|we|you|he|she|they|who|which|to|will|would|shall|should|can|could|may|might|must|do|does|did|of|about|for|a|an|any|every|another|no|"
    r"not|or|if|when|unless|before|after|until|till|almost|nearly|ever|never|nobody|be|by|is|was|are|were|has|have|had|been|being|gonna|maybe|perhaps|"
    r"the|my|his|her|their)|'ll|'d|'m|'re|'ve|n't)\s*$")
_PERHAPS = re.compile(
    r"(?:(?<!you )\b(?:might|may)|\b(?:was|were) (?:just )?(?:going|about) to|\b(?:thinking (?:of|about)|considering|planning to)|"
    r"\b(?:maybe|perhaps) (?:i|we) (?:should|will|could|can)|\bi wonder (?:if|whether) (?:i|we) should)(?: (?:just|also|probably|even|rather))*\s*$")
_LATER = re.compile(r"\b(?:later|tomorrow|afterwards|next time|some other time|(?:after|in) (?:a|some|\d+) (?:while|time|hours?|min(?:ute)?s?))\b")

_GETS_SOMETHING = re.compile(r"mak|doubl|swap|swit|replac|exchang|substitut|chang")

# A condition. Some only sound polite, and some are checked anyway: whether the kitchen has started, or whether a dish is there.
_IF = re.compile(r"\b(?:if|unless|in case|provided|as long as|assuming|suppose|when|whenever|once|until|till|as soon as)\b")
_WHO = r"(?:it|that|this|you|we|i|they|he|she|there|the (?:kitchen|restaurant|food|order|chef)|my (?:food|order))"
_FINE = re.compile(
    rf"\b(?:if|when|whenever|once|as soon as|unless)(?: {_WHO}(?:'s|'re|'ve)?)?(?: (?:is|are|at all|still|not|yet|already|too|all|also|please|just|has|have|hasn't|"
    r"haven't|isn't|aren't|did|didn't|don't|been|being))* "
    r"(?:possible|ok|okay|fine|right|alright|allowed|late|available|open|necessary|needed|can|could|may|like|want|wish|mind|agree|ready|sure|"
    r"start\w*|begun|prepar\w*|cook\w*|made|making|left|gone|dispatched|delivered|so|makes sense|helps|works)\b"
    r"|\bif (?:there(?:'s| is| are)|they have|you have|you find|you see)\b|\bif (?:so|not|any(?:thing)?)\b")

# A new request after the refused one: "don't remove the dosa, add an idli". After "and", only another kind of request is new:
# "don't clear the cart and start over" refuses both.
_NEW_START = re.compile(
    r"(?:\s*[,.;:!]\s*|(?<!\bor)(?<!\bnor)(?<!\bto)(?<!\bnot)(?<!\byou)(?<!\bmy)(?<!\bthe)(?<!\bthis)(?<!\bthat)\s+)"
    r"(?:(?:but|and|so|then|just|only|instead|rather|please|also|now|ok|okay|yes)\s+)*"
    r"(?=(?:add|get me|give me|order (?:a|an|one|two|three|the|some|me|\d+)|show me|track|i want|i need|i'd like|i'll have|i'll take|make (?:it|that)|"
    r"check ?out|place (?:the|my|an|it|this))\b)")


@dataclass(frozen=True)
class Held:
    """A command that is no request: why, what it is about, its own words, and what the message says besides."""
    why: Why
    about: Literal["order", "cart"]
    words: str
    rest: str = ""
    buys: bool = False


def held_back(body: str) -> Held | None:
    """The first command in this text that is no request, or None if there is no such command."""
    if _UNDO.search(body):
        return Held("undo", "cart", body)
    complaint = _ASKED_FOR.search(body)
    if complaint:  # "you added a dosa, I didn't ask for it", "no more dosas"
        return Held("no", "cart", complaint.group())
    for verb in _VERB.finditer(body):
        kind, before, after = verb.lastgroup, body[:verb.start()], body[verb.end():]
        placed = kind == "cancel" and bool(re.search(r"\b(?:orders?|delivery)\b", after) or re.search(r"\b(?:orders?|delivery)\b[^,.;!?]*$", before))
        about: Literal["order", "cart"] = "order" if placed or kind == "cancel" and _PLACED.match(after) else "cart"
        refused = _REFUSED.search(before) or (_STOP.search(before) if verb.group().endswith("ing") else None)
        if refused:
            new = _NEW_START.search(body, verb.end())
            rest = f"{before[:refused.start()]} {body[new.end():] if new else ''}".strip(" ,.;:!")
            return Held("no", about, body[refused.start():new.start() if new else None], rest, buys=kind == "buy")
        if kind == "buy":
            if _IF_IT_HAS.search(body):
                return Held("if", about, body)
            continue
        final = kind == "clear" or placed
        if final and not (_is_asked_for(verb.group(), before) or _PASSIVE_WISH.search(before)):
            return Held("maybe", about, body)
        later = _LATER.search(after)
        limit = later and re.match(r"in \d+ min", later.group()) and _GETS_SOMETHING.match(verb.group())  # "make it two in 30 minutes"
        if _PERHAPS.search(before) or later and not limit:
            return Held("maybe", about, body)
        condition = _IF.search(_FINE.sub(" ", body))
        if condition and (final or condition.group() in ("if", "unless", "in case", "provided", "as long as", "assuming", "suppose")):
            return Held("if", about, body)
    return None


def _is_asked_for(verb: str, before: str) -> bool:
    """"Cancel", "please cancel", "I want to cancel": yes. "Cancelled", "how to cancel", "I will cancel", "should you cancel": no."""
    if verb not in ("cancel", "call off", "abort", "clear", "empty", "reset") and not re.fullmatch(r"start (?:over|again|afresh|fresh|from scratch)", verb):
        return False
    return bool(_WISHES.search(before)) or not _NO_WISH.search(before)
