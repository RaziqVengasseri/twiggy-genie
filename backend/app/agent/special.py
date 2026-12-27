"""Wishes about how a dish is made or packed: "extra crispy", "with butter", "cut it in half", "chutney on the side".

No menu here takes such wishes. So they are read apart from the rest: Genie names them, says that they are not passed on, and
does the rest of the message as usual. None of these words may be taken for something else: "with butter" is no Butter Chicken,
and "make sure it's hot" does not ask for a spicy dish.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

_TOPPING = (r"(?:cheese|butter|ghee|oil|salt|sugar|sauces?|ketchup|chutneys?|mayo(?:nnaise)?|gravy|onions?|garlic|chill?(?:i|ies)|cream|curd|raita|pickles?|"
            r"papad|podi|coriander|mint|lemon|lime|toppings?|seasoning|sev|dip|dressing)")
_TOPPINGS = rf"{_TOPPING}(?:(?: and| &|,) {_TOPPING})*"
_MADE = (r"(?:(?:extra|super|very|really|nice and|nicely|more|less|a bit|a little|quite|properly) )*"
         r"(?:crisp(?:y|ier)?|crunch(?:y|ier)|fluffy|juicy|soft(?:er)?(?! drinks?\b)|well[- ](?:done|cooked|roasted)|golden brown)(?: (?:edges|corners|crust))?")
_IT = r"(?:it|them|this|that|these|everything|each(?: one)?|(?:the|my) (?!bill\b)[a-z]+)"
_BOXES = r"(?:box(?:es)?|bags?|containers?|packs?|packets?)"
# After a topping the wish must be over: in "with butter naan" and "with curd rice" a dish name goes on.
_END = (r"(?=\s*(?:$|[,.!?;)&]|(?:and|but|please|pls|on|if|with|without|under|below|within|for|in|at|from|to|too|also|max|as|instead|thanks|now|today|"
        r"tonight|extra|less|more|no|not|i|i'm|we|make|it|that|\d+)\b))")

# Read in every message. In a question, too, these are wishes: "can they cut it in half?"
_ALWAYS = [re.compile(pattern) for pattern in (
    rf"\b(?:with |and |add |but )?(?P<wish>(?:extra|additional|double|triple|more|less|light on(?: the)?|easy on(?: the)?) {_TOPPINGS}(?: on (?:the side|top))?)\b"
    r"(?! (?:chicken|paneer|masala|naan|rice|dosa|idli|vada|roti|paratha))",
    rf"\b(?:with )?(?P<wish>(?:extra|additional|double|triple) (?:masala|sambar|rasam|spices?|filling|stuffing|layers?)(?: and {_TOPPING})?)\b{_END}",
    rf"\bwith (?P<wish>(?:extra|additional|double|triple|more|less) (?:paneer|chicken|eggs?|meat|prawns?|mutton|fish|nuts|cashews|potato(?:es)?|rice|noodles|vegetables|veggies))\b{_END}",
    rf"\b(?:with )?(?P<wish>(?:less|fewer|light on(?: the)?|easy on(?: the)?|not (?:too|so) many) (?:eggs?|prawns?|nuts|peanuts|cashews|almonds|milk|paneer|chicken|meat|potato(?:es)?|vegetables|veggies))\b{_END}",
    rf"\b(?:with |and )?(?P<wish>(?:the |some )?{_TOPPINGS} (?:(?:served|packed|kept) )?(?:on the side|separately))\b",
    rf"\b(?P<wish>(?:pack(?:ed)?|wrap(?:ped)?|keep|kept|served?|put) (?:{_IT} )?(?:separately|in (?:a |an )?(?:separate|different) {_BOXES})|in separate {_BOXES})\b",
    rf"\b(?P<wish>(?:cut|sliced?|chop(?:ped)?) (?:{_IT} )?(?:up )?(?:in(?:to)? )?(?:half|halves|small|smaller|\d+)(?: (?:pieces|slices|parts))?)\b",
    rf"\b(?P<wish>(?:make sure|ensure)(?: that)? {_IT}(?:'s|'re| is| are| comes?| arrives?| stays?)?(?: (?:served|still|really|very|nice and|nicely))* "
    r"(?:hot|warm|fresh|cold|crispy|crisp|crunchy|soft|well[- ]cooked|well[- ]done|well[- ]packed)(?: and (?:hot|warm|fresh|crispy))?)\b",
    rf"\b(?P<wish>(?:serve|keep|send|bring|deliver) {_IT} (?:(?:still|really|very|nice and) )?(?:hot|warm|fresh|cold)(?: and (?:hot|warm|fresh|crispy))?)\b",
    rf"\b(?:make|made|cook(?:ed)?|fry|fried|get|served?|prepared?)(?: {_IT})? (?P<wish>{_MADE})\b",
)]
# Read only in requests: "is it soft?" and "is there anything with cheese?" are questions about the food.
_IN_REQUESTS = [re.compile(pattern) for pattern in (
    rf"\b(?P<wish>{_MADE})\b",
    r"\b(?P<wish>(?:piping|steaming) hot|hot and fresh|fresh and hot|nice and hot)\b",
    r"\b(?P<wish>(?:not (?:too|so|very|that)|less|more|extra) (?:oily|greasy|salty|sour|sweet|buttery|cheesy|creamy|dry|watery|thick|thin|tangy|burnt))\b",
)]
_WITH_A_TOPPING = re.compile(
    rf"\b(?P<wish>with (?:(?:some|a little|a bit of|lots of|plenty of|a lot of|loads of|the|a side of) )*{_TOPPINGS}(?: on top)?)\b{_END}")

_NO_DISH_YET = re.compile(r"\b(?:some|any|no)thing\b[^.;!?]*$")  # "something crunchy" asks for a list
_AVOIDS = re.compile(r"\b(?:no|not|nothing|without|avoid\w*|allerg\w*|intoleran\w*|never|don't|can't|cannot|hate|free|except|skip|hold)\b[^,.;!?]*$")
_POINTS_AT_A_DISH = re.compile(r"(?:^|\b(?:it|that|this|them|these|those|ones?|but|also|please|and))$")
_SMALL_WORDS = set("""
a an the it it's its that that's this them they these those their please pls can could would will should you i i'd
yes yeah yep i'll we we'd me my us get have has make made be is are do does did give gives want like need add put ask tell for to
with and or but also so just too some any if possible kindly sure ok okay on in of dish dishes food one served chef
kitchen restaurant cook come comes thanks thank
""".split())  # noqa: SIM905 - a block of words is easier to read and extend than a list of quoted strings


def read(food: str, *, question: bool = False, dish_ends: Sequence[int] = ()) -> tuple[list[str], str]:
    """The wishes, and the text without them (every other position stays the same). `dish_ends`: where a dish name of the menus ends."""
    wishes: list[tuple[int, str]] = []
    left = food

    def take(match: re.Match[str]) -> None:
        nonlocal left
        wishes.append((match.start("wish"), match["wish"]))
        left = left[:match.start()] + " " * (match.end() - match.start()) + left[match.end():]

    for pattern in _ALWAYS if question else [*_ALWAYS, *_IN_REQUESTS]:
        for match in pattern.finditer(left):
            before = left[:match.start()]
            if pattern in _IN_REQUESTS and (_NO_DISH_YET.search(before) or _AVOIDS.search(before)):
                continue
            take(match)
    for match in [] if question else _WITH_A_TOPPING.finditer(left):
        before = left[:match.start()].rstrip(" ,")
        beside = _POINTS_AT_A_DISH.search(before) or any(end <= match.start() and not left[end:match.start()].strip(" ,") for end in dish_ends)
        if beside and not _AVOIDS.search(left[:match.start()]):
            take(match)
    return [wish for _, wish in sorted(wishes)], left


def nothing_else(left: str) -> bool:
    """Is a special wish all that the message says? "Can you make it crispy?", "extra cheese please"."""
    return set(re.findall(r"[a-z']+|\d+", left)) <= _SMALL_WORDS
