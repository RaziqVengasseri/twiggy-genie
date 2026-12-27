"""Rules that nobody understood.

"Proceed, so long as it contains nary a nut": if neither the word patterns nor the model can say what the nut is about, passing over
it could put nuts on the plate of somebody who is allergic. So every food from the allergy list, every amount of money and every number
of minutes must be explained by a reading. What is left over goes to the model first, and then to the user:
"Should I leave out everything with peanuts and tree nuts?" Genie never drops it, and never takes it for a dish to add.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Sequence
from functools import lru_cache

from app.agent.answers import Answer
from app.agent.intent import Intent
from app.agent.parser import FOOD_TO_AVOID, allergens_named, mentioned_numbers, normalise
from app.agent.policy import ActiveRules
from app.agent.vocabulary import words_of

_PRAISE_WORDS = r"love\w*|great|good|best|better|delicious|favou?rite|fine|ok|okay|nice|healthy|tasty|yummy|amazing|awesome|lovely|life|wonderful|welcome"
_CRAZY = re.compile(r"\b(?:is|are|am|was|be|i'm|you're|he's|she's|it's|that's|go|goes|going|went|drives?|driving|drove) (?:(?:me|you|us|totally|completely|absolutely|just|so) )*nuts\b")
_A_THING = re.compile(  # "a cheese sandwich", "the egg curry": a name, whatever the rest says. "A cashew and I'm in hospital" is none
    rf"\b(?:an?|one|two|three|four|some|any|the|\d+) (?P<food>(?:{FOOD_TO_AVOID})(?<!s)) (?!(?:{FOOD_TO_AVOID})\b)(?P<thing>[a-z]{{3,}})\b")
_COMMON_FOOD = set("""
beverage biscuit bread bun burger burrito cake chaap chai chips chocolate coffee cookie cupcake curry dal dessert dip dish doughnut drink dumpling food fries gravy halwa juice kebab
kheer lassi lemonade lunch dinner breakfast meal milkshake momo muffin naan nachos noodle oat omelet omelette pakora pancake paratha pasta pastry pie pizza porridge puff pudding pulao raita
rice roll roti salad samosa sandwich sauce shake smoothie snack soup starter steak stew sushi sweet taco tea thali toast treat waffle water whey white wrap yolk
""".split())  # noqa: SIM905 - easier to read and extend than a list of quoted strings
# Words that make a wish for a food doubtful, also when every single word of the message is known.
_DOUBTFUL = re.compile(
    r"n't\b|\b(?:no|not|cannot|never|nor|neither|none|nothing(?! (?:beats|like))|nowhere|without|out|off|(?<!right )(?<!straight )away|free(?! delivery)|stop\w*|avoid\w*|except|than|hates?|problems?|issues?|trouble|"
    r"far be it|rid|gave|given|giving|quit\w*|cut(?:s|ting)?|pass|jok(?:e|ing)|kidding|forbid\w*|scrap|remove|drop|ditch|lose|leave|skip|omit|exclude|banish|ban|enemy|enemies|sick|ill|dies?(?! for)|dead|death|kill(?:s|ed)?(?! for)|doctor|hospital\w*|bad|worst|sorry|sadly|alas|however|though|although|yet|used to|careful|traces?|sooner|rather|refuse|zero|minus|"
    r"(?:if|when|whenever|once|should|after) (?:i|i'm|we|he|she|they|it|there|my|our|an?|eating|having)|(?:every|each|last) time)\b")
# A negative word that means a wish: "I can't wait to eat prawns", "I wouldn't mind some eggs".
_LOOKS_LIKE_NO = re.compile(r"\b(?:(?:wouldn't|would not|don't|do not|won't) mind|(?:can't|cannot|can not|couldn't|could not) (?:wait|get enough|go wrong|resist|say no)|"
                            r"never (?:say|said|says) no|why not|not only|no better)\b")
_TASTES_GOOD = re.compile(rf"\b(?:{FOOD_TO_AVOID}) (?:sounds?|looks?|smells?|tastes?|seems?|would be|will be) (?:(?:so|really|very|pretty|quite|just) )?(?:{_PRAISE_WORDS})\b")
# "Soy has it in for me": a food that does something is not a wish, unless somebody praises it.
_DOES_SOMETHING = re.compile(rf"(?:^|[,.;!] ?)(?:the |any |all )?(?:{FOOD_TO_AVOID}) (?:has|have|had|is|are|was|were|does|do|did|makes?|made|gives?|gets?|will|would|could|can|must|should|and (?:i|me|my|we|our)) ?\b")
_PRAISE = re.compile(rf"\b(?:{_PRAISE_WORDS})\b")
_NEXT_CLAUSE = re.compile(r"[,.;!]|\b(?:but|and)\b")
_MORE_OR_LESS = re.compile(  # "extra cheese", "a dollop of butter", "less butter": about the dish that is wanted
    r"\b(?:extra|more|additional|double|less|little|(?:easy|light|heavy) on(?: the)?|(?:lots|plenty|loads|dollop|glass|cup|side|dash|bit|piece|slice|sprinkle|handful|plate|bowl) of|(?:loaded|topped|filled|stuffed) with) $")
_ASKED_FOR = re.compile(  # "fetch me some prawns", "a coffee with milk", "curd rice, my dear fellow"
    r"(?:^|[,.;!] ?|\b(?:(?<!me )(?<!i )and|or|(?P<what>[a-z']+) with|(?P<verb>anything|something|feed|feast on|get|give|bring|fetch|send|find|show|serve|procure|make|cook|whip|want|need|crave|craving|fancy|order|add|have|having|like|love|adores?|enjoy|prefer|eat|"
    r"beats|(?:crazy|mad|wild|passionate) about|fond of|keen on|kill for|die for|murder|treat|mood for)(?: me| us)?(?: up| forth| over| to)?) )(?:(?:an?|the|some|any|one|two|three|four|\d+|your|my|that|this|those|good|nice|fresh|hot|best|finest) )*$")
_ENDS_THERE = re.compile(
    r"(?: (?P<thing>[a-z]{3,}))??\W*(?:$|[,.;!?)]|\b(?:please|pls|from|at|under|below|within|for|with|or|if|before|now|today|tonight|too|also|instead|on|in|works?|and(?! (?:i|i'm|me|my|we|our)\b))\b)")
_RUPEES = re.compile(r"(?:₹ ?|\b(?:rs\.? ?|inr ?))(?P<before>\d{2,6})\b|\b(?P<after>\d{2,6}) ?(?:rupees?|rs|inr|bucks)\b")
_MONEY_TALK = re.compile(r"\b(?:spend\w*|pay\w*|budget|costs?|pric\w+|limit\w*|cap|ceiling|afford|wallet|purse|bill|total|expens\w+|expenditure|money|cheap\w*|maximum|max|at most|north|south)\b")
_A_NUMBER = re.compile(r"(?<![\d.:])(?P<number>\d{2,6})(?![\d:]|\.\d| ?(?:percent|per cent|am|pm|o'?clock|st|nd|rd|th|stars?|portions?|plates?|pieces?|servings?|people|persons?|"
                       r"times|years?|calories|kcal|km|cm|gm?|grams?|ml|kg|min(?:ute)?s?|hours?|days?)\b| ?%)")
_AN_ADDRESS = re.compile(r"\b(?:flat|room|house|door|floor|block|sector|street|road|lane|gate|tower|pin ?code|code|coupon|voucher|phone|mobile|number|no\.|order (?:id|no))\b")
_SAYS_A_LIMIT = re.compile(r"\b(?:spend\w*|pay(?:ing)?|budget|limit|cap|ceiling|afford|wallet|purse|expens\w+|expenditure|maximum|max|at most|exceed\w*|cross\w*)\b")
_SAYS_HOW_LONG = re.compile(r"\b(?:wait(?:ing)?|spare|latest|leave|leaving|break|hurry|only|at most|max|maximum)\b")
_MORE_THAN = re.compile(r"\b(?:more than|longer than|over|above|beyond|past)\b")
_NOT_OR_TOO = re.compile(r"\b(?:not|cannot|never|no|nothing|too|hurts?)\b|n't\b")
_MORE_IS_FINE = re.compile(  # "I don't mind paying more than 300", "over 300 is fine": the opposite of a limit
    r"(?:\b(?:not|never)|n't) (?:really |at all )?(?:mind|care|matter|bothered|worried)\b|\bno (?:problem|worries|issue)s?\b|\bi can (?:wait|pay|spend|go) (?:more|longer|over|above|beyond)\b|"
    r"\b(?:more than|longer than|over|above|beyond) (?:rs\.? ?|₹ ?|inr )?\d{2,6}(?: ?(?:rs|rupees|min(?:ute)?s?))? (?:is|are|would be) (?:(?:also|totally|perfectly|quite) )?(?:fine|ok|okay|good|all ?right|acceptable|no problem)\b")
_MINUTES = re.compile(r"(?<![\d.:])(?P<number>\d{1,3}) ?-?min(?:ute)?s?\b")
_SENTENCE_ENDS = re.compile(r"[.!?;]+(?=\s|$)")
_IN_THE_PAST = re.compile(r"\b(?:been|ago|already|since|late|waited|was|took|taking|taken|sa(?:id|ys?)|told|promised|shows?)\b")

# How people answer "Should I leave out everything with peanuts?" when they say more than yes or no.
_THEM = r"(?:it|them|that|those|these|all|any|everything)"
_OUT = (rf"(?:leave|keep|take|pick|want|need|like) {_THEM}(?: of (?:it|them|that|those))? (?:all )?(?:out|away|off|gone|removed|left out)|"
        rf"(?:skip|exclude|avoid|drop|remove|omit|ban|ditch) (?:{_THEM}|everything)")
_LEAVE_THEM_OUT = re.compile(
    rf"\b(?:allerg\w*|intoleran\w*|without|none|left out|not (?:even )?(?:a|one|any)|hives|rash|sick|ill|swell\w*|itch\w*|hospital\w*|reaction|die(?! for)|kills?|{_OUT}|(?:can't|cannot|can not|don't|do not|never|won't|mustn't|must not|shouldn't|should not) (?:ever |even )?"
    r"(?:eat|have|take|touch|want|include|add|put|use|give|serve|send|bring|need|tolerate|digest|like|stand))\b")
_NOT_LEAVE_OUT = re.compile(  # "don't leave them out", "I'm not allergic", "I have no allergies"
    rf"\b(?:don't|do not|needn't|need not|never|not|no (?:need|reason) to)(?: (?:want|have|need|you|to|bother|even|please|ever|really))* (?:{_OUT})\b|"
    r"\b(?:not|never|don't|no)(?: (?:really|actually|even|have|having|an?|any|got|such|known|food))* (?:allerg|intoleran)")
_LEAVE_THEM_IN = re.compile(
    rf"\b(?:leave|keep|put) {_THEM} (?:all )?(?:in|on)\b|(?:'s|'re|\bis|\bare) (?:[a-z]+ )?(?:fine|ok|okay|good|welcome|all ?right|no problem)\b|\b(?:fine|ok|okay|good|happy) with\b|"
    r"\b(?:i|we) (?:really |do |just |actually )*(?:like|love|enjoy|adore|eat|want|can eat|can have)\b")
_EXCEPT = re.compile(r"\b(?:but|except|besides|apart from|other than|only|just)\b")
_YES_FIRST = re.compile(r"\W*(?:(?:oh|well|um|hmm|ah|please)\W+)*(?:yes|yeah|yep|yup|yup|sure|of course|absolutely|definitely|please do)\b(?! not\b)")
_NO_FIRST = re.compile(r"\W*(?:(?:oh|well|um|hmm|ah|sorry|actually)\W+)*(?:no|nope|nah|not (?:really|at all|necessary|needed|required)|unnecessary|i didn't|i did not|that's not|it's not|it is not|you don't have to)\b")
_THAT_IS_IT = re.compile(r"\W*(?:(?:please|oh|well)\W+)*(?:exactly|right|obviously|always|precisely|you (?:must|should|better)|you'd better|that(?:'s| is) (?:what|why|how) i [a-z ]+)\W*")
_NOT_SURE = re.compile(r"\b(?:maybe|perhaps|don't know|do not know|not sure|unsure|no (?:idea|clue)|dunno)\b")
_STOP = re.compile(r"\b(?:never ?mind|forget|cancel|stop|later|not (?:now|today|yet)|wait|hold on)\b")
_ONLY_A_NUMBER = re.compile(
    r"\W*(?:(?:no|nope|yes|yeah|yep|but|actually|sorry|well|rather|it's|its|it is|make it|make that|i meant|i mean|say|let's say|more like|up to|at most|max|maximum|rs|about|around)\b\W*)*"
    r"(?P<number>\d{1,6})\W*(?:(?:rupees|rs|inr|bucks|max|maximum|at most|tops|minutes|minute|mins|min|please|is (?:my|the) (?:limit|maximum))\b\W*)*")


def left_open(text: str, reads: Sequence[Intent], known: ActiveRules, dish_names: Sequence[str], prices: Iterable[int] = ()) -> Intent | None:
    """What the message demands and no reading explains, written as the rule it probably is.

    A rule that counts already needs no question, and an amount that stands on the screen (`prices`) is no limit.
    """
    low = normalise(text)
    said = [read for whole in reads for read in (whole, whole.what_if) if read]
    unsure, asks = any(_unsure(read) for read in reads), any(read.is_question for read in reads)
    foods = _foods(low, said, set(known.allergens), tuple(dish_names)) if unsure or not asks else []  # "can you guarantee there are no peanuts?" has its own answer

    def counts(position: int, limit_words: re.Pattern[str]) -> bool:
        """Beside a question a number counts if its own sentence is no question. In a clear command it must also be said like a limit."""
        return unsure and not asks or _in_a_statement(low, position, None if unsure else limit_words)

    total = _amount(low, said, {known.limit, known.below, *prices}, counts)
    minutes = _minutes(low, said, counts)
    if minutes == known.max_eta:
        minutes = None
    if not (foods or total or minutes):
        return None
    return Intent(intent="set_preferences", certain=True, allergens=foods, my_allergens=foods, max_total=total,
                  limit_scope="order" if total else None, max_eta_minutes=minutes)


def _unsure(read: Intent) -> bool:
    """The rules did not understand this message completely, whatever a model said about it later."""
    return not read.certain or bool(read.unread)


def without_the_food(read: Intent, allergens: Iterable[str]) -> Intent:
    """After "yes, leave it out": the word was a rule and no dish, so "a meal devoid of peanuts" asks for a meal."""
    gone = set(allergens)

    def wanted(name: str | None) -> bool:
        return bool(name) and not allergens_named(name or "") & gone

    dishes = [item for item in read.other_items if wanted(item.dish)]
    update = {"other_items": dishes, "avoid_dishes": [name for name in read.avoid_dishes if wanted(name)]}
    update |= {name: getattr(read, name) if wanted(getattr(read, name)) else None for name in ("dish_query", "target_reference", "restaurant_name", "cuisine")}
    if read.dish_query and update["dish_query"] is None and dishes:
        update |= {"dish_query": dishes[0].dish, "quantity": dishes[0].quantity, "other_items": dishes[1:]}
    return read.model_copy(update=update)


def only_the_food(name: str, dish_names: Sequence[str]) -> bool:
    """"Those pesky peanuts", but not "peanut chikki" or "a cheese sandwich", which name a dish."""
    foods = set().union(*(words_of(food) for food in re.findall(rf"\b(?:{FOOD_TO_AVOID})\b", name.lower())), set())
    return bool(foods) and not (words_of(name) - foods) & (_COMMON_FOOD | _words_of_menus(tuple(dish_names)))


def one_by_one(rule: Intent) -> list[Intent]:
    """One question for each thing, so that a "no" to the amount cannot take the allergy away."""
    parts = [{"allergens": rule.allergens, "my_allergens": rule.allergens}] if rule.allergens else []
    parts += [{"max_total": rule.max_total, "limit_scope": "order"}] if rule.max_total else []
    parts += [{"max_eta_minutes": rule.max_eta_minutes}] if rule.max_eta_minutes else []
    return [Intent(intent="set_preferences", certain=True, **part) for part in parts]


def answer_to(rule: Intent, text: str, read: Intent, plain: Answer) -> tuple[Answer, Intent]:
    """What a reply says about the rule that Genie asked about, and the rule itself, which the reply may correct: "no, 400".

    `plain` is what `classify_answer` makes of it. Only a clear no takes an allergy away: "skip them" and "whatever" do not. "other" is a
    message about something else.
    """
    low = normalise(text)
    if "?" in text:
        return "other", rule
    answer, rule = _about_the_food(rule, low, read) if rule.allergens else _about_the_number(rule, low, read)
    if answer != "other":
        return answer, rule
    if _YES_FIRST.match(low) or plain == "yes" or _THAT_IS_IT.fullmatch(low) or _NOT_SURE.search(low) and not read.has_food_signal():
        return "yes", rule
    if _NO_FIRST.match(low):
        return "no", rule
    if _STOP.search(low):
        return "other", rule
    if plain == "no" and not (rule.allergens and re.search(r"\b(?:skip|leave|drop|pass)\b", low)):
        return "no", rule
    says_nothing_else = not read.has_food_signal() and (not read.certain or read.intent == "other")
    return "yes" if says_nothing_else else "other", rule  # "whatever": a question without an answer keeps to the safe side


def after_the_answer(text: str) -> str:
    """"Yes, and make it two" goes on after the answer."""
    start = _YES_FIRST.match(text.lower()) or _NO_FIRST.match(text.lower())
    rest = re.sub(r"^\W*(?:(?:and|but|also|then)\b\W*)*", "", text[start.end():], flags=re.IGNORECASE) if start else ""
    return "" if _LEAVE_THEM_OUT.search(rest.lower()) or _LEAVE_THEM_IN.search(rest.lower()) else rest


def _about_the_food(rule: Intent, low: str, read: Intent) -> tuple[Answer, Intent]:
    def leave_out(labels: Iterable[str]) -> tuple[Answer, Intent]:
        foods = list(dict.fromkeys(labels))
        return "yes", rule.model_copy(update={"allergens": foods, "my_allergens": foods})

    named = allergens_named(low)
    if read.allergens:  # "no peanuts please", "no, I'm allergic to dairy", "peanuts are fine, but no cashews"
        return leave_out(read.allergens if read.relax else [*rule.allergens, *read.allergens])
    if named and re.search(r"\b(?:only|just)\b", low) and not read.relax:  # "no, only the cashews"
        return leave_out(sorted(named))
    out = _LEAVE_THEM_OUT.search(low)
    if read.relax or _NOT_LEAVE_OUT.search(low) or _LEAVE_THEM_IN.search(low) and not out and not _EXCEPT.search(low):
        return "no", rule
    return ("yes" if out else "other"), rule


def _about_the_number(rule: Intent, low: str, read: Intent) -> tuple[Answer, Intent]:
    name = "max_total" if rule.max_total else "max_eta_minutes"
    plain = _ONLY_A_NUMBER.fullmatch(low)
    number = getattr(read, name) or (int(plain["number"]) if plain else None)
    if number and not read.has_food_signal():
        return "yes", rule.model_copy(update={name: number})
    free = read.limit_wish or re.search(r"\bno(?:t)? (?:a |my |the |any |such )?limit\b|\btake your time\b|\b(?:i|we) can wait\b", low)
    return ("no" if free else "other"), rule


# --------------------------------------------------------------------------- food


@lru_cache(maxsize=4)
def _pairs(dish_names: tuple[str, ...]) -> set[frozenset[str]]:
    """Two words that stand together in the name of a dish: "peanut chikki", "butter chicken"."""
    names = [sorted(words_of(name)) for name in dish_names]
    return {frozenset((one, other)) for name in names for one in name for other in name if one != other}


def _foods(low: str, reads: list[Intent], known: set[str], dish_names: tuple[str, ...]) -> list[str]:
    if any(read.relax for read in reads):  # "eggs are fine today": that has its own answer
        return []
    explained = known.union(*(allergens for read in reads for allergens in (read.allergens, read.my_allergens, read.asked_allergens)))
    if any(read.diet == "eggetarian" for read in reads):
        explained.add("egg")  # "I eat eggs but no meat"
    strange = _strange_words(reads, dish_names)
    named = {word for read in reads for word in (_named_by_model(read, strange) if _unsure(read) else _names_in(read, strange))}
    refused = {word for read in reads if not _unsure(read) and read.intent in ("order_food", "add_item", "swap_item")
               for word in _names_in(read.model_copy(update={"avoid_dishes": []}))}
    crazy = _CRAZY.search(low)
    found: list[str] = []
    for word in re.finditer(rf"\b(?:{FOOD_TO_AVOID})\b", low):
        labels = allergens_named(word.group())
        if labels <= explained or words_of(word.group()) & named and not (words_of(word.group()) & refused and _refuses(low, word)) or crazy and crazy.start() <= word.start() < crazy.end() or _is_a_name(low, word, dish_names) or _wanted(low, word, strange):
            continue
        found += sorted(labels - explained)
    return list(dict.fromkeys(found))


def _refuses(low: str, word: re.Match[str]) -> bool:
    """"No chance of prawns for me": the words before the food refuse it, also if a reading is sure that it is a dish to add."""
    before = low[max((m.end() for m in _NEXT_CLAUSE.finditer(low[:word.start()])), default=0):word.start()]
    return bool(_DOUBTFUL.search(before)) and not _ASKED_FOR.search(before)


def _names_in(read: Intent, strange: Iterable[str] = ()) -> set[str]:
    """The foods that a sure reading speaks about. A dish called "peanut withheld" is on no menu: that name explains nothing."""
    dishes = [name for name in (read.dish_query, read.target_reference, *(item.dish for item in read.other_items)) if name and not words_of(name) & set(strange)]
    return words_of(" ".join([*dishes, read.cuisine or "", *read.avoid_dishes, *read.keep, *read.special_requests, *read.unchecked]))


def _named_by_model(read: Intent, strange: set[str]) -> set[str]:
    """The model says that prawns are the dish. If it only copied "rice bereft of peanuts", it explained nothing."""
    name = words_of(read.named_by_model or "")
    return set() if name & strange else name


def _strange_words(reads: list[Intent], dish_names: tuple[str, ...]) -> set[str]:
    """The words that nobody understood. The parser takes an unknown word beside a dish for a part of its name: "dosa untainted"."""
    names = [name for read in reads for name in (read.dish_query, read.target_reference, read.restaurant_name, *(item.dish for item in read.other_items)) if name]
    known = _words_of_menus(dish_names) | _COMMON_FOOD | set().union(*(words_of(word) for name in names for word in re.findall(rf"\b(?:{FOOD_TO_AVOID})\b", name.lower())), set())
    places = {word for read in reads if read.restaurant_name and read.restaurant_name[:1].isupper() for word in words_of(read.restaurant_name)}
    return words_of(" ".join(word for read in reads for word in read.unread)) - _COMMON_FOOD | {word for name in names for word in words_of(name) - known - places if not word.isdigit()}


@lru_cache(maxsize=4)
def _words_of_menus(dish_names: tuple[str, ...]) -> frozenset[str]:
    return frozenset(word for name in dish_names for word in words_of(name))


def _is_a_name(low: str, word: re.Match[str], dish_names: tuple[str, ...]) -> bool:
    """Is this word part of a name: "egg biryani" from a menu, or "a cheese sandwich" that no menu has?"""
    before, after = re.search(r"([a-z]+)[ -]$", low[:word.start()]), re.match(r"[ -]([a-z]+)", low[word.end():])
    this = words_of(word.group())
    if any(frozenset(this | words_of(beside[1])) in _pairs(dish_names) for beside in (before, after) if beside):
        return True
    thing = next((m for m in _A_THING.finditer(low) if m.start("food") == word.start()), None)
    return thing is not None and bool(words_of(thing["thing"]) & (_COMMON_FOOD | _words_of_menus(dish_names)))


def _wanted(low: str, word: re.Match[str], strange: set[str]) -> bool:
    """Does somebody ask for this food? "Something with cheese", "a coffee with milk, my good man".

    If every word is known, only a doubtful one beside the food can mean a rule. If some word is strange, the food must stand where a wish
    stands. "A lemon rice bereft of peanuts" and "peanuts are the bane of my existence" do not pass.
    """
    low = _LOOKS_LIKE_NO.sub(lambda no: " " * len(no.group()), low)
    before, after = low[:word.start()], low[word.end():]
    if (good := _TASTES_GOOD.match(low, word.start())) and not _DOUBTFUL.search(low[good.end():]):
        return True
    if _DOES_SOMETHING.search(low[:word.end()] + after[:12]) and not _PRAISE.search(low) and _DOES_SOMETHING.search(low).end() > word.end():
        return False
    if not strange:
        start = max((m.end() for m in _NEXT_CLAUSE.finditer(before)), default=0)
        end = next((m.start() for m in _NEXT_CLAUSE.finditer(after)), len(after))
        clause = before[start:] + word.group() + after[:end]
        return not _DOUBTFUL.search(clause if len(clause.split()) > 2 else low)  # "peanuts? not on my watch", "nuts. never."
    if _DOUBTFUL.search(low):
        return False
    if _MORE_OR_LESS.search(before):
        return True
    ends, asked = _ENDS_THERE.match(after), _ASKED_FOR.search(before)
    if not ends or ends["thing"] and (word.group().endswith("s") or words_of(ends["thing"]) & strange):
        return False
    # "My nemesis, peanuts" and "nuts, heaven forbid": a strange word beside the bare food. "Curd rice, my dear fellow" names a dish.
    at_the_start = not words_of(before) & strange and (ends["thing"] or not re.match(r"\W*[,.;!?]", after) or not words_of(after) & strange)
    return bool(asked and not words_of(asked["what"] or "") & strange and (asked["what"] or asked["verb"] or at_the_start))


# --------------------------------------------------------------------------- money and time


def _in_a_statement(low: str, position: int, words: re.Pattern[str] | None) -> bool:
    """Is the sentence around this place no question, and does it hold one of these words?"""
    start = max((m.end() for m in _SENTENCE_ENDS.finditer(low, 0, position)), default=0)
    end = _SENTENCE_ENDS.search(low, position)
    sentence = low[start:end.start() if end else len(low)]
    says_so = words is None or words.search(sentence) or _MORE_THAN.search(sentence) and _NOT_OR_TOO.search(sentence)
    return bool(says_so) and not (end and "?" in end.group())


def _amount(low: str, reads: list[Intent], known: set[int | None], counts: Callable[[int, re.Pattern[str]], bool]) -> int | None:
    """"For which the expenditure must not surpass 280 rupees". In "not 286 but 250" the 286 is the price on the screen."""
    if any(read.max_total or read.price_check or read.limit_wish or read.too_many for read in reads) or _AN_ADDRESS.search(low) or _MORE_IS_FINE.search(low):
        return None
    marked = [int(m["before"] or m["after"]) for m in _RUPEES.finditer(low) if counts(m.start(), _SAYS_A_LIMIT)]
    plain = [int(n["number"]) for n in _A_NUMBER.finditer(low) if int(n["number"]) >= (50 if _MONEY_TALK.search(low) else 100) and counts(n.start(), _SAYS_A_LIMIT)]
    other = known | _numbers_of_names(reads)
    return next((number for number in marked or plain if number <= 100_000 and number not in other), None)


def _minutes(low: str, reads: list[Intent], counts: Callable[[int, re.Pattern[str]], bool]) -> int | None:
    """"I can spare 25 minutes". Not "it's been 25 minutes", which is no limit."""
    found = _MINUTES.search(low)
    on_its_way = any(read.intent in ("track_order", "cancel_order", "leave_as_is") for read in reads)  # "cancel it if it takes over an hour" is no limit
    if found is None or _IN_THE_PAST.search(low) or _MORE_IS_FINE.search(low) or any(read.max_eta_minutes for read in reads) or not (counts(found.start(), _SAYS_HOW_LONG) or not on_its_way and _in_a_statement(low, found.start(), None)):
        return None
    return int(found["number"]) if 5 <= int(found["number"]) <= 240 else None


def _numbers_of_names(reads: list[Intent]) -> set[int]:
    names = [name for read in reads for name in (read.restaurant_name, read.dish_query, *(item.dish for item in read.other_items)) if name]
    used = {n for read in reads for n in (read.quantity, read.option_index) if n}
    return used | mentioned_numbers(" ".join(names))
