"""Splitting a route into scoring units (scope 3.4, 8.2).

Segmentation policy, fixed once because everything downstream keys off it:

* **Split where the OSM way changes.** Hostility, legality and surface are way
  attributes, so a segment spanning two ways would have to report a blend of two
  different answers.
* **Subdivide so no segment exceeds `max_len_m`.** Position weighting (scope 8.2) rises
  with distance along the route; on a 4 km uniform stretch a single segment would get one
  weight for terrain that spans a large slice of the run.
* **Segment ids are stable across reruns of the same route.** A golden `expected.json`
  diff is only reviewable if ids do not shift when an unrelated scorer changes.

Segments partition the route exactly: no gaps, no overlaps, first starts at point 0 and
last ends at the final point.
"""

from __future__ import annotations

import math
from bisect import bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from longrun.core.geo.projections import bbox_of
from longrun.core.geo.unmoved import (
    LEFT_M,
    Ground,
    Piece,
    Span,
    joined,
    shared,
    unmoved_pieces,
    within,
)
from longrun.core.models.geometry import Corridor, Route, Segment
from longrun.core.models.request import LockedRange

#: Long enough to keep segment counts sane on a 100 km route, short enough that position
#: weighting stays meaningful. Roughly a city block to a few blocks.
DEFAULT_MAX_SEGMENT_M = 250.0

#: Scope 5: scorers query a 300-500 m buffer around the route.
DEFAULT_CORRIDOR_BUFFER_M = 400.0

#: How much of a segment may be new ground before its old measurement is not of all of it.
#: One metre: an edit that leaves a stretch alone leaves its *points* alone, so this only has
#: to cover `cum_dist_m` being re-accumulated from the first point on every pass.
SAME_GROUND_M = 1.0


def segment_id(index: int) -> str:
    """Stable, sortable identity for a segment of a given route."""
    return f"s{index:05d}"


def segment_route(
    route: Route,
    way_ids: list[int | None] | None = None,
    max_len_m: float = DEFAULT_MAX_SEGMENT_M,
) -> list[Segment]:
    """Split a route into scoring segments.

    `way_ids` is aligned to `route.points` and gives the OSM way each point lies on; pass
    None when the route has not been matched to ways yet, and splitting falls back to
    length alone.
    """
    if max_len_m <= 0:
        raise ValueError("max_len_m must be positive")
    if way_ids is not None and len(way_ids) != len(route.points):
        raise ValueError(f"way_ids has {len(way_ids)} entries for {len(route.points)} route points")

    boundaries = _boundary_indices(route, way_ids, max_len_m)

    segments: list[Segment] = []
    for index, (start_idx, end_idx) in enumerate(zip(boundaries[:-1], boundaries[1:], strict=True)):
        cum_start = route.points[start_idx].cum_dist_m
        segments.append(
            Segment(
                id=segment_id(index),
                index=index,
                start_idx=start_idx,
                end_idx=end_idx,
                cum_start_m=cum_start,
                length_m=route.points[end_idx].cum_dist_m - cum_start,
                way_id=way_ids[start_idx] if way_ids else None,
            )
        )
    return segments


def _boundary_indices(
    route: Route, way_ids: list[int | None] | None, max_len_m: float
) -> list[int]:
    """Point indices where one segment ends and the next begins, including both ends.

    A length split closes the segment at the last point that still fits, rather than at
    the first point that overruns, so `max_len_m` is an upper bound and not a target. The
    single exception is a route whose consecutive points are themselves further apart
    than `max_len_m`: that step cannot be subdivided without inventing geometry.
    """
    boundaries = [0]
    run_start_m = route.points[0].cum_dist_m

    for i in range(1, len(route.points)):
        way_changed = way_ids is not None and way_ids[i] != way_ids[i - 1]
        overruns = route.points[i].cum_dist_m - run_start_m > max_len_m

        if way_changed:
            cut = i
        elif overruns:
            # Close before the overrun; fall back to i when the single step is too long.
            cut = i - 1 if i - 1 > boundaries[-1] else i
        else:
            continue

        if cut != boundaries[-1]:
            boundaries.append(cut)
            run_start_m = route.points[cut].cum_dist_m

    last = len(route.points) - 1
    if boundaries[-1] != last:
        boundaries.append(last)
    return boundaries


def corridor(
    route: Route, buffer_m: float = DEFAULT_CORRIDOR_BUFFER_M, pad_deg: float = 0.01
) -> Corridor:
    """The query window every scorer opens with (scope 5): a strip along the route."""
    return Corridor(
        route_id=route.id,
        buffer_m=buffer_m,
        bbox=bbox_of(route, pad_deg),
        line=tuple((p.lon, p.lat) for p in route.points),
    )


def corridor_polygon(corridor: Corridor) -> Any:
    """The corridor as a WGS84 polygon, for a store to query with.

    Defined once, here, because every `LayerStore` implementation must query the *same*
    geometry: if the file store and PostGIS each built their own, an equivalence test
    between them would be comparing two different questions and could not tell a query
    bug from a geometry difference.

    Buffered in the corridor's local metric CRS and transformed back, never buffered in
    degrees - 400 m of longitude is not 400 m of latitude, and the error grows with
    latitude until a corridor in Alaska is several times wider than one in Texas.

    **A strip when the corridor carries its line, the box when it does not** (M34). A 90 km
    loop's bounding box is most of Kansas City - 200,000 ways, where the strip holds 12,000 -
    and every scorer opened with the box. Memoised on the corridor because fifteen scorers
    ask for the same strip in one pass, and building it is the larger half of a small query.
    """
    return _strip(corridor) if corridor.line is not None else _box(corridor)


#: How far the strip's centre line may stray from the route when it is thinned before
#: buffering, in metres. Added back to the buffer, so nothing within `buffer_m` is ever lost.
STRIP_TOLERANCE_M = 2.0

#: Corners a quarter circle of the strip's edge is drawn with. A query is dearer for each.
_STRIP_ARCS = 8

#: UTM's metres are up to this much longer than those on the ground, at the edge of a zone.
_UTM_STRETCH = 1.002

#: Longest step, in degrees and in metres, that is taken over from one projection to the other as
#: straight. A step of 40 km along a parallel is 25 m off its middle; of one of these, millimetres.
_STRAIGHT_DEG = 0.005
_STRAIGHT_M = 500.0


@lru_cache(maxsize=64)
def _strip(corridor: Corridor) -> Any:
    """Everything within `buffer_m` of the line, whatever the line does (ADR 0126).

    Proved for each strip, against the line as it was given. One that cannot be drawn whole is
    the box: slow, and with all of it in.
    """
    import numpy as np
    import shapely
    from pyproj import CRS

    from longrun.core.geo.around import around, is_whole
    from longrun.core.geo.projections import transformer_from, transformer_to, utm_epsg

    centre_lat = (corridor.bbox.min_lat + corridor.bbox.max_lat) / 2
    centre_lon = (corridor.bbox.min_lon + corridor.bbox.max_lon) / 2
    crs = CRS.from_epsg(utm_epsg(centre_lat, centre_lon))
    given = shapely.linestrings(np.array(corridor.line))
    # A line that never leaves its first point is that point, and has no step to cut.
    given = (
        shapely.segmentize(given, _STRAIGHT_DEG) if given.length else shapely.get_point(given, 0)
    )
    line = shapely.transform(given, transformer_to(crs).transform, interleaved=False)
    least_m = corridor.buffer_m * _UTM_STRETCH
    thin_m = least_m + STRIP_TOLERANCE_M
    # Past the arcs, which are drawn inside the circle.
    reach_m = thin_m / math.cos(math.pi / (4 * _STRIP_ARCS)) + 0.01
    strip = around(line.simplify(STRIP_TOLERANCE_M), reach_m, _STRIP_ARCS, least=thin_m)
    if not is_whole(strip, line, least_m):
        return _box(corridor)
    strip = shapely.segmentize(strip, _STRAIGHT_M)
    return shapely.transform(strip, transformer_from(crs).transform, interleaved=False)


def _box(corridor: Corridor) -> Any:
    from pyproj import CRS
    from shapely.geometry import box

    from longrun.core.geo.projections import transformer_from, transformer_to, utm_epsg

    centre_lat = (corridor.bbox.min_lat + corridor.bbox.max_lat) / 2
    centre_lon = (corridor.bbox.min_lon + corridor.bbox.max_lon) / 2
    crs = CRS.from_epsg(utm_epsg(centre_lat, centre_lon))

    rect = box(
        corridor.bbox.min_lon,
        corridor.bbox.min_lat,
        corridor.bbox.max_lon,
        corridor.bbox.max_lat,
    )
    to_local, to_wgs = transformer_to(crs), transformer_from(crs)
    xs, ys = to_local.transform(*rect.exterior.coords.xy)
    local = box(min(xs), min(ys), max(xs), max(ys)).buffer(corridor.buffer_m)
    bx, by = to_wgs.transform(*local.exterior.coords.xy)
    return box(min(bx), min(by), max(bx), max(by))


def position_fraction(segment: Segment, total_m: float) -> float:
    """Where a segment sits along the route, 0 at the start and 1 at the finish.

    Measured at the segment midpoint: using the start would under-weight a long final
    segment, and using the end would over-weight the first one.
    """
    if total_m <= 0:
        return 0.0
    midpoint = segment.cum_start_m + segment.length_m / 2.0
    return min(max(midpoint / total_m, 0.0), 1.0)


def locked_segment_ids(segments: list[Segment], locked: list[LockedRange]) -> frozenset[str]:
    """Segments overlapping any locked range (scope 6.4).

    Overlap, not containment: a lock that covers half a segment still means the loop may
    not reroute through it, so the whole segment is excluded from the worst-N candidates.
    """
    return frozenset(
        segment.id
        for segment in segments
        if any(lock.holds(segment.cum_start_m, segment.cum_end_m) for lock in locked)
    )


@dataclass(frozen=True)
class SegmentMap:
    """Where the ground of one segmentation is in another (ADR 0032, ADR 0092).

    `segment_id(index)` is positional - `f"s{index:05d}"` - so an edit that inserts or
    removes a single point renumbers every segment after it. Anything holding an id from
    before the edit is then holding an index into a list that no longer exists, and the
    dangerous part is that the id is still *valid*: `s00042` names a segment either way, a
    few hundred metres from the one it was measured on.

    So this is the inverse index, in the same spirit as M10.12's
    `cumulative_after_normalize`: a way to ask "where did this go" that goes through the
    ground rather than through the number.
    """

    #: False when the two segmentations describe the same line cut the same way. Then
    #: `onto` is the identity and nothing was lost, and a caller can carry unchanged.
    moved: bool
    #: Old id -> the new id that holds most of what is left of it, for the segments that have
    #: any ground left. What a flag follows: a road that is half gone is still that road.
    onto: Mapping[str, str] = field(default_factory=dict)
    #: Old id -> new id, for the measurements that still describe a whole segment. A new piece
    #: that is partly new ground, or half of the next old one, has not been measured, and takes
    #: no old number.
    measures: Mapping[str, str] = field(default_factory=dict)
    #: Old ids with no ground left. Reported rather than swallowed: "this measurement is
    #: about ground that is not on the route any more" is an answer, and dropping it
    #: silently is how a plan sheet ends up describing a street the runner will not see.
    lost: tuple[str, ...] = ()
    #: One line, drawn or cut twice. Everything is still about this ground, whole-route totals
    #: included, and `onto` says which piece of the new cut holds most of each old one.
    same_line: bool = False
    #: The ground both lines run over, with what the new one runs again: `geo.unmoved`.
    pieces: tuple[Piece, ...] = ()
    old: Mapping[str, Span] = field(default_factory=dict)
    new: tuple[Segment, ...] = ()
    #: How much of the new line is not in `pieces`, so that nothing stored is about it.
    new_ground_m: float = 0.0

    def __contains__(self, old_id: str) -> bool:
        """Whether `old_id` named a segment of the segmentation this map came from.

        The third case a caller has to tell apart. An id that is neither kept nor lost was
        never a segment id: `ROUTE_SUMMARY_ID`, a `start@07:00` sweep row, a `meet#0` crew
        point. Those describe the whole route rather than a piece of it.
        """
        return old_id in self.onto or old_id in self.lost

    def place(self, old_id: str, ground: Sequence[Span] = ()) -> tuple[str, Ground] | None:
        """Where a flag on `old_id` is now and on what, or `None` when none of that is left.

        `ground` is every stretch of the old line the flag is about, which is its segment when
        it does not say. A flag about the whole route stays on it for as long as any of the old
        ground does.
        """
        segment = self.old.get(old_id)
        about = tuple(ground) or ((segment,) if segment else ())
        if not about:
            return (old_id, ()) if self.pieces else None
        left = joined([part for span in about for part in within(self.pieces, span)])
        if not left:
            return None
        if segment is None:
            return old_id, tuple(left)
        # On the segment it was put on, while any of that is left: a stretch is flagged once,
        # where it begins.
        own = [part for span in shared(about, [segment]) for part in within(self.pieces, span)]
        return home(own or left[:1], self.new).id, tuple(left)

    def along(self, old_m: float) -> float | None:
        """Where a place on the old line is along the new one, or `None` when it is gone."""
        found = within(self.pieces, (old_m, old_m))
        return found[0][0] if found else None


def map_segments(
    old_route: Route,
    old: Sequence[Segment],
    new_route: Route,
    new: Sequence[Segment],
) -> SegmentMap:
    """Where each of `old`'s segments went in `new`, by the ground and by nothing else.

    **Not by index, distance or where the line is cut** (`geo.unmoved`). A detour near the
    start moves every kilometre mark after it, and another ways layer, or none, cuts the same
    street elsewhere. Matching on those left a plan with one flag of 27 after an edit to its
    middle: the rest were on streets nobody had touched. So a segment is where its ground is,
    and it is lost when the new line does not run over that ground in the same direction.

    **A flag and a measurement are not carried alike.** A flag goes to the new segment holding
    most of what is left of its ground, because a hazard on half a street is on the street. A
    measurement is a number for a whole segment, and on a line that moved it goes only to one
    that is the same ground from end to end: half of the next segment is not what was measured,
    and "close to where this was taken" is not "where this was taken".

    Only `lat`/`lon` are compared, never `ele_m`: `_score_pass` writes terrain heights onto
    the points it returns, so the elevations of two readings of the same line differ
    whenever one of them ran on a machine with a DEM and the other did not. That is a
    difference in what was measured, not in where the segment is.

    **A line that did not move loses nothing**, however it was cut or drawn.
    """
    if _same_line(old_route, old, new_route, new):
        same = {segment.id: segment.id for segment in old}
        return SegmentMap(moved=False, onto=same, measures=same)

    everywhere = unmoved_pieces(old_route, new_route)
    pieces = tuple(piece for piece in everywhere if not piece.again)
    ground = joined([(p.new_start_m, p.new_end_m) for p in pieces])
    same_line = _all_of(old_route, new_route, pieces)
    onto: dict[str, str] = {}
    #: New id -> how much of it the old segment that speaks for it held, and which that was.
    spoken: dict[str, tuple[float, str]] = {}
    lost: list[str] = []
    whole = [segment for segment in new if _covered(segment, ground)]
    for segment in old:
        stretch = (segment.cum_start_m, segment.cum_end_m)
        left = within(pieces, stretch)
        if not left:
            # Off the line where it was, and what is on that street may be met later on it.
            if later := within(everywhere, stretch):
                onto[segment.id] = home(later, new).id
            else:
                lost.append(segment.id)
            continue
        onto[segment.id] = home(left, new).id
        if whole:
            best = home(left, whole)
            held = _shared(left, best)
            if not same_line and not _same_ground(segment, best, held):
                continue
            if held > spoken.get(best.id, (0.0, ""))[0]:
                spoken[best.id] = (held, segment.id)
    return SegmentMap(
        moved=True,
        onto=onto,
        measures={was: now for now, (_, was) in spoken.items()},
        lost=tuple(lost),
        same_line=same_line,
        pieces=everywhere,
        old={s.id: (s.cum_start_m, s.cum_end_m) for s in old},
        new=tuple(new),
        new_ground_m=0.0 if same_line else new_route.length_m - sum(b - a for a, b in ground),
    )


def _same_line(
    old_route: Route, old: Sequence[Segment], new_route: Route, new: Sequence[Segment]
) -> bool:
    """Whether both segmentations cut the same line in the same places.

    The fast path, and the one that keeps `longrun refresh` exactly what it was: a refresh
    passes no router, so the line is identical by construction (ADR 0030) and every carried
    result keeps every measurement it had.
    """
    if len(old) != len(new) or list(old) != list(new):
        return False
    return [(p.lat, p.lon) for p in old_route.points] == [(p.lat, p.lon) for p in new_route.points]


def _all_of(old: Route, new: Route, pieces: Sequence[Piece]) -> bool:
    """Whether the new line is the old one from end to end, in order, and nothing more."""
    if not pieces:
        return False
    a = joined([(p.old_start_m, p.old_end_m) for p in pieces])
    b = joined([(p.new_start_m, p.new_end_m) for p in pieces])
    in_order = all(
        after.new_start_m >= before.new_end_m - LEFT_M
        for before, after in zip(pieces[:-1], pieces[1:], strict=True)
    )
    return in_order and all(
        len(spans) == 1 and spans[0][0] <= LEFT_M and spans[0][1] >= route.length_m - LEFT_M
        for spans, route in ((a, old), (b, new))
    )


def _covered(segment: Segment, ground: Sequence[Span]) -> bool:
    slack = min(SAME_GROUND_M, segment.length_m / 2.0)
    return any(
        start <= segment.cum_start_m + slack and end >= segment.cum_end_m - slack
        for start, end in ground
    )


def _same_ground(old: Segment, new: Segment, held: float) -> bool:
    """Whether two segments are one stretch, given how much of the old one is in the new."""
    return held >= max(old.length_m, new.length_m) - 2 * SAME_GROUND_M


def _shared(spans: Sequence[Span], segment: Segment) -> float:
    return sum(
        max(0.0, min(end, segment.cum_end_m) - max(start, segment.cum_start_m))
        for start, end in spans
    )


def home(spans: Sequence[Span], segments: Sequence[Segment]) -> Segment:
    """The segment that holds most of some stretches, or the one a single place is in."""
    near: dict[int, Segment] = {}
    for start, end in spans:
        index = bisect_right(segments, start, key=lambda segment: segment.cum_end_m)
        near[index] = segments[min(index, len(segments) - 1)]
        while index < len(segments) and segments[index].cum_start_m < end:
            near[index] = segments[index]
            index += 1
    return max(near.values(), key=lambda segment: _shared(spans, segment))
