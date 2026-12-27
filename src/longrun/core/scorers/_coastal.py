"""Which stretches of a route the tide governs (scope 7.6).

Scope §7.6 asks `access_hours` for *"tide conflicts for beach segments"*, and a tide client with
nothing to point it at is a client that runs on every route or on none.

**Two things say it: the ground and the way.** A beach is an area on the map, and so is a tidal
flat, and they are a layer of their own (`core/data/tidal_areas.py`, ADR 0156). What is asked of it
is where the *line* is inside one, so a line somebody drew over open sand is asked like any other.
A line on a way is where the way is, and not where a watch put it: 5 m of error beside a marsh is
not a run in the marsh.
A way can say it as well, by its own tags. Until ADR 0156 that was all that was read, and of 2.7
million ways in six regions 4 said so and none was a beach.

**Not everything over an area is on it.** A bridge, a boardwalk and a paved promenade cross a
beach and are no part of it (`is_carried_over`, `is_built_over`). And nothing is read off being
*near* one: a promenade 3 m from the sand is dry.

**`natural` is not in `osm.WAY_KEYS`, and stays out.** `KeyFilter` is a disjunction, so one more key
admits every pond, ridge and cliff into `osm.ways` - the table `way_matching`, `segment_hostility`,
`surface_profile` and `legality` all read as "ways a runner can be on".

**Of a way's tags, two rules, and the third was rejected on evidence.**

*`tidal=yes` is a categorical statement by whoever mapped it* that the way is covered at
high water — a tidal causeway, a tidal ford, a strand crossing. ADR 0013's test for what a
scorer may flag without inventing a sign is exactly this: "the sign is already in the datum".

*`natural=beach` or `natural=shoal` co-tagged on a runnable way* is weaker. It says the
ground is beach; it does not say the tide takes it. So it is a separate class with its own
confidence and, in `access_hours`, its own tier.

*`surface=sand` alone was rejected as a third rule.* It is the obvious heuristic and it is
wrong in a way this repository can check: a desert track is `highway=track surface=sand`,
and `phoenix-heat` is a golden route. (Measured before writing this: no golden fixture
carries `sand`, `mud`, `shingle` or `shells` as a surface today, so the rule would have been
inert *and* would have stayed inert until the first Sonoran fixture that had one. A rule
whose false positive is invisible in the suite is worse than no rule.) A soft surface is
corroboration for a coastal tag, never evidence on its own, and there is no coastal tag on a
way without one of the two rules above.

**Absence is not zero, and here there are three answers.** `coastal_stretches` returns a
list, and an empty list means "the ways layer was read and no segment on this route is
tidal" — *measured as none*. A caller that could not read the layer at all must not call
this and report an empty list; it has to say "not checked", which is why this module raises
nothing and reads no store. The third answer, "a tidal stretch whose tide could not be
established", belongs to the tide client and not here.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from longrun.core.data.tidal_areas import TIDAL_VALUES
from longrun.core.geo.unmoved import Span, joined, shared, without
from longrun.core.scorers.surface import surface_class

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.geometry import Segment

#: What a stretch is. `tidal` is a way a mapper says the water covers. `flat` is open ground they
#: say it of, which lies lower: a way over a flat is built up as far as it could be, and a flat is
#: what is between the low water and the high. `beach` is a statement about the ground that leaves
#: the water an inference.
CoastalKind = Literal["tidal", "flat", "beach"]

#: `natural` values that put a runnable way on the beach. `shoal` is included because a
#: causeway across one is the same question; `sand` is not, because inland dune tracks
#: carry it and it is the desert false positive this module's docstring rejects.
BEACH_NATURAL: frozenset[str] = frozenset({"beach", "shoal"})

#: Confidence in each class, multiplied into flag severity the way `hazards` and `closures`
#: multiply adapter confidence (ADR 0013: confidence scales severity, never the tier).
#:
#: 0.9 rather than 1.0 for `tidal=yes` because the tag says *that* the way floods and never
#: *how far up the tide* it floods, so even a definitive tag leaves the threshold inferred.
TIDAL_CONFIDENCE = 0.9

#: 0.5 for a beach: the ground is beach and the water is an inference from it.
BEACH_CONFIDENCE = 0.5

#: Stretches of one kind with less than this between them are one visit to a shore, and one flag: a
#: line drawn along a beach goes in and out of its outline. Only what is inside is counted.
ONE_VISIT_M = 500.0

#: A visit with less than this on open ground is not said. An outline is drawn no closer, and what
#: is left of a watch's error beside one adds up to less. It is not asked of a way whose own tags
#: say the tide covers it: forty metres of causeway is as shut as four hundred.
SHORTEST_VISIT_M = 30.0

#: Ways with no surface on the map that are taken for the ground they cross. A road is not among
#: them, nor a footway over a flat: over water twice a day it is a harbour's walk or a pier, as
#: Boston's HarborWalk is where it crosses two, and one that is not says `tidal=yes`.
_BARE_WAYS: dict[CoastalKind, frozenset[str]] = {
    "flat": frozenset({"path", "track", "bridleway"}),
    "beach": frozenset({"path", "track", "bridleway", "footway"}),
}

_CARRIED = ("bridge", "tunnel", "embankment", "man_made")

#: What a boardwalk's surface is called beside the plain `wood` and `metal`.
_BUILT_OF = ("board", "wood", "metal", "deck")

_CONFIDENCE: dict[str, float] = {
    "tidal": TIDAL_CONFIDENCE,
    "flat": TIDAL_CONFIDENCE,
    "beach": BEACH_CONFIDENCE,
}


def coastal_kind(tags: dict[str, Any] | None) -> CoastalKind | None:
    """Whether the tide governs this way, and on what evidence.

    `None` for the overwhelmingly common case and for a segment whose way is not in the
    layer — both of which mean "nothing here says the tide matters", which is not the same
    as "the tide does not matter" and is why `access_hours` keeps the two apart by only
    ever asking about ways it has.
    """
    if not tags:
        return None
    if str(tags.get("tidal", "")).strip().lower() in TIDAL_VALUES:
        return "tidal"
    if str(tags.get("natural", "")).strip().lower() in BEACH_NATURAL:
        return "beach"
    return None


def is_carried_over(tags: dict[str, Any]) -> bool:
    """Whether a way is on a bridge, a pier or a bank, or in a tunnel."""
    said = {key: str(tags.get(key, "no")).strip().lower() for key in _CARRIED}
    return said.pop("man_made") == "pier" or any(value != "no" for value in said.values())


def is_built_over(tags: dict[str, Any], kind: CoastalKind) -> bool:
    """Whether a way across a beach or a tidal flat is paved, or boards, and not the ground."""
    said = {key: str(value).strip().lower() for key, value in tags.items()}
    if said.get("footway") == "sidewalk" or said.get("tidal") == "no":
        return True
    surface = surface_class(tags)
    if surface is None:
        built = any(word in said.get("surface", "") for word in _BUILT_OF)
        return built or said.get("highway") not in _BARE_WAYS[kind]
    return surface == "paved"


@dataclass(frozen=True)
class CoastalStretch:
    """A run of ground the tide governs, with where it starts and ends.

    A *stretch* rather than a point, and that is the whole reason this type exists. A gate
    is a point a runner arrives at; a tidal causeway is 800 m of ground that is passable or
    is not, and a tide station is tens of kilometres away governing all of it. Nothing about
    that fits `access_hours._place`, which drops a feature past `GATE_REACH_M = 200 m`.
    """

    kind: CoastalKind
    segment_ids: tuple[str, ...]
    cum_start_m: float
    cum_end_m: float
    #: Route-point index nearest the middle of the stretch, for placing the station query.
    #: An index rather than a `LatLon` so this module stays free of geometry and of the
    #: rounding `core.data.cache.COORD_PRECISION` applies at the cache key.
    mid_route_index: int
    #: What of it is on that ground, where that is not all of it.
    parts: tuple[Span, ...] = ()

    @property
    def spans(self) -> tuple[Span, ...]:
        return self.parts or ((self.cum_start_m, self.cum_end_m),)

    @property
    def length_m(self) -> float:
        return sum(end - start for start, end in self.spans)

    @property
    def mid_cum_m(self) -> float:
        return (self.cum_start_m + self.cum_end_m) / 2.0

    @property
    def confidence(self) -> float:
        return _CONFIDENCE[self.kind]


def coastal_stretches(
    segments: list[Segment],
    by_way: dict[int, dict[str, Any]],
    areas: Mapping[CoastalKind, Sequence[Span]] | None = None,
) -> list[CoastalStretch]:
    """The stretches of tide-governed ground, in route order.

    `areas` is where the line is on a beach or a tidal flat. With none, they are the runs of
    segments whose ways say so. With some, both are put together (`_with_areas`).

    **A run breaks on any segment that is not the same kind**, including one whose way is
    simply missing from the layer. That is deliberate and it under-claims: a causeway split
    by one unmatched segment becomes two stretches and asks the same station twice. The
    alternative — bridging a gap of unknown ground — would extend a tidal claim across
    ground nothing said was tidal, which is the failure scope §12 names.

    **No minimum length for a way that says so.** `surface_profile` requires a sustained run
    because forty metres of gravel is not a surface problem; forty metres of tidal causeway is
    exactly as impassable at high water as four hundred, so there is nothing for a threshold to
    buy. Where only an area's outline says it there is one (`SHORTEST_VISIT_M`).
    """
    from longrun.core.scorers._common import segment_tags

    stretches: list[CoastalStretch] = []
    run: list[Segment] = []
    run_kind: CoastalKind | None = None

    def flush() -> None:
        if run_kind is None or not run:
            return
        middle = run[len(run) // 2]
        stretches.append(
            CoastalStretch(
                kind=run_kind,
                segment_ids=tuple(s.id for s in run),
                cum_start_m=run[0].cum_start_m,
                cum_end_m=run[-1].cum_end_m,
                mid_route_index=middle.start_idx,
            )
        )

    for segment in segments:
        kind = coastal_kind(segment_tags(segment, by_way))
        if kind != run_kind:
            flush()
            run, run_kind = [], kind
        if kind is not None:
            run.append(segment)
    flush()

    if not areas or not any(areas.values()):
        return stretches
    return _with_areas(segments, stretches, areas)


def _with_areas(
    segments: list[Segment],
    said: list[CoastalStretch],
    areas: Mapping[CoastalKind, Sequence[Span]],
) -> list[CoastalStretch]:
    """What the ways say and what the ground says, as one list.

    Ground that is several of them is the one that lies lowest.
    """
    kinds: tuple[CoastalKind, ...] = ("flat", "tidal", "beach")
    tagged = [span for stretch in said for span in stretch.spans]
    ground: dict[CoastalKind, list[Span]] = {}
    lower: list[Span] = []
    for kind in kinds:
        on_ways = [span for stretch in said if stretch.kind == kind for span in stretch.spans]
        ground[kind] = without(joined([*on_ways, *areas.get(kind, ())]), lower)
        lower += ground[kind]

    out: list[CoastalStretch] = []
    for kind, spans in ground.items():
        visits: list[list[Span]] = []
        for span in spans:
            if visits and span[0] - visits[-1][-1][1] < ONE_VISIT_M:
                visits[-1].append(span)
            else:
                visits.append([span])
        out += [
            _visit(kind, visit, segments)
            for visit in visits
            if sum(b - a for a, b in visit) >= SHORTEST_VISIT_M or shared(visit, tagged)
        ]
    return sorted(out, key=lambda stretch: stretch.cum_start_m)


def _visit(kind: CoastalKind, spans: list[Span], segments: list[Segment]) -> CoastalStretch:
    on = [s for s in segments if any(s.cum_start_m < b and a < s.cum_end_m for a, b in spans)]
    return CoastalStretch(
        kind=kind,
        segment_ids=tuple(segment.id for segment in on),
        cum_start_m=spans[0][0],
        cum_end_m=spans[-1][1],
        mid_route_index=on[len(on) // 2].start_idx,
        parts=tuple(spans),
    )


__all__ = [
    "BEACH_CONFIDENCE",
    "BEACH_NATURAL",
    "TIDAL_CONFIDENCE",
    "TIDAL_VALUES",
    "CoastalKind",
    "CoastalStretch",
    "coastal_kind",
    "coastal_stretches",
    "is_built_over",
    "is_carried_over",
]
