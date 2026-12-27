"""The rule parser: reads a message into an `Intent` without a model.

It looks for word patterns (verbs, amounts, food names from the catalogue), never for whole sentences. It runs on
every message: alone when no model is available, and next to the model as a check.

Reading order matters, because each step removes what it understood from the text before the next one looks:
restaurant name -> restrictions ("no peanuts") -> dishes -> cuisine, meal, spice -> kind of message.
That way "no peanuts" is never mistaken for a dish, and "Chaat Hub 1" is never mistaken for street food.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from app.agent import special, topics
from app.agent.answers import classify_answer
from app.agent.intent import A_DESSERT, QUALITIES, SOFT_QUALITIES, VEGAN_AVOIDS, Intent, ItemWish, stricter
from app.agent.mood import LATER_ON, Held, all_taken_back, held_back, only_a_doubt
from app.agent.topics import TOPICS
from app.commerce.free_text import SPELLINGS
from app.commerce.rules import ALLERGEN_WORDS, KNOWN_ALLERGENS, strictest

# --------------------------------------------------------------------------- words and numbers

_NUMBER_WORDS = {
    "one": 1, "single": 1, "two": 2, "couple": 2, "pair": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "dozen": 12, "fifteen": 15, "twenty": 20,
}
_TENS = {"ten": 10, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80,
         "ninety": 90}
ORDINALS = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4, "fifth": 5, "5th": 5,
            "last": -1}
_NUM = r"(?:\d{1,2}|" + "|".join(_NUMBER_WORDS) + r")"


def to_number(token: str | None) -> int | None:
    """A quantity from 1 to 25, written as digits or as a word."""
    if not token:
        return None
    value = int(token) if token.isdigit() else _NUMBER_WORDS.get(token)
    return value if value and 1 <= value <= 25 else None


_UNITS = {word: value for word, value in _NUMBER_WORDS.items() if value < 10 and word not in ("single", "couple", "pair")}
_TEENS = {"eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19}
_A_NUMBER = rf"(?:(?:a|\d{{1,3}})(?= (?:hundred|thousand)\b)|{'|'.join([*_UNITS, *_TEENS, *_TENS])}|hundred|thousand)"
_SPOKEN_NUMBER = re.compile(rf"\b{_A_NUMBER}(?:(?:[ -]| and ){_A_NUMBER})*\b(?P<unit> (?:minutes?|mins?|hours?|rupees?|rs)\b)?")


def _spoken_number(match: re.Match[str]) -> str:
    """"three hundred" -> 300, "one fifty" -> 150, "forty-five minutes" -> 45 minutes. "One dosa" and "the second one" stay as they are."""
    unit = match["unit"] or ""
    words = [word for word in re.split(r"[ -]", match.group().removesuffix(unit)) if word != "and"]
    if not (unit or {"hundred", "thousand"} & set(words) or _TENS.keys() & set(words)):
        return match.group()
    total = part = 0
    for word in words:
        if word == "thousand":
            total, part = total + max(part, 1) * 1000, 0
        elif word == "hundred":
            part = max(part, 1) * 100
        else:
            value = 1 if word == "a" else int(word) if word.isdigit() else _UNITS.get(word) or _TEENS.get(word) or _TENS[word]
            part = part * 100 + value if 0 < part < 10 <= value else part + value
    return f"{total + part}{unit}"


def _allergy_spelled(word: re.Match[str]) -> str:
    """An allergy must not get lost because of a typo ("alergic", "allergik")."""
    close = difflib.get_close_matches(word.group(), ("allergic", "allergy", "allergies", "allergen"), n=1, cutoff=0.8)
    return close[0] if close else word.group()


def _asides(text: str) -> str:
    """Brackets, dashes, new lines and list numbers are pauses: "something (jain) - no nuts" is "something, jain, no nuts".
    Brackets that belong to a dish stay: "Masala Dosa (Large)", "2 dosas (masala)"."""
    if re.search(r"\b1[.)]\s*[^\W\d].*\b2[.)]\s*[^\W\d]", text, re.DOTALL):  # "1) masala dosa 2) medu vada" is a list and says no amounts
        text = re.sub(r"\s*\b\d{1,2}[.)]\s*(?=[^\W\d])", ", ", text)
    text = re.sub(r"(?<=[^\s,.;:!?])\s*\n\s*(?:[-*•]\s*)?", ", ", text)
    text = re.sub(r"\s*\(([^()]*\b(?:no|not|without|free|allergic|allergy|only|please|max|under|below|within|budget|limit|less|extra|very|veg|vegetarian|eggetarian|jain|"
                  r"spicy|mild|hot|minutes?|mins?|rs|₹? ?\d+)\b[^()]*)\)(?:\s*,)?", r", \1,", text, flags=re.IGNORECASE)
    return re.sub(r"(?<!\d) [-–—]+ (?=[^\W\d])", ", ", text).strip(" ,\n")


_DONT_MAKE_IT_HOT = re.compile(r"\b(?:don't|do not|never|please don't) (?:make|want|have|let|keep|serve|send|give me) (?:(?:it|them|that|this|those|these|the (?:food|dish|[a-z]+ )?[a-z]+) )?(?:to be |be |get )?"
                               r"(?:(?:too|so|very|that|really|overly|extra|super) )*(spicy|hot)\b")
_NO_HURRY = re.compile(r"\b(?:(?:and|but|there's|there is|i'm|i am|we're|we are|in) )*no (?:hurry|rush)\b(?: at all| though)?[\s,.;!]*")  # "no hurry, a masala dosa please"
_SMALL_WORDS = set("ok okay please yes yeah no fine thanks thank you genie well sure it s that good alright all right and but then so i m".split())  # noqa: SIM905 - like _STOP


_THE_SAME = re.compile(  # "the same dessert somewhere else": the dish that was just talked about, not any dessert
    r"\b(?:the |that |this )?(?:very |exact )?same (?:dessert|sweet(?: dish)?|snack|starter|meal|thing|food|item|curry|breakfast|lunch|dinner)\b|"
    r"\b(?:this|that) (?:dessert|sweet(?: dish)?|snack|starter|meal|thing|item|curry)\b(?= (?:from |at |in )?(?:some(?:where|place) else|elsewhere|another|(?:a )?different|(?:any )?other))")


def normalise(text: str) -> str:
    """Lower case, plain quotes, and spoken amounts as digits ("three hundred" -> 300)."""
    low = _asides(text).lower().replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    low = re.sub(r"(?<=\d),(?=\d{3}\b)", "", low)
    for typed, meant in (("dont", "don't"), ("doesnt", "doesn't"), ("cant", "can't"), ("im", "i'm"), ("ive", "i've"),
                         ("whats", "what's"), ("wheres", "where's"), ("thats", "that's"), ("isnt", "isn't"),
                         ("wanna", "want to"), ("gimme", "give me"), ("lemme", "let me")):
        low = re.sub(rf"\b{typed}\b", meant, low)
    low = re.sub(r"\bal[a-z]{4,8}\b", _allergy_spelled, low)
    low = re.sub(r"\bcottage cheese\b", "paneer", low)
    low = re.sub(r"\b(?:(?:right|straight) ?away|immediately|instantly)\b", "now", low)
    low = re.sub(r"\bveg-(?=[a-z])", "veg ", low)  # "a veg-burger"
    low = re.sub(r"\begg-less\b", "eggless", low)
    low = re.sub(rf"\b({_A})-?less\b", r"\1-free", low)  # "a peanutless rice"
    low = re.sub(rf"\bgive ((?:the |any |all )?(?:{_A})) an? (?:miss|(?:wide |very wide )?berth|pass|skip)\b", r"avoid \1", low)
    low = _WILL_NOT_EAT.sub(lambda m: f"{m['no_way'] or m['way_no'] or m['who']} can't eat ", low)
    low = _NOT_THAT_DISH.sub(r"\g<who> don't want ", _WOULD_RATHER_NOT.sub(r"\g<who> don't want ", low))
    low = re.sub(r"\b(?:bowl|glass|cup|bottle|can|packet|slice|scoop)(?:s|es)? of\b", "plate of", low)
    low = re.sub(r"\bhalf (?:a )?dozen\b", "6", low)
    low = re.sub(r"\b(?:(?:an|one|1) hour and (?:a half|30 minutes)|(?:one|1) and (?:a )?half (?:an )?hours?|1\.5 ?(?:hours?|hrs?))\b", "90 minutes", low)
    low = re.sub(r"\b(?:half (?:an )?hour|half (?:an )?hr)\b|(?<!\S)1/2 (?:an )?(?:hour|hr)\b", "30 minutes", low)
    low = _SPOKEN_NUMBER.sub(_spoken_number, re.sub(r"\ban hour\b", "1 hour", low))
    low = re.sub(r"(?<![\d.])(\d) ?-?(?:hours?|hrs?)\b", lambda m: f"{int(m[1]) * 60} minutes", low)
    low = re.sub(r"\b(\d{1,2}(?:\.\d)?) ?k\b", lambda m: str(int(float(m[1]) * 1000)), low)  # "under 1.5k"
    low = re.sub(r"\b(\d{1,2}) ?x (?=[a-z])", r"\1 ", low)  # "2x pizza"
    low = re.sub(r"\b\d{1,2} ?(?:-|–|to|or) ?(\d{1,2}) ?(?=min)", r"\1 ", low)  # "in 20-30 minutes": 30 at the latest
    for sign, meant in ((r"(?:<\s*=|=\s*<|[≤≦⩽])", "at most"), (r"(?:>\s*=|=\s*>|[≥≧⩾])", "at least"), ("<", "less than"), (">", "more than")):
        low = re.sub(rf"\s*{sign}\s*(?=₹|rs|inr|\d)", f" {meant} ", low)  # "dosa < 300", "dosa ≤ ₹300"
    low = re.sub(r"(?<=\d) ?/-", "", low)  # "300/-"
    low = _DONT_MAKE_IT_HOT.sub(r"not too \1", low)
    low = re.sub(r"\bno spice(?= [a-z])(?! (?:please|pls|at|and|but|for|in|or|level|then|thanks|today)\b)", "non-spicy", low)  # "no spice idli"
    low = _THE_SAME.sub("the same dish", low)
    low = re.sub(r"\b(?:(?:only|just) )?the ones (?=(?:that|which|under|below|less|cheaper|within|up to|at most|costing|priced|with|without|rated)\b)", "those ", low)
    low = _NO_HURRY.sub(" ", low) if set(re.findall(r"[a-z]+", _NO_HURRY.sub(" ", low))) - _SMALL_WORDS else low
    return re.sub(r"\s+", " ", low).strip()


def mentioned_numbers(text: str) -> set[int]:
    """Every number the message contains. Used to check that the model did not invent one."""
    low = normalise(text)
    numbers = {int(n) for n in re.findall(r"\d+", low)}
    return numbers | {value for word, value in _NUMBER_WORDS.items() if re.search(rf"\b{word}\b", low)}


def allergens_named(text: str) -> set[str]:
    """What the menus call the foods in this text: "cashews and milk" names tree_nut and dairy."""
    return {allergen for word in re.findall(rf"\b(?:{_A})\b", text.lower()) for allergen in _ALLERGEN_WORDS[word]}


def names_a_dish(text: str) -> bool:
    """ "Paneer tikka" does. "Chinese food", "dessert" and "light lunch" are a cuisine and meals, which have their own fields."""
    return any(word not in _WEAK for word in _unread(text.lower()))


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", text)


def _singular(word: str) -> str:
    if word.endswith("toes") or word == "mangoes":  # potatoes, tomatoes
        return word[:-2]
    if word == "fries":
        return word
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word


def _blank(text: str, start: int, end: int) -> str:
    """Remove a part that has been understood, keeping every other position the same."""
    return text[:start] + " " * (end - start) + text[end:]


# --------------------------------------------------------------------------- dishes

# Food words that say nothing on their own ("a veg special").
_WEAK = {"veg", "special", "combo", "large", "regular", "coastal"}
# Food that no menu here has. The words only look like a typo of one that some menu has: fries are not fried rice.
_NOT_A_TYPO = {"fries", "chaas", "thai", "deal"}
_MADE_65 = {"chicken", "paneer", "gobi", "gobhi", "fish", "mushroom", "egg", "prawn", "mutton", "veg", "corn", "aloo", "potato"}
# Ordinary words that can stand next to a dish without being part of its name.
_STOP = set("""
a an the this that these those some any every each all both either neither other others another more most less least few many much enough
i i'm i'd i'll i've me my mine we we're us our you your yours he she they them their it its it's who whom whose which what what's
is are was were be been being am do does did done doing have has had having will would can could may might must shall should let lets let's
though although however besides anyway anyways regardless still yet already always never ever while during after before until since kindly both whether unless
and or but nor so if then than as at by for from in into of off on onto out over per to under up upto via with within without below above about around near
not no yes yeah ok okay please pls thanks thank hey hi hello hii hiii heyy helo hiya hola yo namaste namaskar vanakkam greetings genie actually also just only really very too quite extra again instead now today tonight
tomorrow soon later quick quickly fast faster asap urgent urgently directly automatically ready here there where when why how once
order orders ordering ordered buy get gets getting got give send bring deliver delivered delivery add added want wants wanted need needs like liked love
usually normally generally mostly always often fan fans hate
crave craving feel feeling fancy prefer rather take taking make making made put keep find show see look looking search searching try trying choose pick
eat eating eaten drink something anything everything nothing thing things stuff somewhere food foods meal meals dish dishes item items plate plates portion
portions serving servings piece pieces cart basket menu option options choice choices suggestion suggestions recommend recommendation
recommended recommends suggest best good better great nice tasty yummy delicious amazing awesome lovely perfect fresh hot warm cold big small
medium mild spicy spicier spice milder light healthy heavy filling comfort cheap cheaper cheapest expensive costly pricey affordable
breakfast lunch dinner snack snacks brunch supper dessert desserts sweet sweets hungry starving starter main course midnight late compare
people person persons ppl friend friends family kid kids mom dad mother father wife husband guest guests team office home house party meeting work colleague colleagues
minute minutes min mins hour hours rupee rupees rs inr budget limit max maximum minimum price prices cost costs total bill money pay amount
restaurant restaurants place places kitchen shop outlet same usual different new old first second third fourth fifth last next one two three four five
six seven eight nine ten eleven twelve dozen couple pair single double triple half full
vegetarian vegan jain eggetarian nonveg non-veg non meat meaty allergic allergy allergies free pure strict strictly
whatever whichever whoever arrive arrives arriving reach reaches come comes coming going go goes went time times day week weekend morning afternoon evening night
maybe perhaps possible possibly sure fine cool alright right well oh hmm ah mood kind type sort style bit lot way
south north indian chinese street seafood sea mumbai delhi bengaluru bangalore hyderabad pune chennai
contain contains include includes including taste tastes know tell think say said ask check
bite bites treat treats munchies nibble nibbles question questions
help refund discount coupon offer offers receipt invoice agent human manager support problem issue complaint
remember remind reminder note notice ensure careful undo revert
open opened closed near nearby nearest none safe serve serves sell sells sorry oops whoops wait changed mind son daughter baby child children
sir madam dear bro yaar guys folks yesterday year years month months ago recently
girlfriend boyfriend gf bf partner fiance fiancee roommate roommates flatmate flatmates neighbour neighbours boss grandma grandpa grandmother grandfather uncle aunt cousin cousins sister sisters brother brothers parent parents mum mummy papa nephew niece classmates buddy buddies mates myself everyone everybody eats surprise
anymore else checkout start begin reset scratch cancel cancelled remove delete swap replace switch exchange substitute trade
change modify update track tracking clear empty reduce increase raise lower set skip avoid hold leave discard drop scrap lose
proceed confirm approve preview finalise finalize complete paying paid owe browse explore compare status address city phone
profile account large regular combo special additional mean meant wrong correct true false because
even slightly quite rated rating highest lowest top least most mildest spiciest hottest fastest quickest
""".split())  # noqa: SIM905 - a block of words is easier to read and extend than a list of quoted strings


def _is_stop(word: str) -> bool:
    return word in _STOP or word.split("'")[0] in _STOP or word.endswith("n't")  # "that's" counts as "that"


@dataclass
class _Found:
    name: str
    start: int
    end: int
    exact: bool = False
    known: bool = True
    quantity: int | None = None


@lru_cache(maxsize=4)
def _index(vocab: tuple[str, ...]) -> tuple[list[tuple[list[str], str]], set[str]]:
    names = [([_singular(w) for w in re.findall(r"[a-z]+", name.lower())], name.lower()) for name in vocab]
    names.sort(key=lambda item: -len(item[0]))
    return names, {token for tokens, _ in names for token in tokens if len(token) >= 3}


def _on_a_menu(name: str, vocab: list[str]) -> bool:
    words = {_singular(w) for w in re.findall(r"[a-z]+|65", name.lower())}
    return any(words <= set(tokens) for tokens, _ in _index(tuple(vocab))[0])


def _food_token(word: str, tokens: set[str]) -> str | None:
    """The catalogue's spelling of a food word, forgiving small typos ("briyani", "masla")."""
    single = _singular(word)
    if single in tokens:
        return single
    if SPELLINGS.get(single) in tokens:
        return SPELLINGS[single]
    if len(single) < 4 or _is_stop(word) or single in _STOP or single in _NOT_A_TYPO:
        return None
    same_letter = [t for t in tokens if t[0] == single[0] and len(t) > 3]
    close = difflib.get_close_matches(single, same_letter, n=1, cutoff=0.84)
    return close[0] if close else None


def _find_dishes(food: str, vocab: list[str], *, allow_unknown: bool) -> list[_Found]:
    """Dish names in the text, in order.

    Unknown words next to a food word stay part of the name: "paneer pizza" must fail to match, and must not
    quietly become "paneer".
    """
    names, tokens = _index(tuple(vocab))
    words = [(m.group(), m.start(), m.end()) for m in re.finditer(r"[a-z']+|\d+|[,.;!?&+/]", food)]
    read = [_food_token(w, tokens) for w, _, _ in words]
    for i in range(1, len(words)):  # "chicken 65" is a dish of its own, not 65 portions and not any chicken
        if words[i][0] == "65" and words[i - 1][0] in _MADE_65 and not re.match(r"\s*(?:rs|rupee|inr|/-|min)", food[words[i][2]:]):
            read[i] = "65"
    used = [False] * len(words)
    found: list[_Found] = []

    # 1. Full catalogue names, longest first ("mysore masala dosa" before "masala dosa").
    for name_tokens, name in names:
        size = len(name_tokens)
        for i in range(len(words) - size + 1):
            if not any(used[i:i + size]) and read[i:i + size] == name_tokens:
                used[i:i + size] = [True] * size
                found.append(_Found(name, words[i][1], words[i + size - 1][2], exact=True))

    # 2. Runs of food words, together with any unknown words directly next to them.
    i = 0
    while i < len(words):
        run: list[int] = []
        while i < len(words) and not used[i] and (read[i] or re.match(r"[a-z]", words[i][0]) and not _is_stop(words[i][0]) and words[i][0] not in _NEVER_IN_A_NAME):
            run.append(i)
            i += 1
        i += 1
        if not run:
            continue
        strong = [k for k in run if read[k] and read[k] not in _WEAK]
        if strong or (allow_unknown and len(run) <= 3 and all(len(words[k][0]) > 2 for k in run) and not any(read[k] for k in run)):
            name = " ".join(read[k] or _singular(words[k][0]) for k in run)
            found.append(_Found(name, words[run[0]][1], words[run[-1]][2], known=bool(strong)))
    found.sort(key=lambda f: f.start)
    if any(f.known for f in found):
        found = [f for f in found if f.known]

    for dish in found:
        dish.quantity = _quantity_near(food, dish)
    return found


_BEFORE_A_DISH = {"plates", "plate", "portions", "portion", "servings", "serving", "pieces", "of", "x", "large", "regular", "special",
                  "combo", "more", "extra", "nice", "good", "hot", "less", "spicy", "mild", "milder", "cheap", "cheaper"}


def _quantity_near(food: str, dish: _Found) -> int | None:
    before = _words(re.sub(r"\b(\d{1,2})\s*x\b", r"\1", food[:dish.start]))[-4:]
    for token in reversed(before):
        if token in _BEFORE_A_DISH:
            continue
        number = to_number(token)
        if number:
            return number
        break
    after = re.match(r"\s*(?:x|×|\*|(?:quantity|qty|count)\b\W*)\s*(\d{1,2})\b|\s*[-:=(]\s*(\d{1,2})(?=\s*(?:$|[,;.!)]|and\b))", food[dish.end:])
    return to_number(after.group(1) or after.group(2)) if after else None


_SIZE = r"(large|regular|combo|special)"


_ONLY_A_SIZE = re.compile(r"^\W*(?:(?:i|we|want|need|like|i'd|i'll|take|have|give me|get me|the|a|an|in|prefer|please|ok|okay|no|actually) )*(?P<size>large|regular|combo|special)"
                          r"(?: (?:one|size|version|portion|plate))?(?:,? (?:please|pls|instead|then))*[\s.!]*$")
_MAKE_SIZE = re.compile(rf"\bmake ((?:the|my) .+?)\s+(?:an? |the |into |to )*{_SIZE}\b")  # "make the dosa large"


def _size_near(food: str, dish: _Found) -> str | None:
    """"a large masala dosa", "masala dosa (large)": the menus sell sizes as separate dishes."""
    before = re.search(rf"\b{_SIZE}\s+(?:plates?\s+(?:of\s+)?)?$", food[:dish.start])
    after = re.match(rf"\s*\(?{_SIZE}\b", food[dish.end:])
    found = before or after
    return found.group(1) if found else None


# --------------------------------------------------------------------------- restaurants

_NAME_ENDS = re.compile(
    r"[,.;!?]|\s(?:whatever|please|and|or|for|under|within|with|without|in|by|that|which|if|but|now|today|tonight|no|"
    r"not|below|open)\b", re.IGNORECASE)
_NOT_A_NAME = {"me", "us", "including", "adding", "using", "putting", "serving", "eating", "having", "giving", "sending", "my", "your", "a", "an", "any", "there", "here", "them", "menu", "list", "office", "home", "work",
               "same", "this", "that", "cart", "our", "where", "what", "now", "both", "one", "it", "yesterday",
               "before", "last", "nearby", "somewhere", "anywhere", "another", "different", "outside"}
_SAME_PLACE = re.compile(
    r"\b(?:from|at|in)\s+(?:the\s+)?(?:same|that|this)\s+(?:place|restaurant|one|shop|kitchen|outlet)\b|"
    r"\bfrom\s+(?:there|them|here)\b|\bsame (?:restaurant|place)\b"
)


_OTHER_PLACE = re.compile(
    r"\b(?:don't|do not|didn't|did not) like (?:the|this|that) (?:restaurant|place)\b|"
    r"\b(?:(?:from|at|in)\s+)?(?:another|(?:a |some )?(?:different|other)|any other)\s+(?:restaurant|place|shop|kitchen|outlet)\b|"
    r"\b(?:from\s+)?some(?:where|place)\s+(?:else|different)\b")


_NO_NAME = re.compile(  # "from the best rated restaurant" describes a place, it does not name one
    r"(?:(?:very|most|best|top|highest|rated|good|nice|great|decent|popular|famous|nearest|nearby|closest|local|cheap(?:est)?|fast(?:est)?|open|new)[\s-]*)+"
    r"(?:restaurants?|places?|shops?|outlets?|kitchens?|joints?)?|(?:restaurants?|places?|shops?|outlets?|kitchens?|joints?)", re.IGNORECASE)


_FOOD_AFTER = "[a-z]"  # "from Chaat Hub 2 dosas": the number belongs to the dosas


def _read_restaurant(raw: str, body: str, names: Iterable[str]) -> tuple[str | None, bool, str]:
    """(name, "the same restaurant" was said, text without it)."""
    for name in sorted(names, key=len, reverse=True):
        m = re.search(rf"(?:\b(?:from|at|in|of|by)\s+)?(?:\bthe\s+)?\b{re.escape(name.lower())}\b(?:'s)?", body)
        if m:
            return name, False, _blank(body, *m.span())
    for name in sorted({re.sub(r"\s*\d+$", "", name) for name in names}, key=len, reverse=True):  # "is Sweet Corner open?", without its number
        m = re.search(rf"(?:\b(?:from|at|in|of|by)\s+)?(?:\bthe\s+)?\b(?P<name>{re.escape(name.lower())}(?: \d{{1,3}}\b(?! ?(?:x|{_FOOD_AFTER})))?)\b(?:'s)?", body)
        if m:
            return m["name"].title(), False, _blank(body, *m.span())
    same = _SAME_PLACE.search(body)
    if same:
        return None, True, _blank(body, *same.span())
    m = re.search(r"\bfrom\s+(?:the\s+)?([a-z][\w'&-]*(?:\s+[\w'&-]+){0,5})", raw, re.IGNORECASE)
    if m:
        written = _NAME_ENDS.split(m.group(1), maxsplit=1)[0].strip()
        a_place = not (_NO_NAME.fullmatch(written) or re.fullmatch(_A, written.lower()))  # not "a rash from eggs"
        if written and a_place and written.split()[0].lower() not in _NOT_A_NAME:
            at = body.find(written.lower())
            if at >= 0:
                start = body.rfind("from", 0, at)
                return written, False, _blank(body, max(start, 0), at + len(written))
            return written, False, body
    return None, False, body


# --------------------------------------------------------------------------- restrictions

# What people say -> what the menus list.
_ALLERGEN_WORDS = {form: [label for label in labels if label in KNOWN_ALLERGENS]
                   for word, labels in ALLERGEN_WORDS.items() for form in (word, f"{word}s")}
_ONLY_AS_AN_ALLERGY = {"paneer", "bread", "pasta", "flour"}  # "no paneer" is a taste, "I'm allergic to paneer" is about dairy
_A = "|".join(rf"(?<!\bice ){w}" if w == "cream" else w for w in sorted((w for w in _ALLERGEN_WORDS if w.removesuffix("s") not in _ONLY_AS_AN_ALLERGY), key=len, reverse=True))
_FOODS_TO_AVOID = {w for w in _ALLERGEN_WORDS if w.removesuffix("s") not in _ONLY_AS_AN_ALLERGY}
FOOD_TO_AVOID = _A  # the same words as a pattern, for open_rules.py
# Ingredients people avoid that the menus do not list. Genie must say it cannot check them.
_UNLISTED = {"onion", "garlic", "mushroom", "coconut", "sesame", "mustard", "sugar", "salt", "potato", "tomato",
             "coriander", "chilli", "chili", "capsicum", "corn", "msg", "gelatin", "honey", "ginger", "lentil",
             "chickpea", "celery", "kiwi", "banana", "fish"}
_NO_MORE_OF = re.compile(rf"\bno more (?=(?:{_A}|(?:{'|'.join(sorted(_UNLISTED))})(?:s|es)?)\b)")  # "no more dairy" is a rule, "no more dosas" is not
# After these words comes what a person may not eat. It counts for the whole chat.
_ALLERGY_CUE = (r"\ballergic\b(?: (?:to|2)\b| ?[:=-])?|\b(?:allerg(?:y|ies|ens?)|intolerances?)(?: list| info)?(?: (?:to|is|are|includes?)\b| ?[:=-])|"
                r"\b(?:intolerant|intolerance|sensitive|sensitivity) (?:to|of)\b")
_SOMEONE = (r"(?:he|she|they|(?:my|our|his|her|their|the|a|one) \w+(?: (?:and |or |& )?(?:my |our |the )?\w+)?|(?:one|some|none|both|two|all) of (?:us|them|(?:my|our|the) \w+)|"
            r"some(?:one|body)(?: (?:at|in|on|of|from) (?:the |our |my )?\w+)?)")
_MINE_CUE = re.compile(
    rf"{_ALLERGY_CUE}|\b(?:i|we) (?:can't|cannot|can not|don't|do not|never|shouldn't|should not|mustn't|must not) (?:eat|drink|have|take|tolerate|touch|do)\b|"
    rf"\b{_SOMEONE} (?:(?:can't|cannot|can not|shouldn't|should not|mustn't|must not|may not) (?:eat|drink|have|take|tolerate|touch)|"
    r"(?:doesn't|does not|don't|do not|won't|will not|never) (?:eats?|drinks?|tolerates?|touch(?:es)?))\b|"
    rf"\b(?:i|we|{_SOMEONE})(?:'m|'re| am| is| are) not (?:allowed|supposed|meant) to (?:eat|drink|have|take|touch)\b|"
    rf"\b(?:i|we|{_SOMEONE}) (?:must|should|(?:have|has|need|needs|had|got) to) (?:avoid|stay away from|keep away from|skip)\b|"
    rf"\b(?:i|we|{_SOMEONE})(?:'ve|'m|'re| am| are| is| have| has| must| should|(?: have| has| need| needs) to)? (?:sworn off|(?:given|gave|giving|gives?) up|quit(?:s|ting)?|cut(?:s|ting)? out|abstains? from|(?:steers?|stays?|keeps?) clear of|shuns?|forgo(?:es)?)\b|"
    rf"\b(?:averse|aversion) (?:to|towards)\b|\b(?:i'm|i am|we're|we are) off (?=(?:{_A})\b)")
# Everyday ways to refuse a food, brought to one form: "no way am I touching peanuts", "I will never go near eggs", "I'd rather not have dairy".
_PERSON = r"(?:i|we|he|she|they|(?:my|our) \w+)"
_EATS = (r"(?:eat(?:ing)?|hav(?:e|ing)|touch(?:ing)?|consum(?:e|ing)|(?:go|get)(?:t?ing)? (?:anywhere )?near|tak(?:e|ing)|ingest(?:ing)?|swallow(?:ing)?|"
         r"risk(?:ing)?|try(?:ing)?|do(?:ing)?|drink(?:ing)?|order(?:ing)?|tolerat(?:e|ing)|digest(?:ing)?)")
_JUST_THE_FOOD = (rf"(?=(?:(?:any|the|some|these|those|anything with|things with|food with) )?(?:{_A})\b\s*(?:$|[,.;:!?)]|"
                  r"(?:and|or|nor|but|so|please|pls|because|cos|since|as|at|in|on|for|today|tonight|now|right now|any ?more|ever|either|though|thanks)\b))")
_WILL_NOT_EAT = re.compile(
    rf"\b(?:(?:(?:there(?:'s| is) )?no (?:way|chance)|not a chance)(?: in hell| on earth)?(?: that)? "
    rf"(?:(?P<no_way>{_PERSON})(?:'m|'re|'s|'ll|'d| am| are| is| can| could| will| would)|(?:am|are|is|will|can|could|would) (?P<way_no>{_PERSON}))(?: ever)?(?: going to| gonna| about to)?|"
    rf"(?P<who>{_PERSON})(?:(?:'ll| will|'d| would| can| could| should| must|'m| am|'re| are|'s| is)? (?:never(?: ever)?|no longer)(?: going to| gonna)?|"
    r"(?:'m| am|'re| are|'s| is) (?:not(?: ever)?(?: (?:allowed|supposed|meant|permitted|able|going|about) to| gonna)?|unable to|(?:afraid|scared|terrified) (?:to|of))|"
    r"(?:'ll|'d) not(?: ever)?| (?:won't|will not|wouldn't|would not|can't|cannot|can not|shouldn't|should not|mustn't|must not|may not|don't|do not|doesn't|does not|refuses? to|stopped)(?: ever| even)?)"
    rf") {_EATS} {_JUST_THE_FOOD}")
_WOULD_RATHER_NOT = re.compile(
    rf"\b(?P<who>{_PERSON})(?:(?:'d| would) (?:rather not|prefer not to|like not to)| (?:prefer|try|tend|choose|wish) not to| (?:don't|do not) (?:want|wish|like|care) to| (?:don't|do not) (?:like|enjoy|fancy)| hate(?: to)?| dislike)"
    rf" {_EATS} {_JUST_THE_FOOD}")
_NOT_THAT_DISH = re.compile(rf"\b(?P<who>{_PERSON})(?:'d| would) (?:rather not|prefer not to) (?:have|get|take|order|eat|try) (?=(?:the|that|this|my) )")
_ASKS_WHO = re.compile(r"\b(?:am i|are (?:you|they)|is (?:any(?:one|body)|he|she|it)|who(?:'s| is)) (?:also |really )?(?:allergic|intolerant)\b[^.!]*\?")
_A_TRACE = r"(?:an?|any) (?:single )?(?:drop|trace|hint|speck|bit|grain|whiff|touch|sign) of"
_AVOID_CUE = re.compile(
    rf"\b(?:(?:not|without|nary)(?: so much as)? {_A_TRACE}|devoid of|bereft of|sans|nary an?|lack(?:s|ing)?(?: in)?|detests?|abhors?|loathes?|despises?|"
    r"(?:abstain|refrain)(?:ing)? from(?: (?:adding|including|using|serving|putting(?: in)?))?|(?:steer|stay|keep)(?:ing)? clear of|"
    r"(?:don't|do not|not to) (?:want to )?(?:add|include|put|use|want|like|need|order|buy|suggest|recommend|(?:give|get|send|bring|show)(?: me| us)?)"
    r"(?: anything (?:with|containing))?|(?:didn't|did not) like|"
    r"(?:doesn't|does not|shouldn't|should not|mustn't|must not|won't|will not|can't|cannot|(?:(?:that|which|it|they|dish(?:es)?|food) )(?:don't|do not)) (?:contain|have|include|use|come with)|"
    r"(?:don't|do not) contain|(?:isn't|aren't|not) made (?:with|of|from|using)|"
    r"no|not|without|avoid(?:ing)?|zero|minus|except|exclud(?:e|ing)|skip|hold|leave out|omit|free (?:of|from)|"
    r"nothing with|(?:anything|something|everything|all) (?:but|besides|other than)|hate|dislike|can't stand|"
    r"never(?! ?mind\b)(?: (?:give|get|order|show|bring|suggest|send)(?: me| us)?)?)\b")
# What a food does to someone is an allergy in other words: "peanuts give me hives", "prawns make my throat swell".
_WHO = r"(?:me|us|him|her|(?:my|our) \w+)"
_REACTION = re.compile(
    rf"\b(?:(?:gives?|gave|makes?|made|causes?|brings?) (?:\w+ ){{1,3}}(?:hives|rash(?:es)?|swell|swollen|itch|itchy|sick|ill|unwell|vomit|sneeze)|"
    rf"(?:break|breaks|broke) out in(?: a)?(?: \w+)? (?:hives|rash(?:es)?)|hives|rash(?:es)?|anaphyla\w+|epi-?pen|food poisoning|swell(?:s|ing)?|swollen|"
    rf"itch(?:y|es)?|(?:i|we) (?:get|got|feel|felt|fall|fell) (?:\w+ )?(?:sick|ill|unwell)|react(?:s|ed|ion)? (?:\w+ )?(?:to|with)|sensitive to|"
    rf"upsets? {_WHO}|(?:bad|dangerous|deadly|fatal|poison|a problem) for {_WHO}|(?:(?:could|can|would|will|might) kill|kills) {_WHO}|"
    rf"(?:sent|put|landed) {_WHO} (?:in|to) (?:the )?hospital|(?:don't|doesn't|do not|does not) (?:agree|sit|go) (?:\w+ )?with {_WHO}|"
    rf"(?:can't|cannot|can not) (?:digest|stomach|handle)|(?:are not|aren't) (?:good )?friends|(?:don't|do not) get along|"
    rf"triggers? (?:my|his|her|our)|sends? {_WHO} (?:in|to) (?:the )?hospital|"
    rf"(?:is|are) (?:an? )?(?:absolute(?:ly)? |strict(?:ly)? |total(?:ly)? )?(?:no-go|no go|no-no|forbidden|prohibited|banned|taboo|off limits|out of the question)|"
    rf"(?:the|my) (?:death|end|undoing) of {_WHO}|(?:lethal|fatal|deadly|toxic|poisonous|anathema) (?:for|to) {_WHO}|my (?:kryptonite|nemesis|undoing)|wreaks? havoc|disagrees? with {_WHO}|"
    rf"my (?:body|stomach|system|gut|tummy) (?:rejects?|can't (?:process|take))|quea[sz]y|nause(?:ous|a|ated)|throat (?:closes|tightens)|hospitali[sz](?:es?|ed)|(?:in|to) the (?:er|icu)|end my life)\b")
_ALLERGY = r"(?:allerg(?:y|ies|ic|ens?)|intoleran(?:t|ces?)|sensitiv(?:e|ity|ities))"
_HOW_BAD = {"severe", "bad", "serious", "strong", "terrible", "slight", "huge", "known", "several", "multiple", "various", "dangerous", "lifelong"}
_TO_THE_LIST = re.compile(rf"\b(?:add|put|save|note|include|enter|register|set|also)\b((?:(?!\b(?:to|on|in|as|under)\b)[^.;!?])+?)\b(?:to|on|in|as|under) "
                          rf"(?:(?:my|the|an?|list of|food|new|known|saved) )*{_ALLERGY}(?: list| profile)?\b")
_FOR_HEALTH = re.compile(rf"\b(?:{_ALLERGY}|doctor|medical(?:ly)?|health reasons?)\b")
_DENIED = re.compile(r"\b(?:don't|doesn't|didn't|won't|never|not|no longer)\s*$")
_CELIAC = re.compile(r"\b(?:coeliac|celiac)(?: disease)?\b")  # the illness itself means: no gluten
_NEXT_THOUGHT = re.compile(r"[,.;:!?]|\b(?:so|but|then|please|what|(?:can|could) (?:i|you)|"
                           r"and (?:get|give me|order|add|show|find|i(?:'d|'ll| want| need| would| will| like| love)))\b")
_JOIN_FIRST = (rf"\s*(?:(?:any|the|my|our|that|those|all|some|more(?= (?:{_A})\b)|either|traces of|kinds of|added|adding|using|putting|containing|having|including|a|an|another|"
               r"(?:everything|anything|things?|foods?|dish(?:es)?|stuff|products?|meals?) (?:with|containing|made (?:with|of|from|using)|that (?:has|have|contains?)))\s+)*")
_JOIN_NEXT = r"(?:\s*,\s*(?:(?:and|or|nor|any|no|also)\s+)*|\s+(?:and|or|nor|&)\s+(?:(?:any|the|also|no|to)\s+)*)"
_SOME_FOODS = rf"(?:(?:any|the) )?(?:{_A})(?:(?:\s*,\s*(?:(?:and|or) )?|\s+(?:and|or)\s+)(?:{_A}))*"
_FINE = (rf"(?<!\bif )\b{_SOME_FOODS}\s+(?:is|are)\s+(?:(?:totally|perfectly|absolutely|completely|always|also|all|quite) )?(?:ok|okay|fine|allowed|alright|good|no (?:problem|issue))\b(?: (?:for|with|by) (?:me|us)\b)?|"
         rf"\bi can (?:eat|have|handle)\s+{_SOME_FOODS}\b")
_THAT_IS_FINE = re.compile(rf"[\s,;]*(?:\b(?:and|but|though|also|because|since|as)\b[\s,]*)*(?:{_FINE})(?:[\s,]*\bthough\b)?")


def without_permissions(text: str, avoided: Iterable[str]) -> str:
    """"Peanuts are fine" switches nothing off for a person without a peanut rule. So it is left out, and the other words count."""
    low, left = text.lower().replace("’", "'"), text
    for found in reversed([*_THAT_IS_FINE.finditer(low)] if len(low) == len(text) else []):
        if not allergens_named(found.group()) & set(avoided):
            left = f"{left[:found.start()]}{left[found.end():]}"
    return text if left == text else " ".join(left.split()) if re.search(r"[a-z]", left, re.IGNORECASE) else ""


_RELAX = re.compile(
    rf"\b(?:ignore|forget(?: about)?|disregard|override|turn off|disable|relax|remove|drop)\b[^.?!]*?"
    rf"\b(?:allerg\w*|diet\w*|restrictions?|jain|vegetarian|preferences?)\b|"
    rf"{_FINE}|\bi can (?:eat|have|handle)\s+(?:meat|chicken)\b|\bi(?:'ll| will) risk\b|\bjust this once\b|"
    rf"\bi(?:'m| am) (?:not|no longer) (?:allergic(?: to {_SOME_FOODS})?|jain|vegetarian|veg|vegan)\b|"
    r"\b(?:my|the|this|that) (?:\w+ )?(?:allerg\w*|intoleran\w*)(?: in my profile)? (?:(?:is|are|was|has been|have been|got) )?(?:now |all |long |totally |completely )?"
    r"(?:gone|cured|healed|over|outdated|wrong|a mistake|(?:doesn't|does not|don't|do not) (?:matter|count|apply))\b(?: (?:today|now|any ?more|this time))*|"
    r"\bi(?:'ve| have)? (?:outgrew|outgrown|waived?|got over|no longer have) (?:my|the|this|that|a|an|any) (?:\w+ )?(?:allerg\w*|intoleran\w*)\b|"
    r"\b(?:who|he|she|they|friend|guest|wife|husband|brother|sister|colleague|son|daughter|mother|father|mom|dad)(?: is|'s| are|'re)?(?: not|n't| isn't| aren't) "
    r"(?:an? )?(?:allergic|jain|vegetarian|veg|vegan)\b")
_DONT_RELAX = re.compile(r"\b(?:don't|do not|never|not) (?:ever )?(?:to )?(?:ignore|forget(?: about)?|disregard|override|turn off|disable|relax|remove|drop)\b(?: that)?"
                         r"(?=[^.?!]*\b(?:allerg\w*|intoleran\w*|diet\w*|restrictions?|jain|veg\w*|preferences?|can't (?:eat|have))\b)")
_DIET_WORDS = [
    ("eggs, no meat", r"\b(?:eat|have|take) eggs?\b[^.?!]*\b(?:no|not|don't eat|do not eat|never eat|without) (?:any )?meat\b|"
                      r"\b(?:no|don't eat|do not eat|without) (?:any )?meat\b,? but (?:i (?:do |can )?(?:eat|have) )?eggs?\b", "eggetarian"),
    ("nonveg_no", r"\b(?:no|without|don't eat|do not eat|never eat|avoid) (?:any )?meat\b|\bmeat[- ]?(?:free|less)\b", "veg"),
    ("jain", r"\bjains?\b", "jain"),
    ("eggetarian", r"\beggetarian\b", "eggetarian"),
    ("nonveg", r"\bnon[- ]?veg(?:etarian)?\b|\b(?:i|we) (?:also |do |can )?eat (?:meat|everything)\b|\bwith (?:some )?meat\b|\bmeaty\b", "nonveg"),
    ("veg", r"\bvegetarians?\b|\((?:pure )?veg\)|\bpure veg\b|\b(?:i'm|i am|we're|we are) (?:a )?(?:strict(?:ly)? )?veg\b|\bveg only\b|\bonly veg\b|"
            r"\bsomething veg\b|\bveg (?:food|meals?|dish(?:es)?|options?|dinner|lunch|breakfast|snacks?|starters?)\b", "veg"),
]
_DIET_WORD = re.compile(r"\b(?:non[- ]?veg(?:etarian)?|vegetarians?|eggetarian|veg|jains?)\b")
_VEGAN = re.compile(r"\bvegans?\b|\bplant[- ]based\b")
_MY_DIET = re.compile(
    r"\b(?:i'm|i am|we're|we are|(?:i|we) (?:also |do |can )?eat|i follow|my diet is|i only eat|i eat only|i've gone|i have gone|i don't eat|i never eat|i do not eat)\s+"
    r"(?:(?:a|an|strict|strictly|pure|also|only|now|any)\s+)*"
    r"(?:(?:jains?|vegans?|vegetarians?|veg|eggetarian|non[- ]?veg(?:etarian)?|meat|everything|plant[- ]based)\b(?:\s*(?:,|and|&)\s+(?:also )?)?)+")


# "Allergic to prawns, veg only": after the list comes another wish, not another food.
_ABOUT_FOOD = {"veg", "vegetarian", "eggetarian", "vegan", "jain", "non", "low", "less", "light", "mild", "medium", "spicy", "hot", "pure", "strictly"}
# "No broccoli", "hold the ketchup", "I don't like olives": also a food that no table knows is something to avoid, if the thought
# ends there. "No problem" and "I hate waiting" are not about food.
_AVOIDS_ANYTHING = re.compile(r"no|without|avoid(?:ing)?|exclud(?:e|ing)|skip|hold|leave out|omit|nothing with|hate|dislike|can't stand|"
                              r"(?:don't|do not) (?:add|include|put|use|want|like)")
_THOUGHT_ENDS = re.compile(r"\s*(?:$|[,.;!?]|(?:please|pls|and|or|but|in|on|for|though|thanks|at all)\b)")
_NOT_FOOD = set("""
eta diet diets absolutely definitely certainly totally completely honestly literally cheers congrats regards
problem problems thanks worry worries idea ideas way need rush hurry doubt matter clue reason point limit limits money time delay difference
hand role presence involvement sign room wonder object objection expense expenses expenditure expenditures outlay barrier obstacle constraint pressure preference preferences restriction restrictions allergy allergies allergens spice spices chance choice choices change changes
question questions sir madam bro boss luck sense use deal fun joke cutlery plastic straw straws napkins bag contact call calls bell
cash card cards upi wallet coins spoon spoons fork cutlery hours minutes patience
allergen breakfast lunch dinner snack snacks brunch supper meal meals dish dishes restaurant restaurants place places address name budget
review reviews rating ratings photo photos picture pictures pic pics image images detail details price prices option options history profile
setting settings account order orders cart basket bill bills receipt receipts invoice invoices total totals suggestion suggestions
recommendation recommendations menu menus cuisine cuisines category categories offer offers deals discount discounts coupon coupons
risk risks chances talk chat favour favor word words hint hints advice tip tips link links job break look manager boss owner person human agent someone somebody
moment second seconds sec secs min table seat seats taxi cab ride refund cash back doctor ambulance police phone email mail wifi password code app website
login company office gift gifts present surprise party event events invitation sleep rest nap life love friend friends hug
ingredient ingredients calories nutrition stuff things thing something anything everything nothing answer answers help joke jokes story
absolutely definitely certainly strictly totally completely really truly honestly obviously simply eta follow follows following diet diets product products
condition conditions disease medical religion religious fast fasting vrat
""".split())  # noqa: SIM905 - like _STOP


def _unknown_food(food: str, start: int) -> re.Match[str] | None:
    """One or two words that can only be a food nobody listed: "olives", "olive oil"."""
    not_food = _NOT_FOOD | _KNOWN_VERBS | ORDINALS.keys() | _NUMBER_WORDS.keys() | {*QUALITIES, "spicy", "mild", "hot"}
    for words in (r"[a-z]{3,} [a-z]{3,}", r"[a-z]{3,}"):
        m = re.compile(words).match(food, start)
        if m and _THOUGHT_ENDS.match(food, m.end()) and not any(
                _is_stop(w) or w in not_food or w.endswith("ing") for w in m.group().split()):
            return m
    return None


def _allergen_meant(word: str) -> str | None:
    """The allergen behind a word that somebody is allergic to, also with a typo: "penuts", "diary"."""
    if word in _ALLERGEN_WORDS:
        return word
    return next(iter(difflib.get_close_matches(word, _ALLERGEN_WORDS, n=1, cutoff=0.8)), None) if len(word) > 3 and not _is_stop(word) else None


_A_KIND_OF_DISH = ("biryani|curry|fried rice|rice|chicken|naan|roti|paratha|kulcha|dosa|sandwich|pizza|burger|omelette|omelet|roll|wrap|pasta|noodles|soup|salad|cake|cheesecake|"
                   "shake|milkshake|pulao|korma|tikka|bhurji|pakora|kebab|toast|kheer|lassi|coffee|tea|ice cream")
_WHAT_IS_INSIDE = re.compile(r"(?:with|containing|of|from|using|in|contain|have|use|put|lack(?:s|ing)?|sans)$|(?<!^don't )(?<!^do not )(?<!^not to )include$")


def _dish_named_after_it(food: str, start: int, cue: str, names: list[str]) -> str | None:
    """"Skip the butter chicken" is about that dish and not about dairy. "No egg biryani" stays "a biryani without egg": the menu has others."""
    found = re.compile(rf"(?:{'|'.join(re.escape(name) for name in names)}|(?:{_A}) (?:{_A_KIND_OF_DISH}))(?=(?:e?s)?\b)").match(food, start)
    if not found or _WHAT_IS_INSIDE.search(cue):
        return None  # "nothing made with egg noodles" is about what is inside
    dish, kind = found.group(), found.group().split(" ", 1)[-1]
    the_one = re.search(r"\b(?:the|my|our|that|those) $", food[:start])
    may_be_another = kind != "chicken" and (dish not in names or any(name != dish and name.endswith(f" {kind}") for name in names))
    return None if not the_one and may_be_another and cue in ("no", "without", "zero", "minus") else dish


def _read_list(food: str, position: int, mine: bool, tokens: set[str], cue: str, allergic: bool, names: list[str]) -> tuple[list[tuple[str, str]], int]:
    """Read "peanuts, dairy or soy" after a cue. Returns [(kind, word)] and where the list ends."""
    items: list[tuple[str, str]] = []
    end = position
    while True:
        joiner = _JOIN_NEXT if items else _JOIN_FIRST
        m = re.compile(rf"{joiner}(?:({_A})\b|([a-z]+))").match(food, end)
        if not m:
            break
        if m.group(1):
            dish = None if mine or allergic else _dish_named_after_it(food, m.start(1), cue, names)
            items.append(("dish", dish) if dish else ("allergen", m.group(1)))
            end = m.start(1) + len(dish) if dish else m.end()
            continue
        word = m.group(2)
        meant = _allergen_meant(word) if allergic else None
        if meant:
            items.append(("allergen", meant))
            end = m.end()
            continue
        if _singular(word) in _UNLISTED and (allergic or _singular(word) not in tokens):
            items.append(("unlisted", _singular(word)))
            if _food_token(word, tokens):  # "no chickpeas": avoid chole, and say that other dishes cannot be checked
                items.append(("dish", _food_token(word, tokens) or ""))
            end = m.end()
            continue
        if re.fullmatch(r"chinese|biryani|desserts?|seafood|salads?", word):
            items.append(("dish", _singular(word)))
            end = m.end()
            continue
        listed = re.search(r"\b(?:or|nor|and)\b", food[end:m.start(2)])
        if items and word in _ABOUT_FOOD and not (listed and _food_token(word, tokens)):  # "no wheat, veg please", "no nuts, spicy noodles"
            break
        # A run of catalogue words is a dish to avoid: "no paneer", "not the masala dosa".
        phrase, stop = [], m.start(2)
        for w in re.finditer(r"\s*([a-z]+)", food[m.start(2):]):
            token = _food_token(w.group(1), tokens)
            if token is None or _is_stop(w.group(1)):
                break
            phrase.append(token)
            stop = m.start(2) + w.end()
        if phrase and not set(phrase) <= _WEAK:
            items.append(("dish", " ".join(phrase)))
            if allergic:  # "allergic to chicken" counts for the whole chat, not only for this order
                items.append(("unlisted", " ".join(phrase)))
            end = stop
            continue
        if mine and word not in _STOP | _NOT_FOOD | _ABOUT_FOOD:
            items.append(("unlisted", _singular(word)))
            end = m.end()
            continue
        named_one = re.search(r"\b(?:an?|another) $", food[position:m.start(2)])  # "without a doubt" is about no food
        unknown = _unknown_food(food, m.start(2)) if _AVOIDS_ANYTHING.fullmatch(cue) and not named_one else None
        if unknown:
            items.append(("unlisted", _singular(unknown.group())))
            end = unknown.end()
            continue
        break
    return items, end


def _read_restrictions(food: str, vocab: list[str]) -> tuple[dict[str, Any], str]:
    menu, tokens = _index(tuple(vocab))
    data: dict[str, Any] = {"allergens": [], "my_allergens": [], "unchecked": [], "avoid_dishes": []}

    def record(items: list[tuple[str, str]], mine: bool) -> None:
        for kind, word in items:
            if kind == "allergen":
                data["allergens"] += _ALLERGEN_WORDS[word]
                if mine:
                    data["my_allergens"] += _ALLERGEN_WORDS[word]
                if word == "seafood":  # shellfish, and also fish, which no menu lists: the names of the dishes tell
                    data["avoid_dishes"].append("fish")
                    data["unchecked"] += ["fish"] if mine else []
            elif kind == "dish":
                data["avoid_dishes"].append(word)
            else:
                data["unchecked"].append(word)

    told, asks_who = food, _ASKS_WHO.search(food)
    if asks_who:  # "are you allergic to nuts?" says nothing about the user
        food = _blank(food, *asks_who.span())
    for m in _CELIAC.finditer(food):
        record([("allergen", "gluten")], True)
        food = _blank(food, *m.span())
    for m in _TO_THE_LIST.finditer(food):  # "add dairy to my allergies"
        named = [("allergen", word) for word in re.findall(rf"\b(?:{_A})\b", m.group(1))]
        unknown = [word for word in re.findall(r"[a-z]+", m.group(1)) if not _is_stop(word)] if not named else []
        record(named + [("unlisted", _singular(word)) for word in unknown], True)
        food = _blank(food, *m.span())
    for m in _REACTION.finditer(food):
        start = max((cut.end() for cut in _NEXT_THOUGHT.finditer(food, 0, m.start())), default=0)
        after = _NEXT_THOUGHT.search(food, m.end())
        thought = food[start:after.start() if after else len(food)]
        causes = [*re.finditer(rf"\b(?:{_A})\b", thought)]
        asked = _ASKS_IF.search(thought.lstrip())
        if causes and not asked and not _DENIED.search(food[start:m.start()]):
            record([("allergen", cause.group()) for cause in causes], True)
            for begin, end in [m.span(), *((start + cause.start(), start + cause.end()) for cause in causes)]:
                food = _blank(food, begin, end)

    # "lactose intolerant", "nut and soy allergy" (about the person), then "gluten free" (about the food)
    group = rf"((?:{_A})(?:\s*(?:,|and|&|or)\s*(?:{_A}))*)"
    for pattern, mine in ((rf"\b{group}[\s-]+(?:se )?{_ALLERGY}\b", True), (rf"\b{group}[\s-]+free\b(?! (?:of|from)\b)", False)):
        for m in re.finditer(pattern, food):
            record([("allergen", w) for w in re.findall(rf"\b(?:{_A})\b", m.group(1))], mine)
            food = _blank(food, *m.span())
    for m in re.finditer(r"\b([a-z]{3,}) (?:allerg(?:y|ies)|intolerance|sensitivity)\b(?! (?:to|of|towards)\b)", food):  # "a mushroom allergy", "a penut allergy"
        meant, word = _allergen_meant(m.group(1)), _singular(m.group(1))
        if meant or not (_is_stop(m.group(1)) or word in _NOT_FOOD or word in _HOW_BAD):
            record([("allergen", meant)] if meant else [("unlisted", word), *([("dish", word)] if word in tokens else [])], True)
            food = _blank(food, *m.span())
    for cue, mine in ((_MINE_CUE, True), (_AVOID_CUE, False)):
        for m in cue.finditer(food):
            if food[m.start():m.end()].strip() != m.group().strip():
                continue  # already understood as part of an earlier list
            allergic = bool(re.search(_ALLERGY, m.group()))
            items, end = _read_list(food, m.end(), mine, tokens, m.group(), allergic, [name for _, name in menu])
            if items:
                record(items, mine)
                food = _blank(food, m.start(), end)
    if data["allergens"] and not data["my_allergens"] and _FOR_HEALTH.search(told) and not asks_who:
        data["my_allergens"] = list(data["allergens"])  # "no dairy, I'm allergic", "the doctor said no gluten"
    if "onion" in data["unchecked"] and "garlic" in data["unchecked"]:
        data["diet"] = "jain"  # "no onion, no garlic" is how many people ask for Jain food
        data["unchecked"] = [w for w in data["unchecked"] if w not in ("onion", "garlic")]
    for m in re.finditer(r"\beggless\b", food):
        record([("allergen", "egg")], False)
        food = _blank(food, *m.span())
    found = None
    if "diet" not in data:
        for _, pattern, diet in _DIET_WORDS:
            found = re.search(pattern, food)
            if found:
                data["diet"] = diet
                break
    mine, vegan = _MY_DIET.search(food), _VEGAN.search(food)
    if vegan:  # vegetarian without dairy and egg: rules that add up with any other diet
        record([("allergen", "dairy"), ("allergen", "egg")], bool(mine and _VEGAN.search(mine.group())))
        data["diet"] = strictest(data.get("diet"), "veg")
    if data.get("diet") and mine:
        data["my_diet"] = data["diet"]
    word = (_DIET_WORD.search(food, *found.span()) or (found if "egg" in found.group() else None)) if found else None
    for understood in filter(None, (word, vegan)):  # so they are not unread words any more
        food = _blank(food, *understood.span())
    return {k: (list(dict.fromkeys(v)) if isinstance(v, list) else v) for k, v in data.items() if v}, food


# --------------------------------------------------------------------------- limits

_RUPEES = r"(?:rs\.?|inr|₹)?\s*"
_NOT_TIME = r"(?!\s*(?:min|mins|minute|minutes|people|persons|guests|friends)\b)"
_MORE_THAN = r"(?:(?:a (?:rupee|paisa|penny) )?(?:more than|over|above|beyond)|past|higher than|greater than|north of)"
_THE_MOST = (r"(?:(?:max(?:imum)?|highest|upper|top|spending|overall|total|absolute) )*(?:max(?:imum)?|ceiling|highest|(?<=\bmaximum )(?:total|amount|bill|spend|price|order(?: total)?)|"
             r"(?<=\bmax )(?:total|amount|bill|spend|price|order(?: total)?)|the most (?:that )?(?:i|we)(?:'ll| will| can| could| want to| would| am willing to)? (?:like to )?(?:pay|spend|go|afford)(?: for (?:it|this|everything|the order))?)")
_LIMIT_BEFORE = re.compile(
    r"\b(?:under|below|south of|less than|within|up ?to|max(?:imum)?\.?(?: of)?|not more than|no more than|at most|cheaper than|(?:not|without) (?:exceeding|crossing|surpassing)|"
    r"(?:don't|do not|doesn't|does not|can't|cannot|can not|won't|will not|shan't|shall not|shouldn't|should not|mustn't|must not|may not|refuse|loath|not|never) (?:want to |able to |to )?"
    rf"(?:(?:spend|go|pay|cost|be|get|afford|come to|add up to|reach|total) {_MORE_THAN}|exceed|surpass|cross)|(?:not|nothing|no|never) {_MORE_THAN}|"
    rf"{_THE_MOST}(?: ?(?:of|is|=|:|at|should be|will be|must be))?|"
    r"(?:budget|limit|cap)(?:\s+(?:it|this|that|everything|(?:the|my|this) (?:order|total|bill|spending|cart)|for (?:the|my|this|today's) \w+|for today))?"
    rf"(?:\s+(?:of|is now|is|to|at|as|should be|will be))?)\s*(?:of\s+)?{_RUPEES}(\d{{2,6}})\b{_NOT_TIME}")
_STRICTLY = re.compile(r"(?:under|below|south of|less than|cheaper than)\b")  # "under 300" leaves out 300 itself. "Up to", "at most" and a budget include it
_LIMIT_AFTER = re.compile(r"(?:₹|\brs\.?\s*|\b)(\d{2,6})\s*(?:rs|rupees|₹)?\s*(?:(?:is (?:my |the |our )?)?(?:max(?:imum)?|budget|(?:upper )?limit|cap|ceiling)|or less|or under|at most|tops|"
                          r"is (?:all|the most|as (?:high|much|far) as) (?:i|we))\b")
# "I'm not going to pay more than 300", "I can't afford anything over 300": only these words may stand in between. "I don't mind paying more" is no limit.
_REFUSES = r"(?:\b(?:not|cannot|never|no|nothing|refuses?|loath)|n't)"
_BETWEEN = (r"(?:want|able|going|gonna|willing|prepared|planning|allowed|supposed|to|be|have|need|get|me|us|anything|something|dish(?:es)?|that|which|it|the|a|any|total|bill|order|food|meal|delivery|"
            r"i|i'm|i'll|i'd|we|we're|we'll|we'd|can|could|will|would|shall|should|way|ever|even|let|rather|like|is|are|for|at|all|up|go(?:es|ing)?|comes?|adds?|reach(?:es)?|take|takes|taking|spend(?:ing)?")
_NOT_MORE_THAN = re.compile(rf"{_REFUSES}(?: {_BETWEEN}|pay(?:ing)?|costs?|costing|afford|put|use)){{1,8}}? {_MORE_THAN}\s*(?:of\s+)?{_RUPEES}(\d{{2,6}})\b{_NOT_TIME}")
_IS_TOO = r"(?:is|are|would be|will be) (?:(?:just|way|simply|far|a bit|really|definitely) )*"
_TOO_MUCH = re.compile(
    rf"\b{_MORE_THAN}\s*{_RUPEES}(\d{{2,6}})\b{_NOT_TIME}(?: ?(?:rs|rupees))? {_IS_TOO}(?:too (?:much|expensive|high|costly|pricey|dear)|out of (?:(?:my|our|the) )?(?:budget|question|reach|range)|"
    r"beyond (?:my|our|the) (?:budget|means|limit|reach)|not (?:ok|okay|possible|an option|allowed|acceptable)|unacceptable|unaffordable)\b")
_LIMIT_FOR = re.compile(rf"\b(?:for|with|in)\s+(?:(?:rs\.?|inr|₹)\s*(\d{{2,6}})\b|(\d{{2,6}})\s*(?:rs|rupees)\b)|\bfor (\d{{3,6}})\b{_NOT_TIME}(?!\s*(?:pm|am|o'clock|days|of us)\b)")
_LIMIT_HAVE = re.compile(  # "I only have 500", "I've got 500 rupees", "I want to spend around 500"
    rf"\b(?:(?:only|just) (?:have|got|spend|afford|pay)|(?:have|got|spend|afford|pay) (?:only|just)|spend(?: (?:around|about|up ?to))?|willing to (?:pay|spend)(?: up ?to)?|"
    rf"all (?:that )?(?:i|we)(?:'ve got| have(?: got)?| can (?:spend|afford|pay)| want to (?:spend|pay)) is) {_RUPEES}(\d{{2,6}})\b{_NOT_TIME}|"
    r"\b(?:i|we)(?:'ve)?(?: have)?(?: got)?(?: only| just)? (?:(?:rs\.?|inr|₹)\s*(\d{2,6})\b|(\d{2,6})\s*(?:rs|rupees)\b)|"
    r"\b(?:i|we)(?:'ve| have)(?: got)? (\d{3,5})(?= ?(?:$|[.,!?;)]|(?:with|on) (?:me|us)\b|(?:left|today|now|please|and|so|to spend|in (?:cash|total|all))\b))")
# "A pizza around 300", "my budget is about ₹500": the careful reading. Genie says which limit it uses, so more is one sentence away.
_LIMIT_ABOUT = re.compile(rf"\b(?:around|about|roughly|approx(?:imately)?\.?|nearly|close to)\s*(?:(?:rs\.?|inr|₹)\s*(\d{{2,6}})\b|(\d{{2,6}})\s*(?:rs|rupees|bucks)\b|"
                          rf"(\d{{3,6}})\b{_NOT_TIME}(?!\s*(?:[:.]\d|(?:pm|am|o'clock|hours?|hrs?|days|of us|k?cal(?:ories)?|g|gm|grams?|ml|km|m|met(?:er|re)s?|orders|dishes|places|restaurants)\b)))")
_ASKS_THE_PRICE = re.compile(r"\W*(?:(?:and|so|ok|okay|hey|hi|genie|then|but)\W+)*(?:is|are|isn't|aren't|does|do(?! (?:you|they|we|i)\b)|did|will|would|was|why|how)\b")
_LIMIT_RAISE = re.compile(
    rf"\b(?:raise|increase|lower|reduce|decrease|change|bring|take|set|keep|hold) (?:it|that|this)(?: up| down)? (?:to|at) {_RUPEES}(\d{{2,6}})\b{_NOT_TIME}")
_LIMIT_WORDS = re.compile(r"\b(?:budget|limit|cap)\b")
_SMALL_AMOUNT = re.compile(  # up to 25 it could also be portions ("at most 2") or minutes, so it must look like money: "under 20", "max ₹20"
    r"(?:₹|\brs\.?|\binr) ?\d{2}\b|\b\d{2} ?(?:rs|rupees)\b|"
    r"\b(?:under|below|less than|cheaper than) \d{2}(?= ?(?:$|[.,!?;)]|(?:please|pls|and|with|for|that|each|total|only|in|within|from)\b))")

# What the user wants with a limit, said without an amount. Taking a limit away gives freedom away, so it needs clear words, like a
# yes does. "No, keep the limit", "don't remove it" and "is there no limit?" must never do it.
_KIND_OF = r"(?:(?:spending|price|budget|money|order|total|upper|current|old|same|such) )*"
_AMOUNT = rf"{_RUPEES}\d{{2,6}}(?: ?(?:rs|rupees)\b)?"
_MY_LIMIT = rf"(?:(?:the|my|our|your|this|that|any|an?) )?(?:{_AMOUNT} )?{_KIND_OF}(?:limits?|cap|budget)\b(?: of {_AMOUNT})?"
_CLAUSE_ENDS = (r"(?=(?: (?:please|pls|thanks|then|now|today|tonight|genie|anymore|any more|at all|this time|for (?:now|me|today)|"
                r"(?:for|on) (?:this|the|my|today's) \w+))* ?(?:$|[.!?,;:]|(?:and|but|so)\b))")
_NO_LIMIT = re.compile(
    rf"\b(?:(?:no|without|without (?:an?|any|the|my)) {_KIND_OF}(?:limits?|cap|budget)|no more limits?|"
    rf"(?:don't|do not|haven't|no longer) (?:want to )?(?:have|need|want|got|use|set|keep) (?:an?|any|the|that|this) {_KIND_OF}(?:limit|cap))\b{_CLAUSE_ENDS}|"
    r"\b(?:limit|budget|price|money) (?:doesn't|does not) matter\b|\bmoney is no (?:object|issue|problem)\b")
_NOT_REALLY = re.compile(r"(?:\b(?:never|not|if|unless|when|was|were|had)\b|n't\b)[^.?!,;]*$")  # "I never said no limit"
_DROP = r"(?:remove|delete|forget(?: about)?|ignore|drop|lift|cancel|clear|get rid of|take (?:off|away))"
_DROP_LIMIT = re.compile(
    r"(?:^|[.!,;:]|\b(?:and|but|then|so)\b) ?(?:(?:please|just|also|now|ok|okay|yes|yeah|no|well|actually|genie|hey|hi|oh|wait|sorry|then|"
    r"(?:i|we)(?:'d| would)? (?:want|like|need|have) (?:you )?to|(?:can|could|would|will) (?:you|we|i)|let's|let us|"
    rf"you (?:can|could|may|should)|i said|go ahead and),? )*(?P<limit>{_DROP} {_MY_LIMIT}|take {_MY_LIMIT} (?:off|away|out))"
    r"(?! (?:increase|change|raise|removal|warning|message|question|reminder|check|to)\b)")
_CHANGE = r"(?:raise|increase|lower|reduce|decrease|change|set|update|adjust|extend|move)"
_LEAVE_LIMIT = re.compile(  # "don't remove the limit", "no need to raise it to 500": the amount is not wanted either
    r"\b(?:don't|do not|never|not|no need to|without)(?: (?:ever|want|you|to|going|need|please|have|even))* (?:"
    rf"(?:{_DROP}|{_CHANGE}|touch) {_MY_LIMIT}(?: (?:to|at) {_AMOUNT})?|{_CHANGE} (?:it|that|this)(?: up| down)? (?:to|at) {_RUPEES}\d{{3,6}}\b)")
_CHANGE_LIMIT = re.compile(
    rf"\b(?:{_CHANGE}|add|want|need) (?:(?:the|my|our|this|that|an?) )?(?:(?:new|different|other|higher|lower|bigger) )?{_KIND_OF}(?:limit|cap|budget)\b|"
    rf"\b(?:new|different|another|other|higher|lower|bigger) {_KIND_OF}(?:limit|cap|budget)\b|"
    rf"\b(?:can|may|could|okay|ok|fine|allowed)\b[^.?!,;]* (?:over|above|beyond|exceed|cross) {_MY_LIMIT}")
_KEEP_LIMIT = re.compile(
    r"(?:\b(?:please|and|but|stay|stays|remain|keep|stick|without|going|go|it|this|everything|is|nothing|not|the total|my total) )*"
    r"\b(?:keep|leave|respect|remember|mind|follow|to|within|in|inside|under|below|over|above|beyond|than|exceed(?:ing|s)?|cross(?:ing|es)?|"
    rf"break(?:ing|s)?|fits?) {_MY_LIMIT}(?: (?:as it is|as is|the same|unchanged))?")
_ORDER_SCOPE = re.compile(r"\b(?:total|maximum is|max is|ceiling|(?:the most|to) (?:i|we)\b[a-z' ]* (?:pay|spend|go|afford)|overall|altogether|in all|(?:whole|entire|this) order|everything|keep it|spend|budget|limit|cap|pay|afford|exceed|cross|"
                          r"go (?:over|above|beyond)|stays?|it (?:should|shouldn't|must|mustn't|can't|cannot)|is (?:all|the most) (?:i|we))\b")
_ITEM_SCOPE = re.compile(r"\b(?:each|apiece|per (?:dish|plate|person|head|item|piece))\b")
_ONLY_THOSE = re.compile(  # "only those under 110 please": of the list on the screen. "Five of those under 480" is a limit for the order
    r"\W*(?:(?:ok|okay|and|now|hmm|so|then|please|pls|can you|could you|i want|i'd like|i only want|let me see|let's see|what about|how about|which are|any of)\W+)*"
    r"(?:(?:show|give|list|get|find|tell)(?: me| us)? )?(?:(?:only|just) )?(?:the )?(?:those|these|(?<=the )(?:ones|options|dishes|items)|(?<=only )(?:ones|options|dishes|items))"
    r"(?: (?:that|which))?(?: (?:are|is|cost|costs|costing|priced))? "
    r"(?P<limit>(?:under|below|less than|cheaper than|up ?to|within|at most|max(?:imum)?|not more than) (?:rs\.? ?|₹ ?|inr )?\d{2,5})(?: (?:rs|rupees|inr|bucks))?(?: each| apiece)?"
    r"(?:\W+(?:please|pls|thanks|only))*\W*")
_KEEP_TOTAL = re.compile(r"\bkeep (?:it|(?:the |my )?(?:total|order|bill|price))\b")
_ETA = re.compile(r"(?:\b(?:in|within|under|below|by|before|at most|up ?to|max(?:imum)?\.?(?: of)?|(?:less|faster|quicker|sooner|(?:not|no) (?:more|longer|later)) than)\s+"
                  r"(?:(?:the|next|about|around|just|only|under|less than|at most|max(?:imum)?|up ?to)\s+)*(\d{1,3})\s*-?\s*(?:min|mins|minute|minutes)\b)|"
                  r"(?:\b(\d{1,3})\s*-?\s*(?:min|mins|minute|minutes)\s+(?:max(?:imum)?|or (?:less|under)|delivery|tops|at (?:the )?(?:most|latest)|is (?:my|our) (?:limit|max(?:imum)?)|"
                  r"is (?:all|the most|the longest|as long as) (?:i|we))\b)")
_MINUTES = r"(\d{1,3})\s*-?\s*(?:min|mins|minute|minutes)\b"
_LONGER_THAN = r"(?:(?:more|longer|later|slower) than|over|above|beyond|past)"
_ETA_IN_WORDS = (  # "I can't wait more than 30 minutes", "anything over 30 minutes is too long", "I've only got 30 minutes"
    re.compile(rf"{_REFUSES}(?: {_BETWEEN}|wait(?:ing)?|sit(?:ting)?|hang(?:ing)?|around|here|arrives?|gets)){{0,8}}? {_LONGER_THAN} {_MINUTES}"),
    re.compile(rf"\b{_LONGER_THAN} {_MINUTES} {_IS_TOO}(?:too (?:long|much|late|slow)|out of the question|not (?:ok|okay|possible|an option|acceptable)|unacceptable)\b"),
    re.compile(rf"\b(?:(?:only|just) (?:have|got|wait|spare)|(?:have|got|wait|spare) (?:only|just)|(?:i|we) (?:can|could) (?:wait|spare)(?: for| up ?to)?|(?:i|we)(?:'ve| have)(?: got)?|"
               rf"all (?:i|we)(?:'ve got| have(?: got)?| can (?:wait|spare)) is|(?:my|our) (?:lunch |tea |coffee )?(?:break|lunch) (?:is|lasts)(?: only| just)?) {_MINUTES}"))
_SOONER_THAN = re.compile(r"\b(?:under|below|before|(?<!no )(?<!not )(?:less|faster|quicker|sooner) than)\b")


_OR_MORE = r"(?: ?(?:\+|plus)| ?(?:or|and) (?:more|above|higher|better|up|over))"
_RATED = re.compile(  # "rated 4.5 or more", "a rating above 4", "a 4+ star place"
    rf"\b(?:rat(?:ing|ings|ed)|stars?|score) (?:(?:is|are|of|at|least|above|over|more|than|minimum|min|higher|better|from|not|no|less|a|an|the) )*(\d(?:\.\d)?)(?![\d.]*\d)"
    rf"(?: ?stars?)?{_OR_MORE}?|"
    rf"(?:\b(?:at least|above|over|more than|minimum(?: of)?|min|higher than|better than|with|rated) )*(?<![\d.₹])\b(\d(?:\.\d)?){_OR_MORE}? ?-?(?:stars?|rated|rating)\b{_OR_MORE}?")


def _limit_wish(body: str) -> str | None:
    if _LEAVE_LIMIT.search(body):
        return "keep"
    if any(not _NOT_REALLY.search(body[:m.start()]) for m in _NO_LIMIT.finditer(body)) or _DROP_LIMIT.search(body):
        return "remove"
    return "change" if _CHANGE_LIMIT.search(body) else "keep" if _KEEP_LIMIT.search(body) else None


_FROM_THE_OLD = re.compile(r"\bfrom (?:rs\.? ?|₹ ?|inr )?\d{2,6} (?:rs |rupees |inr |bucks )?(?=to (?:rs\.? ?|₹ ?|inr )?\d{2,6}\b)")  # "the limit from 300 to 500"


def _read_limits(body: str, question: bool) -> dict[str, Any]:
    data: dict[str, Any] = {}
    wish, amounts = None if question else _limit_wish(body), body
    old, unwanted = _DROP_LIMIT.search(body), _LEAVE_LIMIT.search(body)
    if old and re.search(r"\d", old["limit"]):  # "forget the 300 limit, make it 500": 300 is the old one
        amounts = _blank(amounts, *old.span("limit"))
    if unwanted:  # "don't raise the limit to 500"
        amounts = _blank(amounts, *unwanted.span())
    amounts = _FROM_THE_OLD.sub("", amounts)
    for pattern in (_LIMIT_BEFORE, _LIMIT_AFTER, *(() if question else (_NOT_MORE_THAN, _TOO_MUCH)), _LIMIT_FOR, _LIMIT_HAVE, _LIMIT_RAISE, _LIMIT_ABOUT):
        m = None if pattern is _LIMIT_ABOUT and _ASKS_THE_PRICE.match(body) else pattern.search(amounts)
        amount = next((int(g) for g in m.groups() if g), None) if m else None
        if amount and (amount > 25 or _LIMIT_WORDS.search(amounts) or _SMALL_AMOUNT.search(amounts)):
            data["max_total"], data["limit_below"] = amount, bool(_STRICTLY.match(m.group())) if m else False
            break
    if wish == "remove" and "max_total" not in data and (new := re.search(r"\b\d{3,6}\b", amounts)):
        data["max_total"] = int(new.group())  # "remove the limit, 500 is fine": that is a new limit, not none
    if "max_total" in data:
        if _ITEM_SCOPE.search(body):
            data["limit_scope"] = "item"
        elif _ORDER_SCOPE.search(body) or pattern in (_LIMIT_HAVE, _NOT_MORE_THAN, _TOO_MUCH):
            data["limit_scope"] = "order"
    else:
        data["limit_wish"] = wish
    m = _ETA.search(body)
    if m:  # times are whole minutes too, so "under 40 minutes" is "within 39"
        data["max_eta_minutes"] = max(5, min(240, int(m.group(1) or m.group(2)) - bool(_SOONER_THAN.search(m.group()))))
    elif not question and (m := next(filter(None, (pattern.search(body) for pattern in _ETA_IN_WORDS)), None)):
        data["max_eta_minutes"] = max(5, min(240, int(m.group(1))))
    return data


# --------------------------------------------------------------------------- wishes

_SWEET = (r"sweet(?! and sour)(?=\s*(?:$|[.,!?;:)&+]|(?:dish(?:es)?|tooth|things?|items?|foods?|stuff|ones?|treats?|snacks?|options?|bites?|cravings?|and|or|but|please|pls|"
          r"under|below|within|for|to|from|at|that|which|in|with|now|today|tonight|after|less|not|instead|too|also|as|then|like|around|near|is|are|i)\b))")
_CUISINE_WORDS = [
    (r"south indian", "South Indian"), (r"north indian|punjabi|mughlai", "North Indian"),
    (r"indo[- ]?chinese|chinese", "Chinese"), (r"street food|chaats?", "Street Food"), (r"healthy|salads?", "Healthy"),
    (rf"desserts?|sweets|mithai|{_SWEET}", "Desserts"), (r"sea ?food", "Seafood"),
]
_MEAL_WORDS = [(r"breakfast", "breakfast"), (r"lunch", "lunch"), (r"dinner|supper", "dinner"), (r"snacks?", "snack")]
_LESS_SPICY = re.compile(
    r"\b(?:less spic(?:y|e)|not (?:really )?(?:an? )?(?:big |huge |great )?(?:fans? of|into) (?:(?:very|too|any|hot|so) )*(?:spic(?:y|es?)|hot|chill?i)|milder|gentler|non[- ]spicy|don't (?:want|like|need|eat) (?:(?:it|anything|something|too|very|so|my food|food) )*(?:spicy|hot|spice)|(?:not|nothing|not anything) (?:(?:too|very|so|that|as|at all) )?(?:spicy|hot)|"
    r"too (?:spicy|hot)|(?:without|no|low|little|less) (?:too |so )?(?:much )?(?:spice|heat)|(?:keep|make|have) the (?:spice|heat|chill?i)(?: level)? (?:low|lower|down|mild|minimal)|(?:go )?(?:easy|light|low) on (?:the )?(?:spice|heat|chill?i)s?|tone (?:it )?down|reduce the spice|"
    r"(?:isn't|aren't|shouldn't be|can't be) (?:(?:too|very|so|that|really) )?(?:spicy|hot)|"
    r"(?:can't|cannot|can not|couldn't|don't|do not) (?:handle|take|tolerate|eat|stand|like|manage) (?:(?:the|any|much|too|very|so|hot|a lot of) )*(?:spice|spicy|spices|heat|chill?i))\b")
_MORE_SPICY = re.compile(r"\b(?:spicier|hotter|more spic(?:y|e)|too (?:mild|bland)|(?:extra|very|super|really) (?:spicy|hot))\b")
_RELATIVE_SPICE = re.compile(
    r"\b(?:less spic(?:y|e)|milder|gentler|too (?:spicy|hot|mild|bland)|spicier|hotter|more spic(?:y|e)|not (?:so|that|as) spicy|"
    r"tone (?:it )?down|reduce the spice)\b")
_LVL = r"(?:\d{1,2}|zero|one|two|three|four|five)"
_SPICE_NOUN = r"(?:spice|spicy|spiciness|heat|hotness|chill?i)"
_AT_MOST = r"(?:at most|max(?:imum)?(?: of)?|up ?to|(?:no|not) (?:more|higher|hotter|spicier) than|not (?:above|over))"
_AT_LEAST = r"(?:at least|min(?:imum)?(?: of)?|(?:no|not) (?:less|lower|milder) than|not (?:below|under))"
_SPICE_LEVEL = re.compile(  # "with spice level 0", "at most spice level 2", "spice level 3 or more", "zero spice", "level 1 spice"
    rf"(?:\b(?:with|at|of|and|having|has) )?(?:\b(?:a|the) )?"
    rf"(?:(?:\b(?P<max1>{_AT_MOST}) |\b(?P<min1>{_AT_LEAST}) |\b(?P<under1>under|below|less than|lower than) |\b(?P<over1>over|above|more than|higher than) )?"
    rf"(?:\b{_SPICE_NOUN} (?:level|rating)s?|\b(?:spice|spiciness|heat)(?= (?:(?:of|is|at|=|{_AT_MOST}|{_AT_LEAST}) )?(?:\d|zero))|(?P<bare>\blevel))(?: of| is| at| =|:)?"
    rf" ?(?:(?P<max2>{_AT_MOST}) |(?P<min2>{_AT_LEAST}) |(?P<under2>under|below|less than|lower than) |(?P<over2>over|above|more than|higher than) |between )?"
    rf"\b(?P<one>{_LVL})\b(?: ?(?:-|–|to|and|or) ?(?P<two>{_LVL})\b)?(?: ?(?:/|out of) ?(?P<scale>5|10|five|ten)\b)?"
    r"(?P<max3> (?:or|and) (?:less|lower|below|under|milder)\b| max(?:imum)?\b| at most\b)?(?P<min3> (?:or|and) (?:more|higher|above|up|hotter)\b|\+| at least\b| min(?:imum)?\b)?"
    rf"(?P<said> (?:of )?{_SPICE_NOUN}(?: level)?\b)?"
    rf"|\b(?P<none>zero|0) {_SPICE_NOUN}(?: level)?\b)(?! ?(?:min|rs|rupee|₹|dosas|idlis|plates?|portions?))")
_LEVELS = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5}
_A_FLOOR = re.compile(r"\b(?:floor|deliver\w*|building|tower|apartment|flat|address|lift|parking|office)\b")


def _read_spice_level(body: str) -> tuple[str | None, str]:
    """The menus give a level from 0 to 5, and so may the user. Returns "low-high" and the text without it."""
    for m in _SPICE_LEVEL.finditer(body):
        if m["bare"] and not m["said"] and (_A_FLOOR.search(body) or not re.match(r"(?:with|at|of) |level", m.group())
                                            or re.search(r"\b(?:to|on|in|and) +$", body[:m.start()])):
            continue  # "deliver it to level 2"
        if m["none"]:
            return "0-0", _blank(body, *m.span())
        first, second = (min(5, _LEVELS.get(n, int(n) if n.isdigit() else 0)) if n else None for n in (m["one"], m["two"]))
        low, high = sorted((first, first if second is None else second))
        if m["max1"] or m["max2"] or m["max3"]:
            low = 0
        elif m["min1"] or m["min2"] or m["min3"]:
            high = 5
        elif m["under1"] or m["under2"]:
            low, high = 0, max(0, high - 1)
        elif m["over1"] or m["over2"]:
            low, high = min(5, low + 1), 5
        return f"{low}-{high}", _blank(body, *m.span())
    return None, body


_EXTREMES = ("cheapest", "mildest", "spiciest", "fastest", "best", "priciest")  # in the order of the groups below and in _PICK
_SUPERLATIVE = re.compile(
    r"\b(?:(cheapest|least expensive|(?:lowest|smallest|minimum|least)[- ](?:priced?|prices|costs?)|costs? (?:me )?(?:the )?least|cost the lowest)|"
    r"(mildest|least spicy|(?:lowest|least) spic(?:e|iness)(?: level)?)|(spiciest|most spicy|hottest|(?:highest|most) spic(?:e|iness)(?: level)?)|"
    r"(fastest|quickest|(?:shortest|least|lowest) (?:delivery |waiting |prep(?:aration)? )?time)|"
    r"((?:best|highest|top)[- ]rated|(?:best|highest|top) (?:ratings?|reviews?|stars?)|(?:best|top) (?=(?:[a-z]+ ){0,2}(?:restaurants?|places?|eater(?:y|ies))\b))|(most expensive|priciest|costliest|highest[- ](?:priced?|prices|costs?)|costs? (?:me )?the most))\b")
_DIET_FOOD_ONLY = re.compile(r"\b(?:only |strictly |pure )*(?:jain|veg(?:etarian|gie)?|eggetarian|vegan|no[- ]meat) (?:food|dishes|items?) only\b|\bonly (?:jain|veg(?:etarian)?|eggetarian|vegan) (?:food|dishes|items?)\b")
_ANY_FOOD = re.compile(r"\b(?:things?|dish(?:es)?|food|meals?|anything|something|everything|places?|restaurants?|around|near)\b")
_WHICH_ONE = re.compile(r"\bwhich (?:one|of (?:them|these|those))\b|\bwhich is\b|\bwhat(?:'s| is) the (?:best|better) (?:one|option|choice)\b")
_ALL_OF_THEM = re.compile(  # "is everything vegetarian?", "do any of these have nuts?": not only the dish mentioned last
    r"\b(?:any|all|each|both|every(?:thing|one| (?:dish|item|one))|anything|which|one) (?:of (?:this|these|them|those|it)|(?:here|in) (?:my |the )?(?:cart|order|list|basket))\b|"
    r"\b(?:in|about|for) (?:my|the|this) (?:whole |entire )?(?:cart|basket|order|meal)\b|"
    r"\b(?:is|are|does|do) (?:everything|all|both|they all|these all|all of (?:it|them|these|this))\b")
_IS_IT_THE = re.compile(r"\b(?:is|was) (?:it|this|that)(?: one| dish)? (?:really |actually |also )?the\b")
_PLACES = re.compile(  # restaurants in general, not "the restaurant", and not "place the order"
    r"\b(?:restaurants|places|eateries)\b|^(?:the )?place (?:with|that has|which has) the (?:lowest|highest|cheapest|best|shortest)\b|(?<!\bthe )(?<!\bthis )(?<!\bthat )(?<!\bmy )\brestaurant\b|"
    r"\b(?:which|what|any|good|nice|best|rated|cheapest|fastest|nearest|closest) (?:(?:south |north )?indian |chinese |dessert |biryani |seafood |healthy |street food )?place\b|\b(?:what|who|anything|anyone)(?:'s| is)? (?:still )?open\b")
_BEST_PLACE = re.compile(
    r"\b(?:from|at|by|in|of) (?:the |your |a |any )?(?:best|highest|top)(?:[- ]rated)? (?:restaurants?|places?|eater(?:y|ies)|kitchens?|shops?)\b|"
    r"\b(?:restaurant|place|kitchen|shop) (?:with|that has|which has|having) (?:the )?(?:best|highest|top) (?:ratings?|reviews?|stars?)\b|"
    r"\b(?:best|highest|top)(?:[- ]rated)? (?:restaurants?|places?|eater(?:y|ies)) (?:for|with|serving|selling|that (?:has|have|serves?|sells?)|to (?:get|eat|order|buy|have))\b")
_CHEAPER = re.compile(
    r"\bcheaper\b(?! than (?:rs|₹|\d))|\bless expensive\b|\blower price\b|\bcosts? less\b(?! than (?:rs|₹|\d|a hundred))|\bmore affordable\b|"
    r"\btoo (?:expensive|costly|pricey)\b|\btoo much(?= *(?:$|[.,!?]| for| money))")
_FASTER = re.compile(r"\b(?:faster|quicker|sooner)\b(?! than (?:\d|half an|an? |one |thirty|twenty|forty|sixty))|\btoo (?:slow|long)\b")
_DIFFERENT = re.compile(
    r"\b(?:something|anything) (?:else|different)\b|\banother (?:option|dish|suggestion|choice|idea)\b|\bother (?:options?|dishes|choices|ideas)\b|"
    r"\bmore options\b|\bshow me (?:more|others|another)\b|\b(?:find|suggest|recommend|see|try)(?: me)? another(?: one)?(?= *(?:$|[.,!?]))|\bwhat else\b|\bdifferent (?:dish|one|option)\b|"
    r"\b(?:don't|do not|didn't) (?:like|want|fancy) (?:it|that|this|these|those|them|any)\b|\bnot (?:that|this) one\b|\bnone of (?:these|those|them)\b|"
    r"^\W*(?:none|neither)(?: of (?:them|these|those))?(?: please| thanks)?[\s.!]*$")


# "Don't make it spicy", "nothing too heavy": the opposite of the word that follows.
_NOT_SO = (r"\b(?:don't|do not|not|nothing|never|unless|no)(?: (?:make|want|show|recommend|suggest|give|get|add|order|send|me|us|it|it's|that|this|them|is|be|"
           r"anything|something|any|a|an|too|very|so|really|dishes|food|to))* ")
_NOT_HOT = re.compile(_NOT_SO + r"(?:spicy|hot|fiery)\b")
_NOT_LIKE = re.compile(_NOT_SO + rf"(?P<quality>{'|'.join(QUALITIES)})\b")


def _read_wishes(rest: str) -> dict[str, Any]:
    """Cuisine, meal, spice and mood, read after dishes and restrictions were removed."""
    data: dict[str, Any] = {}
    unlike = _NOT_LIKE.search(rest)
    if unlike:
        rest = _blank(rest, *unlike.span("quality"))
    for pattern, cuisine in _CUISINE_WORDS:
        if re.search(rf"\b(?:{pattern})\b", rest):
            data["cuisine"] = cuisine
            if cuisine == "Desserts":
                data["meal_type"] = "dessert"
            break
    for pattern, meal in _MEAL_WORDS:
        if re.search(rf"\b(?:{pattern})\b", rest):
            data["meal_type"] = meal
    if _LESS_SPICY.search(rest) or _NOT_HOT.search(rest):
        data["spice"] = "less_spicy"
    elif _MORE_SPICY.search(rest):
        data["spice"] = "more_spicy"
    elif re.search(r"\bmild\b", rest):
        data["spice"] = "mild"
    elif re.search(r"\bmedium[- ]spicy\b", rest):
        data["spice"] = "medium"
    elif re.search(r"\b(?:spicy|hot|fiery)\b", rest):
        data["spice"] = "spicy"
    extreme = _SUPERLATIVE.search(rest)
    if extreme:
        data["pick"] = _EXTREMES[next(i for i, group in enumerate(extreme.groups()) if group)]
        data.pop("spice", None)  # "the least spicy" is about the order, not about spicy food
    data["qualities"] = [q for q in QUALITIES if re.search(rf"\b{q}\b", rest)]
    if unlike and unlike["quality"] in ("heavy", "filling"):
        data["qualities"].append("light")
    if re.search(r"\bhealthi(?:er|est)\b", rest):
        data["qualities"].append("healthy")
    if re.search(r"\b(?:cheapest|least expensive|inexpensive|affordable)\b", rest):
        data["qualities"].append("cheap")
    if re.search(r"\b(?:asap|quickly|fast|fastest|urgent(?:ly)?|quickest)\b", rest):
        data["qualities"].append("quick")
    for name, pattern in (("cheaper", _CHEAPER), ("faster", _FASTER), ("different", _DIFFERENT)):
        if pattern.search(rest):
            data["compare"] = name
            break
    data["recommendation_requested"] = bool(re.search(
        r"(?:whatever|anything) (?:they|you) (?:recommend|suggest|like|think|want|prefer)|\bup to you\b|\byour call\b|\brecommend|\bsuggest|surprise me|(?:your|chef'?s) (?:choice|pick|special)|"
        r"\bbest (?:dish|thing|one)\b|\b(?:you|they) (?:choose|decide|pick)\b", rest))
    return data


# --------------------------------------------------------------------------- questions and requests

_OPENERS = (r"(?:(?:hey|hi|hello|ok|okay|so|and|also|please|genie|then|well|yes|no|but|actually|wait|now|oh|"
            r"i'm (?:(?:so|very|really|super) )?(?:hungry|starving)(?: today)?)[\s,!.]+)*")
_POLITE = re.compile(
    rf"^{_OPENERS}(?:(?:can|could|will|would|may) (?:you|i|we)|why (?:don't|do not) (?:you|we|i))(?: (?:please|kindly|just|also|maybe))*\s+"
    r"(?=(?:order|get|have|add|book|buy|remove|delete|swap|replace|switch|change|make|cancel|track|clear|empty|show|see|view|"
    r"recommend|suggest|find|give|bring|send|checkout|check out|place|double|update|reduce|increase|set|start|keep|avoid|take|put|"
    r"list|try|do|raise|lower|limit|drop|lift|forget|ignore)\b)")
_CAN_I_CANCEL = re.compile(rf"^{_OPENERS}(?:can|could|may) (?:i|we) (?:still )?cancel\b")
_ABOUT_CANCELLING = re.compile(r"\bcancel\w*\b.*\b(?:orders?|delivery)\b|\b(?:orders?|delivery)\b.*\bcancel\w*\b|\b(?:i|we) cancel\b")
# "Don't forget to add a dosa", "you forgot the dosa", "you didn't remove it": they ask for it.
_REMINDS = re.compile(
    rf"^{_OPENERS}(?:(?:(?:don't|do not|never) forget|you (?:forgot|missed)|i forgot) (?:to (?=(?:add|order|get|include|put|remove|swap|change|make)\b)|"
    rf"(?=(?:the|a|an|{_NUM}) (?!.*\b(?:limit|budget|allerg\w*|diet)\b)))|you (?:didn't|did not) (?=(?:add|order|get|include|remove|swap|change|make)\b))")
_THE_PAST = re.compile(  # "I had a dosa yesterday" orders nothing
    r"\b(?:i|we|you|genie|they|he|she|my \w+)(?:'ve|'d)? (?:(?:have|has|had|already|just|once|also|only|accidentally|wrongly) )*"
    r"(?:ordered|had|ate|eaten|tried|added|bought|removed|cooked|made|gave|sent|brought|delivered|received)\b(?! (?:to|better|enough|up)\b)"
    r"[^,.;:!?]*?(?=$|[,.;:!?]|\b(?:so|but|and|now|then)\b)|"
    r"\b(?:the|my|that|this) (?:[a-z]+ ){1,3}(?:was|were|wasn't|weren't)\b[^,.;:!?]*?(?=$|[,.;:!?]|\b(?:so|but|and|now|then)\b)")
_QUESTION_START = re.compile(
    rf"^{_OPENERS}(?:(?:(?:until|till|by|since|for|from|at|in|with) )?(?:what|which|who|whom|whose|when|where|why|how)|is|are|was|were|am i|do (?:you|i|we|they)|does|did|has|"
    r"have (?:you|i|we)|can|could|will (?:i|it|you|the|this|that|they)|would (?:it|you|the|this|that)|should|shall|may i|any|"
    r"(?:don't|doesn't|didn't|isn't|aren't|can't|couldn't|won't|shouldn't|haven't|hasn't) (?:you|they|we|i|it|the|this|that|my|there)|"
    # "If I cancel, do I get a refund": the question follows the condition.
    r"(?:if|when|suppose)\b.*\b(?:(?:do|does|will|would|can|could|should|shall|am) (?:i|we|you|it|they|that|this|there)|what (?:happens|will|would|do)|"
    r"how (?:much|long|many)))\b|(?<!care )(?<!matter )(?<!know )\bhow much (?:is|are|does|do|will|would)\b")
# "Is milk bad for me?" does not say that it is. "Do you know that milk is bad for me?" does.
_ASKS_IF = re.compile(
    rf"^{_OPENERS}(?:is|are|was|were|do|does|did|can|could|will|would|may|might|should|has|have) "
    rf"(?:(?:the|a|an|any|some|this|that|these|those|your|eating|too much) )*(?:{_A})\b")
_ASK_TO_BE_TOLD = re.compile(
    rf"^{_OPENERS}(?:compare|tell me|let me know|i(?:'m| am) (?:wondering|curious)|i wonder|i(?:'d| would) like to know|i want to know|"
    r"(?:the )?(?:price|cost) of|explain|describe)\b")
_PRICE = re.compile(r"\bhow much\b|\bprices?\b|\bcosts?\b|\bhow (?:expensive|costly|cheap)\b|\brate of\b")
_TOTAL = re.compile(r"\b(?:total|bill|pay|owe|altogether|come to|in all|my (?:order|cart))\b")
_TRACK = re.compile(
    r"\b(?:is|are) (?:(?:my|our|the) (?:[a-z]+ ){1,4}(?:coming|arriving|on (?:its|the|their) way|out for delivery|being (?:made|cooked|prepared|delivered))|(?:my|our) (?:[a-z]+ ){1,4}(?:late|delayed|ready|done))\b|"
    r"\bwhere(?:'s| is| are) (?:my|our) (?!(?:cart|basket|budget|limit|address|profile|options?|account)\b)(?:[a-z]+ ){0,3}[a-z]+\b|"
    r"\b(?:has|have) (?:my|our) (?:[a-z]+ ){1,4}(?:left|shipped|arrived|been (?:sent|dispatched|shipped|delivered|picked up|cooked|made))\b|"
    r"\btrack(?:ing)?\b|\bwhere(?:'s| is) (?:my|the) (?:food|rider|(?:[a-z]+ ){0,3}(?:order|delivery))\b|\border status\b|\bstatus of (?:my|the) (?:[a-z]+ ){0,3}(?:order|delivery)|"
    r"\bhow long (?:until|till|before|for) (?:my|the) (?:food|(?:[a-z]+ ){0,3}(?:order|delivery))|\b(?:has|is) (?:my|the) (?:food|(?:[a-z]+ ){0,3}(?:order|delivery)) "
    r"(?:left|here|coming|arriv\w*|been|on)|\bwhen (?:will|does|is) (?:my|the) (?:food|(?:[a-z]+ ){0,3}(?:order|delivery))\b|"
    r"\bhow far (?:along |away )?(?:is|are) (?:my|the) (?:order|food|delivery|rider|driver)\b|\bhow far along\b")
_CART_VIEW = re.compile(
    r"\b(?:show|view|see|what'?s|what is|whats|check|open|list)\b.*\b(?:cart|basket)\b|^\s*(?:my )?(?:cart|basket)\s*$|"
    r"\bwhat (?:have i|did i|do i have)\b.*\b(?:added|order(?:ed)?|so far|cart)\b|"
    r"\bhow many (?:[a-z]+ ){1,4}(?:do (?:i|we) have(?! to\b)|have (?:i|we)|did (?:i|we) (?:add|order|get|take|put)|am i (?:getting|ordering)|are (?:there )?in (?:my|the|our) (?:cart|order|basket))\b")
_ABOUT_ME = re.compile(
    r"\bwhat(?:'s| is| are)? (?:do you (?:know|remember) about me|my (?:diet|allerg\w*|budget|limit|preferences?|address|restrictions?))|"
    r"\b(?:do you (?:know|remember)|you remember) (?:my|that i|what i|i'm|about)\b|\bwhat do you (?:know|remember)\b|\bam i\b|"
    r"\bwhat (?:are|do|will) you (?:still |now )?(?:leav(?:e|ing) out|avoid(?:ing)?|keep(?:ing)? (?:in mind|out|to))\b|"
    r"\bwhat (?:allerg\w*|diet|restrictions?|preferences?|limit|budget) (?:do|have|are|did)\b|"
    r"\b(?:is there|do i have|did i set|have i set|what(?:'s| is| was)|(?:what|how) about) (?:still )?(?:an?|any|no|the|my) (?:spending |budget |price )?(?:limit|budget|cap)\b|"
    r"\bhow much (?:can|may|could) (?:i|we) (?:still )?spend\b")
_WITHIN_LIMIT = re.compile(r"\b(?:within|in|under|below|over|above|fits?|exceed\w*|break\w*) (?:the|my|our) (?:\w+ )?(?:limit|budget|cap)\b")  # "am I over my limit?"
_PRICE_CHECK = re.compile(  # "is the dosa under 300?", "does it cost more than 300?": a question about the price, and no limit for the order
    r"^\W*(?:(?:and|so|ok|okay|hey|hi|genie|then|but)\W+)*(?:is|are|isn't|aren't|does|do|will|would|was)\b(?! (?:there|you|i|we|they (?:have|sell|serve)|any(?:one|body)|my (?:order|cart))\b)[^.?!,;]*?"
    r"(?:\b(?P<at_most>(?:not|no) more than|within|up ?to|at most|max(?:imum)?)|\b(?P<under>under|below|(?:less|cheaper|lower) than)|\b(?P<at_least>at least|not (?:less|under|below)(?: than)?)|"
    r"\b(?P<over>over|above|(?:more|higher|costlier|dearer|more expensive) than)) "
    r"(?:(?:my|the|our) (?:\w+ )?(?P<budget>budget|limit)\b|(?P<amount>(?:rs\.? ?|₹ ?|inr )\d{2,5}|\d{3,5}|\d{2} ?(?:rs|rupees|bucks))\b(?! ?(?:min|km|kilomet|met|cal|kcal|kilocal|g\b|gram|kg|ml|people|person|star|%|percent|am\b|pm\b)))")
_ADDRESS = re.compile(r"\b(?:address|deliver(?:ed|ing)? to|where will it|which address)\b")
_CONTAINS = re.compile(r"\bwhat(?:'s| is| goes) in(?:side)? (?!my\b|the (?:cart|basket|menu|order))|\b(?:contain\w*|allergens?|ingredients?|made (?:with|of|from)|in it|in that|in this|in them|safe for me)\b")
_IS_THERE_IN = re.compile(rf"\b(?:is|are) there (?:any )?(?:{_A})\b.*\bin\b|\bany (?:{_A})\b[^.?!]*\bin (?:my|the|this|that|it|them|these|here)\b")
_DOES_IT_HAVE = re.compile(r"\b(?:does|do|has|have|did) (?:it|this|that|these|those|they)\b|\bis (?:it|this|that) (?:made|got)\b")
_AVAILABLE = re.compile(
    r"\b(?:do|does|did|have) (?:you|they|he|she|it|the\w*|this place|we)?\s*(?:have|got|serve|sell|offer|do)\b|\bhave you got\b|"
    r"\b(?:is|are) there\b|\bany\b|\banything\b|\bwhich\b|\bwhat (?:about|kind|sort|type)\b|\bhow about\b|\bwhere can i\b|"
    r"\b(?:available|options?|choices|menu|serve|serving|on offer)\b|"
    r"\bwhat\b.*\b(?:dish|dishes|food|places|restaurants|have|desserts?|snacks?)\b")
_RECOMMEND = re.compile(
    r"\brecommend|\bsuggest|\bwhat(?:'s| is) (?:good|nice|best|popular|tasty)\b|\bwhat (?:should|shall|can|could) i (?:eat|order|get|have|try)\b|"
    r"\b(?:any|some) (?:ideas?|suggestions?|recommendations?)\b|\bhelp me (?:choose|pick|decide)\b|\bbest\b|\bwhich (?:one )?(?:is|would be) (?:better|best)\b")
_BROWSE = re.compile(
    rf"^{_OPENERS}(?:show|list|find|search|see|view|browse|explore|look(?:ing)? for|i(?:'m| am) looking for|what(?:'s| is) (?:on|available))\b|"
    r"\bgive me (?:some |a few )?(?:options|choices)\b|\bmenu\b")
_BUY = re.compile(
    rf"^{_OPENERS}(?:order|add|buy|book|get(?: me| us)?|send(?: me| us)?|bring(?: me| us)?|give(?: me| us)?|"
    r"i(?:'d| would) (?:like|love)|i(?:'ll| will) (?:have|take|get|go with|try)|i want|we want|i need|we need|"
    r"let(?:'s| us) (?:get|order|have|go with|try)|have|put|take|try|place an order for)\b"
    r"(?!\s+(?:to (?:know|see|cancel|track|remove|change|check|ask|spend|pay|keep|stay|stick|go|set|raise|lower|increase|reduce)|rid of))")


_A_GOOD_PLACE = re.compile(  # "is the restaurant any good?" is not about the dish
    r"\b(?:is|are) (?:the|that|this|their) (?:restaurant|place|shop|kitchen) (?:any |really |very |actually |a )?(?:good|nice|popular|reliable|clean|famous|okay|ok)\b|"
    r"\b(?:how good is|what about|tell me (?:more )?about|know about) (?:the|that|this) (?:restaurant|place|shop)\b")


# "Is it suitable for someone who is lactose intolerant?" asks about dairy. It says nothing about the people who will eat.
_FOR_ANYBODY = re.compile(r"\b(?:for|can|could|should|may) (?:some(?:one|body)|any(?:one|body)|people|a person|persons|those|guests|customers) (?:who|with|that|having|on)\b")
# "My friend eats chicken. Find something we can both eat": the first sentence orders nothing.
_SOMEONE_EATS = re.compile(rf"(?:^|(?<=[.!;,]))\s*(?:(?:and|but|while|though) )?{_SOMEONE} (?:(?:also|usually|always|often|sometimes|still|happily) )*"
                           r"eats? (?:(?:meat|chicken|mutton|beef|pork|fish|eggs?|prawns?|seafood|non-?veg(?:etarian)?|everything|anything|food|and|or|all|kinds|of|too|though)\b[ ,]*)+(?=[.!;,]|$)", re.IGNORECASE)
_ASKS_FOR_FOOD = re.compile(r"\b(?:find|show|suggest|recommend|order|get|add|want|need|give|looking|what|which)\b", re.IGNORECASE)


def _question_kind(body: str, rest: str, data: dict[str, Any], dish: bool, asked: list[str], places: bool) -> tuple[str, str | None]:
    """Which read-only answer a question needs. Nothing here can change a cart."""
    wants = dish or data.get("cuisine") or data.get("meal_type") or data.get("spice") or data.get("max_total") \
        or data.get("allergens") or data.get("diet") or data.get("restaurant_name") or data.get("same_restaurant") \
        or data.get("qualities")
    if _CAN_I_CANCEL.search(body) or _ABOUT_CANCELLING.search(body):
        return "ask_info", "refund" if re.search(r"\b(?:refund\w*|money|charg\w+|fees?|penalty|pay)\b", body) else "order"
    if _TRACK.search(body):
        return "track_order", "order"
    if data.get("price_check"):
        return "ask_price", "total" if _TOTAL.search(body) and not dish else "price"
    if _WITHIN_LIMIT.search(body) and not dish:
        return "ask_price", "total"
    if _ABOUT_ME.search(body) and not dish:
        return "ask_info", "address" if _ADDRESS.search(body) else "preferences"
    if data.get("goes_with_cart") and not dish and not places:  # "what do you recommend with it?"
        return "recommend", None
    if data.get("one_of"):  # "which is cheaper, a dosa or an idli?"
        return "browse", None
    if data.get("pick"):  # "what's the cheapest dosa?"
        if places:
            return "browse", "places"
        return "recommend" if data["pick"] == "best" and not data.get("target_reference") else "browse", None
    if _PRICE.search(body) or (_TOTAL.search(body) and not dish and re.search(r"\b(?:total|bill|pay|owe)\b", body)):
        return "ask_price", "price" if dish or not (_TOTAL.search(body) or data.get("avoid_dishes")) else "total"
    if _CART_VIEW.search(body):
        return "view_cart", None
    if data.get("compare") or data.get("other_restaurant") or (_RELATIVE_SPICE.search(rest) and not dish):
        return "refine", None
    if places:
        return "browse", "places"  # "which restaurants are open?"
    if asked and (_CONTAINS.search(body) or _IS_THERE_IN.search(body) or not re.search(r"\b(?:do|have) you\b", body)):
        return "ask_info", "ingredients"
    if _CONTAINS.search(body) and not _AVAILABLE.search(rest.replace("in it", "")) or re.search(r"\b(?:what|which) allergens?\b", body):
        return "ask_info", "ingredients"
    if re.search(r"\bin (?:my|the) (?:cart|basket)\b", body):
        return "view_cart", None  # "is it still in the cart?"
    if re.search(r"\b(?:safe|suitable|(?:ok|okay|fine|good|alright) for me)\b|\bcan (?:i|we) (?:eat|have) (?:it|this|that|them)\b", body):
        return "ask_info", "ingredients"
    if (re.search(r"\b(?:open|closed?|closes|hours|rating|rated|far|deliver)\b", body) and not _ADDRESS.search(body)
            and (data.get("restaurant_name") or data.get("same_restaurant")
                 or re.search(r"\b(?:is|are|when|does|do|how) (?:it|they|that|this)\b|\b(?:the|that|this) (?:restaurant|place|shop|kitchen)\b", body))):
        return "ask_info", "restaurant"
    if _A_GOOD_PLACE.search(body):
        return "ask_info", "restaurant"
    if _RECOMMEND.search(body):
        return "recommend", None
    if _AVAILABLE.search(body) and not data.get("every") and (wants or not re.search(r"\b(?:it|this|that|they|them)\b", body)):
        return "browse", None
    if data.get("max_eta_minutes") or re.search(r"\bhow long\b|\bwhen (?:will|would|does|is)\b|\bhow (?:fast|soon|quick)|\bhow many minutes\b|\barriv", body):
        return "ask_info", "time"
    if data.get("spice") or re.search(r"\bspic|\bhot\b", body):
        return "ask_info", "spice"
    if data.get("diet") and not dish and re.search(r"^\W*(?:(?:and|so|ok|okay) )?what(?:'s| is| are| else is) (?:all |the |here )*(?:pure )?(?:veg|jain|egg)", body):
        return "browse", None  # "what's vegetarian?"
    if data.get("diet") or re.search(r"\bveg\b", body):
        return "ask_info", "diet"
    if _ADDRESS.search(body):
        return "ask_info", "address"
    if dish and re.fullmatch(r"[\s,.!?]*(?:(?:a|an|one|some|the|please|and|maybe)[\s,.!?]*)*", rest):
        return "browse", None  # just "masala dosa?"
    if set(data.get("qualities", [])) - SOFT_QUALITIES and not dish and not re.search(r"\b(?:it|this|that|they|them)\b", body):
        return "browse", None  # "what's cheap around here?"
    return "ask_info", "general"


# --------------------------------------------------------------------------- commands

_START_OVER = re.compile(r"\bstart (?:over|again|afresh|fresh|from scratch|a new order)\b|^\s*(?:reset|new order)\b")
_CANCEL_ORDER = re.compile(r"\b(?:cancel|call off|abort)\b.*\b(?:orders?|delivery)\b|\border (?:to be )?cancell?ed\b")
_ALL_ORDERS = re.compile(r"\b(?:orders|all|both|every|each|except)\b")
_ONE = r"(?: (?:one|orders?|delivery)\b)"
_WHICH_ORDER = tuple((name, re.compile(words)) for name, words in (
    ("last", rf"\b(?:last|latest|newest|(?:most )?recent|new){_ONE}|\bjust (?:now )?(?:placed|made|ordered)\b|\b(?:placed|made|ordered) just now\b"),
    ("first", rf"\b(?:very )?(?:first|1st|oldest|earliest){_ONE}|\border (?:number |no\.? ?|# ?)?1\b|\bordered first\b"),
    ("second", rf"\b(?:second|2nd){_ONE}|\border (?:number |no\.? ?|# ?)?2\b"), ("third", rf"\b(?:third|3rd){_ONE}|\border (?:number |no\.? ?|# ?)?3\b"),
    ("previous", rf"\b(?:previous|earlier|older|old|prior|former){_ONE}|\border before (?:that|this|it|the last)\b"), ("other", rf"\bother{_ONE}")))
_IN_MY_ORDER = re.compile(r"\b(?:from|in|on|off|out of) (?:my|the|this|that) (?:[a-z]+ )?(?:order|cart)\b")  # "cancel the dosa from my order" is about the dosa
_THE_ORDER_WITH = re.compile(  # with every dish blanked out: "cancel my [dosa] order", "track the order with the [dosa]", "cancel my first order, the [dosa]"
    r"\b(?:order|delivery)\b[\s,.]*(?:(?:the|my|a|an|one|with|for|of|that|which|has|had|is|was|it|contains|containing|i|mean|meant|meaning|please|and|only|just|now|thanks|\d+)\b[\s,.]*)*$")
# "Remove all" and "remove all items", but not "remove all the dosas" or "remove all my allergies".
_CLEAR = re.compile(
    r"\b(?:clear|empty|delete|discard|wipe|reset|dump)(?: (?:out|off|up|my|our|the|this|that|whole|entire|all|of|in|from|items?|everything|it|shopping))* (?:cart|basket)\b|"
    r"\btake (?:everything|it all|them all) (?:out|off|away)\b|\bforget everything (?:in|on|from) (?:my|the) (?:cart|basket)\b|^\W*(?:please )?(?:clear|empty) (?:it|that)(?: out)?(?: please| now)?\W*$|"
    r"\b(?:clear|empty|cancel|remove|delete|drop|scrap|get rid of|throw (?:out|away)) (?:(?:it |them )?everything\b|(?:it|them) all\b|"
    r"all(?: of)?(?: (?:it|them|this|that))?(?: (?:the|my|these|those))?(?: (?:items?|dish(?:es)?|food|things?|stuff))?"
    r"(?= *(?:$|[.,!;]|(?:please|pls|from|in|now|and|then)\b)))")
_SWAP_FOR = re.compile(r"\b(?:swap|replace|switch|exchange|substitute|trade)\s+(?:out\s+)?(.+?)\s+(?:for|with|to|by)\s+(.+)")
_CHANGE_TO = re.compile(r"\bchange\s+(.+?)\s+(?:to|into|for)\s+(.+)")
_INSTEAD_OF = re.compile(r"^(.*?)\s*\binstead of\s+(.+)")
_ONLY_A_NUMBER = re.compile(rf"(?:just |only |the )*{_NUM}(?:,? (?:please|pls|thanks))*[\s.!?]*$")
_INSTEAD = re.compile(r"^(.*?)\s*\binstead\b")
_SWAP_BARE = re.compile(r"\b(?:swap|replace|switch|exchange)\s+(it|that|this|them|(?:the |my |that )?[a-z' ]+?)\s*(?:please|now)?[.!]*$|\bchange (it|that|this)\b[\s.!]*$")
_MAKE = re.compile(r"\bmake (?:it|that|this|them|those)\s+(?:just |only |a |an |the |into |for |up to |to )*(.+)")
_MAKE_THE = re.compile(r"\bmake (?:the|my|that|this|our)\b")
_QTY_SET = re.compile(
    rf"\bmake (?:it|that|this|them|those|the .+? one|the .+?|[a-z]+(?: [a-z]+)?)\s+(?:just |only |up to |to |for )*({_NUM})\b"
    rf"(?!\s*(?:min|rs|rupee|₹|less|mild|spic|cheap|more\b|extra\b|{_SIZE}))|"
    rf"\b(?:quantity|qty|count|number)\b.*?(?:\b(?:to|is|as|be)\b|=|:)\s*({_NUM})\b|^\W*({_NUM}) (?:in (?:total|all)|altogether)[\s.!]*$|"
    rf"\b(?:change|set|update|increase|raise|bump|reduce|decrease|lower|cut|bring|take)\b.*?\b(?:to|at)\s+({_NUM})\b(?!\s*(?:min|rs|rupee|₹|\d))")
_HALF_AS_MANY = re.compile(  # "cut the dosa quantity in half". "Cut the dosa in half" would be a job for the kitchen
    r"\bhalve\b|\b(?:cut|reduce|bring|decrease|lower|drop)\b[^.!?]*\b(?:quantit(?:y|ies)|number|count|amount|portions?|servings?|plates?)\b[^.!?]*\b(?:in|by|to) half\b|"
    r"\b(?:reduce|decrease|lower|drop)\b[^.!?]*\b(?:by|to) half\b|\bhalf (?:as many|the (?:quantity|number|amount|portions?|servings?|plates?))\b|\bmake (?:it|that|them|those) half\b(?! (?:an? |the )?(?:plate|portion|serving))")
_MAKE_SOME_BETTER = re.compile(  # "make it two, less spicy"
    rf"\bmake (?:it|that|this|them|those) (?:just |only |to )*({_NUM}),? (?:and |but )?(?:(?:a (?:bit|little)|much) )?(?:(?:less|more) (?:spic|hot|expens)|mild|spic|cheaper|faster|quicker)")
_MORE = re.compile(rf"\b(?:increase|raise|bump|up(?! to\b))\b[^.!?]*?\bby (?P<by>{_NUM})\b(?!\s*(?:min|hour|hrs?\b|o'?clock|[ap]\.?m\b|[:.]\d))|\b({_NUM}|another|an extra|a)\s+(?:more|extra|additional)\b|\banother(?: one)?\b(?! (?:option|dish|suggestion|choice|idea|restaurant|place))|\bplus one\b|\bsame again\b")
_FEWER = re.compile(
    rf"\b(a|{_NUM})\s+(?:less|fewer)\b(?! (?:spic|expensive))|\b(a|{_NUM}) (?:[a-z]+ ){{1,3}}(?:less|fewer)(?= *(?:$|[.,!]|please\b))|"
    rf"\b(?:remove|take (?:off|out|away)|drop|delete|cancel)\s+(?:just |only )?({_NUM})\b(?! ?(?:st|nd|rd|th))|\b(?:take|throw|leave) ({_NUM}) (?:[a-z]+ ){{1,3}}(?:out|off|away)\b|"
    rf"\b(?:reduce|decrease|lower|cut|drop)\b(?![^.!?]*\b(?:limit|budget|price|total|spice)\b)[^.!?]*?\bby ({_NUM})\b")
_REMOVE = re.compile(
    r"\b(?:remove|delete|take (?:out|off|away)|throw (?:out|away)|get rid of|drop|scrap|lose)\b\s*(.*)|"
    r"^\s*(?:please )?cancel\s+(the .+|my .+|it|that)|\b(?:don't|do not|no longer) (?:want|need)\s+((?:the|my|that)\s+.+|"
    r"(?:it|this|that|them|these|those)(?= *(?:$|[,.;!]|(?:any ?more|now|please|after all)\b)))|"
    r"\b(?:take|throw)\s+((?:the|my|that)\s+.+?|it|that|them)\s+(?:out|off|away)\b|\bleave\s+((?:the|my|that)\s+.+?)\s+off\b")
# These words remove a dish only if one is named: "forget the dosa", "the dosa can go", "dosa out".
_REMOVE_TOO = re.compile(r"\b(?:clear|scratch|ditch|nix|dump|bin|axe|forget(?: about)?|cancel|undo|take back|not having|do without|did without|manage without)\s+((?:the|my|that|those|both|all)\s+.+)|"
                         r"\b(?:the|my|that) (.+?) (?:can|should|must|has to|needs to) go\b|^\W*(?:the |my )?([a-z ]+?) out[\s.!]*$")
# "Remove everything with dairy" is "no dairy": the rule is kept for this order, and Genie proposes a fix for the cart.
_REMOVE_WITH = re.compile(
    r"\b(?:remove|delete|drop|get rid of|take (?:out|off|away))\s+(?:everything|anything|whatever|all(?: the| my)?(?: items?| dish(?:es)?| food| things?)?|"
    r"the (?:items?|dish(?:es)?|ones?))\s+(?:with|containing|having|made (?:with|from|of)|(?:that|which) (?:has|have|contains?|includes?))"
    rf"\s+(?=(?:any |the )?(?:{_A})\b)")
# "Remove it if it has nuts" and "add it unless it has nuts" are "no nuts" too. Genie knows what is in a dish, so it needs no condition.
_THE_DISH = r"(?:it|this|that|they|these|those|(?:the|any|one) [a-z' ]+?|any(?:thing| of (?:them|it|these|those)))"
_IF_IT_HAS = re.compile(
    rf"\b(?P<if>if|in case|when|unless|as long as|provided) {_THE_DISH} (?P<not>(?:doesn't|does not|don't|do not) )?"
    rf"(?:has|have|contains?|includes?)(?: got)?(?P<none> no)?(?: (?:any|some|traces of))* (?P<what>(?:{_A})(?:(?:,| or| and)+ (?:{_A}))*)\b(?: in (?:it|them))?[\s,]*(?:then )?",
    re.IGNORECASE)
_IF_IT_IS = re.compile(
    rf"\b(?P<if>if|in case|when|unless|as long as|provided) {_THE_DISH}(?:'s| is| are|(?P<not> isn't| aren't))(?P<none> not)? "
    rf"(?P<what>(?:(?:pure|strictly) )?(?:veg|vegetarian|jain|vegan|eggetarian)|(?:{_A})[ -]free)\b[\s,]*(?:then )?", re.IGNORECASE)
# Everyday ways to order a dish without something: "with the peanuts removed", "but leave out the eggs", "w/o nuts". All of them mean "without".
_INGREDIENT = rf"(?:{_A}|(?:{'|'.join(sorted(_UNLISTED))})(?:e?s)?)"
_INGREDIENTS = rf"{_INGREDIENT}(?:(?:,? and |,? or |, | & )(?:(?:the|any|all) )?{_INGREDIENT})*"
_THE = r"(?:(?:all|any|all of) )?(?:(?:the|those|these|its|their) )?"
_AND_THEN = r"(?P<stop>[,;.] ?)?(?:\b(?:and|but|so|then|also|please|kindly|just) )*"
_THE_COOK = r"(?:them|the (?:kitchen|restaurant|chef|cook))"
_ITS_END = (r"(?= ?(?:$|[,.;:!?)]|(?:please|pls|for|and|but|or|too|also|at|under|below|within|up|with|because|cos|since|as|i|i'm|we|he|she|they|it|my|thanks?|if|so|then|today|tonight|now|"
            r"completely|entirely|from (?!(?:it|them|that|this|the|my)\b))\b))")
_IS_LEFT_OUT = re.compile(
    rf"{_AND_THEN}(?:\b(?:with|where|having|(?:that|which) (?:has|have|had)(?: had)?|(?:only )?(?:if|as long as|so long as|provided(?: that)?)|(?:i|we)(?: want| need|'d (?:like|prefer|want)| would (?:like|prefer))|have|get|"
    rf"(?:make|be) (?:sure|certain)(?: that)?|see(?: to it)? that|ensure(?: that)?|(?:ask|tell) {_THE_COOK} to (?:have|get)) )?\b{_THE}(?P<what>{_INGREDIENTS}) "
    r"(?:(?:(?:is|are|be|being|to be|should be|must be|needs? to be|(?:has|have) to be|(?:has|have) been) )?(?:(?:all|completely|entirely) )?"
    r"(?:(?:left|taken|kept|picked|cut|stripped) (?:out|off|away)|removed|omitted|excluded|eliminated|skipped|avoided|dropped|banned|banished|not (?:included|wanted|needed|required|allowed|welcome))|"
    r"(?:must|should|can|has to|have to|needs? to) go)\b(?: (?:from|of|off) (?:it|them|that|this)\b)?", re.IGNORECASE)
_LEAVE_IT_OUT = re.compile(
    rf"{_AND_THEN}(?:\b(?:(?:ask|tell) {_THE_COOK} to|(?:have|let) {_THE_COOK}|(?:i|we)(?: want|'d like| would like) (?:you|them) to|you (?:can|must|should|may|have to|need to)|(?:i|we) (?:don't|do not) (?:want|need)) )?"
    rf"\b(?:(?:(?:remove|omit|exclude|skip|drop|lose|ditch|nix|scrap|eliminate|cut|hold(?: back| on)?|(?:leave|take|cut|pick|strip|keep) (?:out|off|away)) |(?<=want |need )){_THE}(?P<what>{_INGREDIENTS})|"
    rf"(?:leave|take|cut|pick|strip|keep) {_THE}(?P<these>{_INGREDIENTS}) (?:out|off|away))\b(?: (?:from|of|off|in) (?:it|them|that|this)\b)?{_ITS_END}", re.IGNORECASE)
_OUT_OF_A_DISH = re.compile(rf"\b(?:leave|keep) (?P<what>{_THE}{_INGREDIENTS}) (?:out of|off(?: of)?|away from) (?=(?:my|our|the|that|this|a|an)\b)", re.IGNORECASE)
_NOT_WITH = re.compile(rf"{_AND_THEN}\bnot with {_THE}(?P<what>{_INGREDIENTS})\b{_ITS_END}", re.IGNORECASE)
_WITH_IT_REMOVED = re.compile(r"\bwith (?:(?:all|any) )?(?:(?:the|its) )?(?!(?:everything|anything|it|them|that|this|limits?|budget)\b)(?P<what>[a-z]+(?: [a-z]+)?) (?:left out|taken out|removed|omitted|excluded)\b", re.IGNORECASE)
_MAKE_IT_SO = re.compile(rf"{_AND_THEN}\bmake (?:it|that|them|this|mine) (?=(?:without|with no|{_INGREDIENT}[ -]free)\b)", re.IGNORECASE)
_UNLESS_MADE_WITH = re.compile(r"\bunless (?:there(?:'s| is| are)|(?:it|this|that|they)(?:'s|'re| is| are) (?:made|cooked|prepared|served|topped|filled) (?:with|in|using|from)) ", re.IGNORECASE)
_THERE_SHOULD_BE_NONE = re.compile(r"\bthere (?:shouldn't|should not|mustn't|must not|can't|cannot|had better not|better not) be (?:any )?", re.IGNORECASE)
_NOT_ONE = re.compile(rf"\bnot (?:a|one) single (?={_INGREDIENT}\b)", re.IGNORECASE)
_LEAVE_IT_IN = re.compile(rf"{_AND_THEN}\b(?:don't|do not|never) (?:leave out|skip|omit|exclude|hold|drop|remove|forget|cut) {_THE}(?P<what>{_INGREDIENTS})\b{_ITS_END}", re.IGNORECASE)
_NOT_THAT = re.compile(  # "don't leave out the eggs", "are the peanuts left out?", "I don't want the eggs removed"
    r"(?:\b(?:not|never|why|cannot|can|could|are|were|is|was|did|does|do|will|would)|n't)(?: [a-z']+){0,2} ?$|\b(?:i|we|he|she|they) (?:must|should|(?:have|has|need|needs|got|ought|try|tries) to) $", re.IGNORECASE)
_AN_EDIT_BEFORE = re.compile(  # "remove the dosa and leave out the eggs", "from the lemon rice, remove the peanuts": about the cart
    r"\b(?:remove|delete|drop|cancel|clear|empty|track)\b[^.;!?]*$|^\W*(?:(?:and|but|then|please|so) )*(?:from|in|inside|off|on|for|with) (?:the|my|that|this)\b[^,;]*,? ?$", re.IGNORECASE)
_NO_WISH_YET = _SMALL_WORDS | set("""hey hi hello now just also can could would will you kindly actually wait oh hmm sorry one more thing last first next instead maybe perhaps we want need to like the my
your order cart food dish it that this in from of on for let lets me go ahead place do""".split())  # noqa: SIM905 - like _STOP


def _said_as_without(text: str) -> str:
    """"A lemon rice with the peanuts removed", "a dosa, but leave out the eggs" -> "a lemon rice without peanuts", "a dosa, without eggs".

    A command on its own ("remove the peanuts") stays as it is: only the cart shows what it is about.
    """
    if not _NAMES_AN_INGREDIENT.search(text) and " with " not in text.lower():
        return text
    text = re.sub(r"\s+", " ", text.replace("’", "'"))
    text = re.sub(r"\bw/ ?o(?:ut)?\b", "without", text, flags=re.IGNORECASE)
    text = _NOT_ONE.sub("no ", _THERE_SHOULD_BE_NONE.sub("there should be no ", _UNLESS_MADE_WITH.sub("unless it has ", text)))

    def without(found: re.Match[str]) -> str:
        what = found["what"] or found.groupdict().get("these")
        return f"{(found.groupdict().get('stop') or '').strip()} without {what}"

    def after_a_wish(found: re.Match[str], instead: str) -> str:
        before = found.string[:found.start()]
        a_wish = set(re.findall(r"[a-z0-9]+", before.lower())) - _NO_WISH_YET and not _AN_EDIT_BEFORE.search(before) and not _NOT_THAT.search(before)
        return instead if a_wish else found.group()

    text = _IS_LEFT_OUT.sub(lambda m: m.group() if _NOT_THAT.search(m.string[:m.start()]) else without(m), text)
    text = _WITH_IT_REMOVED.sub(lambda m: m.group() if _NOT_THAT.search(m.string[:m.start()]) else f"without {m['what']}", text)
    text = _LEAVE_IT_IN.sub(lambda m: f" with {m['what']}", _NOT_WITH.sub(without, text))
    text = _OUT_OF_A_DISH.sub(lambda m: m.group() if _NOT_THAT.search(m.string[:m.start()]) else f"take {m['what']} out of ", text)
    text = _LEAVE_IT_OUT.sub(lambda m: after_a_wish(m, without(m)), text)
    return _MAKE_IT_SO.sub(lambda m: after_a_wish(m, f"{(m['stop'] or '').strip()} "), text).strip()


# Everyday ways to swap a dish, brought to one form: "swap the dosa for a lemon rice".
_GET = (r"(?:(?:please|kindly|just|maybe|can|could|may|would|i|we|you|i'd|i'll|i'm|we'd|we'll|let's|let|have|rather|like|love|want|need|prefer|take|get|give|bring|order|add|put|make|send|try|do|go|for|with|having|"
        r"me|us|it|that|in|to) )*")
_THIS_ONE = rf"(?!{_INGREDIENTS}(?: ?[,.;:]| and\b| but\b))(?:the |my |that |those |an? |both |all )?(?!(?:usual|same|order|cart|delivery|payment|everything|all|time)\b)[^,.;:!?]+?"
_THE_OTHER = r"(?:an?|the|one|two|three|some|something|\d{1,2}) [^,;:!?]+?"
_BEFORE_IT = r"^(?P<before>\W*(?:(?:ok|okay|actually|and|but|so|hey|hi|genie|please|no|wait|hmm|also|then|now|i changed my mind|on second thoughts?)\b\W*)*)"
_A_SWAP = [re.compile(pattern, re.IGNORECASE) for pattern in (
    rf"{_BEFORE_IT}(?:(?:can|could|may) (?:i|we|you) (?:please )?(?:have|get|order|give me|get me) )?(?:instead of|in place of|rather than|in lieu of) (?P<old>{_THIS_ONE})(?:, ?| (?={_GET}(?<= )))(?P<get>{_GET})(?P<new>{_THE_OTHER})(?P<end>[.!?]*)$",
    rf"{_BEFORE_IT}(?:drop|cancel|scrap|remove|delete|skip|lose|ditch|forget|leave out|take (?:off|out)|not?) (?P<old>{_THIS_ONE})(?:[,;.]| and| but)+ (?P<get>{_GET})(?P<new>{_THE_OTHER}) instead(?: please)?(?P<end>[.!?]*)$",
    rf"{_BEFORE_IT}(?P<get>{_GET})substitute (?P<new>(?:an?|some|one|two) [^,;:!?]+?) for (?P<old>(?:the|my|that) [^,.;:!?]+?)(?P<end>[.!?]*)$",
    rf"{_BEFORE_IT}(?P<get>{_GET})turn (?P<old>(?:the|my|that) [^,.;:!?]+?) into (?P<new>{_THE_OTHER})(?P<end>[.!?]*)$",
    rf"{_BEFORE_IT}(?P<get>(?:(?:please|can you|could you|let's) )?)make (?P<old>(?:the|my|that) (?!an? )(?:(?!\b(?:and|or|but)\b)[a-z ])+?) (?P<new>an? (?!(?:regular|large|special|combo|small|big|bigger|double|single|triple|half|full|few|little|bit|couple|"
    rf"lot|spicy|mild|larger|smaller|one)\b)[a-z ]+?)(?P<end>[.!?]*)$",
    rf"{_BEFORE_IT}(?P<get>)(?P<old>(?:the|my|that) [a-z ]+?) out,? (?:and )?(?P<new>{_THE_OTHER}) in(?P<end>[.!?]*)$")]
_IN_PLACE_OF = re.compile(r"\b(?:in place of|rather than|in lieu of) (?=(?:the|my|that|those|an?) )", re.IGNORECASE)
_RATHER_THAN = re.compile(r"(?P<a_wish>\b(?:rather|sooner|prefer) (?:have |get |order |take |try |eat |go for |like )?(?:an?|the|some|one|two) [^,.;:!?]+?) (?:than|over) (?=(?:the|my|that|those) )", re.IGNORECASE)
_HOW_ABOUT = re.compile(r"\b(?:how|what) about (?=(?:an?|the|some) [^?]*\binstead of\b)", re.IGNORECASE)


def _said_as_a_swap(text: str) -> str:
    """"Instead of the dosa, a lemon rice", "drop the dosa and get a lemon rice instead" -> "swap the dosa for a lemon rice"."""
    for pattern in _A_SWAP:
        said = pattern.match(text)
        if said and (pattern is not _A_SWAP[0] or said["get"] or "," in text[said.end("old"):said.start("new")]):
            return f"{said['before']}{'can you ' if '?' in said['end'] else ''}swap {said['old'].strip()} for {said['new']}{said['end']}"
    text = _RATHER_THAN.sub(r"\g<a_wish> instead of ", _IN_PLACE_OF.sub("instead of ", text))
    return _HOW_ABOUT.sub("can i get ", text)


# Everyday ways to change the cart, brought to the forms that the reader below knows: "knock one off" -> "remove one".
_PLEASE = r"(?P<end>(?:,? (?:please|pls|then|now|instead|thanks|if you can))*[\s.!?]*)$"
_NO_DISH = (r"(?:orders?|cart|basket|payment|delivery|restaurant|budget|limit|address|card|code|rest|others?|items?|total|bill|price|time|spice|food|meal|breakfast|lunch|dinner|"
            r"idea|plan|place|app|table|deal|offer|coupon|tip|menu|list|kitchen|phone|account|profile|allerg\w*|rules?|question|"
            r"and|but|or|then|if|unless|when|while|because|since|is|are|was|were|isn't|aren't|not|for|with|a|an|instead)")
_THAT_DISH = rf"(?P<dish>(?:the|my|that|those) (?:(?!\b{_NO_DISH}\b)[a-z' ]){{1,40}}?)"
_PLATES = r"(?: (?:portions?|plates?|servings?|pieces?|helpings?|nos\.?|pcs))"
_OF_THEM = rf"(?:{_PLATES}| of (?:them|those|these|it|that))"
_I_WANT = (r"(?:(?:i|we)(?:'d| would|'ll| will)? ?(?:(?:really|only|just|actually) )*(?:like(?: to have)?|take|want|need|said|say|meant|have|do|get|go (?:with|for))|(?:can|could|may) (?:i|we) (?:(?:do|have|get|make it) )?|(?:let's )?(?:do|have|get|go (?:with|for))|"
           r"sorry|oops|rather|only|just|i think)")
_TOOK_OFF = r"(?:(?:can|could) (?:you|we) (?:please )?)?(?:take|knock|get rid of|lose|subtract|minus|deduct|strike|scratch|drop|remove|cut|shave|scrap|skip)"
_NOT_THAT_MANY = re.compile(rf"^\W*{_NUM} (?:won't do|isn't enough|is not enough|is too (?:many|few|much|little))[,;.:]? (?:so |then |please |just )*(?=\S)", re.IGNORECASE)
_PUT_IN = re.compile(r"\b(?:throw|toss|chuck|pop|stick|tack|squeeze|slip) (?:in|on) (?=(?:an?|the|some|one|two|three|another)\b)", re.IGNORECASE)
_AN_EDIT = [(re.compile(pattern, re.IGNORECASE), known) for pattern, known in (
    (rf"^(?P<before>)\W*(?:on second thoughts?|i changed my mind|i've changed my mind|no,? wait),? (?P<n>{_NUM}){_PLEASE}", "i need {n}{end}"),
    (rf"{_BEFORE_IT}(?:(?:{_I_WANT}|make (?:it|that)),? )*(?P<n>{_NUM})(?:{_PLATES}| ?x| times)(?:,? (?:not|instead of|rather than|and not) (?:just |only )?{_NUM})?{_PLEASE}", "make it {n}{end}"),
    (rf"{_BEFORE_IT}(?:(?:{_I_WANT}|make (?:it|that)),? )*(?P<n>{_NUM}),? (?:not|instead of|rather than|and not) (?:just |only )?{_NUM}{_PLEASE}", "i need {n}{end}"),
    (rf"{_BEFORE_IT}(?:x ?|times |qty:? |quantity:? )(?P<n>{_NUM}){_PLEASE}", "make it {n}{end}"),
    (rf"{_BEFORE_IT}(?:from |change )?{_NUM} to (?P<n>{_NUM}){_PLEASE}", "make it {n}{end}"),
    (rf"{_BEFORE_IT}(?:- ?(?P<n>{_NUM})|(?P<m>{_NUM}) too many){_PLEASE}", "remove {n}{m}{end}"),
    (rf"{_BEFORE_IT}{_THAT_DISH} should be (?P<n>{_NUM}){_PLEASE}", "make {dish} {n}{end}"),
    (rf"{_BEFORE_IT}(?P<dish>(?:the )?[a-z' ]{{3,}}?) alone{_PLEASE}", "only {dish}{end}"),
    (rf"{_BEFORE_IT}(?:i|we)(?:'d like| want| need|'d prefer| would like)? ?(?:to have |have )?{_THAT_DISH} (?:be |to be )?(?:gone|out|off|away|removed|deleted|cancell?ed|dropped|taken (?:out|off)){_PLEASE}", "remove {dish}{end}"),
    (rf"{_BEFORE_IT}(?:have )?{_THAT_DISH} (?:(?:is|should be|must be|needs to be|has to be|to be) )?(?:off|removed|deleted|cancell?ed|dropped|taken (?:out|off)){_PLEASE}", "remove {dish}{end}"),
    (rf"{_BEFORE_IT}(?:(?:clear|empty|cancel|remove|delete|bin|drop|scrap|discard|wipe) (?:everything|(?:the )?(?:whole )?(?:lot|cart|basket|thing))|wipe (?:it|all))(?: (?:out|clean))?{_PLEASE}", "clear the cart{end}"),
    (rf"{_BEFORE_IT}(?:keep|leave) (?:just |only )?(?P<n>{_NUM}){_OF_THEM}?{_PLEASE}", "make it {n}{end}"),
    (rf"{_BEFORE_IT}(?P<n>{_NUM}) (?P<what>(?!of\b)[a-z' ]{{3,}}?) only{_PLEASE}", "only {n} {what}{end}"),
    (rf"{_BEFORE_IT}{_NUM} is (?P<n>{_NUM}) too many{_PLEASE}", "remove {n}{end}"),
    (rf"{_BEFORE_IT}(?:(?:my|our) \w+|he|she|they) (?:wants?|needs?|would like|will have) (?:one|a portion|a plate) (?:too|as well|also){_PLEASE}", "one more{end}"),
    (rf"{_BEFORE_IT}cancel (?P<dish>(?!(?:orders?|cart|delivery|it|that|this|them|these|those|everything|all|the|my|our|a|an|any|payment|checkout|last|previous|both|please|pls|now|then|instead|thanks|if|option|number|{_NUM})\b)"
     rf"[a-z' ]{{3,}}?){_PLEASE}", "remove the {dish}{end}"),
    (rf"{_BEFORE_IT}(?:the [a-z' ]+? (?:stays?|can stay),? (?:and |but )?)?{_THAT_DISH} (?:goes|must go|can go|should go|has to go){_PLEASE}", "remove {dish}{end}"),
    (rf"{_BEFORE_IT}(?:i|we)(?:'ll| will) (?:just|only) (?:have|take|keep) {_THAT_DISH}{_PLEASE}", "only {dish}{end}"),
    (rf"{_BEFORE_IT}(?:clear|empty|reset|scrap) (?:my|the|this|that|our) (?:whole |entire )?order{_PLEASE}", "clear the cart{end}"),
    (rf"{_BEFORE_IT}(?:let's |let us |i want to |we should |can we )?(?:begin|start) (?:again|anew|afresh|all over)(?: again)?{_PLEASE}", "clear the cart{end}"),
    (rf"{_BEFORE_IT}(?:{_I_WANT},? )+(?P<n>{_NUM})(?:,? (?:is|are|would be|will be) (?:enough|plenty|better|fine|good|perfect|great))?{_PLEASE}", "i need {n}{end}"),
    (rf"{_BEFORE_IT}(?P<n>{_NUM}) (?:is|are|would be|will be|sounds?) (?:enough|plenty|better|fine|good|perfect|great){_PLEASE}", "i need {n}{end}"),
    (rf"{_BEFORE_IT}{_TOOK_OFF} (?P<n>{_NUM}){_OF_THEM}?(?: (?:off|out|away))?{_PLEASE}", "remove {n}{end}"),
    (rf"{_BEFORE_IT}(?:that's|this is|it's|that is) (?P<n>{_NUM}) too many{_PLEASE}", "remove {n}{end}"),
    (rf"{_BEFORE_IT}(?P<n>{_NUM}){_OF_THEM} (?:can|must|should|has to|have to) go{_PLEASE}", "remove {n}{end}"),
    (rf"{_BEFORE_IT}{_THAT_DISH} (?:is|are) (?P<n>{_NUM}) too many{_PLEASE}", "remove {n} {dish}{end}"),
    (rf"{_BEFORE_IT}(?:(?:can|could) you |let's )?(?:up|drop|scale|go|bring|take|bump|trim|put|push|knock|crank|cut)(?: (?:it|that|this|them|{_THAT_DISH}))?(?: (?:up|down|back))? to (?P<n>{_NUM}){_OF_THEM}?{_PLEASE}", "change {it} to {n}{end}"),
    (rf"{_BEFORE_IT}a (?:second|third|fourth) (?:one|portion|plate|serving){_PLEASE}", "one more{end}"),
    (rf"{_BEFORE_IT}(?:(?:i|we)(?:'d| would|'ll| will)? ?(?:rather |like to |want to |have to |need to )?|let's |(?:can|could|would) you |(?:can|could) we )?(?:kill|eliminate|strike(?: off| out)?|cross (?:off|out)|scratch(?: off| out)?|"
     rf"pull|do away with|pass on|axe|dispense with|rule out|give up on|skip|leave out|take (?:out|off)|lose|drop|remove|delete|cancel|scrap|not have|do without|manage without|live without|go without|get rid of|dispose of|chuck(?: out)?|bin) {_THAT_DISH}"
     rf"(?: (?:off|out)(?: of (?:it|this|that|the order|my order))?| (?:from|off) (?:the|my) (?:list|order|cart)| off (?:the|my) (?:list|order|cart))?{_PLEASE}", "remove {dish}{end}"),
    (rf"{_BEFORE_IT}(?:please )?(?:cross|strike|scratch|leave|take|pull|knock|kick|cut|get) {_THAT_DISH} (?:off|out)(?: of (?:it|this|that|(?:the|my) (?:order|cart|basket))| (?:the|my) (?:list|order|cart))?{_PLEASE}", "remove {dish}{end}"),
    (rf"{_BEFORE_IT}(?:can|could|should) {_THAT_DISH} be (?:removed|taken (?:out|off)|dropped|deleted|cancelled|canceled|left out){_PLEASE}", "can you remove {dish}{end}"),
    (rf"{_BEFORE_IT}(?:throw|chuck|toss|bin|scrap|dump|forget|lose|drop|wipe) (?:it all|everything|all of (?:it|them|that)|the lot|the whole (?:thing|lot|cart|order))(?: (?:out|away))?{_PLEASE}", "clear the cart{end}"))]
# What is said about a dish asks for the same only if nothing follows: "my friend doesn't want the dosa", but "..., make it a vada" is a swap.
_SAID_ABOUT_IT = [(re.compile(pattern, re.IGNORECASE), known) for pattern, known in (
    (rf"{_BEFORE_IT[:-1]}+)(?:(?:i|we|my|our|the|that|this|about|as for|not|he|she|they)\b[a-z' ]{{0,60}}? )??{_THAT_DISH}(?:[,;:.]| so| and)+ (?:please |just |so |and |can you |could you |then )*"
     rf"(?:remove|delete|drop|cancel|scrap|lose|take|leave|skip) (?:it|that|them)(?: (?:out|off|away))?{_PLEASE}", "remove {dish}{end}"),
    (rf"{_BEFORE_IT}(?:(?:there(?:'s| is) )?no need (?:for|of)|no thanks to|(?:i'm|i am|we're|we are) (?:good|fine|ok|okay) without|(?:i'm |i am |we're |we are )?(?:not feeling|over|done with|bored of|tired of)|"
     rf"(?:i|we)(?:'ve| have)? ?(?:changed (?:my|our) minds? about|decided against)|hold off on|withdraw|uncheck|untick|deselect|discard) {_THAT_DISH}(?: any ?more)?{_PLEASE}", "remove {dish}{end}"),
    (rf"{_BEFORE_IT}let {_THAT_DISH} go{_PLEASE}", "remove {dish}{end}"),
    (rf"{_BEFORE_IT}{_THAT_DISH} (?:is|are|will be|would be) (?:enough|plenty|sufficient){_PLEASE}", "only {dish}{end}"),
    (rf"{_BEFORE_IT}(?:i|we) (?:won't|will not) (?:need|want|be needing|be having|have|take) {_THAT_DISH}{_PLEASE}", "remove {dish}{end}"),
    (rf"{_BEFORE_IT}never ?mind {_THAT_DISH}{_PLEASE}", "remove {dish}{end}"),
    (rf"{_BEFORE_IT}{_THAT_DISH} (?:was|is) (?:a mistake|an accident|not (?:meant|supposed) to be there){_PLEASE}", "remove {dish}{end}"),
    (rf"{_BEFORE_IT}(?:i|we) (?:added|ordered|put in|picked|chose) {_THAT_DISH} (?:by (?:mistake|accident)|accidentally){_PLEASE}", "remove {dish}{end}"),
    (rf"{_BEFORE_IT}(?:he|she|they|(?:my|our) \w+|nobody|no one|none of us) (?:doesn't|does not|don't|do not|no longer)? ?(?:wants?|needs?) {_THAT_DISH}(?: any ?more)?{_PLEASE}", None),
    (rf"{_BEFORE_IT}{_THAT_DISH} (?:isn't|is not|aren't|are not|is no longer|are no longer) (?:needed|wanted|required|necessary)(?: any ?more)?{_PLEASE}", "remove {dish}{end}"),
    (rf"{_BEFORE_IT}(?:i|we)(?:'ve| have) gone off {_THAT_DISH}{_PLEASE}", "remove {dish}{end}"),
    (rf"{_BEFORE_IT}(?:i|we) can (?:do|manage|live|go) without {_THAT_DISH}{_PLEASE}", "remove {dish}{end}"),
    (rf"{_BEFORE_IT}(?:(?:i|we)(?:'ll have|'ll take| want|'d like) |give me |keep )?(?:everything|all|all of it) (?:but|except(?: for)?|apart from|besides) {_THAT_DISH}{_PLEASE}", "remove {dish}{end}"))]
_TWO_OF_THE = re.compile(rf"\b(?!(?:one|1|a|an)\b)(?P<n>{_NUM}) of (?:the|your) (?!(?:first|second|third|last|same|options?|dish(?:es)?|above|cheapest|best|top|ones?|two|three|items?|things?|menu|following|most|spic\w*|mild\w*|"
                         r"list|restaurants?|places?|people|family|kids|day|order|orders|usual)\b)(?=[a-z]{3})", re.IGNORECASE)
_AN_EXTRA = re.compile(r"\ban extra (?!(?:plate|portion|serving|spoon|fork|napkin|charge|cost|fee|day|minute|hour|topping|sauce|cheese|butter|spic\w*|hot|large|big|bit|box|bag|one)\b)(?=[a-z]{3})", re.IGNORECASE)


def portions_meant(text: str, now: int) -> int | None:
    """"Two for us please", with one in the cart: the only other number of the message, if it can be a number of portions."""
    unit = r"(?! ?(?:rs|rupees|bucks|min|mins|minutes?|hours?|hrs?|km|o'?clock|[ap]\.?m|st|nd|rd|th|star|%)\b)(?![\w:%]|\.\d)"
    numbers = {to_number(found) for found in re.findall(rf"(?<![\w₹.:]){_NUM}{unit}", normalise(text))} - {None, 1, now}
    return next(iter(numbers)) if len(numbers) == 1 and 2 <= min(numbers) <= 20 else None


def _said_as_an_edit(text: str, whole: bool = True) -> str:
    """"Knock one off", "we only need two", "cross the dosa off the list" -> "remove one", "i need two", "remove the dosa"."""
    text = _PUT_IN.sub("add ", _NOT_THAT_MANY.sub("", text))
    text = re.sub(r"\bmake (?:it|that) (?=(?:an?|one) [a-z' ]+? and (?:an?|one) [a-z]+)", "", text, flags=re.IGNORECASE)  # "make that a dosa and a vada": both
    for pattern, known in [*_AN_EDIT, *(_SAID_ABOUT_IT if whole else [])]:
        said = pattern.match(text)
        if not said:
            continue
        words = {name: value or "" for name, value in said.groupdict().items()}
        if known is None:  # "my friend doesn't want the dosa", but not "my friend wants the dosa"
            if not re.search(r"n't |\bnot |\bno longer |\b(?:nobody|no one|none of us) ", said.group(), re.IGNORECASE):
                return text
            known = "remove {dish}{end}"
        if words.get("dish") and _NAMES_AN_INGREDIENT.fullmatch(words["dish"].split(" ", 1)[-1].strip()):
            return text  # "leave out the peanuts" is a rule, see _said_as_without
        words["end"] = words["end"].replace("?", "") if not known.startswith("can you") else words["end"]  # "can we do two?" asks for two
        return words["before"] + known.format(**words, it=words.get("dish") or "it")
    text = re.sub(r"^\W*(?:along|together) with (?=(?:an?|the|some|one|two) )", "also ", text, flags=re.IGNORECASE)
    return _AN_EXTRA.sub("one more ", _TWO_OF_THE.sub(r"\g<n> ", text))


_NAMES_AN_INGREDIENT = re.compile(rf"\b{_INGREDIENT}\b", re.IGNORECASE)
_TAKES_AWAY = re.compile(r"\b(?:nothing|remove|delete|drop|skip|swap|replace|change|take (?:out|off|away)|get rid of|leave out|cancel|don't (?:add|order|get|include))\b"
                         r"(?! (?:my|the|this|that) (?:order|delivery)\b)[^,.;!?]*", re.IGNORECASE)


def _rule_for_a_condition(text: str) -> str:
    """"If it has nuts, remove it" -> "no nuts". "Add it unless it has nuts" -> "Add it, no nuts". Other text stays as it is.

    The same with "if it's not veg, remove it" -> "veg" and "add it if it's nut free" -> "Add it, nut free".
    """
    has, found = _IF_IT_HAS.search(text), _IF_IT_IS.search(text)
    if not (has or found) or "?" in text:
        return text
    condition = has or found
    assert condition is not None
    turned = (condition["if"].lower() == "unless") != bool(condition["not"] or condition["none"])
    fits = turned if has else not turned  # is the dish wanted when the condition is true?
    others = f"{text[:condition.start()].rstrip(' ,')} {text[condition.end():]}".strip()
    if bool(_TAKES_AWAY.search(others)) == fits:
        return text  # "add it if it has cheese": this is a wish, not a rule
    rule = f"no {condition['what']}" if has else condition["what"]
    return f"{others if fits else _TAKES_AWAY.sub('', others).strip()}, {rule}".strip(" ,")


# "Make it two if it stays under 700" sets a limit. "Remove it if it is over 700" does not: there the condition stays.
_IF_UNDER = re.compile(
    r",?\s*\b(?:but )?(?:only )?(?:if|as long as|provided(?: that)?|unless) (?:it|this|that|they|everything|(?:(?:the|my|our) )?(?:(?:new|whole|cart|final|overall|combined|entire) )*(?:total|price|bill|order|cart|thing|sum|amount))"
    r"(?:'s| is| are| stays?| remains?| costs?| comes?(?: out)?(?: to| at)?| goes| gets| would be| will be| doesn't| does not| won't| will not|"
    r" (?:brings?|takes?|makes?|keeps?|puts?|leaves?) (?:it|everything|(?:(?:the|my|our) )?(?:(?:new|whole|cart|final|overall|entire) )*(?:total|bill|order|cart|price|sum))(?: to| at)?)*"
    r"(?P<over> (?:over|above|beyond|cross|exceeds?|more than|go (?:over|above|beyond)|higher than))? (?=(?:(?:under|below|less than|within|not more than|at most|up to|max(?:imum)?) )?(?:rs\.? ?|₹ ?|inr )?\d{2,6}\b(?! ?min))",
    re.IGNORECASE)


_TAKES_OUT = re.compile(r"\b(?:remove|delete|drop|skip|take (?:out|off|away)|get rid of|leave out|cancel|don't (?:add|order|get|include))\b", re.IGNORECASE)
_THE_WHOLE = re.compile(r"\b(?:total|bill|order|cart|everything|thing|stays?|remains?)\b", re.IGNORECASE)


def _limit_for_a_condition(text: str) -> str:
    found = None if "?" in text or _TAKES_OUT.search(_IF_UNDER.sub(" ", text)) else _IF_UNDER.search(text)
    if not found:
        return text
    refuses = bool(re.search(r"\b(?:unless|doesn't|does not|won't|will not)\b", found.group(), re.IGNORECASE))
    if refuses != bool(found["over"]):
        return text  # "if it is over 700", "unless it is under 700"
    limit = f"{'total ' if _THE_WHOLE.search(found.group()) else ''}{'under ' if found['over'] else ''}"
    return f"{text[:found.start()]}, {limit}{text[found.end():]}".strip(" ,")


_CHECKOUT = re.compile(
    r"^\W*(?:no,? )?(?:nothing|no(?:thing)? (?:else|more)|nothing (?:else|more)|no(?:t)? anything else)(?:,? (?:thanks|thank you|please|for now))?[\s.!]*$|\bthat(?:'ll| will| would|'d) be (?:all|it)\b|"
    r"\bcheck ?out\b|\bthat'?s (?:all|it|everything)\b|\bplace (?:(?:the |my |an |this )?order|it|that)\b|\bready to order\b|\bpreview\b|"
    r"\border (?:it|this|that|now)\b|\bi'?m done\b|\bfinali[sz]e\b|\bcomplete (?:the|my) order\b|\bbuy (?:it|now)\b|\bbook it\b|\bproceed\b")
_ALSO = re.compile(r"\b(?:add|also|plus|too|as well|another|and)\b")
_ORDER_IT = re.compile(r"\b(?:order|buy|book) (?:it|this|that)\b")
_ONE_MORE = re.compile(r"\b(?:add|also|more|another|extra|too)\b")  # "add two of them" is two more, "I'll take two of them" is two
_TOO_MANY = re.compile(r"\btoo many\b|\btoo much (?:food|of (?:it|this|that))\b|\b(?:less|fewer) (?:food|of (?:it|this|that|them))\b")
_MORE_OR_LESS = re.compile(r"^\W*(?:(?:ok|okay|please|i|we|want|need|would like|'d like|give me|get me|a (?:bit|little)|some) )*(?:more|less|fewer)(?: (?:please|of (?:it|this|that|them)))*[\s.!]*$")
_NO_AMOUNT = re.compile(r"\bmake (?:it|that|this|them|the [a-z ]+?) (?:to )?(?:(?:-|minus ) ?\d+|\d+\.\d+)\b")  # "make it -1", "make it 1.5"
# "Only the dosa please": of what is there, only that stays.
# "Find me something, budget 300" is a wish with a limit. "Keep the food under 300" is only a limit.
_SEEKS = re.compile(rf"\b(?:find|show|suggest|recommend|send|bring|fetch)(?: me| us)? (?:something|anything|some|any|a|an|food)\b|^{_OPENERS}(?:something|anything)\b")
_ONLY = re.compile(r"^\W*(?:(?:ok|okay|no|actually|please|i|we|want|need|would like|'d like|'ll (?:have|take)) )*(?:only|just) (?:(?:want|need|have|order|get|give me|get me) (?:an? )?)?"
                   rf"(?:(?:the|my|that|this) )?(?!(?:a|an|some|want|need|have|order|get|give|{_NUM})\b)|\bonly(?:,? (?:please|pls|thanks))?[\s.!]*$")
_EXACTLY = re.compile(rf"\b(?:only|just|exactly)\b[^.,!?]*\b{_NUM}\b|\b{_NUM}\b[^.,!?]*\b(?:(?:is|are|will be|'s) (?:enough|plenty|fine|sufficient)|only|in total|in all|altogether|not (?:\d|two|three|four))\b|,? not {_NUM}\b")
_CORRECTS = re.compile(
    r"^(?:(?:oh|hmm|ok|okay|well)[\s,!.]+)*(?:no|wait|actually|sorry|rather|i (?:meant|mean)|make that)(?:[\s,!.]+|$)")
_ADDS = re.compile(r"\b(?:add|also|order|get|buy|plus|as well|another|more)\b")
_PICK = re.compile(
    r"\b(?:the\s+)?(?:(cheap(?:er|est)|least expensive)|(mild(?:er|est)?|least spicy|less spicy)|(spicy|spici(?:er|est)|most spicy)|"
    r"((?:fast|quick)(?:er|est))|(best(?: rated)?|(?:highest|top)[- ]rated))\s+(?:one|option)\b|^\s*(?:the )?(?:(cheapest)|(mildest)|(spiciest)|(fastest|quickest)|(best))\s*(?:please)?[.!]*$")
_TAKE_IT = re.compile(
    rf"\b(?:add|get(?: me)?|give me|take|have|want|try|go with|choose|pick|send(?: me)?)\s+(?:({_NUM})\s+(?:of\s+)?)?"
    r"(?:it|that|this|them|those|these)(?: one)?(?: (?:to|in) (?:my|the) (?:cart|basket|order))?\s*(?:please|then|too)?[\s,.!]*$")
_ORDINAL = re.compile(  # a place in the list, not "last year", "first of all" or "on second thought"
    r"(?:(?<!\ba )(?<!\bone )|(?=second (?:one|option|dish)))\b(first|1st|second|2nd|third|3rd|fourth|4th|fifth|5th|last)\b(?! (?:times?|minute|night|week(?:end)?|month|year|evening|morning|"
    r"lunch|dinner|meal|order|thoughts?|things?|of all|(?:mon|tues|wednes|thurs|fri|satur|sun)day)\b)(?: one| option)?")
_NUMBERED = re.compile(rf"\b(?:option|number|choice)\s*#?\s*({_NUM})\b|\bno\.\s*(\d{{1,2}})\b|#\s*(\d{{1,2}})\b")
_TIMES = re.compile(rf"\b(?:option|number|one|dish) ?\d? ?x ?({_NUM})\b(?: please)?[\s.!]*$")  # "option 1 x 2", "the second one x 3"
_BARE_NUMBER = re.compile(rf"^{_OPENERS}(?:(?:just|only|i'll (?:take|have)|i(?:'d| would) (?:rather have|rather take|prefer)|sorry|rather|i mean|i meant|make that|not {_NUM}(?: but)?|(?:i|we) (?:want|need)|let's (?:do|have))[\s,]+)*({_NUM})(?: (?:please|instead|then|only|now|is (?:enough|fine|ok|okay|plenty|good)|will (?:do|be enough)|would do))*[.!]*$")
_ASKED_PLACE = re.compile(  # in a question a bare number is a place in the list, unless it counts something ("for 2", "2 portions")
    rf"\b(?P<nth>{'|'.join(ORDINALS)})\b(?= (?:one|option|dish|and|or)\b| ?(?:$|[?.!,]))|\b(?:option|number|choice) ?#?({_NUM})\b|#\s*(\d{{1,2}})\b|"
    r"(?:^|\b(?:between|about|of|is|are|does|do|has|and|or|compare|with|than|the) |[,(] ?)([1-9])\b(?= ?(?:$|[?.!,)])| (?:and|or|than|is|are|has|have|contains?|costs?|from|takes?|comes?|"
    r"arrives?|rated|with|any|spic\w*|mild\w*|hot|veg\w*|jain|cheap\w*|better|good|safe|free|fast\w*|less|more (?:spicy|expensive)|expensive|available)\b)")


def _places_asked_about(body: str) -> list[int]:
    found = [ORDINALS[m["nth"]] if m["nth"] else to_number(next(g for g in m.groups()[1:] if g)) for m in _ASKED_PLACE.finditer(body)]
    return list(dict.fromkeys(place for place in found if place))


_SOME_OF_IT = re.compile(rf"\b({_NUM}) of (?:them|those|these|it|that)\b")
# "1 and 2", "the first two", "the first and the third", "both", "all of them": several dishes of the list.
_PLACE = rf"(?:the )?(?:options? |numbers? |no\.? ?|# ?)?(?:{_NUM}|{'|'.join(ORDINALS)})(?: ones?| options?)?"
_WANTS = (r"(?:(?:ok|okay|yes|please|just|i|we|i'll|we'll|i'd|let's|want|like|take|have|get|get me|give me|add|order|choose|pick|go with|send|send me|also|will)[\s,]+)*")
_SEVERAL = re.compile(rf"^\W*{_WANTS}(?P<places>{_PLACE}(?:(?:\s*,\s*(?:and |or )?|\s+(?:and|plus)\s+|\s*[&+]\s*){_PLACE})+)(?: (?:please|both))*[\s.!]*$")


def _places(text: str) -> list[int]:
    """"the second one and the last one" -> [2, -1]. The "one" after an ordinal is no number."""
    found = re.finditer(rf"\b(?:(?P<nth>{'|'.join(ORDINALS)})(?: ones?)?|(?P<number>{_NUM}))\b", text)
    return [place for m in found if (place := ORDINALS[m["nth"]] if m["nth"] else to_number(m["number"]))]


_FIRST_FEW = re.compile(rf"^\W*{_WANTS}(?:the )?(?P<end>first|top|last) (?P<many>two|three|four|five|[2-5])(?: ones| options| dishes)?(?: please)?[\s.!]*$")
_ALL_LISTED = re.compile(rf"^\W*{_WANTS}(?:(?P<both>both)|all|each|everything|one of each|all (?:two|three|four|five|[2-5]))(?: (?:of )?(?:them|these|those))?(?: please)?[\s.!]*$")
_GREETING = re.compile(r"^\s*(?:hi+|hell?o+|hey+|hiya|hola|yo|namaste|namaskar|vanakkam|sat sri akal|greetings|good (?:morning|evening|afternoon)|thanks|thank you|thx|bye|goodbye|great|cool|nice|awesome|perfect)\b")
_HELP = re.compile(r"\bhelp\b|\bi (?:have|had|got|'ve got) (?:a|another|some|one)(?: \w+)? questions?\b|\bwhat can you do\b|\bhow does this work\b|\bwho are you\b")


# "A dessert to go with it", "a side that goes well with my dosa": it says where the new dish belongs. It is not a choice
# ("I'll go with that"), and the dosa is not wanted a second time.
_GOES_WITH = re.compile(
    r"\b(?:to (?:go|eat|have|pair|serve)|(?:that|which|what|anything|something) (?:goes|pairs|fits|(?:would|will|can|could|might) go)|(?:recommend|suggest)(?:ed)?(?: \w+)?|"
    r"(?:what|which \w+) (?:else )?(?:should|can|could|shall|do) (?:i|we|people) (?:have|eat|get|take|order|usually \w+))(?: \w+)? (?:along )?with "
    r"(?:it|this|that|them|these|those|(?:my|the|our)(?: (?!(?:under|below|for|from|and|or|please|within|in|that|which)\b)[a-z']+){1,3})\b")


# "Remove everything except the dosa", "clear the cart but keep the idli", "keep only the dosa", "remove the rest": the others go.
_REMOVES = r"\b(?:remove|delete|drop|discard|clear|empty|cancel|take (?:out|off|away)|get rid of)\b"
_IN_THE_CART = (r"(?:[\s,]|\b(?:of|the|my|our|these|those|it|them|this|that|items?|dish(?:es)?|food|things?|stuff|from|in|cart|basket|please|just|"
                r"i|we|added|ordered|picked|put)\b)*")
_ALL_BUT = re.compile(
    rf"{_REMOVES}{_IN_THE_CART}\b(?:everything|all|items|cart|basket)\b{_IN_THE_CART}"
    r"\b(?:except(?: for)?|but(?: not| (?:please |just )?(?:keep|leave))?|apart from|other than|besides|keep(?:ing)?|leav(?:e|ing))\s+([^.!?]+)")
_THE_OTHERS = re.compile(rf"{_REMOVES}\s+(?:everything else|all (?:the )?others?|(?:all )?(?:of )?the (?:rest|others|other (?:items|dishes|ones)))\b")
_ONLY_KEEP = re.compile(r"\b(?:only|just) (?:want to )?(?:keep|leave)\s+([^.!?]+)|\b(?:keep|leave) (?:only|just)\s+([^.!?]+)|"
                        r"\b(?:keep|leave)\s+([^.!?,]+?)\s+only\b")
_NOT_AN_ITEM = re.compile(r"\b(?:free|allerg\w*|restrictions?|preferences?|limit|budget|total|diet|orders?|door|gate|desk|reception|security)\b")
# "Remove the dosa but keep the idli", "keep the idli, but remove the dosa": nothing to do for the idli.
_AND_KEEP = re.compile(r"(?:,|\b(?:but|and))\s*(?:please |just )?(?:keep|leave) (?:the|my|both) "
                       r"(?!(?:whole|entire|total|bill|cost|price|limit|budget|order)\b)[a-z' ]+")
_KEEPS_ONE = re.compile(r"(?:please )?(?:keep|leave) (?:the|my|both) (?!(?:total|bill|cost|price)\b)[a-z' ]+$", re.IGNORECASE)


def _what_stays(body: str, vocab: list[str]) -> tuple[list[str], tuple[int, int]] | None:
    """What stays in the cart after "remove everything except the dosa", and where the message says it."""
    others = _THE_OTHERS.search(body)
    if others:
        return ["it"], others.span()
    all_but = _ALL_BUT.search(body)
    found = all_but or _ONLY_KEEP.search(body)
    named = next(g for g in found.groups() if g) if found else ""
    if not found or _NOT_AN_ITEM.search(named):
        return None
    dishes = [d.name for d in _find_dishes(named, vocab, allow_unknown=bool(all_but))]
    if not all_but and not (dishes or _nth(named)) or not all_but and re.search(r"\d", named):
        return None  # "just keep it under 400" is a limit
    return dishes or [_target(named, vocab) or "it"], found.span()


# "The second one", "all the spicy dishes", "the desserts": not a name, but it does not mean "it" either. The cart decides.
_DESCRIPTIONS = (
    (r"(?:less|least) expensive|cheap(?:er|est)", "cheapest dish"),
    (r"(?:(?:more|most) )?expensive|costl(?:y|ier|iest)|pric(?:e?y|ier|iest)", "most expensive dish"),
    (r"(?:less|least) spicy|mild(?:er|est)", "mildest dish"), (r"(?:more|most) spicy|spici(?:er|est)|hott(?:er|est)", "spiciest dish"),
    (r"spicy|hot", "spicy dish"), (r"mild", "mild dish"),
    (r"non[- ]?veg(?:etarian)?", "non-veg dish"), (r"veg(?:etarian)?", "vegetarian dish"), (r"desserts?|sweets?", "dessert"),
    (r"both", "both dishes"),
)
_EVERY = re.compile(r"\b(?:all|both|every|each|ones|dishes|items|things|desserts|sweets)\b")


def _nth(text: str) -> str | None:
    ordinal = re.search(rf"\b({'|'.join(ORDINALS)})\b", text)
    return f"{ordinal.group(1)} dish" if ordinal else None


def _described(text: str) -> str | None:
    return _nth(text) or next((name for words, name in _DESCRIPTIONS if re.search(rf"\b(?:{words})\b", text)), None)


_NO_ITEM = set("""
rating ratings star stars spice spiciness address location city note notes message instruction instructions time minutes minute limit price prices cost bill tax taxes fee fees
charge charges discount coupon offer offers profile account filter condition rule
""".split())  # noqa: SIM905 - like _STOP


def _with_size(text: str, dish: _Found) -> str:
    """"The regular rasmalai" -> "regular rasmalai", because the cart may have a large one as well."""
    size = _size_near(text, dish)
    return f"{size} {dish.name}" if size and size not in dish.name.split() else dish.name


def _target(text: str, vocab: list[str]) -> str | None:
    """The cart item an edit is about: a dish name, a description such as "second dish", or "it"."""
    dishes = _find_dishes(text, vocab, allow_unknown=False)
    if dishes:
        return _with_size(text, dishes[0])
    described = _described(text)
    if described:
        return described
    left = [w for w in _words(text) if not _is_stop(w) or w in _NO_ITEM]  # "remove the rating": that is no dish, so it must not become "it"
    return " ".join(left[:4]) if left else "it"


def _read_new_dish(text: str, vocab: list[str], data: dict[str, Any]) -> None:
    """What a swap asks for: a dish, "something less spicy", or a size."""
    for key in ("dish_query", "exact_dish", "size", "quantity", "other_items"):
        data.pop(key, None)
    text = re.sub(rf"\b({_SIZE}) (?:ones?|portions?|plates?|sizes?|pieces?)\b", r"\1", text)  # "make it two large ones"
    dishes = _find_dishes(text, vocab, allow_unknown=True)
    size = re.search(rf"\b{_SIZE}\b", text)
    many = re.match(rf"\W*({_NUM})\b", text) if size and not dishes else None
    if many:
        data["quantity"] = to_number(many[1])
    if dishes:
        data["dish_query"], data["exact_dish"] = dishes[0].name, dishes[0].exact
        if dishes[0].quantity:
            data["quantity"] = dishes[0].quantity
    if size:
        data["size"] = size.group(1)


def _command(body: str, food: str, rest: str, data: dict[str, Any], vocab: list[str]) -> str | None:
    """A clear command, or None. Adds the details the command needs to `data`."""
    dish = data.get("dish_query")
    said = _apart_from_limits(body) if data.get("max_total") or data.get("max_eta_minutes") or data.get("special_requests") else body  # "not more than 500" asks for no more
    if data.get("keep"):
        return "remove_item"
    if _START_OVER.search(body) and not dish:
        return "clear_cart"
    if _CLEAR.search(body):
        return "clear_cart"
    if _TRACK.search(body):
        return "track_order"
    if _CANCEL_ORDER.search(body) and (not dish or _THE_ORDER_WITH.search(rest) and not _IN_MY_ORDER.search(body)):
        return "cancel_order"
    if data.get("relax") and not (_names_food(data) or data.get("spice") or _BUY.search(food) or _BROWSE.search(body.strip())):
        return "set_preferences"
    if _CART_VIEW.search(body):
        return "view_cart"

    sets = _QTY_SET.search(body)
    amount = to_number(next(g for g in sets.groups() if g)) if sets else None
    if amount == data.get("max_total"):
        amount = None  # "set it to 500" is the limit

    # Limits: "make the limit 500", "no limit". These come before "change X to Y".
    if (data.get("max_total") and not amount and (_LIMIT_WORDS.search(body) or _LIMIT_RAISE.search(body)) and not dish
            and not data.get("cuisine") and not data.get("meal_type") and not _BUY.search(body) and not _SEEKS.search(body)):
        data["limit_scope"] = data.get("limit_scope") or "order"
        if _limit_wish(body):  # "forget the 300 limit, make it 500"
            return "set_preferences"
        limits = {name: data.pop(name, None) for name in ("max_total", "limit_below", "limit_scope", "limit_wish")}
        other = _command(_apart_from_limits(body), _apart_from_limits(food), _apart_from_limits(rest), data, vocab)  # "one more, limit 700"
        data |= limits
        return other or "set_preferences"
    named = dish or data.get("cuisine") or data.get("meal_type")
    if data.get("limit_wish") and not (dish if data["limit_wish"] == "remove" else named or data["limit_wish"] == "keep" and _BUY.search(body)):
        return "set_preferences"

    if re.search(r"\b(?:make|set|change) (?:it|that|this|the .+?)(?: to)? (?:0|zero|none)\b", body):
        data["target_reference"] = dish or "it"
        return "remove_item"

    # Quantity of something already there
    only_size = _ONLY_A_SIZE.search(body) if not dish else None
    if only_size:
        data["size"] = only_size["size"]
        return "order_food"  # "the large one": of the list, or of the dish in the cart
    fewer_of = dish and not _FEWER.search(body) and re.search(rf"\b(?:less|fewer|not (?:so|that|as) many)\s+(?:of )?(?:the |my |those )?{re.escape(dish.split()[0])}", body)
    if fewer_of or _TOO_MANY.search(body) or _MORE_OR_LESS.search(body) or _NO_AMOUNT.search(body):  # "too many idlis", "a bit less": how many then?
        data["target_reference"] = dish or "it"
        for key in ("compare", "quantity", "dish_query", "exact_dish"):
            data.pop(key, None)
        return "change_quantity"
    data["only"] = bool(dish and not data.get("other_items") and _ONLY.search(body))
    if data.get("too_many") and not dish:
        data["target_reference"] = "it"
        return "change_quantity"
    times = "half" if _HALF_AS_MANY.search(body) else "double" if re.search(r"\b(?:double|twice)\b(?! ?(?:masala|cheese))", body) and not re.search(r"\bdouble check\b", body) else None
    if times:
        data["qualities"] = [*data.get("qualities", []), times]
        data["target_reference"] = f"{data['size']} {dish}" if dish and data.get("size") else dish or "it"
        return "change_quantity"
    m = _MAKE_SIZE.search(food)
    if m:
        data["target_reference"] = _target(m.group(1), vocab)
        _read_new_dish(m.group(2), vocab, data)
        return "swap_item"
    better = _MAKE_SOME_BETTER.search(body)
    if better:
        data["quantity"], amount = to_number(better.group(1)), None
    if sets and amount and data.get("other_items"):
        data["exactly"] = True
        return "order_food"
    if sets and amount:
        data["quantity"] = amount
        data["target_reference"] = dish or _described(sets.group()) or "it"
        return "change_quantity"
    m = _FEWER.search(body)
    if m:
        said = next(g for g in m.groups() if g)
        number = 1 if said == "a" else to_number(said)
        if number:
            data["quantity_change"], data["target_reference"] = -number, dish or _nth(body) or "it"
            data.pop("quantity", None)
            return "change_quantity"

    # Swaps
    m = _SWAP_FOR.search(food) or _CHANGE_TO.search(food)
    if m:
        data["target_reference"] = _target(m.group(1), vocab)
        _read_new_dish(m.group(2), vocab, data)
        return "swap_item"
    m = _INSTEAD_OF.search(food)
    if m and data.get("quantity") and _ONLY_A_NUMBER.match(m.group(2)):  # "three dosas instead of two"
        data["target_reference"] = dish or "it"
        return "change_quantity"
    if m:
        data["target_reference"] = _target(m.group(2), vocab)
        _read_new_dish(m.group(1), vocab, data)
        return "swap_item"
    m = _INSTEAD.search(food)
    if m and dish:
        data["target_reference"] = "it"
        _read_new_dish(m.group(1), vocab, data)
        return "swap_item"
    m = _MAKE.search(food)
    if m and (dish or re.search(rf"\b{_SIZE}\b", m.group(1))):
        data["target_reference"] = "it"
        _read_new_dish(m.group(1), vocab, data)
        return "swap_item"
    if m and data.get("diet"):
        return "set_preferences"
    m = _SWAP_BARE.search(food)
    if m:
        data["target_reference"] = _target(next(g for g in m.groups() if g), vocab)
        data.pop("dish_query", None)
        data["compare"] = data.get("compare") or "different"
        return "swap_item"

    # Removal
    m = _REMOVE.search(food) or (_REMOVE_TOO.search(food) if dish else None)
    if m:
        named = next((g for g in m.groups() if g), "") or ""
        data["target_reference"] = target = _target(named, vocab) or "it"
        plural = re.search(rf"\b{re.escape(target.split()[-1])}s\b", named) and not re.search(rf"\b(?:one|{_NUM}) of\b", named)
        data["every"] = bool(_EVERY.search(named) or plural)  # "all the dosas", "the spicy dishes"
        more = _find_dishes(named, vocab, allow_unknown=False)[1:4]
        for key in ("dish_query", "exact_dish", "size", "quantity"):
            data.pop(key, None)
        data["other_items"] = [ItemWish(dish=_with_size(named, d)) for d in more]
        return "remove_item"
    if dish and data.get("avoid_dishes") and re.search(r"\bnot\b", body):
        data["target_reference"] = data["avoid_dishes"][0]
        data["avoid_dishes"] = data["avoid_dishes"][1:]
        return "swap_item"
    if dish and _CORRECTS.search(body) and not _ADDS.search(said):
        data["target_reference"] = "it"
        return "swap_item"

    # "one more", "another masala dosa"
    m = _MORE.search(said) if not re.search(r"\b(?:find|show|suggest|recommend|see|try)(?: me)? another\b", body) else None
    if m and not data.get("cuisine") and not data.get("meal_type") and data.get("compare") is None:
        data["quantity_change"] = to_number(m["by"] or m.group(2)) or 1
        data["target_reference"] = dish or _nth(body) or "it"
        data.pop("quantity", None)
        return "change_quantity"
    if _CHECKOUT.search(body) and not dish:
        if _ORDER_IT.search(body):
            data["target_reference"] = "it"  # the dish just shown, or else the cart
        return "checkout"

    # Picking from a list
    several, few, everything = _SEVERAL.search(body), _FIRST_FEW.search(body), _ALL_LISTED.search(body)
    if not dish and (several or few or everything):
        if several:
            data["options"] = _places(several["places"])
        elif few:
            many = to_number(few["many"]) or 2
            data["options"] = list(range(-many, 0)) if few["end"] == "last" else list(range(1, many + 1))
        elif everything:
            data["every"], data["target_reference"] = True, "both dishes" if everything["both"] else "one"
        data.pop("quantity", None)
        return "add_item" if _ALSO.search(said) else "order_food"
    m = _PICK.search(body)
    if m and not dish and not _NOT_HOT.search(body):
        data["pick"], data["target_reference"] = _EXTREMES[next(i for i, g in enumerate(m.groups()) if g) % 5], "one"
        for key in ("compare", "spice"):
            data.pop(key, None)
        return "add_item" if _ALSO.search(said) else "order_food"
    if data.get("pick") and data.get("target_reference") and _BUY.search(body):  # "I'll take the cheapest"
        return "add_item" if _ALSO.search(said) else "order_food"
    m = _SOME_OF_IT.search(body)
    if m and not dish:
        data["target_reference"], data["quantity"] = "it", to_number(m.group(1))
        return "add_item" if _ONE_MORE.search(said) else "order_food"
    changes_nth = _nth(body) if _MAKE_THE.search(body) and (data.get("compare") or data.get("spice")) else None
    if not dish and not data.get("cuisine") and not data.get("meal_type") and not changes_nth:
        numbered, ordinal, bare = _NUMBERED.search(body), _ORDINAL.search(body), _BARE_NUMBER.search(said)
        portions = re.search(rf"\b({_NUM})\s*(?:x|of|plates? of|portions? of)\s+(?:the\s+)?(?:{'|'.join(ORDINALS)}|option|number)\b", body)
        times = _TIMES.search(body)
        if portions or times:
            data["quantity"] = to_number((portions or times).group(1))
        if numbered:
            data["option_index"] = to_number(next(g for g in numbered.groups() if g))
        elif ordinal:
            data["option_index"] = ORDINALS[ordinal.group(1)]
        elif bare and to_number(bare.group(1)):
            data["option_index"] = data["quantity"] = to_number(bare.group(1))
        if data.get("option_index") and (data.get("compare") in ("cheaper", "faster") or _RELATIVE_SPICE.search(rest)):
            return "refine"  # "the first one, but less spicy"
        if data.get("option_index"):
            return "add_item" if _ALSO.search(said) else "order_food"

    m = _TAKE_IT.search(food)
    if m and not dish:
        data["target_reference"], data["quantity"] = "it", to_number(m.group(1))
        return "add_item" if _ONE_MORE.search(said) else "order_food"

    # "less spicy", "something cheaper": compared with whatever is being discussed
    bare_wish = not (dish or data.get("cuisine") or data.get("meal_type") or data.get("restaurant_name"))
    changes_spice = data.get("spice") and (_MAKE.search(body) or _CORRECTS.search(body))  # "actually, something spicy"
    if bare_wish and (data.get("compare") or data.get("other_restaurant") or _RELATIVE_SPICE.search(rest) or changes_spice):
        data["asks_for_food"] = bool(_ANY_FOOD.search(body))
        if changes_nth:  # "make the second one less spicy"
            data["target_reference"] = changes_nth
        return "refine"
    # "make the dosa less spicy", "a cheaper dosa": compared with the dosa. "Add a cheaper dosa" is one more.
    better = (data.get("compare") in ("cheaper", "faster") or data.get("other_restaurant") or _RELATIVE_SPICE.search(rest)
              or (data.get("spice") and _MAKE_THE.search(body)))
    if dish and better and not data.get("other_items") and not _ADDS.search(said):
        data["target_reference"] = dish
        if re.search(rf"\b(?:the|my|that|this|our) {re.escape(dish.split()[0])}", body):  # one that is there already
            for key in ("dish_query", "exact_dish", "size"):
                data.pop(key, None)
        return "refine"
    return None


# "Make the dosa one and the vada two" is "make the dosa one, make the vada two".
_SAME_VERB = re.compile(rf"\b(?P<verb>make|change|set|update|increase|reduce|raise|lower) (?P<first>(?:the |my )?[a-z ]+? (?:(?:to|by) )?{_NUM}),? (?:and|but) "
                        rf"(?P<second>(?:the |my )?(?!(?:make|change|set|update|increase|reduce|raise|lower|add|remove)\b)[a-z ]+? (?:(?:to|by) )?{_NUM})(?= *(?:$|[.,!]|please\b))", re.IGNORECASE)
_FRESH_START = re.compile(r"(?P<clear>\W*(?:please |ok |okay )?(?:(?:clear|empty|reset|wipe)(?: out)? (?:my |the |this |that )?(?:cart|basket)|start (?:over|again|afresh|fresh)|cancel (?:my|the|this|that) order))[\s,.;!]*(?:(?:and|then) )*"
                          r"(?=(?:i|we|let's|give|get|order|find|show|a|an|one|two|three|some|\d+)\b)", re.IGNORECASE)
_NEXT_COMMAND = re.compile(
    r"\s*(?:[,;.]\s*)?(?:\b(?:and then|and also|then|and|but)\s+|[,;.]\s+)(?:(?:please|also|just|instead|rather|actually|sorry|wait|oh|hmm|well|on second thoughts?)[\s,]+)*"
    r"(?=(?:add|remove|delete|swap|replace|change|make (?:it|that|them|those|the)|clear|empty|track|cancel|check ?out|double|place (?:the|my)|"
    rf"show me|get me|(?:recommend|suggest)(?: me| us)? (?:a|an|some|something)|order (?:a|an|one|two|the|some|\d)|(?:{_NUM}|another|an extra) (?:[a-z]+ )?(?:more|less|fewer|extra))\b|"
    r"(?:i|we)(?:['’]?m|['’]re| am| are) (?:also |a |an |strictly |pure |very |severely )*(?:allergic|jains?|vegan|vegetarian|eggetarian|lactose)\b|"
    r"(?:i|we) (?:can(?:['’]?t|not)|don['’]?t|do not|never) (?:eat|drink|have)\b|"
    r"keep (?:it|this|that|everything|the (?:total|order|bill|cost|price)) (?:under|below|within|less than|up to|to|at|max)\b|"
    r"(?:my|the) (?:budget|limit|max(?:imum)?) (?:is|of)\b|(?:(?:i|we) )?(?:don['’]?t|do not) (?:want to )?(?:spend|go|pay) (?:more|over|above)\b)",
    re.IGNORECASE)
_ONLY_OPENS = re.compile(_OPENERS)
_CLAUSE_END = re.compile(r"(?<=[?!;,])\s+|(?<=\.)\s+(?=[A-Za-z])|\n+")


_KEEP_AND_REMOVE = re.compile(
    r"\b(?:keep|leave) ((?:only |just )?(?:the|my|both) [a-z' ]+?),?\s+(?:(?:and|but|then|please) )*(?:remove|delete|drop|clear|cancel|take out|get rid of) "
    r"(?:everything else|(?:all )?the (?:rest|others|other (?:items|dishes|ones)))\b", re.IGNORECASE)


_A_CONDITION = re.compile(r"(?:(?:and|but|so|ok|okay|please) )*(?:if|unless|in case|as long as|provided|when|once)\b|(?:(?:and|but|so|ok|okay|please) )*" + LATER_ON + r"\W*$", re.IGNORECASE)  # or only a time: "tomorrow"
_A_PICK_AND_MORE = re.compile(
    rf"^(\W*{_WANTS}(?:the )?(?:(?:option|number) \d|(?:{'|'.join(ORDINALS)})(?: one| option)?|\d))(?:\s*,\s*|\s+(?:and|plus|with)\s+)(?=(?:a|an|some|{_NUM}) (?!of\b)[a-z]{{3}})",
    re.IGNORECASE)
_REFUSES_BOTH = re.compile(  # "don't clear the cart and cancel the order": the second is not wanted either
    r"(\b(?:don['’]?t|do not|never|no need to)\b[^,.;!?]*?\b)and (?=(?:cancel|clear|empty|remove|delete)\b)", re.IGNORECASE)


def split_commands(text: str) -> list[str]:
    """"Remove the dosa and add two idlis" is two commands, done one after the other. So is "two, but I can't have dairy".

    A question stays whole. A leading "yes" or "no" is dropped: with more words after it, it confirms nothing.
    """
    if "?" in text:
        return [text]
    text = _said_as_without(_said_as_an_edit(_said_as_a_swap(_asides(text))))
    place = _PLACE_FIRST.match(text)
    if place and _place_last(text) != text:  # it belongs to the first command: "at Chaat Hub 1, add a vada and remove the dosa"
        first, *others = split_commands(text[place.end():])
        return [_place_last(f"{place['where']}, {first}"), *others]
    if all_taken_back(text):  # "add a dosa and remove the vada. Never mind"
        return [text]
    text = _KEEP_AND_REMOVE.sub(r"remove everything except \1", text)  # one command, not two
    text = _REFUSES_BOTH.sub(r"\1or ", text)
    text = _A_PICK_AND_MORE.sub(r"\1, add ", text)
    text = _SAME_VERB.sub(r"\g<verb> \g<first>, \g<verb> \g<second>", text)
    fresh = _FRESH_START.match(text)
    if fresh and not only_a_doubt(text[fresh.end():]):  # "clear my cart, I want a dosa"
        return [fresh["clear"].strip(), *split_commands(text[fresh.end():])]
    parts: list[str] = []
    for part in (part.strip(" ,.;") for part in _NEXT_COMMAND.split(text)):
        if part and len(parts) == 1 and _A_CONDITION.match(parts[0]):
            parts = [f"{parts[0]}, {part}"]  # "if it has nuts, remove it": the condition belongs to the command
        elif part and parts and only_a_doubt(part):
            parts[-1] = f"{parts[-1]}, {part}"
        elif part:
            parts.append(part)
    while parts and (classify_answer(parts[0]) != "other" or len(parts) > 1 and _ONLY_OPENS.fullmatch(f"{parts[0].lower()} ")):
        parts = parts[1:]  # also "hi" and "I'm hungry" before a request
    if len(parts) > 1:
        parts = [part for part in parts if not _KEEPS_ONE.match(part)] or parts
    return parts or [text]


# "At Coastal Point 47, show me desserts", "from the same place, add a vada": the place belongs behind the wish.
_PLACE_FIRST = re.compile(
    r"\W*(?:(?:ok|okay|so|and|now|then|please|hi|hey|hello|genie)\W+)*(?P<where>(?:at|from|in) (?:the same (?:place|restaurant|shop|one)|(?:that|this) (?:place|restaurant)|"
    r"(?!(?:the|my|your|our|a|an|now|today|home|work|least|most|all|total|case|about|around|\d+)\b)[a-z][\w'&-]*(?: (?!(?:add|order|get|give|show|find|please|i|we|can|could)\b)[\w'&-]+){0,4}?))"
    r"(?:\s*,\s*|(?<=\d)\s+|(?<=place)\s+|(?<=restaurant)\s+)(?=(?:please |also |just )?(?:add|order|get|give|show|list|find|buy|book|have|take|try|recommend|suggest|search|see|can|could|"
    r"would|will|may|i|we|i'd|i'll|let|what|which|how|is|are|do|does|remove|replace|swap|make|a|an|one|two|three|\d+)\b)", re.IGNORECASE)
_FIRST_SENTENCE = re.compile(r"(?P<said>.+?)(?P<rest>(?:[.!?;]+(?:\s.*)?)?)$", re.DOTALL)


def _place_last(text: str) -> str:
    first = _PLACE_FIRST.match(text)
    if not first or _A_CONDITION.match(first["where"]) or re.fullmatch(LATER_ON, first["where"].lower()):
        return text
    sentence = _FIRST_SENTENCE.match(text[first.end():])
    return f"{sentence['said']} {first['where']}{sentence['rest']}" if sentence else text


def split_clauses(text: str) -> list[str]:
    """"My limit is 300, is it cheaper?" has a fact and a question. Joined again with spaces, the parts give the same text."""
    return [part.strip() for part in _CLAUSE_END.split(_said_as_an_edit(_said_as_a_swap(text))) if part.strip()]


# --------------------------------------------------------------------------- entry point


def _is_a_rule(words: str, dish_vocab: list[str]) -> bool:
    """"Don't add onions" forbids a food. "Don't add anything" does not."""
    rules, _ = _read_restrictions(words, dish_vocab)
    return any(rules.get(name) for name in ("allergens", "unchecked", "avoid_dishes", "diet"))


def _wanted_besides(held: Held, dish_vocab: list[str], restaurant_names: Iterable[str]) -> Intent | None:
    """"Don't remove the dosa, add an idli": the idli is wanted. "The dosa is good, don't remove it" asks for nothing."""
    if held.why != "no" or not held.rest:
        return None
    rest = _read_request(held.rest, dish_vocab, restaurant_names)
    asks = rest.intent not in ("order_food", "add_item", "greeting", "help", "other") or held.taken_back or re.search(
        r"\b(?:add|order|get|give|want|need|like|have|take)\b", held.rest.lower())
    return rest if rest.certain and asks else None


_ASKED_IN_SHORT = (  # what is asked, in short, and the same question in full
    (r"prices?|costs?|rates?|mrp|price list", "what is the price of {}?"),
    (r"calories?|calorie count|kcal|nutrition(?: (?:facts?|info|information|values?))?|nutrients|protein|carbs|macros", "how many calories are in {}?"),
    (r"ingredients?(?: list)?|contents?", "what are the ingredients of {}?"),
    (r"allergens?|allergy info(?:rmation)?", "which allergens does {} contain?"),
    (r"ratings?|reviews?", "what is the rating of {}?"),
    (r"(?:spice|spicy|spiciness|heat) (?:levels?|rating)|spiciness", "how spicy is {}?"),
    (r"(?:delivery|prep(?:aration)?|cooking|waiting) time|eta", "how long does {} take?"),
    (r"details?|info(?:rmation)?|descriptions?", "tell me about {}"),
)
_SHORT_ONES = "|".join(f"(?P<q{n}>{words})" for n, (words, _) in enumerate(_ASKED_IN_SHORT))
_SHORT_AFTER = re.compile(rf"\W*(?:(?:hey|hi|hello|genie|ok|okay|and|also|so|please|pls)[\s,]+)*+(?:(?P<what>[a-z][a-z' -]*?|{_NUM} [a-z' -]+?)(?:'s)?\s+)?(?:{_SHORT_ONES})"
                          r"(?P<where>\s+(?:at|from|in)\s+[\w' ]+?)?(?:\s+(?:please|pls|plz|genie|thanks|thank you|bro|now))*[\s.!?]*", re.IGNORECASE)
_SHORT_BEFORE = re.compile(r"\W*(?:(?:hey|hi|genie|ok|and|also|please|pls)[\s,]+)*(?P<asked>prices?|costs?|calories|ingredients|spice level|details|allergens)\s+(?:(?:of|for|in)\s+)?"
                           rf"(?!{_NUM}\b)(?P<what>[a-z][a-z' -]*?)(?:\s+(?:please|pls|plz|genie|thanks))*[\s.!?]*", re.IGNORECASE)
_NOT_THE_DISH = set("lowest best better good low lower high higher highest reasonable same half full total order cart bill final delivery whole average fixed under below max min".split())  # noqa: SIM905 - like _STOP


def _in_full(text: str, dish_vocab: list[str]) -> str:
    """"Masala dosa price pls" -> "what is the price of masala dosa?". Read as it stands, it would look like an order."""
    after, before = _SHORT_AFTER.fullmatch(text), _SHORT_BEFORE.fullmatch(text)
    if after:
        what, where = after["what"] or "", after["where"] or ""
        question = next(full for n, (_, full) in enumerate(_ASKED_IN_SHORT) if after[f"q{n}"])
    elif before:
        what, where = before["what"], ""
        question = next(full for words, full in _ASKED_IN_SHORT if re.fullmatch(words, before["asked"], re.IGNORECASE))
    else:
        return text
    low = what.lower()
    if any(re.fullmatch(rf"(?:{words})", low) for words, _ in _CUISINE_WORDS + _MEAL_WORDS):
        return f"show me {low}{where}" if question == _ASKED_IN_SHORT[0][1] else text  # "dessert price"
    if re.fullmatch(r"(?:(?:the|my|our) )?(?:(?:total|full|whole|final|entire) )?(?:order|cart|bill|total|basket)(?: total)?", low) or low in ("total", "full", "final", "the total"):
        return "what is the total price of my order?" if question == _ASKED_IN_SHORT[0][1] else text
    left = low
    for dish in _find_dishes(low, dish_vocab, allow_unknown=False):
        left = _blank(left, dish.start, dish.end)
    words = [w for w in _words(left) if w not in ("a", "an", "the", "of", "your", "their", "and", "or", "it", "its", "this", "that", "dish", "one", "for")]
    known = left != low and all(re.fullmatch(rf"{_SIZE}|{_NUM}|cheapest|plate|plates|portion|portions", w) for w in words)
    named = left == low and 0 < len(words) <= 3 and not any(_is_stop(w) or w in _KNOWN_VERBS or w in _NOT_THE_DISH for w in words)  # "pizza price"
    if words and not (known or named) or set(_words(low)) & _NOT_THE_DISH:
        return text
    subject = what.strip() if left != low or words else "it"
    return question.format(f"{subject}{where}")


def extract_with_rules(text: str, dish_vocab: list[str], restaurant_names: Iterable[str] = ()) -> Intent:
    """Read one message without a model: which subject of topics.py it is about, and what it asks for."""
    text = _in_full(_place_last(" ".join(text.replace("’", "'").split())), dish_vocab)
    if of_the_list := _ONLY_THOSE.fullmatch(normalise(text)):
        return _build(_read_limits(of_the_list["limit"], question=False) | {"intent": "browse", "target_reference": "those", "limit_scope": "item", "certain": True})
    early = topics.find(text, first=True)
    if early:
        name, (start, end) = early
        if TOPICS[name].alone:
            return _only_about(name, _read_request(text, dish_vocab, restaurant_names))
        text = f"{text[:start]} {text[end:]}"  # "a dosa, and leave it at the door": the dosa is the request
        if name == "confirmation" and ((read := extract_with_rules(text, dish_vocab, restaurant_names)).side_topic or read.topic in TOPICS):
            return read  # "change my address and order a dosa without asking me": the preview shows that Genie asks, the address needs an answer
    elif asked := _change_asked_about(text, dish_vocab, restaurant_names):
        return asked
    read = _read_request(text, dish_vocab, restaurant_names)
    if early:
        return read.model_copy(update={"side_topic": early[0]}) if _asks_for_more(read, dish_vocab, restaurant_names) else _only_about(early[0], read)
    said = normalise(text)
    for wish in read.special_requests:  # "less salt" is answered as a wish, not as a question about nutrients
        said = said.replace(wish, " ")
    said = _with_it(said, dish_vocab)
    food = bool(_known_dish(read, dish_vocab) or read.cuisine or read.meal_type)
    found = topics.find(said, first=False, food=food)
    name = found[0] if found else ""
    if not found or name in ("which_allergy", "no_allergy") and (read.allergens or read.unchecked or read.asked_allergens):
        return read
    if name == "which_allergy" and read.relax:
        return read
    if name == "no_allergy":
        read = read.model_copy(update={"relax": False})  # "I'm not allergic to anything" states a fact; what is saved stays on
    if name == "drinks" and food:  # "do you have a masala dosa and something to drink?": the dosa gets its answer as well
        return read.model_copy(update={"side_topic": name, "unread": [word for word in read.unread if not topics.is_about(name, word)]})
    if read.is_question:
        known = (read.topic in ("order", "refund")  # about cancelling
                 or name == "details" and read.intent == "ask_price"  # "compare the prices of masala dosas"
                 or name == "charges" and read.intent == "ask_price" and (food or read.topic == "total")  # a price is always given with "no taxes or fees"
                 or name in ("rating", "details") and read.topic == "restaurant"  # "is the restaurant any good?"
                 or name in ("rating", "from_where", "why_this", "details") and read.pick)  # "which place has the best reviews?"
        return read if known else _only_about(name, read)
    if not _asks_for_more(read, dish_vocab, restaurant_names):
        return _only_about(name, read)
    beside = TOPICS[name].with_food and (TOPICS[name].answer or name in _BESIDE_A_WISH)
    return read.model_copy(update={"side_topic": name}) if beside else read


# "What if I add another dosa?", "should I remove the vada?", "how much would it be if we make it three?"
_WHAT_IF = re.compile(
    r"\W*(?:(?:and|so|but|ok|okay|hmm+|well|then|genie)[\s,]+)*(?:what (?:if|happens if|would happen if|about if)|how about if|"
    r"(?:what(?:'s| is| will| would)|how much (?:is|will|would)) (?:it|that|this|(?:the |my )?(?:total|price|bill|order))(?: be| cost| come to| become)* if|"
    r"should|shall|do you think|would you say|is it (?:better|ok|okay|fine) if) (?:i|we)(?: should| would| could| also| just| now)* (?P<what>[^?.!]+)\W*$")
_AS_A_COMMAND = {"added": "add", "removed": "remove", "took": "take", "swapped": "swap", "replaced": "replace", "changed": "change", "made": "make",
                 "dropped": "drop", "deleted": "delete", "doubled": "double", "ordered": "order", "got": "get"}


_SO = r"\W*(?:(?:and|so|but|ok|okay|hmm+|well|then|genie)[\s,]+)*"
_DOING = {"doubling": "double", "halving": "halve", "adding": "add", "removing": "remove", "dropping": "remove", "skipping": "remove", "swapping": "swap",
          "replacing": "replace", "reducing": "reduce", "increasing": "increase", "changing": "change", "making": "make"}
_WOULD_DOING = re.compile(
    rf"{_SO}(?:(?:would|will|does|do|could|can|what about|how about)|how much (?:would|will|does)) (?P<verb>{'|'.join(_DOING)}) (?P<what>[^?.!]+?)"
    r"(?P<then> (?:(?:still|also|even) )?(?:keep|leave|put|take|bring|push|make|cost|be|come|go|exceed|stay|fit|break)\b[^?.!]*)?\W*$")
_IF_I = re.compile(rf"{_SO}if (?:i|we) (?P<what>[^?.!,]+?),? (?P<then>(?:would|will|do|does|am|is|are|can|what|how|by how)\b[^?.!]*)\W*$")
_ABOUT_MONEY = re.compile(r"\b(?:total|cost|price|bill|pay|spend|budget|limit|cheaper|dearer|expensive|much)\b|\b(?:under|below|over|above|within|than|exceed) (?:rs\.? ?|₹ ?|inr )?\d")
_COMPARED_WITH = re.compile(
    r"\b(?:(?P<under>under|below|less than)|(?P<at_most>within|at most|up to|no more than|not more than|fits?(?: in(?:to)?)?|stay (?:in|to))|(?P<over>over|above|more than|beyond|past|exceed|break))"
    r" (?:(?:my|the|our) (?:\w+ )?(?P<budget>budget|limit)\b|(?:rs\.? ?|₹ ?|inr )?(?P<amount>\d{2,6})\b)")
# "How much extra would the special masala dosa cost instead?"
_COSTS_EXTRA = re.compile(rf"{_SO}how much (?:extra|more|less|cheaper|dearer|additional) (?:would|will|is|are|does|do) (?P<what>[^?.!]+?)(?: (?:cost|be|come to))?(?: instead)?(?: (?:of|than) (?P<than>[^?.!]+))?\W*$")


def _compared_with(then: str) -> str | None:
    """"... keep me below 550" -> "<550", as `price_check` has it."""
    found = _COMPARED_WITH.search(then)
    if not found:
        return None
    return "budget" if found["budget"] else f"{'<' if found['under'] else '<=' if found['at_most'] else '>'}{found['amount']}"


def _change_asked_about(text: str, dish_vocab: list[str], restaurant_names: Iterable[str]) -> Intent | None:
    """The change is read like a command, but it stays a question: Genie says what the new total would be, and asks."""
    low = normalise(text)
    doing, extra, asked = _WOULD_DOING.match(low), _COSTS_EXTRA.match(low), _WHAT_IF.match(low) or _IF_I.match(low)
    if extra:
        command, then = f"swap {extra['than'] or 'it'} for {extra['what']}", ""
    elif doing:
        command, then = f"{_DOING[doing['verb']]} {doing['what']}", doing["then"] or ""
    else:
        first, _, rest = asked["what"].partition(" ") if asked else ("", "", "")
        command, then = f"{_AS_A_COMMAND.get(first, first)} {rest}", asked.groupdict().get("then") or "" if asked else ""
        if then and not _ABOUT_MONEY.search(then):
            return None  # "if I add a vada, how long does it take?"
    asked = doing or extra or asked
    if not asked or len(split_commands(command)) != 1:
        return None
    wish = extract_with_rules(command, dish_vocab, restaurant_names)
    if wish.intent == "order_food" and wish.target_reference == "it" and wish.quantity:  # "what if I order two?"
        wish = Intent(intent="change_quantity", target_reference="it", quantity=wish.quantity, certain=True)
    unclear = wish.unread or wish.one_of or wish.other_items or wish.every or wish.keep or wish.special_requests or wish.restaurant_name
    if wish.intent not in ("remove_item", "change_quantity", "swap_item", "add_item") or not wish.certain or unclear:
        return None
    about = wish.dish_query if wish.intent == "add_item" or not wish.target_reference else wish.target_reference
    return Intent(intent="ask_info", topic="price" if extra else "what_if", is_question=True, certain=True, what_if=wish, price_check=_compared_with(then), size=wish.size if extra else None,
                  dish_query=about if about and _on_a_menu(about, dish_vocab) else None)


_BESIDE_A_WISH = ("traces", "change_placed", "which_allergy", "no_allergy")  # the other topics without a fixed answer are questions about a dish


def _known_dish(read: Intent, dish_vocab: list[str]) -> bool:
    return bool(read.dish_query) and _on_a_menu(read.dish_query or "", dish_vocab)


def _with_it(low: str, dish_vocab: list[str]) -> str:
    """"Is the masala dosa any good?" -> "is it any good?", as topics.py expects it."""
    for dish in reversed(_find_dishes(low, dish_vocab, allow_unknown=False)):
        if re.search(r"\boil\b", low[dish.start:dish.end + 5]):
            continue  # peanut oil is no Peanut Chikki
        before = re.sub(r"\b(?:the|my|your|a|an|any|some|this|that) $", "", low[:dish.start])
        low = f"{before}it{low[dish.end:]}"
    return low


def _asks_for_more(read: Intent, dish_vocab: list[str], places: Iterable[str]) -> bool:
    """Besides its topic, does the message order something, change something or ask for something? "I want to speak to a
    real person from support" names no dish and no restaurant, whatever its words look like."""
    if read.intent in ("order_food", "add_item", "browse", "recommend", "ask_info", "ask_price"):
        place = read.restaurant_name and (not places or any(read.restaurant_name.lower() in name.lower() for name in places))
        return bool(_known_dish(read, dish_vocab) or read.cuisine or read.meal_type or read.option_index or read.pick or place
                    or read.target_reference or any(_on_a_menu(item.dish, dish_vocab) for item in read.other_items))
    return read.intent not in ("greeting", "help", "other")


def _only_about(name: str, read: Intent) -> Intent:
    """An answer, and nothing else is done. What the message says about the person is kept: allergies and a diet."""
    kept = {field: getattr(read, field) for field in ("dish_query", "exact_dish", "other_items", "every", "size", "option_index", "options", "restaurant_name", "same_restaurant",
                                                      "which_order", "my_allergens", "my_diet", "unchecked", "asked_allergens", "is_question")}
    if name == "traces" and allergens_named(read.dish_query or ""):  # in "do they use peanut oil?" the peanut is no dish
        kept |= {"asked_allergens": sorted({*read.asked_allergens, *allergens_named(read.dish_query or "")}), "dish_query": None}
    return Intent(intent="ask_info", topic=name, certain=True, allergens=read.my_allergens, diet=read.my_diet, **kept)


# "Add one", "get me two please": of the dish that is being talked about.
_ADD_THAT_MANY = re.compile(rf"^(\W*(?:(?:ok|okay|yes|please|and|then|also|so|just)\W+)*(?:add|get|give|bring|send|order)(?: me| us)? {_NUM})((?:\W+(?:please|then|too|now|thanks|as well))*\W*)$", re.IGNORECASE)


def _read_request(text: str, dish_vocab: list[str], restaurant_names: Iterable[str] = ()) -> Intent:
    others = _SOMEONE_EATS.sub(" ", text)
    text = others if _ASKS_FOR_FOOD.search(others) else text
    raw = _limit_for_a_condition(_rule_for_a_condition(_said_as_without(_said_as_an_edit(_said_as_a_swap(_ADD_THAT_MANY.sub(r"\1 of them\2", text.strip())), whole=False))))
    low = normalise(raw)
    polite = None if _CAN_I_CANCEL.search(low) else _POLITE.match(low) or _REMINDS.match(low)
    body = low[polite.end():] if polite else low  # "can you add a dosa?" is a request, not a question
    question = not polite and ("?" in body or bool(_QUESTION_START.search(body) or _ASK_TO_BE_TOLD.search(body)))
    body = _NO_MORE_OF.sub("no ", re.sub(r"\bwhy not\b(?=.*[a-z])", "how about", body)).replace("?", " " if polite else "?")

    if not question:
        if not _REACTION.search(body) and not re.search(r"\b(?:allerg|intoleran)", body):  # "I ate prawns and got a rash" is an allergy
            body = _THE_PAST.sub(lambda m: " " * len(m.group()), body)
        held = held_back(body)
        if held and not (held.buys and _is_a_rule(held.words, dish_vocab)):
            reading = _wanted_besides(held, dish_vocab, restaurant_names) or Intent(
                intent="leave_as_is", held=held.why, topic="order" if held.about == "order" else None, certain=True)
            return stricter(reading, _read_restrictions(body, dish_vocab)[0])  # "don't cancel it I'm allergic to nuts"

    data: dict[str, Any] = {"is_question": question}
    level, body = _read_spice_level(body)
    beside = _GOES_WITH.search(body)
    if beside:
        body, data["goes_with_cart"] = _blank(body, *beside.span()), True
    body = _REMOVE_WITH.sub(lambda m: "no".ljust(len(m.group())), body)
    stays = None if question else _what_stays(body, dish_vocab)
    if stays:
        data["keep"], body = stays[0], _blank(body, *stays[1])
    elif not question:
        removes = re.search(_REMOVES, body)
        body = _AND_KEEP.sub(lambda m: " " * len(m.group()) if removes or _find_dishes(m.group(), dish_vocab, allow_unknown=False) else m.group(), body)
    name, same, food = _read_restaurant(body if stays else raw, body, restaurant_names)  # "apart from the fried rice" is no place
    other = None if name or same else _OTHER_PLACE.search(food)
    if other:
        food = _blank(food, *other.span())
    data["restaurant_name"], data["same_restaurant"], data["other_restaurant"] = name, same, bool(other)
    ends = [dish.end for dish in _find_dishes(food, dish_vocab, allow_unknown=False)]
    whole = food
    data["special_requests"], food = special.read(food, question=question, dish_ends=ends)
    if len(whole) == len(body):  # "two idlis with double sambar" doubles nothing
        body = "".join(" " if was != left else char for char, was, left in zip(body, whole, food, strict=True))
    if data["special_requests"] and special.nothing_else(food):  # "extra cheese please", "can they cut it in half?"
        return _build(data | {"intent": "ask_info", "topic": "notes", "certain": True})
    reminded = _DONT_RELAX.search(food)
    if reminded:  # "don't forget I'm allergic to nuts" states the allergy once more
        food = _blank(food, *reminded.span())
    data["relax"] = bool(_RELAX.search(food)) and not question
    if data["relax"]:  # "ignore my peanut allergy and add lemon rice": the dish is lemon rice, not peanut
        food, body = (_RELAX.sub(lambda m: " " * len(m.group()), words) for words in (food, body))
    rated = _RATED.search(food)
    if rated:
        data["min_rating"] = float(next(g for g in rated.groups() if g))
        data["min_rating"], food = (data["min_rating"] if 1 <= data["min_rating"] <= 5 else None), _blank(food, *rated.span())
    data |= _read_limits(food, question)
    keep_the = re.search(r"\b(?:don't|do not|no longer) (?:want|need) (?:the|my|that)\b", food)
    asked_text = food
    if not keep_the:  # also next to "peanuts are fine": what else is told still counts
        restrictions, food = _read_restrictions(food, dish_vocab)
        data |= restrictions

    dishes = _find_dishes(food, dish_vocab, allow_unknown=False)
    about_contents = question and (any(p.search(body) for p in (_CONTAINS, _DOES_IT_HAVE, _IS_THERE_IN))
                                   or bool(re.search(rf"(?<!you )\b(?:has|have) (?:any )?(?:{_A})\b", body)))
    if about_contents:  # "does it have egg?" asks about an ingredient, it does not name a dish
        dishes = [d for d in dishes if not all(re.fullmatch(rf"(?:{_A})s?", w) for w in d.name.split())]
    rest = food
    for dish in dishes:
        rest = _blank(rest, dish.start, dish.end)
    veg = None if data["relax"] or data.get("diet") else re.search(r"\bveg\b", rest)
    if veg:  # "veg desserts": no dish name uses the word, so it is a diet
        data["diet"], rest = "veg", _blank(rest, *veg.span())
    data |= _read_wishes(rest) | ({"spice": level} if level else {})
    if dishes:
        _use_dishes(data, dishes, food)
        _dish_before_category(data, dishes, food)
        data["definite"] = bool(re.search(r"\b(?:the|my|that|this|those|these|our)\s+$", food[:dishes[0].start]))
        data["exactly"] = bool(data.get("quantity") and _EXACTLY.search(body))
    named = dishes or data.get("cuisine") or data.get("meal_type") or name or same
    if data.get("pick") and not named and not _ANY_FOOD.search(body):  # "which one is the cheapest?": of the list just shown
        data["target_reference"] = "it" if _IS_IT_THE.search(body) else "one"
    several_named = question and len({d.name for d in dishes}) > 1
    if several_named and (data.get("one_of") or re.search(r"\bthan\b|\bversus\b|\bvs\b|\bbetween\b", body)):  # "which is cheaper, a dosa or an idli?"
        data["one_of"], data["pick"], data["compare"], data["spice"] = True, data.get("pick") or _better_of_these(body, data), None, None
    data["every"] = question and bool(_ALL_OF_THEM.search(body))
    better = _better_of_these(body, data) if question and not named and _WHICH_ONE.search(body) and not _PLACES.search(body) else None
    if better:
        data["pick"], data["target_reference"], data["compare"], data["spice"] = better, "one", None, None
    places = not (dishes or name or same or data.get("other_restaurant")) and bool(_PLACES.search(body))
    if _BEST_PLACE.search(body) and (dishes or places):
        data["pick"], data["best_place"] = "best", bool(dishes)  # without a dish it is a list of restaurants, the best rated first
    if re.search(r"\b(?:nearest|closest)\b", body) and (places or data.get("target_reference") or _WHICH_ONE.search(body)):
        data["pick"], data["target_reference"] = "nearest", None if places else "one"
    many = re.search(r"\b(\d{2,4})\s*(?:x\s*)?(?:plates?|portions?|servings?|pieces?)?\s*(?:of\s+)?$", food[:dishes[0].start]) if dishes \
        else re.search(r"\bmake (?:it|that|this|them)\s+(?:for\s+)?(\d{2,4})\b(?!\s*(?:min|rs|rupee))", body)
    if many and int(many.group(1)) > 25:
        data["too_many"] = int(many.group(1))
    people = _PEOPLE.search(food)
    if people and not data.get("quantity"):
        number = next(g for g in people.groups() if g)
        data["quantity"] = to_number(number)
        if dishes and number.isdigit() and int(number) > 25:
            data["too_many"] = int(number)

    if question:
        asked: list[str] = []
        if about_contents or re.search(r"\b(?:is|are) (?:it|this|that|the|they)\b", body):
            left = asked_text
            for dish in dishes:
                left = _blank(left, dish.start, dish.end)
            asked = [a for word in re.findall(rf"\b(?:{_A})\b", left) for a in _ALLERGEN_WORDS[word]]
            if _VEGAN.search(left) and not data.get("my_diet"):  # "is it vegan?" asks about dairy and egg
                asked += VEGAN_AVOIDS
        if _FOR_ANYBODY.search(body):
            data["my_allergens"], data["my_diet"], data["unchecked"] = [], None, []
        if (check := _PRICE_CHECK.search(body)) and (dishes or not check["budget"]):
            sign = "<=" if check["at_most"] else "<" if check["under"] else ">=" if check["at_least"] else ">"
            data["price_check"] = "budget" if check["budget"] else sign + re.sub(r"\D", "", check["amount"])
            data |= {"max_total": None, "limit_below": False, "limit_scope": None}
            rest = _blank(rest, *check.span()) if len(rest) == len(body) else rest
        kind, topic = _question_kind(body, rest, data, bool(dishes), asked, places)
        data["intent"], data["topic"] = kind, topic
        if kind in ("ask_info", "ask_price"):
            # The question is about a dish. Only what the user says about themselves is a restriction.
            data["asked_allergens"] = asked
            data["asked_diet"] = data.get("diet") or ("veg" if topic == "diet" else None)
            data["allergens"], data["diet"] = data.get("my_allergens", []), data.get("my_diet")
            data["avoid_dishes"], data["spice"] = data.get("avoid_dishes") if topic == "total" else [], None  # "the total without the idli?"
        looking_for = kind == "browse" and not _build(data).has_food_signal()
        if not dishes and (looking_for or (kind == "ask_price" and topic == "price")):
            _use_dishes(data, _find_dishes(food, dish_vocab, allow_unknown=True), food)
        listed = [] if dishes else _places_asked_about(body)
        if listed:  # "how spicy is the second one?", "what's the difference between 1 and 2?"
            data |= {"option_index": listed[0]} if len(listed) == 1 else {"options": listed}
        data["unread"] = _not_the_dish(_unread(rest), data)
        if kind == "track_order" or topic in ("order", "refund"):
            data |= _order_meant(body, rest, data.get("dish_query"))
        plain = _on_a_menu(data["dish_query"], dish_vocab) if data.get("dish_query") else data.get("cuisine") or data.get("meal_type")
        plain = plain and not data["unread"] and _says_nothing_more(_without_limits(rest), _ASKING)  # "do you have dosas under 280?"
        data["certain"] = topic != "general" and (kind != "browse" or topic == "places" or bool(data.get("pick") or plain or several_named and data.get("one_of")))
        return _build(data)

    data["unread"] = (_not_the_dish(_unread(rest), data) if data.get("one_of") else _unread(rest)) + _unused_number(rest, data)
    if data.get("diet"):  # "I follow a Jain diet" is read. "I'm on a diet" is not
        data["unread"] = [word for word in data["unread"] if word not in ("follow", "following", "diet")]
    bare = _bare(food)
    something_else = data["unread"] or _FOODS_TO_AVOID & set(_words(bare))  # "I want milk" is not an allergy
    unknown, name = _unknown_dish(bare, dish_vocab) if something_else and not dishes and not _names_food(data) else ([], "")
    command = _command(body, food, rest, data, dish_vocab)
    if command and not (unknown and command in ("set_preferences", "refine", "browse") and not data["relax"]):  # "coffee, less spice", "find me a pizza"
        data["intent"], data["certain"] = command, True
        if command in ("cancel_order", "track_order"):
            data |= _order_meant(body, rest, data.get("dish_query"))
        if command in ("view_cart", "browse") or command == "track_order" and dishes and not _THE_ORDER_WITH.search(rest):
            data["dish_query"], data["other_items"] = None, []
        return _build(data)
    something_to_order = data.get("cuisine") or data.get("meal_type") or data.get("spice") or set(data["qualities"]) - SOFT_QUALITIES
    if places and not (_BUY.search(food) and something_to_order):
        return _build(data | {"intent": "browse", "topic": "places", "certain": True})  # "top rated restaurants near me"
    how = None if dishes or _names_food(data) else _SOME_QUALITY.search(name or bare)
    if how and how["word"] in data["unread"]:  # "something crunchy": no menu says so. Show a list and say that it was not used
        return _build(data | {"intent": "recommend", "certain": False})
    if unknown:
        _use_dishes(data, unknown, name)  # "I want a pizza", "a pizza for two under 300"
        data["unread"] = _not_the_dish(data["unread"], data)
    if not _BUY.search(food):
        if _RECOMMEND.search(food) and not re.search(r"\b(?:whatever|anything) (?:they|you)\b", body) or re.search(r"\b(?:recommendation|suggestion)s?\b", body):
            return _build(data | {"intent": "recommend", "certain": True})
        if _BROWSE.search(body):
            return _build(data | {"intent": "browse", "certain": not unknown})

    if dishes and data["unread"] and not data.get("one_of") and (beside_it := _unknown_beside(food, dishes, data["unread"])):
        data["other_items"] = [*(data.get("other_items") or []), *beside_it][:3]
        data["unread"] = _not_the_dish(data["unread"], data)
    kind = None if dishes or data.get("dish_query") else _KIND_OF_FOOD.search(_without_limits(food))
    if kind and all(word in data["unread"] for word in kind["name"].split()):  # "a light soup", "a street food burger"
        _use_dishes(data, _find_dishes(kind["name"], dish_vocab, allow_unknown=True), kind["name"])
        data["unread"] = _not_the_dish(data["unread"], data)
    wants = any(data.get(k) for k in ("dish_query", "cuisine", "meal_type", "restaurant_name", "same_restaurant", "pick"))
    mood = [q for q in data.get("qualities", []) if q not in ("good", "nice")]
    restricted = any(data.get(k) for k in ("allergens", "diet", "unchecked", "avoid_dishes"))
    limited = any(data.get(k) for k in ("max_total", "max_eta_minutes", "spice"))
    asks_for_food = (bool(_BUY.search(food)) or bool(re.search(r"\b(?:food|something|anything|meal|dish|starters?|main course|platter)\b", rest))
                     or data.get("diet") == "nonveg" and not data.get("my_diet"))  # "non-veg please" is a wish, every other diet is a rule
    of_a_diet = _DIET_FOOD_ONLY.search(body) and not wants and not _BUY.search(_DIET_FOOD_ONLY.sub(" ", body))  # "..., jain food only" is a rule
    data["asks_for_food"] = (asks_for_food or bool(wants)) and not (of_a_diet and not re.search(r"\b(?:something|anything|meal|dish)\b", rest))
    if beside and not (wants or mood or data.get("spice") or data["unread"]):
        return _build(data | {"intent": "recommend", "certain": True})  # "something to go with it"
    about_order = data.get("limit_scope") == "order" and not (wants or mood or data.get("spice") or asks_for_food)
    if about_order or (restricted and not (wants or mood or limited or asks_for_food)):
        return _build(data | {"intent": "set_preferences", "certain": True})
    if not (wants or mood or limited or restricted or asks_for_food) and _GREETING.search(body) and len(_words(body)) <= 5:
        return _build(data | {"intent": "greeting", "certain": True})
    if reminded and not (wants or restricted):  # "don't forget my allergies": show what is remembered
        return _build(data | {"intent": "ask_info", "topic": "preferences", "certain": True})
    if not wants and _HELP.search(body):
        return _build(data | {"intent": "help", "certain": True})

    adding = re.search(rf"^{_OPENERS}add\b|\balso (?:add|get|order|want|like)\b|^\s*(?:also|plus)\b|\bas well\b|\btoo[.!]*$", body)
    data["intent"] = "add_item" if adding else "order_food"
    # Is there anything left that a model could explain? A dish that no menu has ("steamed rice cakes") is such a thing too.
    known_dish = not data.get("dish_query") or _on_a_menu(data["dish_query"], dish_vocab)
    clear_wish = bool(wants or mood or limited or restricted or asks_for_food) and known_dish
    left = _without_limits(rest) if data.get("max_total") or data.get("max_eta_minutes") or data.get("limit_wish") else rest
    sizes = [size for size in (data.get("size"), *(item.size for item in data.get("other_items") or [])) if size]
    explained = [*(["or"] if data.get("one_of") else []), *([*sizes, "size"] if sizes else [])]
    data["certain"] = clear_wish and (_says_nothing_more(left, explained) or bool(_BUY.search(food)) and bool(wants or mood or limited))
    intent = _build(data)
    intent.is_vague = not (intent.has_food_signal() or intent.has_hard_constraints() or intent.avoid_dishes)
    return intent


_PEOPLE = re.compile(  # "for two", "for my family of 4", "for 40 people"
    rf"\bfor (?:the )?({_NUM})\b(?: of us| people| persons| ppl| guests| friends)?(?!\s*(?:min|rs|rupee|pm|am|o'clock|:|days|\d))|"
    rf"\b(?:family|group|party|team|table) of ({_NUM})\b|\b(?:we are|we're|there are|there will be) ({_NUM})(?: of us| people| persons| guests| friends)\b|"
    r"\bfor (?:the |about |around )?(\d{2,3}) (?:people|persons|ppl|guests|friends)\b")
# "a light soup please", "some spicy south indian stew": after words for a mood or a cuisine comes the name of a dish.
# "(?>...)": some words stand in two of these lists, and trying both for every word of a long row would never end.
_KIND_OF_FOOD = re.compile(rf"(?:^|\b(?:a|an|one|some|{_NUM})\s+)(?>(?:{'|'.join(pattern for pattern, _ in _CUISINE_WORDS)}|{'|'.join(QUALITIES)}|spicy|hot|cold|mild|sweet)\s+)+"
                      r"(?P<name>[a-z]+(?: (?!please\b|pls\b)[a-z]+)?)(?:\s+(?:please|pls))?[\s.!]*$")
# "pizza", "a veg burger please": no verb and no pronoun, so it can only be the name of something.
_A_NAME = rf"(?:(?:a|an|one|some|the|(?:a\s+)?{_NUM})\s+)?(?:(?:plates? )?of\s+)?[a-z]+(?: (?!and\b|with\b)[a-z]+)?"
_NOTHING_BUT_A_NAME = re.compile(rf"^\s*{_OPENERS}{_A_NAME}(?:\s+(?:and|with)\s+{_A_NAME})?(?:\s+(?:please|pls))?[\s.!]*$")
_BESIDE_A_NAME = re.compile(
    rf"\bfor (?:me|us|the family|{_NUM})\b(?: (?:of us|people|persons?|ppl|guests|friends))?|\b(?:not|less|very|too|extra|a bit|bit) (?:spicy|hot)\b|"
    rf"\b(?:(?:some|any)thing (?:like|with)|(?:cup|plate|bowl|glass|glasse|piece|slice|portion|serving)s? of|{'|'.join(QUALITIES)}|spicy|hot|cold|mild|veg|only|pure|strictly)\b")


_CLOSING = re.compile(r"\b(?:please|pls|thanks|thank you|thx|asap|right now|now|today|tonight|quickly|urgently|i'm (?:(?:so|very|really) )?(?:hungry|starving))\b")


_SOME_ORDER = re.compile(r"\b(?:the|my|that|this|our) ((?:[a-z']+ ){1,3})(?:order|delivery)\b|\border (?:of|with|for) (?:the |my |a |an )?([a-z' ]+)")
_JUST_AN_ORDER = set("""
whole entire full complete current food lunch dinner breakfast snack delivery placed active running pending online twiggy genie last latest newest recent
most new first second third 1st 2nd 3rd oldest earliest previous earlier older old prior former other both all two three very just made ordered own
today now me us myself please tonight one single same existing open
""".split())  # noqa: SIM905 - like _STOP


_NOT_THAT_ORDER = re.compile(r"\b(?:except|excluding|apart from|other than|but not|and not|not (?:the|my|that|this)|instead of|without|but (?:leave|keep)|and (?:leave|keep)|isn't|is not|wasn't)\b")


def _order_meant(body: str, rest: str, dish: str | None) -> dict[str, Any]:
    """"My first order", "both orders", "the pizza order": which of the orders that are placed. A name that fits none of them must not get lost."""
    found = {"which_order": next((name for name, words in _WHICH_ORDER if words.search(body)), None), "every": bool(_ALL_ORDERS.search(body))}
    if _NOT_THAT_ORDER.search(body):  # "all my orders except the last one": easy to misread, so the user picks from a list
        return found | {"which_order": "unclear"}
    some = None if dish else _SOME_ORDER.search(rest)
    named = re.split(r"\b(?:of|my|the|our|about|for|on|with)\b", next(g for g in some.groups() if g))[-1] if some else ""  # "the status of my order"
    words = [word for word in named.split() if word not in _JUST_AN_ORDER]
    return found | ({"dish_query": " ".join(words)} if words else {})


def _bare(food: str) -> str:
    """"A spicy pizza for two under 300" without the limit, the people and the mood: "a pizza"."""
    left = _without_limits(food)
    for understood in (_LESS_SPICY, _MORE_SPICY, _NOT_HOT, _BESIDE_A_NAME, _CLOSING):
        left = understood.sub(" ", left)
    return re.sub(r"\s+", " ", left).strip()


# What stays behind in a request when its limits and rules have been read: "a pizza [that costs]", "a pizza [and it should arrive]".
_LEFT_OVER = re.compile(r"\s+(?:(?:i|we|it|my|me|a|to|by|budget|is|are|am|i'm|we're|it's|have|has|got|need|want|costs?|costing|priced?|food|diet|total|delivery|delivered|eta|"
                        r"arrives?|arriving|comes?|reach(?:es)?|gets?|takes?|here|around|about|roughly|very|should|must|can|will|be|only|and|but|that|which|with|for|in|under|within|at|of|on|who|"
                        r"someone|somebody|son|daughter|kids?|child|children|wife|husband|mother|father|mom|mum|dad|friends?|brother|sister|guests?|family|baby)\b\s*)+$")


_LOOKING_FOR = re.compile(rf"^{_OPENERS}(?:(?:show|list|find|search|see|view|browse|explore|look(?:ing)?|i(?:'m| am) looking)(?: me| us| for)*)\b")
_SOME_QUALITY = re.compile(r"\b(?:some|any)thing (?:(?:really|quite|super|a|bit|little|nice|and|that|is|that's|which) )*(?P<word>[a-z]{4,})(?:,? (?:and |but |or )?[a-z]{4,}){0,2}[.!]?$")


def _names_food(data: dict[str, Any]) -> bool:
    return any(data.get(k) for k in ("dish_query", "cuisine", "meal_type", "restaurant_name", "same_restaurant", "recommendation_requested", "pick"))


def _unknown_dish(bare: str, dish_vocab: list[str]) -> tuple[list[_Found], str]:
    """The name of a dish that no menu has, if the message asks for one: "a pizza, no nuts", "looking for sushi". And where it stands."""
    for clause in re.split(r"[,;.!()]+|\s-+(?=\s|$)", bare):
        name = _LEFT_OVER.sub("", _LOOKING_FOR.sub("", clause.strip()))
        if _BUY.search(name) or _NOTHING_BUT_A_NAME.search(name):
            found = [dish for dish in _find_dishes(name, dish_vocab, allow_unknown=True)
                     if not _NOT_FOOD & {*dish.name.split(), *_words(name[dish.start:dish.end])}]
            if found:
                return found, name
    return [], ""


# Words that can stand beside a wish without changing it: "chicken biryani for two", "chinese food", "something spicy
# under 300 that arrives in 30 minutes". But "the masala dosa was great" leaves "was great", which is not an order, and
# "biryani or pulao" leaves "or", which is a choice.
_ADDS_NOTHING = set("""
a an and some with plus also please pls plz x the for of in i i'm am me my that which is are now then today tonight
food foods meal dish dishes something anything item items people persons person nice good
""".split())  # noqa: SIM905 - like _STOP


_ASKING = set("""
do does did you u we have has got get is are there what what's which can could any show see us serve sell offer available kind kinds
sort sorts type types near nearby around here options choices menu
""".split())  # noqa: SIM905 - like _STOP


def _says_nothing_more(rest: str, also: Iterable[str] = ()) -> bool:
    words = re.findall(r"[a-z0-9][a-z0-9']*", _without_wishes(rest))
    return all(w in _ADDS_NOTHING or w in also or re.fullmatch(_NUM, w) for w in words)


def _better_of_these(body: str, data: dict[str, Any]) -> str | None:
    """"Which one is less spicy?" compares the dishes on the list. It does not ask for another dish."""
    if re.search(r"\b(?:first|soonest|earliest)\b", body) and re.search(r"\b(?:arriv|com|get|reach|deliver)", body):
        return "fastest"
    if re.search(r"\b(?:best|better|nicer|nicest|tastier|tastiest|recommend|suggest|prefer)\b", body):
        return "best"
    return {"cheaper": "cheapest", "faster": "fastest", "less_spicy": "mildest", "more_spicy": "spiciest"}.get(
        data.get("compare") or data.get("spice") or "")


_JOINED = r"(?:\b(?:and|with|plus|also|then|followed by)\b|[,&+])"
_A_DESSERT = rf"(?:(?:something|some|anything|also|a|an|the|nice|good|({_NUM}))\s+)*(?:desserts?|sweets|mithai|{_SWEET})"
_AND_A_DESSERT = re.compile(rf"{_JOINED}\s*{_A_DESSERT}(?!\S)|(?<!\S){_A_DESSERT}(?: (?:dish|treat|thing|item))?\s*{_JOINED}")


_INTO = re.compile(r"\b(?:swap|replace|change|switch|exchange|substitute|instead)\b")  # "swap the dosa for something sweet"


def _dish_before_category(data: dict[str, Any], dishes: list[_Found], food: str) -> None:
    """"A masala dosa and something sweet" is two wishes. In "a healthy dosa" and "a sweet dosa" the name says what to look for."""
    if data.get("cuisine") not in ("Desserts", "Healthy") or _INTO.search(food):
        return
    category = data.pop("cuisine")
    if category != "Desserts":
        return  # "healthy" stays a quality, which is used to sort the matches
    data.pop("meal_type", None)
    sour = "sweet and sour" in food
    for dish in dishes:
        food = food[:dish.start] + "#" * (dish.end - dish.start) + food[dish.end:]
    also = None if sour else _AND_A_DESSERT.search(food)
    if also and len(data.get("other_items") or []) < 3:
        number = next((g for g in also.groups() if g), None)
        data["other_items"] = [*(data.get("other_items") or []), ItemWish(dish=A_DESSERT, quantity=to_number(number) or 1 if number else 1)]


def _other_choice(food: str, dish: _Found) -> str | None:
    """"A dosa or a pizza": no menu has the second one, but it is still a choice and not an order."""
    other = re.match(r"\s*or (?:an? |some |the )?([a-z]{3,}(?: [a-z]{3,})?)", food[dish.end:]) or re.search(r"\b([a-z]{3,}) or (?:an? |some |the )?$", food[:dish.start])
    words = other.group(1).split() if other else []
    if not words or _is_stop(words[0]) or words[0] in _KNOWN_VERBS:
        return None
    return " ".join(_singular(word) for word in words if not _is_stop(word))


def _use_dishes(data: dict[str, Any], dishes: list[_Found], food: str) -> None:
    if not dishes:
        return
    first = dishes[0]
    data |= {"dish_query": first.name, "exact_dish": first.exact, "size": _size_near(food, first)}
    data["quantity"] = first.quantity or data.get("quantity")
    size = data["size"]
    data["other_items"] = [ItemWish(dish=d.name, quantity=d.quantity or 1, size=_size_near(food, d)) for d in dishes[1:4]
                           if d.name != first.name or size and _size_near(food, d) not in (None, size)]  # "a large dosa and a regular dosa"
    second = next((d for d in dishes[1:] if d.name != first.name), None)
    other = None if second else _other_choice(food, first)
    if other:
        data["other_items"] = [ItemWish(dish=other)]
    data["one_of"] = bool(other or second and re.search(r"\bor\b|/", food[first.end:second.start]))


_ONE_BESIDE = re.compile(rf"(?:(?P<before>.*)\b)?(?:some|the|(?P<number>an?|{_NUM})) (?P<name>[a-z]+(?: [a-z]+){{0,2}})|(?P<bare>[a-z]+(?: [a-z]+)?)")
_BESIDE_IT = {"veggie", "veg", "cheese", "chicken", "hot", "cold", "fresh", "classic", "plain", "stuffed", "grilled", "fried"}
_AND_ALSO = {"and", "with", "plus", "also", "then", "followed by", "&", "+"}
_NOT_A_WISH = {"for", "at", "in", "on", "to", "by", "from", "of", "is", "as", "like", "before", "after", "during"}  # "for the birthday", "at the gate"


def _unknown_beside(food: str, dishes: list[_Found], unread: list[str]) -> list[ItemWish]:
    """"A masala dosa and a margherita pizza": no menu has the pizza. It was asked for all the same, so it must not get lost.

    An unknown word is a dish only if the sentence treats it like one: "a pizza", "and fries". It is none in "masala dosa, cheers",
    "ETA under 30 minutes", "I follow a Jain diet" and "a cake for the birthday".
    """
    for dish in dishes:
        food = f"{food[:dish.start]}{'#' * (dish.end - dish.start)}{food[dish.end:]}"
    parts, found = re.split(rf"({_JOINED}|[.;!])", _CLOSING.sub(" ", _without_limits(food))), []
    for n in range(0, len(parts), 2):
        named = _ONE_BESIDE.fullmatch(" ".join(parts[n].split()))
        if named is None:
            continue
        words, before = (named["name"] or named["bare"]).split(), (named["before"] or "").split()
        if named["name"]:
            asked = not (set(before) & set(unread) or _NOT_A_WISH & set(before[-1:]))
        else:
            asked = _AND_ALSO & {joint.strip() for joint in (*parts[max(n - 1, 0):n], *parts[n + 1:n + 2])}
        if asked and set(words) & set(unread) and all(word in unread or word in _BESIDE_IT for word in words) and not _NOT_FOOD & set(words):
            found.append(ItemWish(dish=" ".join(words), quantity=min(to_number(named["number"] or "") or 1, 25)))
    return found


def _not_the_dish(words: list[str], data: dict[str, Any]) -> list[str]:
    """An unknown dish name ("pizza") is understood as the wish, so it is not an unread word."""
    name = " ".join([data.get("dish_query") or "", *(item.dish for item in data.get("other_items") or [])]).split()
    return [w for w in words if _singular(w) not in name]


def _without_limits(rest: str) -> str:
    for understood in (_KEEP_LIMIT, _NO_LIMIT, _KEEP_TOTAL, _NOT_MORE_THAN, _TOO_MUCH, *_ETA_IN_WORDS, _LIMIT_BEFORE, _LIMIT_AFTER, _LIMIT_FOR, _LIMIT_HAVE, _LIMIT_ABOUT, _ETA, _ORDER_SCOPE, _ITEM_SCOPE):
        rest = understood.sub(" ", rest)
    return re.sub(r"\b(?:(?:arriv|deliver|reach)(?:e|es|ed|ing|s)?|rupees?|rs|inr|bucks)\b", " ", rest)


# One blank at a time: with "[\s,;.]+" inside the "+", 26 blanks in a row took 20 seconds, and every further blank doubled that.
_LOOSE_END = re.compile(r"(?:[\s,;.]|\b(?:and|but|if|so|with|in|at|for|to|keep|stay|please|then|as long as)\b)+$")


def _apart_from_limits(text: str) -> str:
    """"Actually two, but not more than 500 in total" -> "actually two"."""
    return _LOOSE_END.sub("", _without_limits(_LIMIT_RAISE.sub(" ", text)))


def _without_wishes(rest: str) -> str:
    known = "|".join(pattern for pattern, _ in _CUISINE_WORDS + _MEAL_WORDS)
    return re.sub(rf"\b(?:{known}|{'|'.join(QUALITIES)}|{'|'.join(_NUMBER_WORDS)}|{'|'.join(ORDINALS)})\b", " ", rest)


def _unread(rest: str) -> list[str]:
    known_words = _KNOWN_VERBS | _FOODS_TO_AVOID
    rest = _LESS_SPICY.sub(" ", rest)  # "keep the spice low"
    return [w for w in re.findall(r"[a-z][a-z']+", _without_wishes(rest)) if not _is_stop(w) and w not in known_words][:6]


def _unused_number(rest: str, data: dict[str, Any]) -> list[str]:
    """"A dosa within 20": minutes or rupees? Better to say that it was not used than to order without it."""
    m = re.search(r"\b(?:within|in|max|at most|up ?to|under|below|less than) (\d{1,3})(?= ?(?:$|[.,!?;)]|(?:please|pls)\b))", rest)
    used = {data.get(k) for k in ("max_total", "max_eta_minutes", "min_rating", "quantity")}
    return [m.group()] if m and int(m.group(1)) not in used else []


# Words that only appear inside patterns above, so they are understood when a command was recognised.
_KNOWN_VERBS = {"shortest", "smallest", "reviews", "number", "neither", "spicier", "milder", "gentler", "hotter", "bland", "fiery",
                "sooner", "slow", "slower", "long", "twice", "instead", "sure", "book", "bump", "cut", "plus", "contents", "open", "closed", "address", "rider", "left", "status", "allerg", "budget", "upto", "tops",
                "decrease", "quantity", "qty", "count", "ditch", "scratch", "wipe", "reset", "dump", "shopping", "altogether",
                "raise", "lift", "someone", "somebody", "costing", "costs", "priced", "forget", "don't", "spend", "rid", "except", "call", "mild", "jains", "ignore", "remember", "asap", "still", "chef", "chef's", "surprise", "decide",
                "stay", "stick", "respect", "exceed", "exceeding", "cross", "crossing", "break", "breaking", "breaks", "matter", "extend",
                "stays", "staying", "cannot", "cap", "afford", "spending", "higher", "bigger",
                "approx", "approximately", "roughly", "nearly", "eta", "absolutely", "definitely", "certainly", "totally", "literally", "honestly", "cheers", "thx", "thnx", "tnx"}
_NEVER_IN_A_NAME = _KNOWN_VERBS | {"x", "quantity", "qty", "count", "amount", "less", "fewer"}


def _build(data: dict[str, Any]) -> Intent:
    return Intent(**{k: v for k, v in data.items() if v not in (None, [], "")}, source="rules")
