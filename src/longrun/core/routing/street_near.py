"""The street a runner meant by a name nothing here has (scope 6.4, ADR 0117).

"Ward Parkwy" was looked for, not found, and left out, and the line ran two kilometres along
Ward Parkway. `core.data.street_names` forgives how a name is spelled by convention; this is for
one spelled wrong. `meant` is the one name it can only be, and `nearest` is what to show a runner
where there is no such one.

**What tells two streets apart is still kept.** A number, a compass point and the kind of street
are never read as another: 63rd Street is two letters from 62nd Street, and Oak Court is not Oak
Drive. One word may be wrong and no more, of five letters at the least and with its first letter
right: "Pine" and "Vine", "Lake" and "Lane", "Harrison" and "Garrison" are streets of one town.

Whether the name as it was given is a street somewhere on the map is for the caller to ask first
(`routing.avoid`): Woodland Avenue is not Woodend Avenue for being ten kilometres off.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import NamedTuple

from longrun.core.data.street_names import COMPASS, KINDS, asked_road, bare, kindless, spelled
from longrun.core.routing.street_match import shown

#: Of a word this long at the least, how many letters may be wrong for it to be the same word.
#: A shorter one is a letter from too many others.
LETTERS_WRONG = ((8, 2), (5, 1))

#: Names shown to a runner whose own is not here.
SHOWN = 3

#: Less alike than this, as a share of the longer name, and a name is no help.
ALIKE = 0.5


class Meant(NamedTuple):
    #: As the map writes it.
    name: str
    #: How many letters it is from what the runner wrote; 0 is another spacing of the same.
    letters: int


def meant(name: str, here: Iterable[str]) -> Meant | None:
    """The street `name` can only be, of all the names `here`; `None` when there are two or none.

    A compass point that was given stays on the name. "West Maine Street" is West Main Street, and
    where the map has a Main Street without one it is that (`street_match.own_rows` says which),
    but it is never East Main Street.
    """
    if asked_road(name) is not None:
        return None
    asked, here = spelled(name), sorted(set(here))
    plain = bare(asked)
    # What is there with no compass point on it, for a name that has one.
    pointless = [raw for raw in here if bare(spelled(raw)) == spelled(raw)]
    for wanted, names in ((asked, here), *(((plain, pointless),) if plain != asked else ())):
        forms = _forms(names)
        close = {
            form: letters
            for form in _sharing(wanted, forms)
            if (letters := _wrong(wanted, form)) is not None
        }
        if len(close) > 1:
            return None
        for form, letters in close.items():
            written = _as_written(form, forms[form])
            if wanted != asked:
                written = asked.replace(plain, "{}", 1).title().format(written)
            return Meant(written, letters)
    return None


def nearest(name: str, here: Iterable[str], most: int = SHOWN) -> list[str]:
    """The names most like this one, the most like it first, each street once."""
    asked = bare(spelled(name))
    forms = _forms(here)
    ranked = []
    for form in _sharing(asked, forms):
        apart = _letters_apart(asked, form)
        alike = 1 - apart / max(len(asked), len(form))
        if alike >= ALIKE:
            ranked.append((-alike, form))
    out: dict[str, str] = {}
    for _, form in sorted(ranked):
        raw = forms[form]
        out.setdefault(bare(spelled(raw)), shown(raw))
        if len(out) == most:
            break
    return list(out.values())


def _forms(here: Iterable[str]) -> dict[str, str]:
    """Every way each street may be asked for, spelled, and a name on the map it is of."""
    out: dict[str, str] = {}
    for raw in sorted(set(here)):
        whole = spelled(raw)
        plain = bare(whole)
        for form in (whole, plain, kindless(whole), kindless(plain)):
            if form:
                out.setdefault(form, raw)
    return out


def _as_written(form: str, raw: str) -> str:
    """`form` as the map writes it, or in plain capitals where it is only part of a name there."""
    whole = next((said for said in (raw, shown(raw)) if spelled(said) == form), None)
    return whole or " ".join(word.capitalize() for word in form.split())


def _pairs(text: str) -> set[str]:
    padded = f" {text.replace(' ', '')} "
    return {padded[i : i + 2] for i in range(len(padded) - 1)}


def _sharing(asked: str, forms: Iterable[str]) -> Iterator[str]:
    """The names with two pairs of letters in common with this one: none closer is left out, and
    a metro area's fifty thousand names are not all measured."""
    pairs = _pairs(asked)
    return (form for form in forms if form != asked and len(pairs & _pairs(form)) >= 2)


def _wrong(asked: str, form: str) -> int | None:
    """How many letters of `asked` are wrong for it to be `form`, or `None` where it is not it."""
    ours, theirs = asked.split(), form.split()
    # A number or a compass point on one side only, or another one.
    if [w for w in ours if _placed(w)] != [w for w in theirs if _placed(w)]:
        return None
    if "".join(ours) == "".join(theirs):
        return 0
    if len(ours) != len(theirs):
        return None
    wrong = [(a, b) for a, b in zip(ours, theirs, strict=True) if a != b]
    if len(wrong) != 1:
        return None
    [(a, b)] = wrong
    if a in KINDS or a[0] != b[0]:
        return None
    letters = _letters_apart(a, b)
    return letters if any(len(a) >= n and letters <= most for n, most in LETTERS_WRONG) else None


def _placed(word: str) -> bool:
    """A number or a compass point, which is never another one spelled wrong."""
    return word in COMPASS or any(c.isdigit() for c in word)


def _letters_apart(a: str, b: str) -> int:
    """Letters added, left out, changed, or changed places with the next."""
    before: list[int] = []
    last = list(range(len(b) + 1))
    for i, x in enumerate(a, start=1):
        row = [i]
        for j, y in enumerate(b, start=1):
            best = min(last[j] + 1, row[j - 1] + 1, last[j - 1] + (x != y))
            if i > 1 and j > 1 and x == b[j - 2] and a[i - 2] == y:
                best = min(best, before[j - 2] + 1)
            row.append(best)
        before, last = last, row
    return last[-1]


__all__ = ["Meant", "meant", "nearest"]
