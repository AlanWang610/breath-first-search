"""One spelling for a street's name, whoever wrote it (scope 6.4).

A runner writes "MLK Blvd", the map writes "Northeast Martin Luther King Junior Boulevard" on one
block and "... Jr Boulevard" on the next, and "avoid Martin Luther King Jr Boulevard" once closed
seven pieces of that road and left nineteen kilometres of it open. So both sides are spelled the
same way here before anything is compared, and a store that looks ways up by name folds its text
with the same table.

**What is only a spelling is made one** (`spelled`): case, accents, apostrophes and stops; "Ave"
and "Avenue"; "NE" and "Northeast"; "5th" and "Fifth"; "Mt" and "Mount"; "St" as Saint or as Street,
and "Dr" as Doctor or as Drive, by where it stands. A "Junior" or a "Doctor" that one sign has and
the next has not is left out, unless the street is called just that.

**What tells two streets apart is kept.** "NE 5th Avenue" is not "SE 5th Avenue", "E Street" is a
letter and not "East Street", "Doctor Court" is not "Drive Court", and "Penn Avenue" is not
"Pennsylvania Avenue": `written_out` is for a request that matches nothing as it was written.

**A road with a number is its number** (`road_of`). "Highway 19" is written on the map as the ref
"MO 19", over a way called "South Walnut Street".
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from typing import NamedTuple

# --- folding: what a store does too ------------------------------------------


def _folds() -> dict[str, str]:
    """One character for one, or for none, so that SQL's `translate` can do it as well."""
    table = dict.fromkeys(".'\u2018\u2019\u02bb\u02bc`\u00b4", "")
    table |= dict.fromkeys('-\u2010\u2011\u2012\u2013\u2014/,;:()[]"\u201c\u201d', " ")
    table |= {chr(code): "" for code in range(0x300, 0x370)}  # accents written on their own
    for code in range(0xC0, 0x250):
        plain = "".join(
            c for c in unicodedata.normalize("NFKD", chr(code)) if not unicodedata.combining(c)
        )
        if len(plain) == 1 and plain.isascii():
            table[chr(code)] = plain.lower()
    return table


FOLDS = _folds()
_TABLE = str.maketrans(FOLDS)


def folded(text: str) -> str:
    """Case, accents, apostrophes and stops taken out, and every dash and comma a space."""
    return text.translate(_TABLE).lower()


def sql_folded(expression: str) -> tuple[str, list[str]]:
    """The same as `folded`, as an SQL expression and its parameters.

    `translate` drops the characters it has no counterpart for, so those come last. The capitals
    with an accent are in the table because a database's `lower` may only know ASCII. A name in
    plain ASCII, as nearly all are, takes the short table: the long one takes four times as long.
    """
    order = sorted(FOLDS, key=lambda c: FOLDS[c] == "")
    plain = [c for c in order if c.isascii()]
    said = (
        f"lower(CASE WHEN octet_length({expression}) = length({expression}) "
        f"THEN translate({expression}, %s, %s) ELSE translate({expression}, %s, %s) END)"
    )
    return said, ["".join(text) for t in (plain, order) for text in (t, [FOLDS[c] for c in t])]


#: Where the map keeps what else a street is called, or was, several with ";" between. A name only
#: found here is a street's, and no misspelling of another's (ADR 0117).
OTHER_NAMES = ("alt_name", "name_1", "old_name", "official_name")


# --- the words ----------------------------------------------------------------

#: What a town puts before or after a street's name to say which part of it this is.
DIRECTIONS = {
    "n": "north", "s": "south", "e": "east", "w": "west",
    "ne": "northeast", "nw": "northwest", "se": "southeast", "sw": "southwest",
}  # fmt: skip
COMPASS = frozenset(DIRECTIONS.values())

#: The kinds of street a town shortens, on a sign or in a request. "St" and "Dr" are not here:
#: they are two words each (`_saint_or_street`).
SHORT = {
    "aly": "alley", "ave": "avenue", "av": "avenue", "blvd": "boulevard", "cir": "circle",
    "ct": "court", "expy": "expressway", "expwy": "expressway", "fwy": "freeway",
    "hwy": "highway", "ln": "lane", "pkwy": "parkway", "pky": "parkway", "pl": "place",
    "plz": "plaza", "rd": "road", "rt": "route", "rte": "route", "sq": "square",
    "ter": "terrace", "terr": "terrace", "tpke": "turnpike", "trl": "trail", "xing": "crossing",
}  # fmt: skip

#: What kind of street it is, which a runner leaves off: "Hawthorne" for Hawthorne Boulevard.
KINDS = frozenset(
    "alley avenue boulevard circle court drive expressway freeway highway lane loop parkway path "
    "pike place road route street terrace trafficway trail turnpike walk way".split()
)

#: A name that ends in one of these is somewhere, and a street called after it is another
#: thing: "Loose Park" is not Loose Park Drive, nor "Central Park" the street west of it.
PLACES = frozenset(
    "airport beach campus cemetery creek field forest garden gardens island lake park plaza "
    "pond reservoir river square stadium zoo".split()
)

#: Words that make a different thing of the name before them. "Loose Park" is a park and not
#: the start of "Loose Park Drive", so a name is never completed with one of these.
STREET_WORDS = KINDS | frozenset(
    "access bikeway bridge bypass connector crossing extension frontage plaza ramp square "
    "tunnel".split()
)

#: Which way a carriageway or a frontage road goes. Two sides of one street.
BOUND = frozenset(f"{point}bound" for point in ("north", "south", "east", "west"))

#: Other words a sign shortens, whichever end of the name they are at.
WORDS = {"mt": "mount", "ft": "fort", "jr": "junior", "sr": "senior", "&": "and"}

#: Initials that are only ever one name.
INITIALS = {"mlk": ("martin", "luther", "king"), "jfk": ("john", "f", "kennedy")}

_UNITS = "first second third fourth fifth sixth seventh eighth ninth".split()
_TEENS = (
    "tenth eleventh twelfth thirteenth fourteenth fifteenth sixteenth seventeenth eighteenth "
    "nineteenth".split()
)
_TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()


def _suffixed(number: int) -> str:
    if number % 100 in (11, 12, 13):
        return f"{number}th"
    return f"{number}{ {1: 'st', 2: 'nd', 3: 'rd'}.get(number % 10, 'th') }"


ORDINALS = {word: _suffixed(n) for n, word in enumerate((*_UNITS, *_TEENS), start=1)} | {
    f"{ten[:-1]}ieth": _suffixed(n * 10) for n, ten in enumerate(_TENS, start=2)
}


def spelled(value: object) -> str:
    """A street's name in the one spelling everything here compares."""
    if not isinstance(value, str):
        return ""
    words = folded(value).split()
    if len(words) > 1 and words[0] == "the":
        words = words[1:]
    words = _numbered([w for word in words for w in INITIALS.get(word, (word,))])
    words = [SHORT.get(word, WORDS.get(word, word)) for word in words]
    words = _saint_or_street(_directed(words))
    # One sign has "Dr" or "Jr" and the next has not. What is called just that keeps it.
    for title in ("doctor", "junior"):
        rest = [word for word in words if word != title]
        if not set(rest) <= KINDS | COMPASS:
            words = rest
    return " ".join(words)


def _numbered(words: list[str]) -> list[str]:
    """ "Twenty First" and "Fifth" as "21st" and "5th"."""
    out: list[str] = []
    for word in words:
        if out and out[-1] in _TENS and word in _UNITS:
            out[-1] = _suffixed(10 * (_TENS.index(out[-1]) + 2) + _UNITS.index(word) + 1)
        else:
            out.append(ORDINALS.get(word, word))
    return out


def _directed(words: list[str]) -> list[str]:
    """The compass points at either end written out, and a street called by a letter left alone."""
    if len(words) < 2:
        return words
    plain = KINDS | COMPASS | DIRECTIONS.keys() | {"st", "dr"}
    first, last = words[0], words[-1]
    # "E Street" and "E J Robson Boulevard" are not east of anything, nor is "Avenue E".
    if first in DIRECTIONS and (
        len(first) > 1 or not (set(words[1:]) <= plain or len(words[1]) == 1)
    ):
        words = [DIRECTIONS[first], *words[1:]]
    if last in DIRECTIONS and (len(last) > 1 or not set(words[:-1]) <= plain):
        words = [*words[:-1], DIRECTIONS[last]]
    return words


def _saint_or_street(words: list[str]) -> list[str]:
    """ "St" and "Dr" after a name are what kind of street it is, and before one are who."""
    out = list(words)
    for at, word in enumerate(words):
        if word not in ("st", "dr"):
            continue
        after = words[at + 1 :]
        kind = at > 0 and (set(after) <= COMPASS or after[0] in STREET_WORDS)
        if word == "st":
            out[at] = "street" if kind else "saint"
        else:
            out[at] = "drive" if kind else "doctor"
    return out


def bare(called: str) -> str:
    """A spelled name without the compass point a town puts at either end of it, or "Eastbound".

    Not where that is the name, as in "North Street" and "Southwest Trafficway", nor the one after
    a place: "Central Park West" is a street and Central Park is not.
    """
    words = called.split()
    if len(words) > 1 and words[-1] in BOUND:
        words = words[:-1]
    if len(words) > 1 and words[0] in COMPASS and not set(words[1:]) <= KINDS:
        words = words[1:]
    if len(words) > 1 and words[-1] in COMPASS and words[-2] not in PLACES:
        words = words[:-1]
    return " ".join(words)


def kindless(called: str) -> str:
    """A spelled name without the kind of street it is, where what is left still names one."""
    *rest, last = called.split() or [""]
    if last not in KINDS or not rest or rest[-1] in KINDS | PLACES or set(rest) <= COMPASS:
        return called
    return " ".join(rest)


def asked_road(name: str) -> NumberedRoad | None:
    """`road_of` what a runner typed, who may give only the number: "93", or "99E".

    Not for a ref on the map, where a number alone is as often a trail's or a county's.
    """
    alone = re.fullmatch(r"\d+[nsew]?", folded(name).strip())
    return road_of(f"Highway {name}" if alone else name)


def says_a_street(name: str) -> bool:
    """Whether a name can only be a street's: it has a number, or says what kind of street."""
    words = bare(spelled(name)).split()
    either = {"loop", "path", "trail", "walk"}  # A place on the map as often as a way.
    return asked_road(name) is not None or (len(words) > 1 and words[-1] in KINDS - either)


_FRONTAGE = re.compile(
    r"(.+) (?:frontage|service|access|side) (?:road|street)"
    rf"(?: (?:{'|'.join(sorted(COMPASS | BOUND))}))?"
)


def fronted(called: str) -> str | None:
    """The street a spelled name says it is the frontage road of: "Apache Trail Frontage Road"."""
    found = _FRONTAGE.fullmatch(called)
    return None if found is None or set(found[1].split()) <= COMPASS else found[1]


def answers(wanted: str, called: str) -> bool:
    """Whether a way called `called` is the street asked for. Both spelled.

    With or without a compass point, and with or without the kind of street, on either side:
    "Hawthorne" is Hawthorne Boulevard and "Main Street" is a way somebody mapped as "Main".
    Said, both are held to: "West 63rd Street" is only that part of it, and "Main Street" is
    not Main Avenue. Never by substring: "Ward Parkway" is not its frontage road.
    """
    if not wanted or not called:
        return False
    names = {called, bare(called)}
    return wanted in names | {kindless(n) for n in names} or kindless(wanted) in names


def written_out(wanted: str) -> str:
    """A spelled name with what people call it for short written out, or as it was."""
    from longrun.adapters.street_shorthand import SHORTHAND

    first, *rest = wanted.split() or [""]
    return " ".join([SHORTHAND.get(first, first), *rest]) if set(rest) <= KINDS else wanted


# --- roads with a number -------------------------------------------------------


class NumberedRoad(NamedTuple):
    """ "US 71 Business" as its parts. `system` is `interstate`, `us`, `state`, `county`, or `any`
    where the name does not say: "Highway 71"."""

    system: str
    number: str
    #: The state's letters, or its name, for a state road that gives them.
    state: str = ""
    #: What makes it another road of the same number: a business loop, the old alignment.
    variant: frozenset[str] = frozenset()


_VARIANTS = {
    "business": "business", "bus": "business", "loop": "loop", "bypass": "bypass", "byp": "bypass",
    "alternate": "alternate", "alt": "alternate", "historic": "historic", "hist": "historic",
    "spur": "spur", "truck": "truck",
}  # fmt: skip
#: Two letters before a number that are not a state's: county, forest, township and tribal roads.
_NOT_A_STATE = frozenset("cr co fr fs tr nf".split())
_NUMBER = re.compile(r"[a-z]?\d+(?!st|nd|rd|th)[a-z]{0,2}")
_LETTERS = re.compile(r"[a-z]{1,2}")
_JOINED = re.compile(r"([a-z]{1,2})(\d+[a-z]?)")


def road_of(text: object) -> NumberedRoad | None:
    """The numbered road a name or a ref is, or None when it is a name like any other.

    All of the text has to say so: "Highway 87 Bikeway" and "Old Highway 19" are not the road.
    """
    if not isinstance(text, str):
        return None
    words = folded(text).split()
    the = words[:1] == ["the"]
    words = [SHORT.get(word, word) for word in words[the:]]
    if len(words) == 1 and (joined := _JOINED.fullmatch(words[0])):
        words = [joined[1], joined[2]]
    points = COMPASS | DIRECTIONS.keys()
    if len(words) > 2 and words[0] in points and not words[1][:1].isdigit():
        words = words[1:]
    if len(words) > 2 and words[-1] in points and words[-2][:1].isdigit():
        words = words[:-1]
    variant = frozenset(_VARIANTS[word] for word in words if word in _VARIANTS)
    words = [word for word in words if word not in _VARIANTS]
    if "business" in variant:
        variant -= {"loop"}  # "Business Loop 70" is the ref "I 70 Business".
    if words[:2] == ["u", "s"]:
        words = ["us", *words[2:]]
    if len(words) == 2 and words[1] == "highway":
        words.reverse()  # "71 Highway"
    if not words:
        return None
    *said, number = words
    if not _NUMBER.fullmatch(number) and not (said and _LETTERS.fullmatch(number)):
        return None
    if number in DIRECTIONS and len(number) > 1:
        return None  # "McDowell Highway SW" is no state's.
    system, state = _system(said, lettered=not number[0].isdigit(), alone=the or bool(variant))
    return NumberedRoad(system, number, state, variant) if system else None


def _system(said: Sequence[str], *, lettered: bool, alone: bool) -> tuple[str, str]:
    """Whose road the words before a number say it is, and which state's; empty for no road."""
    first, rest = (said[0], tuple(said[1:])) if said else ("", ())
    road = rest in ((), ("highway",), ("route",), ("road",))
    if not said:
        return ("any" if alone and not lettered else ""), ""
    if first in ("highway", "route"):
        return ("" if rest else "state" if lettered else "any"), ""
    if not road:
        return "", ""
    if first in ("i", "interstate"):
        return "" if lettered else "interstate", ""
    if first == "us":
        return "" if lettered else "us", ""
    if first in ("state", "sr", "sh"):
        return "state", ""
    if first in ("county", "cr"):
        return "county", ""
    if (
        rest in (("highway",), ("route",))
        and len(first) > 3
        and not {first} & (STREET_WORDS | _VARIANTS.keys())
    ):
        return "state", first  # "Missouri Highway 19"
    if len(first) > 2 or not first.isalpha() or first in _NOT_A_STATE:
        return "", ""
    return ("", "") if lettered and len(first) == 1 else ("state", first)


def same_road(asked: NumberedRoad, here: NumberedRoad) -> bool:
    """Whether a road on the map is the one asked for.

    A state's letters may be one or two: Kansans say K-10. A number is the same with a compass
    letter the runner left off, "OR 99E" for "Highway 99", and a loop with a number of its own is
    that number's road. A business loop or an old alignment is another road.
    """
    if asked.number != here.number and not (
        here.number[:-1] == asked.number and here.number[-1] in DIRECTIONS
    ):
        return False
    if asked.variant != here.variant and not (not asked.variant and here.variant == {"loop"}):
        return False
    if "any" in (asked.system, here.system):
        return "county" not in (asked.system, here.system)
    if asked.system != here.system:
        return False
    short, full = sorted((asked.state, here.state), key=len)
    # A name for its letters: M and O are in Missouri in that order, and O and K are not.
    return full.startswith(short) or (
        len(full) > 2 and full[0] == short[0] and short[1] in full[1:]
    )


# --- looking up ---------------------------------------------------------------


def telling(name: str) -> list[tuple[str, ...]]:
    """What a way's folded name or ref must have in it to answer to `name`: one of each.

    So that a store can leave most ways out before anybody reads their names. None of what
    `answers` forgives - a compass point, the kind of street - unless it is all there is.
    """
    if (road := asked_road(name)) is not None:
        return [(road.number,)]
    words = spelled(name).split()
    said = [word for word in words if word not in KINDS | COMPASS] or words
    return [_spellings(word) for word in said if word.isascii()]


def _spellings(word: str) -> tuple[str, ...]:
    """Every way `spelled` lets a word be written."""
    out = {word}
    tables = (SHORT, WORDS, DIRECTIONS, ORDINALS, {"st": "street", "dr": "drive"})
    for table in (*tables, {"st": "saint", "dr": "doctor"}):
        out |= {short for short, full in table.items() if full == word}
    out |= {short for short, full in INITIALS.items() if word in full}
    if re.fullmatch(r"[2-9][1-9](st|nd|rd|th)", word):
        out.add(_TENS[int(word[0]) - 2])
    return tuple(sorted(out))


__all__ = [
    "COMPASS",
    "DIRECTIONS",
    "FOLDS",
    "KINDS",
    "OTHER_NAMES",
    "PLACES",
    "STREET_WORDS",
    "NumberedRoad",
    "answers",
    "asked_road",
    "bare",
    "folded",
    "fronted",
    "kindless",
    "road_of",
    "same_road",
    "says_a_street",
    "spelled",
    "sql_folded",
    "telling",
    "written_out",
]
