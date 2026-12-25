"""Is a command in a message really a request?

"Cancel my order" is one. These use the same words and are none, so they may not change anything:

    "don't cancel my order"                            no     the opposite is wanted
    "cancel my order. Actually, don't"                 no     the last word counts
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
LATER_ON = (r"(?:later(?: on)?|tomorrow(?: (?:morning|afternoon|evening|night))?|afterwards|next (?:time|week|month|weekend)|some other time|(?:on |next )(?:mon|tues|wednes|thurs|fri|satur|sun)day|"
            r"(?:after|in) (?:a|some|\d+) (?:while|time|hours?|min(?:ute)?s?))")
_LATER = re.compile(rf"\b{LATER_ON}\b")
_AT_A_TIME = re.compile(r"\b(?:at|after|by) \d{1,2}(?:[:.]\d\d)?(?: ?(?:pm|am|o'clock))?\b(?! ?(?:min|rs|rupee))")  # "cancel my order at 8"
_LATER_FIRST = re.compile(  # "tomorrow, make it two": the time stands in front of the command, with nothing else in between
    rf"\W*(?:(?:ok|okay|and|but|please|so|then|also|maybe|only) )*{LATER_ON}\W+(?:(?:please|can|could|would|will|you|i|we|want|would like|need|like|to|let's|just|i'll|i'd|we'll|i will|should)\b\W*)*")
_DOUBT = re.compile(r"\b(?:maybe|perhaps|possibly|probably|not sure|don't know|i guess|i suppose|i think|or not)\b")

_GETS_SOMETHING = re.compile(r"mak|doubl|swap|swit|replac|exchang|substitut|chang")

# A condition: "cancel it if it's late", "cancel it when the rider is lost".
_IF_ANYWAY = r"if|unless|in case|provided|as long as|assuming|suppose|depending on|in the event|on (?:the )?condition"
_IF = re.compile(rf"\b(?<!even )(?<!care )(?<!matter )(?<!problem )(?:(?P<sure>{_IF_ANYWAY})|when|whenever|(?<!at )once(?! more| again)|until|till|as soon as|"
                 r"should (?:it|they|the (?:food|order|delivery|kitchen|restaurant)|anything|something))\b")
_OR_ELSE = re.compile(r"\b(?:otherwise|or else)\W*(?:please )?$")  # "bring it by 8, otherwise cancel my order"
# Some conditions only sound polite ("if possible"), and one is checked anyway: whether the kitchen has started. They must be
# complete: "if you can" is polite, "if you can't deliver by 8" is a condition, and so is "if it is late".
_WHO = r"(?:it|that|this|you|we|i|they|he|she|the (?:kitchen|restaurant|food|order|chef|cook)|my (?:food|order))"
_NOT = r"(?:(?: is| are| am| has| have| had| did| do| does)?(?: still)?(?:n't| not)|(?:'s|'re|'m|'ve)(?: still)? not)"
_STARTED = (r"(?:start\w*|begun|prepar\w*|cook\w*|made|making|left|gone|dispatched|shipped|out|on (?:the|its|their) way)"
            r"(?: (?:on|with|to|it|that|this|them|cook\w*|prepar\w*|mak(?:e|ing)|(?:my|the) (?:food|order)|yet|already|now))*")
_WHEN = r"(?:if|when(?:ever)?|as soon as)"
_NICELY = "|".join((
    rf"{_WHEN}(?: at all)?(?: (?:it|that|this)(?:'s| is)?)?(?: still| at all)? (?:possible|feasible|allowed|ok|okay|fine|all ?right|cool|convenient|no (?:problem|trouble|bother))"
    r"(?: (?:with|for|by) (?:you|them|everyone))?",
    rf"{_WHEN} (?:you|i|we|one) (?:still |just )?(?:can|could|may|might)(?!'| not)(?: (?:still|please|do (?:it|that|this|so)|manage(?: (?:it|that))?|cancel(?: (?:it|that|this|(?:my|the) order))?))*",
    r"if (?:it|that|this|(?:my|the) order) (?:can|could) (?:still )?be (?:done|cancell?ed|changed|cleared|removed)",
    r"if (?:i|we|you)(?:'m|'re| am| are) (?:still )?(?:allowed|able)(?: to)?",
    r"if (?:you|they) (?:(?:don't|do not|wouldn't|would not) mind|like|want|wish|please|would|will|agree)|if (?:it|that|this) (?:makes sense|helps|works)(?: for you)?",
    r"(?:if|when(?:ever)?) you (?:have|get|find) (?:a )?(?:chance|moment|minute|second|time)|when(?:ever)? you(?:'re| are) ready",
    rf"(?:if|as long as|provided)(?: {_WHO})?{_NOT} (?:already )?too late(?: (?:yet|already|now|for (?:it|that|this)))*",
    r"(?:if|as long as|provided) (?:there(?:'s| is)|we have|you have|i have) (?:still )?(?:enough )?time(?: left)?",
    rf"(?:if|as long as|provided)(?: {_WHO})?{_NOT}(?: (?:already|yet|even|actually|been|being))* {_STARTED}|(?:if|as long as) (?:nobody|no one)(?:'s| has)? (?:already )?{_STARTED}",
    rf"unless {_WHO}(?:'s|'re|'ve| is| are| has| have)?(?: (?:already|been|being|now))* (?:too late(?: already| now)?|{_STARTED})",
    r"if (?:you|it|they) (?:haven't|hasn't|have not|has not)(?: already| yet)?(?: been)?(?: done(?: (?:it|that|so))?| cancell?ed(?: it)?)?(?: already| yet)?",
))
# For a change of the cart, one more is checked anyway: whether the restaurant has the dish.
_IF_THERE = "|".join((
    r"if (?:(?:it|that|this|they|one|those|these)(?:'s|'re| is| are)? )?(?:still )?(?:available|there|in stock|on the menu|open)",
    r"if (?:they|you|we|it)(?:'ve)? (?:still |also )?(?:have|has|got|sells?|serves?|makes?|do|does|offers?|find|see)(?: [a-z]+){0,4}",
    r"if there(?:'s|'re| is| are)(?: still| also)? (?:one|any|some|something|another|an?)(?! (?:[a-z]+ )?(?:discount|offers?|deal|coupon|delay|problem|issue|queue)\b)(?: [a-z]+){0,3}",
))
_COMPLETE = r"(?=\s*(?:$|[,.;!?)]|(?:and|but|then|or|please|pls|thanks|thank you|genie|otherwise)\b))"
_THE_COMMAND_NEXT = r"[\s,]*(?:(?:please|then|just|also|and|could|can|would|will|you|i|we|genie|want|need|like|to|let's|go ahead|'d)\b[\s,]*)*"
_POLITE = (re.compile(rf"(?:{_NICELY}){_COMPLETE}"), re.compile(rf"(?:{_NICELY}){_THE_COMMAND_NEXT}"))
_POLITE_OR_THERE = (re.compile(rf"(?:{_NICELY}|{_IF_THERE}){_COMPLETE}"), re.compile(rf"(?:{_NICELY}|{_IF_THERE}){_THE_COMMAND_NEXT}"))

# "Cancel my order. Actually, don't." The last word counts, and it is a no.
_KEEP_IT = (r"(?:keep|leave) (?:it|them|that|this|everything|things|(?:the|my) (?:order|cart|food))"
            r"(?: (?:as (?:it|they|that) (?:is|are|was|were)|as is|alone|like (?:that|this)|unchanged|there|in|then|after all|instead|active|going))*")
_BACK = re.compile(
    r"(?<![\w'])(?<!n't )(?<!not )(?<!never )(?<!and )(?:(?:don't|do not)(?: (?:do|cancel|clear|remove|delete|change|touch|swap|add|order|buy|make|place) (?:it|that|this|them|anything|(?:my|the) order))?|"
    r"never ?mind(?: (?:it|that|this|me|all that))?|forget (?:it|that|this|everything|(?:all )?about (?:it|that|this)|(?:what )?i (?:just )?(?:said|asked|wrote)(?: (?:it|that|anything))?)|"
    r"(?:scratch|strike|ignore|disregard) (?:that|this|it|me|what i (?:just )?(?:said|wrote)|my (?:last )?(?:message|request))|(?:i(?:'ve| have)? )?(?:just )?changed? my mind|"
    rf"(?P<keep>{_KEEP_IT})|(?:just |only )?(?:kidding|joking|testing)|i take (?:it|that) back|let (?:it|them|that) (?:be|stay))"
    r"(?=\s*(?:$|[,.;!)]|(?:and|but|then|please|pls|thanks|sorry|instead|genie)\b))")
_WAIT = (r"(?:no|nope|nah|stop|(?:wait|hold on|hang on)(?: (?:a|one|1) (?:sec|second|minute|min|moment|bit|while))?|not (?:really|now|yet|anymore|any more)|"
         r"(?:maybe|perhaps|probably|better|rather|or) not|on second thoughts?)")
_WAIT_AT_THE_END = re.compile(  # but not "I can't wait" or "too long to wait"
    r"(?<![\w'])(?<!n't )(?<!not )(?<!to )(?<!an )(?<!a )(?<!the )(?<!this )(?<!long )(?<!and )(?<!i )(?<!say )(?<!says )(?<!said )(?<!is )(?<!with )"
    rf"{_WAIT}(?:[\s,.!]+(?:{_WAIT}|actually|sorry|please|thanks|thank you|oh|ok|okay|genie))*[\s,.!]*$")
_ONLY_SOUNDS = re.compile(r"\W*(?:(?:oh|ok|okay|hmm+|um+|well|so|and|but|yes|yeah|no|wait|actually|sorry|please|genie|just|then|now|oops)\b\W*)*")
_ALL_OF_IT = re.compile(r"\b(?:never ?mind|forget (?:it|that|everything|all|i)|ignore (?:that|me|this|my)|disregard|changed? my mind|scratch that|kidding|joking)\b"
                        rf"[^,.;!]*(?:[\s,.;!-]+(?:(?:so|please|just|and) )*(?:{_KEEP_IT}|don't|do not|no))*[\s.!]*$", re.IGNORECASE)
_ONLY_A_DOUBT = re.compile(r"\W*(?:(?:maybe|perhaps|possibly|probably|not sure|i'm not sure|i don't know|i guess|i suppose|i think|or not)\b\W*)+", re.IGNORECASE)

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
    taken_back: bool = False


def all_taken_back(text: str) -> bool:
    """"Add a dosa and remove the vada. Never mind": this is about everything the message said."""
    return bool(_ALL_OF_IT.search(text))


def only_a_doubt(text: str) -> bool:
    """"Cancel my order, I guess": the last words belong to the command, and they make it unclear."""
    return bool(_ONLY_A_DOUBT.fullmatch(text))


_HESITATES = re.compile(r"\b(?:no|nope|wait|actually|sorry|oops|hmm+|uh|oh|ah|but)\W*$")  # "cancel my order. No wait, I changed my mind"


def _only_says_why(back: re.Match[str], before: str) -> bool:
    """"Cancel my order, I changed my mind" gives a reason. After "add a dosa", the same words take the dosa back."""
    first = _VERB.search(before)
    return bool(first) and "my mind" in back.group() and first.lastgroup in ("cancel", "clear", "edit") and not _HESITATES.search(before)


def _refuses_another(back: re.Match[str], before: str) -> bool:
    """"Clear my cart, but don't cancel the order" is one wish and one refusal, and takes nothing back."""
    refused = _VERB.search(back.group())
    return bool(refused) and refused.lastgroup in ("cancel", "clear") and all(verb.lastgroup != refused.lastgroup for verb in _VERB.finditer(before))


def _taken_back(body: str) -> Held | None:
    """"Cancel my order. Actually, don't." What was said before is not wanted any more. What comes after it may be."""
    for back in [*_BACK.finditer(body), *_WAIT_AT_THE_END.finditer(body)]:
        before = body[:back.start()]
        if _ONLY_SOUNDS.fullmatch(before) or _refuses_another(back, before) or _only_says_why(back, before) or back.lastgroup == "keep" and not any(v.lastgroup != "buy" for v in _VERB.finditer(before)):
            continue  # "keep it" takes back a change, but it goes well with a new dish
        cancels = next((verb for verb in _VERB.finditer(before) if verb.lastgroup == "cancel"), None)
        return Held("no", _is_about(before, cancels) if cancels else "cart", before, body[back.end():].strip(" ,.;:!"), taken_back=True)
    return None


def _is_about(body: str, verb: re.Match[str]) -> Literal["order", "cart"]:
    """"Cancel it" and "cancel my order" mean an order that was placed. "Cancel the dosa" does not."""
    before, after = body[:verb.start()], body[verb.end():]
    names_it = re.search(r"\b(?:orders?|delivery)\b", after) or re.search(r"\b(?:orders?|delivery)\b[^,.;!?]*$", before)
    return "order" if verb.lastgroup == "cancel" and (names_it or _PLACED.match(after)) else "cart"


def _depends(body: str, verb: re.Match[str], final: bool) -> bool:
    """Does this command wait for something to happen?"""
    if final and _OR_ELSE.search(body[:verb.start()]):
        return True
    at_the_end, in_front = _POLITE if final else _POLITE_OR_THERE
    for word in _IF.finditer(body):
        if at_the_end.match(body, word.start()) or word.start() < verb.start() and in_front.fullmatch(body, word.start(), verb.start()):
            continue
        if word["sure"] or final and not re.search(r"[,.;!] *\w", body[verb.end():word.start()]):  # "cancel it, I'll order again when I'm home"
            return True
    return False


ANOTHER_SCRIPT = re.compile(r"[^\W\d_a-z\u00c0-\u024f]", re.IGNORECASE)  # "cancel my order नहीं": the word that can't be read may turn it around


def held_back(body: str) -> Held | None:
    """The first command in this text that is no request, or None if there is no such command."""
    if _UNDO.search(body):
        return Held("undo", "cart", body)
    back = _taken_back(body)
    if back:
        return back
    complaint = _ASKED_FOR.search(body)
    if complaint:  # "you added a dosa, I didn't ask for it", "no more dosas"
        return Held("no", "cart", complaint.group())
    for verb in _VERB.finditer(body):
        kind, before, after = verb.lastgroup, body[:verb.start()], body[verb.end():]
        placed = kind == "cancel" and bool(re.search(r"\b(?:orders?|delivery)\b", after) or re.search(r"\b(?:orders?|delivery)\b[^,.;!?]*$", before))
        about = _is_about(body, verb)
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
        if _PERHAPS.search(before) or later and not limit or _LATER_FIRST.fullmatch(before):
            return Held("maybe", about, body)
        if final and (_AT_A_TIME.search(after) or _DOUBT.search(body) or ANOTHER_SCRIPT.search(body)):
            return Held("maybe", about, body)
        if _depends(body, verb, final):
            return Held("if", about, body)
    return None


def _is_asked_for(verb: str, before: str) -> bool:
    """"Cancel", "please cancel", "I want to cancel": yes. "Cancelled", "how to cancel", "I will cancel", "should you cancel": no."""
    if verb not in ("cancel", "call off", "abort", "clear", "empty", "reset") and not re.fullmatch(r"start (?:over|again|afresh|fresh|from scratch)", verb):
        return False
    return bool(_WISHES.search(before)) or not _NO_WISH.search(before)
