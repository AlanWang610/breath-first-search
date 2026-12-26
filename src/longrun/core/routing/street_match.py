"""Which ways on the map are the street a runner named, and what to call it (scope 6.4).

The spelling is `core.data.street_names`. This is the choice between the ways that share one:
every street the name could mean, near the run before far from it, and the frontage road of a
divided avenue with the avenue.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import numpy as np
import shapely

from longrun.core.data.street_names import (
    COMPASS,
    DIRECTIONS,
    KINDS,
    PLACES,
    STREET_WORDS,
    answers,
    asked_road,
    bare,
    folded,
    fronted,
    road_of,
    same_road,
    spelled,
    written_out,
)

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Callable, Sequence

    from numpy.typing import NDArray

    from longrun.core.data.street_names import NumberedRoad

#: How far from a street's centreline a way still belongs to it: its carriageways, its
#: sidewalks and the median between them, and not the parallel street a block over.
STREET_PAD_M = 20.0

#: Ways of one name further apart than this are two streets, and not one with a gap.
APART_M = 500.0

#: How far from a street's centreline its own sidewalk can be. A little more than what is
#: closed, so what the closing missed is still seen.
BESIDE_M = 25.0

#: The same for a trail or a path, which has no sidewalk and no other side: 25 m of one is often
#: the sidewalk of the street it follows, and a run there is not on the trail.
BESIDE_PATH_M = 10.0
_PATHS = frozenset({"footway", "path", "cycleway", "bridleway", "track", "steps", "pedestrian"})

#: How much of a frontage road has to be that near the street it is named after.
FRONTS = 0.5


@dataclass(frozen=True)
class Matched:
    """The rows that are the street, and what the map calls each of them."""

    rows: NDArray[Any]
    #: One for each row that is the street, in their order: its name, or the ref that matched.
    labels: list[str] = field(default_factory=list)
    #: What the most metres of them are called, spelled.
    street: str = ""
    #: Taken for a name with a compass point, though the map has the street without one.
    directionless: bool = False


def own_rows(
    name: str, tags: Sequence[dict[str, Any]], shapes: NDArray[Any], *, near: Any = None
) -> Matched:
    """The rows that are the street `name`. `shapes` and `near` are in WGS84.

    Every way that answers to the name, or to the number it gives. A name that says no kind of
    street may also be only the start of one, and is then completed (`_completed`): "El Camino"
    is a lane in Larkspur and forty kilometres of El Camino Real south of it, and closing the
    lane alone would leave the runner on the road they meant. So the longer street is closed too,
    and never instead.

    Where nothing of that name is in `near`, the ground the run is known to use, a street there
    that lacks only the compass point is the one meant: "West Walnut Street" is Walnut Street
    to the runner whose town does not say West, whatever is called that two towns on. Then what
    people call a street for short.

    A frontage road runs along the street it is named after, and a runner on its sidewalk is on
    that street. It is taken by its name and by where it is: one that leaves the street is not.
    """
    called = [spelled(t.get("name")) for t in tags]
    lines = np.array([s is not None and s.geom_type == "LineString" for s in shapes], dtype=bool)
    metres = np.array([0.0 if s is None else s.length for s in shapes])
    here = lines if near is None else lines & shapely.intersects(shapes, near)

    road = asked_road(name)

    def said(asked: str) -> list[str | None]:
        match = _matcher(asked, road)
        known: dict[tuple[Any, Any], str | None] = {}
        out = []
        for t in tags:
            key = (t.get("name"), t.get("ref"))
            if key not in known:
                known[key] = match(*key)
            out.append(known[key])
        return out

    def rows_of(labels: Sequence[str | None]) -> NDArray[Any]:
        return np.array([label is not None for label in labels], dtype=bool) & lines

    def whole(asked: str) -> tuple[NDArray[Any], list[str | None]]:
        labels = said(asked)
        full = _completed(asked, list(zip(called, metres, strict=True))) if road is None else None
        if full is not None:
            longer = said(full)
            exact = np.array([c == asked for c in called], dtype=bool) & lines
            if metres[rows_of(longer)].sum() > metres[exact].sum():
                labels = [a or b for a, b in zip(labels, longer, strict=True)]
        return rows_of(labels), labels

    def pointless(asked: str) -> tuple[NDArray[Any], list[str | None]]:
        plain = bare(asked) if bare(asked) != asked else None
        labels = [t.get("name") if c == plain else None for c, t in zip(called, tags, strict=True)]
        return rows_of(labels), labels

    wanted = spelled(name)
    tries = [(wanted, whole), (wanted, pointless)]
    if (long := written_out(wanted)) != wanted:
        tries += [(long, whole), (long, pointless)]
    found = [(asked, find is pointless, *find(asked)) for asked, find in tries]
    best = next((f for f in found if (f[2] & here).any()), None) or next(
        (f for f in found if f[2].any()), None
    )
    if best is None:
        return Matched(rows=np.zeros(len(tags), dtype=bool))
    asked, directionless, own, labels = best

    by_name: dict[str, float] = {}
    for label, length in zip(labels, metres * own, strict=True):
        # By what matched: most of a state road has a ref and no name.
        base = bare(spelled(label)) if bare(asked) == asked else spelled(label)
        by_name[base] = by_name.get(base, 0.0) + length
    street = max(sorted(by_name), key=lambda base: by_name[base])

    match = _matcher(bare(asked) if directionless else asked, road)
    beside = _frontage(match, called, shapes, own, lines)
    everything = own | beside
    return Matched(
        rows=everything,
        labels=[
            str(label or tag["name"])
            for label, tag, is_it in zip(labels, tags, everything, strict=True)
            if is_it
        ],
        street=street,
        directionless=directionless,
    )


def _matcher(asked: str, road: NumberedRoad | None) -> Callable[[Any, Any], str | None]:
    """What of a way's name and ref is the street `asked` for, spelled, or the road; or None."""

    def match(name: Any, ref: Any) -> str | None:
        refs = [piece.strip() for piece in ref.split(";")] if isinstance(ref, str) else []
        here = spelled(name)
        if road is None:
            if answers(asked, here):
                return str(name)
            return next((r for r in refs if spelled(r) == asked), None)
        numbered = [(r, parsed) for r in refs if (parsed := road_of(r)) is not None]
        if not numbered and (parsed := road_of(name)) is not None:
            numbered = [(name, parsed)]
        if (label := next((r for r, has in numbered if same_road(road, has)), None)) is not None:
            return label
        return str(name) if asked in (here, bare(here)) else None

    return match


def _frontage(
    match: Callable[[Any, Any], str | None],
    called: Sequence[str],
    shapes: NDArray[Any],
    own: NDArray[Any],
    lines: NDArray[Any],
) -> NDArray[Any]:
    """The rows that are a frontage road of the street in `own`, and run along it."""
    bases = {c: fronted(c) for c in set(called)}
    named = {c for c, base in bases.items() if base and match(base, None) is not None}
    rows = np.array([c in named for c in called], dtype=bool) & lines & ~own
    if not rows.any():
        return rows
    from pyproj import CRS

    from longrun.core.geo.projections import transformer_to, utm_epsg

    centre = shapely.centroid(shapes[np.flatnonzero(rows)[0]])
    to = transformer_to(CRS.from_epsg(utm_epsg(centre.y, centre.x))).transform
    beside = shapely.transform(shapes[rows], to, interleaved=False)
    street = shapely.transform(shapes[own], to, interleaved=False)
    pad = shapely.union_all(shapely.buffer(street, BESIDE_M))
    share = shapely.length(shapely.intersection(beside, pad)) / shapely.length(beside)
    rows[np.flatnonzero(rows)] = share >= FRONTS
    return rows


def _completed(wanted: str, named: Sequence[tuple[str, float]]) -> str | None:
    """The street `wanted` is the start of: the one with the most metres near the run.

    Two words at least, because "Ward" or "Main" starts too many things; none that says a
    kind of street or a place, which is a whole name; and never completed with a word that makes
    another thing of it (`STREET_WORDS`).

    A name that does say its kind may be the end of one: the Harry Wiggins Trolley Track Trail
    is the "Trolley Track Trail" to everybody. Three words at least, because "Park Avenue" ends
    too many, and "Old" before a name is another road.
    """
    words = wanted.split()
    ends = len(words) > 2 and words[-1] in KINDS
    if not ends and (len(words) < 2 or words[-1] in KINDS | PLACES):
        return None
    metres: dict[str, float] = {}
    for called, length in named:
        full = bare(called)
        rest = full.removesuffix(f" {wanted}") if ends else full.removeprefix(f"{wanted} ")
        if rest != full and not (STREET_WORDS | COMPASS | {"old", "new"}) & set(rest.split()):
            metres[full] = metres.get(full, 0.0) + length
    return max(sorted(metres), key=lambda full: metres[full]) if metres else None


def beside_m(kinds: Sequence[Any]) -> float:
    """How far from its own ways, by their `highway` tags, a street or a trail is still run on."""
    return BESIDE_PATH_M if kinds and all(kind in _PATHS for kind in kinds) else BESIDE_M


def what_it_took(labels: Sequence[str], street: Any) -> str:
    """What a name was taken for: each street by its name on the map, and how many there are.

    The longest four by name. `street` is their lines in metres, a line for each label. One
    street is listed once, however its signs are spelled, as most of it is.
    """
    metres: dict[str, float] = {}
    ways: dict[str, int] = {}
    as_written: dict[str, dict[str, float]] = {}
    for label, line in zip(labels, street, strict=True):
        key, written = bare(spelled(label)), shown(label)
        metres[key] = metres.get(key, 0.0) + line.length
        ways[key] = ways.get(key, 0) + 1
        spellings = as_written.setdefault(key, {})
        spellings[written] = spellings.get(written, 0.0) + line.length
    order = sorted(metres, key=lambda key: (-metres[key], key))
    listed = [
        f"{max(as_written[key], key=lambda s: as_written[key][s])} "
        f"({ways[key]} piece{'s'[: ways[key] > 1]})"
        for key in order[:4]
    ]
    if len(order) > 4:
        rest = sum(ways[key] for key in order[4:])
        listed.append(f"{len(order) - 4} more ({rest} piece{'s'[: rest > 1]})")
    text = " and ".join([", ".join(listed[:-1]), listed[-1]] if len(listed) > 1 else listed)
    apart = shapely.get_num_geometries(shapely.union_all(shapely.buffer(street, APART_M / 2)))
    return text + (f", {apart} separate streets" if apart > 1 else "")


def shown(label: str) -> str:
    """A street's name as the map has it, without the compass point its town gave it."""
    words, whole = label.split(), spelled(label)
    plain = bare(whole).split()
    points = COMPASS | DIRECTIONS.keys()
    if plain != whole.split() and len(words) > 1:
        if folded(words[0]) in points and whole.split()[0] != plain[0]:
            words = words[1:]
        if folded(words[-1]) in points and whole.split()[-1] != plain[-1]:
            words = words[:-1]
    return " ".join(words)


__all__ = [
    "APART_M",
    "BESIDE_M",
    "STREET_PAD_M",
    "Matched",
    "beside_m",
    "own_rows",
    "shown",
    "what_it_took",
]
