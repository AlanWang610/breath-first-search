"""The street a runner meant by a name nothing here has (scope 6.4, ADR 0117).

"Ward Parkwy" was looked for, not found, and left out, and the line ran two kilometres along
Ward Parkway. `core.data.street_names` forgives how a name is spelled by convention; this is for
one spelled wrong. `meant` is the one name it can only be, and `nearest` is what to show a runner
where there is no such one.

**What tells two streets apart is still kept.** A number, a compass point and the kind of street
are never read as another: 63rd Street is two letters from 62nd Street, and Oak Court is not Oak
Drive. Nor is a name of three letters, which is one letter from half a town.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import NamedTuple

from longrun.core.data.street_names import COMPASS, KINDS, asked_road, bare, kindless, spelled
from longrun.core.routing.street_match import shown

#: Of a name this long at the least, without its kind and compass point: how many letters may
#: be wrong for it to be the same name.
LETTERS_WRONG = ((8, 2), (4, 1), (0, 0))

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

    The closest has to be alone in being closest: "Main Stret" is Main Street in a town that has
    a Maine Street as well.
    """
    if asked_road(name) is not None:
        return None
    asked = spelled(name)
    forms = _forms(here)
    for wanted in dict.fromkeys((asked, bare(asked))):
        most = next(
            wrong
            for length, wrong in LETTERS_WRONG
            if sum(len(w) for w in wanted.split() if w not in KINDS | COMPASS) >= length
        )
        close: dict[int, list[str]] = {}
        for form in _sharing(wanted, forms):
            if (letters := _wrong(wanted, form, most)) is not None:
                close.setdefault(letters, []).append(form)
        if close:
            best = min(close)
            if len(close[best]) > 1:
                return None
            return Meant(_as_written(close[best][0], forms[close[best][0]]), best)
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


def _wrong(asked: str, form: str, most: int) -> int | None:
    """How many letters of `asked` are wrong for it to be `form`, or `None` where it is not it."""
    ours, theirs = asked.split(), form.split()
    if "".join(ours) == "".join(theirs):
        return 0
    # A number or a compass point on one side only, or another one.
    if [w for w in ours if _placed(w)] != [w for w in theirs if _placed(w)]:
        return None
    if len(ours) == len(theirs):
        total = 0
        for a, b in zip(ours, theirs, strict=True):
            if a == b:
                continue
            if a in KINDS:
                return None
            total += _letters_apart(a, b)
    elif any(w in KINDS for w in ours) and ours[-1] != theirs[-1]:
        return None
    else:
        total = _letters_apart("".join(ours), "".join(theirs))
    return total if total <= most else None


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
