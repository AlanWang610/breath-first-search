"""Which jurisdictions a route crosses (scope 7.10, 13 step 4).

Two callers with two different queries. `regions/build.py` asks about a region polygon
against a live database; a scorer asks about a route against a frozen GeoPackage with no
database anywhere. What they share is the vocabulary in `core/models/jurisdiction.py` and
the two constructors here, which is what keeps them from becoming two implementations of
one idea.

**The route line, not the corridor rectangle.** `corridor_polygon` buffers the route's
*bounding box*, so a point-to-point route's corridor is a rectangle containing everything
between the endpoints - the Bay Area region polygon resolves to 155 places that way.
`lines_crossing` uses the real route LineString and is already on the `LayerStore`
protocol, implemented by both stores. It is what makes the phrase "jurisdictions crossed"
true rather than approximately true.

Parks are the exception and are asked with the corridor, because a park you run *beside*
still owns the path you are on and still posts the alert that closes it.

**Nothing here raises.** A fixture with no `boundaries` layer is the ordinary case for
every golden route committed before M4, and it produces a reason, not an exception. That
is scope 3.6 applied to the question of who owns the ground.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, NamedTuple
from weakref import WeakKeyDictionary

from longrun.core.models.jurisdiction import (
    FEDERAL_AGENCIES,
    OTHER_FEDERAL,
    UNNAMED_MANAGER,
    UNPLACED_MANAGER,
    Jurisdiction,
    is_federal,
    is_unknown_agency,
    manager_name,
    padus_id,
    park_name,
    tiger_id,
)

if TYPE_CHECKING:  # pragma: no cover
    from geopandas import GeoDataFrame

    from longrun.core.models.context import ScorerContext
    from longrun.core.models.features import FeatureKind
    from longrun.core.models.geometry import Corridor, Route

#: TIGER levels, coarsest first. Order matters twice: `within` is built by walking it, and
#: a coarse jurisdiction has to be resolved before a finer one can be told it sits inside.
LEVELS: tuple[str, ...] = ("state", "county", "place")

#: How wide a corridor to ask the parks layer with. Wider than the scoring corridor on
#: purpose - a gate across the trail can sit a few hundred metres off the line.
PARK_BUFFER_M = 500.0

#: What the loader calls a park PAD-US gives no name.
UNNAMED_PARK = "unnamed"

#: The share of a place's area a county must hold to count as containing it. TIGER places
#: and counties are drawn from one topology, so two that merely share an edge intersect in
#: zero area; this is only a guard against a frozen fixture's float noise. A real split -
#: Kansas City lies in four counties - clears it by orders of magnitude.
PLACE_COUNTY_SHARE = 1e-3


def from_tiger_row(
    level: str,
    geoid: str,
    name: str,
    statefp: str | None = None,
    counties: tuple[str, ...] = (),
) -> Jurisdiction:
    """One TIGER boundary as a jurisdiction.

    `statefp` is a column on every row of `tiger.boundaries`, so a place's state is read
    rather than sliced off the front of its GEOID. The slice would be a silent wrong
    answer often enough to matter: county `29095` is a lexical prefix of place `2909512`.

    `counties` are the county GEOIDs a place overlaps, found by geometry (`_counties_of`),
    never by prefix. Until M17 a place recorded only its state, so an adapter registered
    against a *county* - `wzdx.maricopa`, `wzdx.sfbay` - never answered for a city inside
    it: San Francisco the county reported 511 SF Bay while San Francisco the city fell to
    tier 4, on the same ground.
    """
    within: list[str] = []
    if statefp and level != "state":
        within.append(tiger_id("state", statefp))
    if level == "place":
        within.extend(tiger_id("county", c) for c in counties)
    return Jurisdiction(
        id=tiger_id(level, geoid),
        level=level,  # type: ignore[arg-type]
        name=name,
        within=tuple(within),
        source="tiger",
    )


def from_padus_row(
    agency: str | None,
    manager: str | None = None,
    agency_type: str | None = None,
    statefp: str | None = None,
) -> Jurisdiction | None:
    """Who manages one PAD-US area, as a jurisdiction, or `None` if it names nobody.

    **The manager and not the park.** The record used to take the name of the first park met,
    so a sheet that meant every city park in Kansas said `Caenen`. `manager` is PAD-US's
    `Loc_Mang`; which of its parks a line enters is `Jurisdiction.parks`.

    `None` rather than an "unknown" jurisdiction, because a park managed by
    nobody-in-particular is not a body an adapter can be registered against, and carrying
    it would put `padus:UNK` in every coverage manifest in the country.
    """
    if is_unknown_agency(agency):
        return None
    assert agency is not None  # narrowed by is_unknown_agency
    code = agency.strip().upper()
    within = (tiger_id("state", statefp),) if statefp else ()
    named = manager_name(manager)
    if is_federal(code, agency_type) and code != OTHER_FEDERAL:
        named = FEDERAL_AGENCIES.get(code, code)
    elif statefp is None and code != OTHER_FEDERAL:
        named = UNPLACED_MANAGER
    elif named is None:
        named = FEDERAL_AGENCIES[code] if code == OTHER_FEDERAL else UNNAMED_MANAGER
    return Jurisdiction(
        id=padus_id(code, statefp, agency_type, manager),
        level="park",
        name=named,
        within=within,
        agency=code,
        agency_type=agency_type,
        source="padus",
    )


def _column(row: Any, name: str) -> str | None:
    """One field of a frame row, or `None` when the source never carried the column.

    `Series.get` returns `None` for a missing label rather than raising, which is the
    behaviour wanted here and the behaviour that caused a silent NULL load in M3 where it
    was not. A fixture frozen before a column existed - `synthetic-hazards/parks.geojson`
    has no `agency` at all - must read as unknown, not crash the scorer that opens it.
    """
    try:
        value = row.get(name)
    except (AttributeError, KeyError):  # pragma: no cover - defensive
        return None
    if value is None:
        return None
    # A null in a frame is NaN, not None, and `str(float("nan"))` is the *truthy* string
    # "nan" - so a missing GEOID would become a jurisdiction id of `tiger:county:nan` and
    # be reported as a jurisdiction crossed. Caught by the test for a row missing its geoid.
    if value != value:  # noqa: PLR0124 - the NaN test, and the only one that works here
        return None
    text = str(value).strip()
    return None if not text or text.lower() in {"nan", "none", "<na>"} else text


def _state_lookup(boundaries: Any) -> list[tuple[Any, str]]:
    """Boundary polygons paired with the state they belong to.

    A state row carries its own FIPS in `geoid`; a county or place carries it in `statefp`.
    Rows with neither, or with no geometry, cannot qualify anything and are left out.
    """
    if boundaries is None or not len(boundaries):
        return []
    out: list[tuple[Any, str]] = []
    for _, row in boundaries.iterrows():
        statefp = _column(row, "statefp")
        if statefp is None and _column(row, "level") == "state":
            statefp = _column(row, "geoid")
        geometry = getattr(row, "geometry", None)
        if statefp and geometry is not None and not geometry.is_empty:
            out.append((geometry, statefp))
    return out


def _county_lookup(boundaries: Any) -> list[tuple[Any, str]]:
    """County polygons paired with their GEOID, for placing a place inside them."""
    if boundaries is None or not len(boundaries):
        return []
    out: list[tuple[Any, str]] = []
    for _, row in boundaries.iterrows():
        geoid = _column(row, "geoid")
        geometry = getattr(row, "geometry", None)
        if _column(row, "level") == "county" and geoid and geometry is not None:
            if not geometry.is_empty:
                out.append((geometry, geoid))
    return out


def _counties_of(geometry: Any, lookup: list[tuple[Any, str]]) -> tuple[str, ...]:
    """Every county holding a real share of a place, by area, in GEOID order.

    By area rather than `intersects`, because a city that only *touches* the next county
    along their shared edge is not in it, and `intersects` says it is. More than one is
    ordinary and kept: a county adapter answers for the part of a city inside its county,
    and the registry clips what it returns to the corridor anyway.
    """
    if geometry is None or geometry.is_empty or not lookup:
        return ()
    try:
        area = geometry.area
        if area <= 0:
            return ()
        found = {
            geoid
            for shape, geoid in lookup
            if shape.intersects(geometry)
            and shape.intersection(geometry).area / area >= PLACE_COUNTY_SHARE
        }
    except Exception:  # noqa: BLE001 - an invalid geometry is uncontained, never fatal
        return ()
    return tuple(sorted(found))


def _each(work: Callable[[Any], Any], shapes: Any) -> list[Any]:
    """`work` of every shape, asked of all at once, and `None` for one it cannot be had of.

    Asked one by one only where a shape among them is invalid. A long line is beside a thousand
    parks, and every way round it is held against each of them (ADR 0129).
    """
    try:
        return list(work(shapes))
    except Exception:  # noqa: BLE001 - one bad shape fails the whole array
        out: list[Any] = []
        for i in range(len(shapes)):
            try:
                out.append(work(shapes[i : i + 1])[0])
            except Exception:  # noqa: BLE001 - and only that one has no answer
                out.append(None)
        return out


def _array(shapes: Sequence[Any]) -> Any:
    import numpy as np

    out = np.empty(len(shapes), dtype=object)
    out[:] = shapes
    return out


def _states_of(shapes: Sequence[Any], lookup: list[tuple[Any, str]]) -> list[str | None]:
    """Which state each park sits in, by intersecting the boundaries already resolved.

    **This is a read, not a guess**, and the distinction is the whole point. Both frames are
    already in hand, so "which state is this park in" is a point-in-polygon test against
    polygons this plan has already fetched — not an inference from the route's states.

    Zero matches, or more than one, leaves the park unqualified. Zero is ordinary: `parks`
    comes from a corridor buffer and `boundaries` from the route line, so a park beside the
    route can sit in a county the route never enters. More than one is a park that genuinely
    straddles a state line, and naming either half would be wrong.
    """
    import numpy as np
    import shapely

    if not lookup or not len(shapes):
        return [None] * len(shapes)
    held_by = np.array([shape for shape, _ in lookup], dtype=object)[:, None]
    # An invalid geometry is unqualified, never fatal, and a missing one meets nothing.
    met = _each(lambda some: shapely.intersects(held_by, some).T, _array(shapes))
    out: list[str | None] = []
    for row in met:
        states = set() if row is None else {lookup[i][1] for i in np.flatnonzero(row)}
        out.append(states.pop() if len(states) == 1 else None)
    return out


def jurisdictions_from_frames(
    boundaries: GeoDataFrame | None,
    parks: GeoDataFrame | None = None,
) -> list[Jurisdiction]:
    """Two frames in, jurisdiction records out. Pure, and the whole of the interesting part.

    Testable against hand-built rectangles with no store, no database and no fixture, which
    is what the two traps deserve: a park whose state cannot be resolved, and a place whose
    GEOID extends a county's.
    """
    return _from_frames(boundaries, parks)[0]


class ParkRow(NamedTuple):
    """One park polygon, whose it is, and what it is called."""

    geometry: Any
    jurisdiction: str
    park: str | None = None


def _from_frames(
    boundaries: GeoDataFrame | None, parks: GeoDataFrame | None
) -> tuple[list[Jurisdiction], list[ParkRow]]:
    """The records, and each park polygon with the id it was folded into and its own name.

    The rows are what `_merged` cannot keep: one `padus:NPS` record stands for every NPS
    unit on the route, so *where* each unit is has to be carried beside it (M18).
    """
    import shapely

    found: dict[str, Jurisdiction] = {}
    park_rows: list[ParkRow] = []
    counties = _county_lookup(boundaries)

    if boundaries is not None and len(boundaries):
        for _, row in boundaries.iterrows():
            level = _column(row, "level")
            geoid = _column(row, "geoid")
            if level not in LEVELS or not geoid:
                continue
            name = _column(row, "name") or geoid
            inside = (
                _counties_of(getattr(row, "geometry", None), counties) if level == "place" else ()
            )
            record = from_tiger_row(level, geoid, name, _column(row, "statefp"), inside)
            found.setdefault(record.id, record)

    # A park's state is resolved against the boundary polygons already fetched, because
    # `padus.units` carries no `statefp` of its own and a non-federal code without a state
    # claims the whole country: `padus:CITY` would match a city-parks adapter in any of the
    # fifty. The route's own state is only the fallback, and only when there is exactly one
    # - which is precisely the case a state-line route does not have. Kansas City is what
    # found this: with Missouri and Kansas both in play the fallback yields nothing, and
    # four KC parks were reporting national scope.
    lookup = _state_lookup(boundaries)
    # A county line has thousands of corners, and is held against every park on the way.
    shapely.prepare([shape for shape, _ in lookup])
    states = sorted({j.id.rsplit(":", 1)[-1] for j in found.values() if j.level == "state"})
    only_state = states[0] if len(states) == 1 else None

    if parks is not None and len(parks):
        shapes = parks["geometry"].tolist() if "geometry" in parks else [None] * len(parks)
        rows = parks.drop(columns="geometry", errors="ignore").to_dict("records")
        for row, geometry, state in zip(rows, shapes, _states_of(shapes, lookup), strict=True):
            statefp = _column(row, "statefp") or state or only_state
            park = from_padus_row(
                _column(row, "agency"),
                _column(row, "manager"),
                _column(row, "agency_type"),
                statefp,
            )
            if park is not None:
                found[park.id] = _merged(found.get(park.id), park)
                called = _column(row, "name")
                park_rows.append(
                    ParkRow(
                        geometry,
                        park.id,
                        None if called == UNNAMED_PARK else called,
                    )
                )

    records = sorted(
        found.values(), key=lambda j: (LEVELS.index(j.level) if j.level in LEVELS else 9, j.id)
    )
    return records, park_rows


class ParksMet(NamedTuple):
    """One manager's parks along a line, those of each sort in the order they are to be named."""

    entered: tuple[str, ...]
    beside: tuple[str, ...]
    #: How far along the first of `entered` is, or of `beside` when it enters none. The park the
    #: run ends in is before the start.
    first_m: float


def parks_met(route: Route, rows: Sequence[ParkRow]) -> dict[str, ParksMet]:
    """By manager, the parks a line enters and those it only passes within `PARK_BUFFER_M`.

    The park the run ends in is first, because it is the one a runner asked for, and the rest
    are in the order the line comes to them.
    """
    import shapely

    points = [(p.lon, p.lat) for p in route.points]
    if len(points) < 2:
        return {}
    line, finish = shapely.linestrings(points), shapely.points(points[-1])
    rows = [row for row in rows if row.geometry is not None and not row.geometry.is_empty]
    shapes = _array([row.geometry for row in rows])
    # An invalid park polygon names nothing.
    insides = _each(lambda some: shapely.intersection(line, some), shapes)
    crossed = [i for i, inside in enumerate(insides) if inside is not None and not inside.is_empty]
    missed = [i for i, inside in enumerate(insides) if inside is not None and inside.is_empty]
    ends_in = _each(lambda some: shapely.intersects(some, finish), shapes[crossed])
    middles = _each(
        lambda some: shapely.line_locate_point(line, shapely.point_on_surface(some)), shapes[missed]
    )
    at: dict[int, float | None] = dict(zip(missed, middles, strict=True))
    for i, ends in zip(crossed, ends_in, strict=True):
        on = shapely.points(_coordinates(insides[i]))
        first = float(shapely.line_locate_point(line, on).min())
        at[i] = None if ends is None else -1.0 if ends else first
    entered: dict[str, dict[str, float]] = {}
    passed: dict[str, dict[str, float]] = {}
    for i, (_, jurisdiction, park) in enumerate(rows):
        far = at.get(i)
        if far is None:
            continue
        park, far = park_name(park), float(far)
        into = passed if insides[i].is_empty else entered
        held = into.setdefault(jurisdiction, {})
        held[park] = min(far, held.get(park, far))
    out = {}
    for jurisdiction in {**entered, **passed}:
        within = _by_distance(entered.get(jurisdiction, {}))
        beside = _by_distance(passed.get(jurisdiction, {}))
        first_of = entered.get(jurisdiction) or passed[jurisdiction]
        out[jurisdiction] = ParksMet(
            within, tuple(name for name in beside if name not in within), min(first_of.values())
        )
    return out


def _by_distance(parks: dict[str, float]) -> tuple[str, ...]:
    return tuple(sorted(parks, key=lambda name: (parks[name], name)))


def _coordinates(geometry: Any) -> list[tuple[float, float]]:
    """The first and last coordinate of every piece of an intersection."""
    pieces = getattr(geometry, "geoms", [geometry])
    return [c for piece in pieces for c in (piece.coords[0], piece.coords[-1])]


def park_spans(route: Route, rows: Sequence[ParkRow]) -> dict[str, tuple[tuple[float, float], ...]]:
    """Where along the route each park agency's ground is, as `(start_m, end_m)` runs.

    Why it exists: a park-wide rule ("the park closes at dusk") arrives with no geometry,
    and was tested at 0 m - the route's *start* - wherever the park actually was (M18).
    Read here instead, at each run's entry.

    A run is consecutive route points inside one park polygon, so a loop through a park
    twice is two runs. A park the route only passes - the parks layer is asked with a
    500 m corridor - gets a zero-length run at the nearest route point, because its gate
    is still on the runner's way. An invalid geometry is skipped, never fatal.
    """
    import numpy as np
    import shapely

    if not rows or not route.points:
        return {}
    lons = np.array([p.lon for p in route.points], dtype=float)
    lats = np.array([p.lat for p in route.points], dtype=float)
    cum = [p.cum_dist_m for p in route.points]
    found: dict[str, set[tuple[float, float]]] = {}
    rows = [row for row in rows if row.geometry is not None and not row.geometry.is_empty]
    # A tree of the route's points, not every point against every vertex: a river reserve has
    # thousands of both, and a city has a hundred parks.
    tree = shapely.STRtree(shapely.points(lons, lats))

    def spans(some: Any) -> list[list[tuple[float, float]]]:
        which, at = tree.query(some, predicate="contains")
        out: list[list[tuple[float, float]]] = [[] for _ in range(len(some))]
        for i in np.unique(which).tolist():
            out[i] = _runs(np.sort(at[which == i]), cum)
        beside = [i for i, runs in enumerate(out) if not runs]
        if beside:
            asked, near = tree.query_nearest(some[beside])
            for n, i in enumerate(beside):
                nearest = int(near[asked == n].min())
                out[i] = [(cum[nearest], cum[nearest])]
        return out

    # An invalid park polygon places nothing.
    for row, runs in zip(rows, _each(spans, _array([row.geometry for row in rows])), strict=True):
        if runs is not None:
            found.setdefault(row.jurisdiction, set()).update(runs)
    return {jurisdiction: tuple(sorted(runs)) for jurisdiction, runs in found.items()}


def _runs(inside: Any, cum: list[float]) -> list[tuple[float, float]]:
    """Stretches of consecutive points, as the distances of their first and last."""
    import numpy as np

    each = np.split(inside, np.flatnonzero(np.diff(inside) != 1) + 1)
    return [(cum[int(run[0])], cum[int(run[-1])]) for run in each if len(run)]


def _merged(existing: Jurisdiction | None, park: Jurisdiction) -> Jurisdiction:
    """Two park rows under one id, as one jurisdiction that sits in both of their states.

    One record per id is right - `padus:NPS` is one agency however many units a route
    passes - but the record used to keep only the *first* row's `within`. A route through
    a Missouri and a Kansas NPS unit then carried `padus:NPS` inside Missouri alone, and
    Kansas's feed was never asked about the Kansas one. One manager can be spelled in two
    ways that make one id (`Massport`, `MASSPORT`), and the label a sheet prints must not
    change with the order rows arrive in.
    """
    if existing is None:
        return park
    within = tuple(dict.fromkeys((*existing.within, *park.within)))
    return existing.model_copy(
        update={"within": within, "name": max(existing.name, park.name)},
    )


@dataclass(frozen=True)
class JurisdictionScan:
    """Who owns the ground under a route, and which sources could say.

    `boundaries_checked` false is not "the route crossed no jurisdictions" - it is "nobody
    could be asked", and the two have to reach the plan sheet as different sentences.
    """

    jurisdictions: list[Jurisdiction] = field(default_factory=list)
    boundaries_checked: bool = False
    parks_checked: bool = False
    reasons: list[str] = field(default_factory=list)
    #: Park polygons met but not attributable to any agency - PAD-US rows whose `Mang_Name`
    #: is one of the "unknown" codes, or a fixture frozen before the column existed. Counted
    #: rather than dropped, because "no managed land here" and "managed land whose manager
    #: this data cannot name" are different sentences and only the first is an all-clear.
    unattributed_parks: int = 0
    #: Park agencies whose state could not be resolved, so their id claims national scope.
    #: `padus:CITY` matches a city-parks adapter in any of the fifty states, so this is a
    #: correctness hazard the moment such an adapter exists - reported, never inferred.
    unqualified_agencies: list[str] = field(default_factory=list)
    #: Where each park agency's ground lies along the route, by id - `park_spans`. Kept
    #: beside the records because one `padus:NPS` record stands for every NPS unit crossed.
    spans: dict[str, tuple[tuple[float, float], ...]] = field(default_factory=dict)

    @property
    def answered(self) -> bool:
        return self.boundaries_checked or self.parks_checked

    def of_level(self, level: str) -> list[Jurisdiction]:
        return [j for j in self.jurisdictions if j.level == level]


#: The last line scanned, per layer store - so per plan. Closures, trail status and access
#: hours each ask about the line being scored, and the answer is a pure function of it.
_SCANNED: WeakKeyDictionary[Any, tuple[Corridor, JurisdictionScan]] = WeakKeyDictionary()


def route_jurisdictions(route: Route, ctx: ScorerContext) -> JurisdictionScan:
    """The store-backed wrapper. Never raises; a missing layer is a reason."""
    from longrun.core.geo.segments import corridor

    box = corridor(route, buffer_m=PARK_BUFFER_M)
    held = _SCANNED.get(ctx.layers)
    if held is None or held[0] != box:
        held = (box, _scan(route, box, ctx))
        _SCANNED[ctx.layers] = held
    return held[1]


def _scan(route: Route, box: Corridor, ctx: ScorerContext) -> JurisdictionScan:
    boundaries = None
    parks = None
    reasons: list[str] = []

    try:
        boundaries = ctx.layers.lines_crossing(route, "boundaries")
    except Exception as exc:  # noqa: BLE001 - an absent layer is an answer, not a failure
        reasons.append(f"no boundaries layer: {_describe(exc)}")

    try:
        parks = ctx.layers.polygons_intersecting(box, "parks")
    except Exception as exc:  # noqa: BLE001
        reasons.append(f"no parks layer: {_describe(exc)}")

    found, park_rows = _from_frames(boundaries, parks)
    # A park agency that could not be tied to a state is reportable, not silent. Its id
    # claims national scope, so an adapter registered for one state's city parks would
    # match it - the coverage manifest has to say which agencies are in that state.
    unqualified = sorted(
        {
            j.agency or j.id
            for j in found
            if j.source == "padus" and not j.within and not is_federal(j.agency, j.agency_type)
        }
    )
    met = parks_met(route, park_rows)
    named = [
        j.model_copy(update={"parks": met[j.id].entered, "beside": met[j.id].beside})
        if j.id in met
        else j
        for j in found
    ]
    return JurisdictionScan(
        jurisdictions=sorted(named, key=lambda j: _asked_first(j, met)),
        boundaries_checked=boundaries is not None,
        parks_checked=parks is not None,
        reasons=reasons,
        unattributed_parks=len(parks) - len(park_rows) if parks is not None else 0,
        unqualified_agencies=unqualified,
        spans=park_spans(route, park_rows),
    )


def _asked_first(j: Jurisdiction, met: Mapping[str, ParksMet]) -> tuple[int, bool, float]:
    """Census boundaries as they were, then whoever manages a park the line enters.

    A plan asks about so many places and no more, and searches the web for one. The park the run
    ends in is first, the others in the order the line enters them, and whose parks it only
    passes come last. By the parks entered and not by all of a manager's ground: the last of
    that can be a park past the finish, and it put another city's before the one the run ends in.
    """
    if j.source != "padus":
        return (0, False, 0.0)
    return (1, not j.parks, met[j.id].first_m if j.id in met else math.inf)


#: The kinds a scorer asks at plan time. `speed_survey` is not one: it is merged into the
#: road data at region build (M18), so a plan never fetches it and a cassette never needs it.
SCORED_KINDS: tuple[FeatureKind, ...] = (
    "closures",
    "trail_status",
    "access_hours",
    "park_facility",
)


def jurisdictions_for(kind: FeatureKind, scan: JurisdictionScan) -> list[Jurisdiction]:
    """Which of a route's jurisdictions a kind is asked about - decided once, here (M17).

    Closures are published by DOTs and cities, which register against census boundaries,
    and by park agencies too, so every jurisdiction is asked. Trail status and access hours
    are properties of managed land, so only park agencies are. Speed surveys are municipal
    and state road data, and a city's list of its own fountains is the city's, so for both only
    census boundaries. The scorers, the region build and
    `freeze-cassette` all ask through this, so a cassette records exactly the questions a
    plan will put.
    """
    if kind in ("trail_status", "access_hours"):
        return [j for j in scan.jurisdictions if j.source == "padus"]
    if kind in ("speed_survey", "park_facility"):
        return [j for j in scan.jurisdictions if j.source == "tiger"]
    return list(scan.jurisdictions)


#: What marks that sentence. The agencies in it are each asked about by name as well, so a list
#: of places nobody answered for has them already.
UNQUALIFIED = "could not be tied to a state"


def unqualified_reason(scan: JurisdictionScan) -> str | None:
    """The sentence a plan owes when a park agency could not be tied to a state.

    Written once here rather than three times in the scorers, because all three read the
    same jurisdiction set and the claim is about the set, not about closures or trails.
    """
    if not scan.unqualified_agencies:
        return None
    codes = scan.unqualified_agencies
    shown = ", ".join(codes[:4]) + ("..." if len(codes) > 4 else "")
    return (
        f"{len(codes)} park agency code{'' if len(codes) == 1 else 's'} {UNQUALIFIED} "
        f"({shown}); a non-federal PAD-US code without one names every such manager "
        f"in the country, so no adapter may be matched to it"
    )


def _describe(exc: Exception) -> str:
    """A failure, named without leaking a path.

    `LayerNotFound` interpolates an absolute path, and a coverage reason carrying a Windows
    drive letter fails on CI - M2 shipped that bug into a golden expectation once already.
    """
    from longrun.core.data.file_store import LayerNotFound

    if isinstance(exc, LayerNotFound):
        return "not in this fixture"
    return type(exc).__name__


__all__ = [
    "LEVELS",
    "PARK_BUFFER_M",
    "UNNAMED_PARK",
    "UNQUALIFIED",
    "JurisdictionScan",
    "ParkRow",
    "from_padus_row",
    "from_tiger_row",
    "jurisdictions_from_frames",
    "park_spans",
    "parks_met",
    "unqualified_reason",
    "route_jurisdictions",
]
