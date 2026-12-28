"""Park gates and dawn-to-dusk limits, tested at arrival (scope 7.6, 7.10).

The only one of M4's three scorers whose whole subject is *time*. A park gate is not a
property of the ground; it is a property of the ground at 05:40 on a Tuesday, and a scorer
that tested the route's date rather than each segment's ETA would report a locked gate for a
runner who arrives two hours after it opens.

**Soft, at severity 0.9, and a locked gate really is disqualifying** - which looks like a
contradiction and is the most considered decision in
[ADR 0013](../../../../docs/decisions/0013-closures-may-hard-fail.md). An arbitration tier is
not a severity ranking; it is a claim of *incommensurability*, and `Tier.SAFETY` means no
amount of everything below can buy it back. A gate is bought back by starting twenty minutes
later. Scope 6.4 already files *"earliest start (e.g. gate opens)"* as a **request
constraint**, and 8.1 step 7 is where the clock solves it: `start_time_optimizer` asks this
scorer at every start of its sweep, and `core/plan/start_time.py` takes one that finds the gate
open before a cooler or a lighter one (ADR 0152). The flag says when the gate opens.

The start shift in the route's summary is not what that is done by. It is counted from one start
and is the longest of the waits, so it says nothing of a gate that shuts meanwhile.

It deliberately does **not** write that shift into `PlanRequest.time_constraints`. Check 9
tests the constraints the *user* stated, and a scorer that added its own would make check 9
start failing on a requirement nobody asked for.

## How a gate's rules are read (M18, ADR 0052)

A gate record carries its rule in `hours` - OSM `opening_hours` on the local clock, read by
`_hours` - and its `start`/`end` say when that *rule* holds: a season, or one dated
exception. A gate's rules are judged together: of those holding at the arrival, a dated
one beats a standing one, and then any rule that opens the gate opens it. No rule holding
is `gate_hours_unknown`, not closed. A rule for a whole park, with no geometry, is read
where the route enters that agency's ground (`JurisdictionScan.spans`), not at 0 m.

## Gates that keep hours on the map (ADR 0150)

A gate node can carry `opening_hours` itself. One the line is run through is asked whether it is
open at the arrival, by the same parser, and hours nobody could read are said to be unread. The
clock solves it as it does a park's gate, so the flag is the same kind. A line with none has no
row, as one with no tidal ground has none.

## The other half: tide conflicts (ADR 0042)

Scope 7.6 signs this tool *"park gate and dawn-to-dusk violations at ETA; **tide conflicts
for beach segments**"*, and the second clause is a different question wearing the same name.

**None of the paragraph above transfers, and the tier is decided separately.** A gate is
bought back by starting twenty minutes later; the tide is not bought back by starting at
all. On an out-and-back the same stretch is crossed twice, separated by however long the
run takes, and a semidiurnal tide is ~12 h 25 min periodic — so for a route whose two
crossings straddle high water there is **no start time** that clears both, and
the sweep of start times, which asks about the tide too, cannot make a second low water. The
failure mode differs too: you turn round at a locked gate, and a causeway that floods behind you
cuts off the way back. That is what `Tier.SAFETY` claims — incommensurability, not magnitude —
so a conflict on ground a mapper tagged `tidal=yes` is **soft at SAFETY**, the first flag in
this codebase that is one without the other. A beach is an inference rather than a statement and
stays at COMFORT. ADR 0042 is the argument in full; ADR 0013's rule that a scorer emits HARD flags
only where §7.9 gives it a check is why neither is hard.

**The ground is asked as well as the way (ADR 0156).** Beaches by the sea and tidal flats are a
layer of areas, and what counts is where the line is inside one, matched to a way or not. With
none loaded that is said, and only of a line that comes down to the height of the sea.

**The feature seam does not fit and is not used.** `_place` drops anything past
`GATE_REACH_M = 200 m`, which is right for a gate and meaningless for a tide station tens
of kilometres away. Nor is a station a *feature*: it governs a **stretch** of ground, not a
point beside the route. So the tide path reads the `ways` and `tidal_areas` layers directly through
`_coastal.coastal_stretches`, places its flag with `segment_at` on the segment the stretch
begins at — one flag per stretch, following `surface_profile`'s rule that a 2 km run must
not outweigh a worse 300 m one just by covering more segments — and lets
`tides.STATION_REACH_M` decide, with its own number and its own reason, whether any gauge
governs the stretch at all.

**A route with no tidal stretch reports nothing, and that is deliberate.** No flag, no
measurement key, no coverage row. "No key" and "zero" read differently — `expectation.py`
already says so for waypoints — so `tidal_stretches` is absent on an inland route and
present as `2` with `tide_conflicts: 0` on a coastal one that was checked and found benign.
That is the difference between *not asked*, *asked and unanswerable* (a `checked=False`
`noaa_coops` row) and *measured as none*.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta
from functools import partial
from typing import TYPE_CHECKING, Any

from longrun.core.data.file_store import LayerNotFound
from longrun.core.data.jurisdictions import (
    JurisdictionScan,
    jurisdictions_for,
    route_jurisdictions,
    unqualified_reason,
)
from longrun.core.data.tides import HIGH_WATER_WINDOW_MIN, station_tides
from longrun.core.geo.segments import corridor
from longrun.core.geo.solar import utc_offset_for
from longrun.core.geo.unmoved import shared, without
from longrun.core.models.context import once_a_pass
from longrun.core.models.coverage import CoverageEntry
from longrun.core.models.geometry import LatLon
from longrun.core.models.measurement import Flag, FlagKind, ScorerResult, SegmentMeasurement, Tier
from longrun.core.models.waypoint import PlanWaypoint
from longrun.core.pacing.model import eta_at_distance
from longrun.core.scorers._coastal import (
    CoastalKind,
    CoastalStretch,
    coastal_stretches,
    is_built_over,
    is_carried_over,
)
from longrun.core.scorers._common import (
    ROUTE_SUMMARY_ID,
    WAY_ID_COLUMN,
    WAYS_LAYER,
    RouteFrame,
    route_frame,
    segment_at,
    segment_tags,
    vertices,
    way_tags_in_corridor,
)
from longrun.core.scorers._gates import gates_on_line
from longrun.core.scorers._hours import is_open, last_open, next_open, sun_at
from longrun.core.scorers.base import record_coverage
from longrun.core.scorers.crossings import NODES_LAYER

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Callable, Iterable, Sequence

    from longrun.core.data.features import RouteFeatures
    from longrun.core.data.tides import StationTides, TideExtreme
    from longrun.core.geo.unmoved import Span
    from longrun.core.models.context import ScorerContext
    from longrun.core.models.features import Feature, FeatureKind
    from longrun.core.models.geometry import Route, Segment
    from longrun.core.scorers._hours import SunOn

name: FeatureKind = "access_hours"

#: How far off the route a gate still governs. A gate is a point on a way; the way is what
#: matters, and 200 m is generous enough to catch one placed at a car park entrance.
GATE_REACH_M = 200.0

#: Severity for arriving at a closed gate. High enough to top the comfort tier and always
#: survive into `residual_flags`, which is what makes it visible without making it a reroute
#: demand - see the module docstring.
CLOSED_SEVERITY = 0.9

#: Severity when a gate exists and the arrival time cannot be established. Lower, because
#: the claim is weaker: a gate whose hours nobody could check is a thing to know about.
UNKNOWN_TIME_SEVERITY = 0.3

#: Severity for arriving on tidal ground inside the high-water window. Above
#: `CLOSED_SEVERITY` because a shut gate is a detour and a flooded causeway is not, and
#: scaled by the stretch's evidence - `TIDAL_CONFIDENCE` 0.9 or `BEACH_CONFIDENCE` 0.5 -
#: exactly as ADR 0013 has adapter confidence scale a soft closure.
TIDE_CONFLICT_SEVERITY = 0.95

#: Severity when the ground is tidal and the tide could not be established. Low, because the
#: claim is only that nobody checked; the *coverage* entry is what carries that fact, and a
#: flag this size exists so the stretch is visible in `residual_flags` rather than to argue.
TIDE_UNKNOWN_SEVERITY = 0.35

#: Arbitration tier per class of coastal evidence (ADR 0042). `tidal=yes` is a categorical
#: statement that the water covers the way, and nothing below SAFETY buys that back. A beach
#: is a statement about the ground with the water inferred, so it sits where the gate does.
TIDE_TIER: dict[str, Tier] = {"tidal": Tier.SAFETY, "flat": Tier.SAFETY, "beach": Tier.COMFORT}

#: How near high water is near, for each. Of a tidal flat it is until half tide, a quarter of the
#: way round from one high water to the next: what is left bare at low water and covered at high is
#: under water for about half of the time, and not for the three hours a causeway is (ADR 0156).
TIDE_WINDOW_MIN: dict[str, float] = {
    "tidal": HIGH_WATER_WINDOW_MIN,
    "flat": 2 * HIGH_WATER_WINDOW_MIN,
    "beach": HIGH_WATER_WINDOW_MIN,
}

#: How near the middle of its way a brought line is on it. A watch is about 5 m out each way, and
#: three times that is nearly all of its error: with 10 m, half of the lines recorded on a levee
#: 3 m from the mud were in the mud somewhere. One matched to a road from further off than this,
#: and inside a beach, is on the sand beside the road.
ON_THE_WAY_M = 15.0

#: The layer of beaches by the sea and tidal flats (ADR 0156).
TIDAL_LAYER = "tidal_areas"

#: A line that comes no lower than this is on no beach and no flat of the sea, whether or not
#: anybody loaded them. High water is under 4 m on the scale terrain is measured on everywhere in
#: the US but Alaska, and a beach goes some way up from it.
NEAR_THE_SEA_M = 10.0


def shift_to_open(
    rules: Sequence[Feature], arrival: datetime, sun: SunOn | None = None
) -> float | None:
    """Minutes a start would have to move for this gate to be open on arrival.

    `arrival` is naive **local**: a gate's rule is a rule on the local clock (ADR 0046 §5),
    and so is the opening this finds. Only an opening later the *same day* counts - a gate
    that shut at 22:00 is not bought back by starting nine hours later, it is bought back
    by starting earlier, and the long way round would be the wrong direction. `None` when no
    rule opens it again today.
    """
    midnight = datetime.combine(arrival.date() + timedelta(days=1), time())
    opens = [
        next_open(rule.hours, arrival, sun, horizon=midnight - arrival)
        for rule in rules
        if rule.hours
    ]
    first = min((at for at in opens if at is not None), default=None)
    if first is None or first <= arrival or first.date() != arrival.date():
        return None  # open already, or not again until tomorrow
    return round((first - arrival).total_seconds() / 60.0, 1)


#: From when to when something is shut, on the clock of the place. `None` is not known, or over a
#: day off.
Shut = tuple[datetime | None, datetime | None]


def _shut_from_to(
    hours: Iterable[str | None],
    arrival: datetime,
    sun: SunOn | None,
    opened: Callable[[datetime], bool | None],
) -> Shut:
    """When a gate that is shut at `arrival` shut, and when it opens.

    `opened` is asked of each moment some rule names: a rule for summer opens nothing in May, and
    a notice of one day's closure shuts what the standing hours open.
    """
    specs = [spec for spec in hours if spec]
    shut = [at for spec in specs if (at := last_open(spec, arrival, sun)) is not None]
    opens = [at for spec in specs if (at := next_open(spec, arrival, sun)) is not None]
    return (
        max((at for at in shut if opened(at - timedelta(seconds=1)) is True), default=None),
        min((at for at in opens if opened(at) is True), default=None),
    )


def _shut_said(arrival: datetime, opens: datetime | None) -> str:
    """That it is shut, and from when it is not."""
    said = f"shut when you get there, at {arrival:%H:%M}"
    if opens is None:
        return f"{said}, and not open again within a day by its hours"
    days = (opens.date() - arrival.date()).days
    return f"{said}; it opens at {opens:%H:%M}{' the next day' if days else ''}"


def access_hours(
    route: Route,
    segments: list[Segment],
    ctx: ScorerContext,
    etas: list[datetime] | None = None,
) -> ScorerResult:
    """Gate violations and tide conflicts at each segment's ETA (scope 7.6).

    Two independent questions sharing one tool because scope 7.6 signs it that way. They
    are asked in that order and neither gates the other: a route may cross tidal ground
    with no park on it, and a park with no coast, and the plan sheet has to be able to
    report either alone. The gate half runs first so that its coverage entries keep the
    positions seven golden routes already pin.
    """
    result = ScorerResult(name=name)
    counts: dict[str, dict[str, int]] = {}

    agencies, shift = _gates(route, segments, ctx, etas, result, counts)
    mapped = _mapped_gates(route, segments, ctx, etas, result, counts)
    shift = max((each for each in (shift, mapped) if each is not None), default=None)
    tide = _tides(route, segments, ctx, etas, result, counts)

    return _summarise(result, segments, counts, agencies=agencies, shift=shift, tide=tide)


def _gates(
    route: Route,
    segments: list[Segment],
    ctx: ScorerContext,
    etas: list[datetime] | None,
    result: ScorerResult,
    counts: dict[str, dict[str, int]],
) -> tuple[int, float | None]:
    """Park gates at arrival: the M4 scorer, moved out whole.

    Returns the agency count and the proposed start shift, which is everything
    `_summarise` needs from it. Extracted when the tide half arrived, because its four
    early returns each used to call `_summarise` — so a second question could not be asked
    after any of them without being skipped on exactly the routes that took them.
    """
    from longrun.core.data.features import route_features

    scan = route_jurisdictions(route, ctx)

    # A park agency with no resolvable state is a jurisdiction this plan cannot safely match
    # an adapter to. Reported on every run rather than only when nothing resolved: the route
    # around it is fully covered, which is exactly what would make the gap invisible.
    unqualified = unqualified_reason(scan)
    if unqualified:
        result.coverage.append(
            CoverageEntry(source=name, kind=name, checked=False, reason=unqualified)
        )
    agencies = jurisdictions_for(name, scan)

    if not scan.parks_checked:
        result.coverage.append(
            CoverageEntry(
                source=name,
                kind=name,
                checked=False,
                reason=next(
                    (r for r in scan.reasons if "parks" in r),
                    "no parks layer: gated land not established",
                ),
            )
        )
        return 0, None

    if not agencies:
        result.coverage.append(
            CoverageEntry(source=name, kind=name, checked=True, reason=_no_agency_reason(scan))
        )
        return 0, None

    if ctx.features is None:
        for agency in agencies:
            result.coverage.append(
                CoverageEntry(
                    source=name,
                    kind=name,
                    checked=False,
                    jurisdiction=f"{agency.name} ({agency.id})",
                    parks=agency.parks,
                    beside=agency.beside,
                    reason="no adapter registry configured for this plan",
                )
            )
        return len(agencies), None

    clock = route_features(name, agencies, route, ctx)
    found = clock.found
    result.coverage += found.coverage(name)

    frame = route_frame(route, ctx)
    shifts: list[float] = []

    for rules in _by_gate(found.features):
        first = rules[0]
        label = str(first.name or first.detail or first.category or "gate")
        for cum_m, offset_m, at, ground in _places(first, frame, route, scan):
            segment = segment_at(segments, cum_m)
            segment_id = segment.id if segment is not None else ROUTE_SUMMARY_ID
            arrival = _eta_for(route, etas, cum_m)
            offset = clock.utc_offset_hours
            sun = sun_at(at.lat, at.lon, offset) if offset is not None else None
            state, applicable = (
                _gate_state(rules, arrival, clock, sun) if arrival is not None else (None, [])
            )

            if state is True:
                continue  # open when the runner gets there, which is the ordinary case
            if state is None:
                code, severity = "gate_hours_unknown", UNKNOWN_TIME_SEVERITY
            else:
                code, severity = "gate_closed_at_eta", CLOSED_SEVERITY
                shift = shift_to_open(applicable, arrival, sun) if arrival is not None else None
                if shift is not None:
                    shifts.append(shift)

            holds: Shut | None = None
            told = ""
            if state is False and arrival is not None:
                holds = _shut_from_to(
                    (rule.hours for rule in rules),
                    arrival,
                    sun,
                    partial(_is_open_at, rules, clock, sun),
                )
                told = f": {_shut_said(arrival, holds[1])}"

            confidence = max(rule.confidence for rule in (applicable or rules))
            where = (
                f"{offset_m:.0f} m from the route"
                if first.geometry
                else f"park-wide, entered at {cum_m / 1000:.1f} km"
            )
            counts.setdefault(segment_id, {})
            counts[segment_id][code] = counts[segment_id].get(code, 0) + 1
            result.flags.append(
                Flag(
                    scorer=name,
                    segment_id=segment_id,
                    kind=FlagKind.SOFT,
                    tier=Tier.COMFORT,
                    severity=round(severity * confidence, 3),
                    reason_code=code,
                    detail=f"{label} ({where}, tier {first.tier}){told}",
                    ground_m=ground,
                    holds=holds,
                    sources=tuple(dict.fromkeys(s for rule in rules for s in rule.sources)),
                    about=_gate(first),
                )
            )
            # Only where it flagged. A gate that is open when the runner reaches it is not
            # a waypoint - it is the ordinary case, and a marker on every open park gate
            # would bury the one that is shut.
            result.waypoints.append(
                PlanWaypoint(
                    position=at,
                    kind="gate",
                    label=label,
                    cum_dist_m=cum_m,
                    scorer=name,
                    offset_m=round(offset_m, 1),
                    eta=arrival,
                    detail=code,
                )
            )

    return len(agencies), (max(shifts) if shifts else None)


def _mapped_gates(
    route: Route,
    segments: list[Segment],
    ctx: ScorerContext,
    etas: list[datetime] | None,
    result: ScorerResult,
    counts: dict[str, dict[str, int]],
) -> float | None:
    """Gates on the line with `opening_hours` of their own, at arrival, and the start shift that
    would have the last of them open. One that is shut to the runner at any hour is `legality`'s."""
    try:
        found = gates_on_line(route, segments, ctx)
    except (LayerNotFound, FileNotFoundError):
        return None  # `legality` says that nobody read the gates
    gates = [gate for gate in found if gate.hours is not None and gate.verdict != "shut"]
    if not gates:
        return None
    record_coverage(
        result, source=NODES_LAYER, kind="gate_hours", vintage=ctx.layers.vintage(NODES_LAYER)
    )
    shifts: list[float] = []
    for gate in gates:
        arrival = _eta_for(route, etas, gate.at_m)
        sun, state = None, None
        if arrival is not None:
            offset, _ = utc_offset_for(
                gate.place.lat, gate.place.lon, arrival, ctx.utc_offset_hours
            )
            sun = sun_at(gate.place.lat, gate.place.lon, offset)
            state = is_open(gate.hours, arrival, sun)
        if state is True:
            continue
        code, severity = "gate_hours_unread", UNKNOWN_TIME_SEVERITY
        why = "nobody could tell from that whether it is open when you get there"
        holds: Shut | None = None
        if state is False and arrival is not None:
            code, severity = "gate_shut_at_eta", CLOSED_SEVERITY
            holds = _shut_from_to(
                [gate.hours],
                arrival,
                sun,
                partial(is_open, gate.hours, sun=sun),
            )
            opens = holds[1]
            why = _shut_said(arrival, opens)
            if opens is not None and opens.date() == arrival.date():
                shifts.append(round((opens - arrival).total_seconds() / 60.0, 1))
        segment = segment_at(segments, gate.at_m)
        segment_id = segment.id if segment is not None else ROUTE_SUMMARY_ID
        counts.setdefault(segment_id, {})
        counts[segment_id][code] = counts[segment_id].get(code, 0) + 1
        called = f"{gate.name}, " if gate.name else ""
        result.flags.append(
            Flag(
                scorer=name,
                segment_id=segment_id,
                kind=FlagKind.SOFT,
                tier=Tier.COMFORT,
                severity=severity,
                reason_code=code,
                detail=f"{called}{gate.said} on the map: {why}",
                ground_m=((gate.at_m, gate.at_m),),
                holds=holds,
            )
        )
        result.waypoints.append(
            PlanWaypoint(
                position=gate.place,
                kind="gate",
                label=gate.name or "gate with hours",
                cum_dist_m=gate.at_m,
                scorer=name,
                offset_m=0.0,
                eta=arrival,
                detail=code,
            )
        )
    return max(shifts, default=None)


def _by_gate(features: list[Feature]) -> list[list[Feature]]:
    """A gate's rules, together. One gate posts several: `06:00-12:00` and `13:00-22:00`,
    or a standing rule and a dated exception. Read one at a time, the first said "closed"
    at 14:00 of a gate the second had open - so rules are grouped by what they are about,
    the agency, the name and the place, and the gate is judged on all of them (M18)."""
    groups: dict[str, list[Feature]] = {}
    for feature in features:
        groups.setdefault(_gate(feature), []).append(feature)
    return list(groups.values())


def _gate(feature: Feature) -> str:
    """Which gate a rule is about: whose it is, what it is called and where it is."""
    import json
    from hashlib import sha1

    called = feature.name or feature.detail or feature.category or ""
    said = json.dumps([feature.jurisdiction or "", called, feature.geometry], sort_keys=True)
    return sha1(said.encode()).hexdigest()[:16]


def _gate_state(
    rules: list[Feature], arrival: datetime, clock: RouteFeatures, sun: SunOn | None
) -> tuple[bool | None, list[Feature]]:
    """Whether a gate is open at a local arrival, and the rules that decided it.

    A rule's `start`/`end` say *when the rule holds* - a season, a dated exception - and
    are instants read through the route's clock; its `hours` say when the gate is open and
    are read on the local clock (ADR 0046 §5). Of the rules that hold, a dated one beats a
    standing one ("closed 2026-09-15" over "sunrise-sunset"), and then any open rule opens
    the gate - the same three-valued OR `_hours` uses within one string. No rule holding
    is not closed: it is a gate nobody has said anything about for this date.
    """
    holding: list[Feature] = []
    unsure = False
    for rule in rules:
        holds = clock.active_at(rule, arrival)
        if holds is None:
            unsure = True
        elif holds:
            holding.append(rule)
    dated = [rule for rule in holding if rule.start is not None or rule.end is not None]
    applicable = dated or holding
    if not applicable:
        return None, []
    answers = [is_open(rule.hours, arrival, sun) for rule in applicable]
    if True in answers:
        return True, applicable
    if None in answers or unsure:
        return None, applicable
    return False, applicable


def _is_open_at(
    rules: list[Feature], clock: RouteFeatures, sun: SunOn | None, at: datetime
) -> bool | None:
    return _gate_state(rules, at, clock, sun)[0]


@dataclass
class _TideScan:
    """What the tide half found, for `_summarise` to report as route totals.

    A dataclass rather than four loose returns because every field is only meaningful
    beside the others: `conflicts: 0` says nothing until `stretches` says whether anything
    was asked, and `unchecked` is what separates "no conflict" from "nobody could tell".
    """

    stretches: int = 0
    conflicts: int = 0
    unchecked: int = 0
    #: Minutes to the next predicted low water at the worst conflict, or None.
    wait_min: float | None = None


def _tides(
    route: Route,
    segments: list[Segment],
    ctx: ScorerContext,
    etas: list[datetime] | None,
    result: ScorerResult,
    counts: dict[str, dict[str, int]],
) -> _TideScan:
    """Tide conflicts on the stretches of this route the tide governs (scope 7.6).

    **Silent on a route with no tidal stretch**, which is three quarters of why this is
    safe to add: no flag, no measurement key, no coverage row, so no existing plan changes.
    The module docstring argues that "absent" and "zero" are the right pair of answers here.

    The fourth quarter is that a `ways` layer that cannot be read is a *fourth* answer and
    does get a row: on that route nobody established whether the tide matters, and silence
    would be indistinguishable from an inland route.
    """
    try:
        by_way = way_tags_in_corridor(route, ctx)
    except (LayerNotFound, FileNotFoundError) as exc:
        result.coverage.append(
            CoverageEntry(
                source=WAYS_LAYER,
                kind="tidal_ground",
                checked=False,
                reason=f"whether this route crosses tidal ground is not established: {exc}",
            )
        )
        return _TideScan()

    areas = once_a_pass(ctx, route, TIDAL_LAYER, partial(_on_tidal_ground, route, segments, ctx))
    lowest = min((p.ele_m for p in route.points if p.ele_m is not None), default=NEAR_THE_SEA_M)
    if areas is None and lowest < NEAR_THE_SEA_M:
        result.coverage.append(
            CoverageEntry(
                source=TIDAL_LAYER,
                kind="tidal_ground",
                checked=False,
                reason=(
                    "no beaches or tidal flats are loaded here, so nobody asked whether this line "
                    "is on one; only ways that are tagged as tidal or as a beach were looked for"
                ),
            )
        )
    stretches = coastal_stretches(segments, by_way, areas)
    if not stretches:
        return _TideScan()

    by_id = {segment.id: segment for segment in segments}
    scan = _TideScan(stretches=len(stretches))
    day = ctx.clock.now().date()

    for stretch in stretches:
        where = f"{stretch.cum_start_m / 1000:.1f}-{stretch.cum_end_m / 1000:.1f} km"
        anchor = route.points[min(stretch.mid_route_index, len(route.points) - 1)]
        # Once a pass, and for a gauge that did not answer too: the sweep of start times asks this
        # of every start (ADR 0152).
        tides = once_a_pass(
            ctx,
            route,
            ("tides", anchor.lat, anchor.lon, day),
            partial(station_tides, ctx, anchor.lat, anchor.lon, day),
        )
        result.coverage.append(
            tides.coverage("tidal_ground", where=f"{_CALLED[stretch.kind]} {where}")
        )

        first = by_id.get(stretch.segment_ids[0])
        segment_id = first.id if first is not None else ROUTE_SUMMARY_ID
        conflict = _stretch_conflict(stretch, route, etas, tides)
        holds: Shut | None = None

        if not tides.answered:
            scan.unchecked += 1
            code, severity = "tide_unknown", TIDE_UNKNOWN_SEVERITY
            arrival = _eta_for(route, etas, stretch.cum_start_m)
            detail = tides.reason or "no tide prediction"
        elif conflict is None:
            continue  # checked, and the water is not up when the runner is there
        else:
            scan.conflicts += 1
            arrival, extreme = conflict
            code, severity = "tide_conflict_at_eta", TIDE_CONFLICT_SEVERITY
            wait = tides.minutes_to_next_low(arrival)
            if wait is not None and (scan.wait_min is None or wait > scan.wait_min):
                scan.wait_min = wait
            near = timedelta(minutes=TIDE_WINDOW_MIN[stretch.kind])
            holds = (extreme.time - near, extreme.time + near)
            height = "" if extreme.height_m is None else f" at {extreme.height_m:.2f} m MLLW"
            when = "less than half a tide from" if stretch.kind == "flat" else "near"
            detail = (
                f"{when} high water when you get there, at {arrival:%H:%M}: high water "
                f"{extreme.time:%H:%M}{height}"
            )
            if stretch.kind != "beach":
                # Clear from the end of the window on, which is hours before the low.
                detail += f", taken to be clear from {holds[1]:%H:%M}"
            detail += f", {wait:.0f} min to the next low" if wait is not None else ""

        counts.setdefault(segment_id, {})
        counts[segment_id][code] = counts[segment_id].get(code, 0) + 1
        result.flags.append(
            Flag(
                scorer=name,
                segment_id=segment_id,
                kind=FlagKind.SOFT,
                tier=TIDE_TIER[stretch.kind],
                severity=round(severity * stretch.confidence, 3),
                reason_code=code,
                # One flag per stretch, on the segment it begins at. `surface_profile`'s
                # rule and its reason: a flag per segment would let a 2 km beach outweigh a
                # worse 300 m causeway purely by covering more of them.
                detail=_ground_said(stretch, detail),
                ground_m=stretch.spans,
                holds=holds,
                sources=(tides.gauge,) if tides.answered and tides.gauge else (),
            )
        )
        if first is not None:
            point = route.points[min(first.start_idx, len(route.points) - 1)]
            result.waypoints.append(
                PlanWaypoint(
                    position=LatLon(lat=point.lat, lon=point.lon),
                    # `hazard`, not a ninth `WaypointKind`. Scope 9's own list names
                    # hazards, a stretch under water is one, and widening a closed Literal
                    # would reach both course writers for a symbol they already have.
                    kind="hazard",
                    label=f"{_CALLED[stretch.kind]}, {where}",
                    cum_dist_m=stretch.cum_start_m,
                    scorer=name,
                    offset_m=0.0,
                    eta=arrival,
                    detail=code,
                )
            )

    return scan


#: What each is called.
_CALLED: dict[str, str] = {"tidal": "tidal ground", "flat": "tidal flat", "beach": "beach"}


def _on_tidal_ground(
    route: Route, segments: list[Segment], ctx: ScorerContext
) -> dict[CoastalKind, list[Span]] | None:
    """Where the line is on a beach by the sea or a tidal flat, or None with none loaded.

    Inside one, and not near it: a promenade is a few metres from the sand. What crosses one on a
    bridge or on something built is not on it.
    """
    import shapely

    try:
        found = ctx.layers.lines_crossing(route, TIDAL_LAYER)
    except (LayerNotFound, FileNotFoundError):
        return None
    if not len(found):
        return {}
    frame = route_frame(route, ctx)
    out: dict[CoastalKind, list[Span]] = {}
    kinds: tuple[tuple[str, CoastalKind], ...] = (("tidal", "flat"), ("beach", "beach"))
    for loaded_as, kind in kinds:
        shapes = found.geometry[(found["kind"] == loaded_as).to_numpy()]
        if len(shapes):
            # One ground: two outlines that meet are not an edge between them.
            whole = shapely.union_all([shapely.make_valid(frame.local(each)) for each in shapes])
            if inside := frame.inside(whole):
                out[kind] = without(inside, _on_its_way(route, segments, ctx, kind, whole))
    return out


def _on_its_way(
    route: Route, segments: list[Segment], ctx: ScorerContext, kind: CoastalKind, ground: Any
) -> list[Span]:
    """Where the line is on a way that is not the ground, whatever side of the edge it is drawn.

    A way over it on something built is not it. Nor is a way beside it, of any surface: a levee's
    gravel path is 3 m from the mud, and a watch is out by more than that.
    """
    ways = ctx.layers.ways_in_corridor(corridor(route))
    ids = [] if ways.empty else ways[WAY_ID_COLUMN].astype(int)
    drawn = dict(zip(ids, ways.geometry, strict=True))
    by_way = way_tags_in_corridor(route, ctx)
    frame = route_frame(route, ctx)
    beside: dict[int, list[Span]] = {}
    out: list[Span] = []
    for segment in segments:
        tags = segment_tags(segment, by_way)
        if not tags:
            continue
        span = (segment.cum_start_m, segment.cum_end_m)
        way_id = segment.way_id or 0
        if is_carried_over(tags) or (is_built_over(tags, kind) and way_id not in drawn):
            out.append(span)
        elif way_id in drawn:
            if way_id not in beside:
                way = frame.local(drawn[way_id])
                beside[way_id] = (
                    list(frame.beside_local(way, ON_THE_WAY_M))
                    if is_built_over(tags, kind)
                    else _beside_the_dry(way, ground, frame)
                )
            out += shared([span], beside[way_id])
    return out


def _beside_the_dry(way: Any, ground: Any, frame: RouteFrame) -> list[Span]:
    """Where the line is on the part of a way that is off the ground, and not on the part over it.

    A way drawn along the edge is off it, as a line is (`RouteFrame.inside`).
    """
    over = way.intersection(ground).difference(ground.boundary)
    dry = frame.beside_local(way.difference(over), ON_THE_WAY_M)
    return without(dry, frame.beside_local(over, ON_THE_WAY_M))


def _ground_said(stretch: CoastalStretch, tide: str) -> str:
    """How much of what is run, and what the tide does then. A beach is not said to be under water:
    the map draws all of it, and does not say which part a tide takes."""
    km = f"{stretch.length_m / 1000:.2f} km"
    if stretch.kind == "beach":
        return f"{km} on a beach, {tide}. The map does not say how far up the beach the tide comes"
    return f"{km} of {_CALLED[stretch.kind]}, {tide}"


def _stretch_conflict(
    stretch: CoastalStretch,
    route: Route,
    etas: list[datetime] | None,
    tides: StationTides,
) -> tuple[datetime, TideExtreme] | None:
    """The first arrival on this stretch that falls inside a high-water window.

    **Both ends are tested, not just the entry.** A 3 km beach takes twenty minutes and the
    water rises while the runner is on it, so entering at the edge of the window and leaving
    inside it is a conflict that testing the entry alone would miss. The *other* direction
    of an out-and-back needs no special handling: it is a second, non-contiguous run of
    segments, so `coastal_stretches` already returns it as its own stretch with its own ETA.

    The ends are the stretch's own distances. They were the arrival at its first and last
    *segment*, read by segment number from a per-point list - early, and for the exit
    early by the whole last segment (M18).
    """
    for cum_m in dict.fromkeys(at for span in stretch.spans for at in span):
        arrival = _eta_for(route, etas, cum_m)
        if arrival is None:
            continue
        extreme = tides.high_water_conflict(arrival, TIDE_WINDOW_MIN[stretch.kind])
        if extreme is not None:
            return arrival, extreme
    return None


def _places(
    feature: Feature, frame: RouteFrame, route: Route, scan: JurisdictionScan
) -> list[tuple[float, float, LatLon, tuple[Span, ...]]]:
    """Where a gate's rules are tested: along the route, how far off, where on a map, and all
    of the route the gate is for.

    A gate with a geometry is one place, or none past `GATE_REACH_M`. A rule for a whole
    park (`{}` geometry) is tested where the route **enters** each of that agency's parks
    (`JurisdictionScan.spans`, M18) - it used to be tested at 0 m, the route's start,
    wherever the park was. With no span on record it falls back to 0 m, which is what it
    always did.
    """
    coords = vertices(feature.geometry)
    if coords:
        cum_m, offset_m = frame.locate_geometry(feature.geometry)
        if offset_m > GATE_REACH_M:
            return []
        lon, lat = coords[0]
        ground = frame.ground(feature.geometry, GATE_REACH_M, cum_m)
        return [(cum_m, offset_m, LatLon(lat=lat, lon=lon), ground)]
    # The longest run from each entry: two units of one agency can begin at one place.
    # With no run on record the park could be under any of the route.
    runs = dict(sorted(scan.spans.get(feature.jurisdiction or "", ()))) or {0.0: route.length_m}
    return [(start, 0.0, _point_at(route, start), ((start, end),)) for start, end in runs.items()]


def _point_at(route: Route, cum_m: float) -> LatLon:
    """The first route point at or past a distance - where a park-wide rule is placed."""
    point = next((p for p in route.points if p.cum_dist_m >= cum_m), route.points[-1])
    return LatLon(lat=point.lat, lon=point.lon)


def _eta_for(route: Route, etas: list[datetime] | None, cum_m: float) -> datetime | None:
    """The arrival at a distance along the route. It indexed the per-point ETAs by segment
    number, which reads every segment early (M18)."""
    return eta_at_distance(route, etas, cum_m) if etas else None


def _summarise(
    result: ScorerResult,
    segments: list[Segment],
    counts: dict[str, dict[str, int]],
    agencies: int,
    shift: float | None,
    tide: _TideScan | None = None,
) -> ScorerResult:
    total = 0
    for segment in segments:
        found = counts.get(segment.id, {})
        total += sum(found.values())
        result.measurements.append(
            SegmentMeasurement(
                segment_id=segment.id,
                values={"access_violations": sum(found.values()), **found},
                confidence=1.0,
            )
        )
    values: dict[str, float | int | str | bool | None] = {
        "access_violations": total,
        "agencies_crossed": agencies,
        # Only entries naming an agency count as one answering. The "no managing
        # agency on this route" entry is `checked=True` - the parks layer *was* read -
        # but counting it here produced "1 answered of 0 crossed", which is nonsense a
        # reader would have to decode.
        "agencies_answered": sum(1 for c in result.coverage if c.checked and c.jurisdiction),
    }
    if shift is not None:
        # For whoever reads the numbers. No start is chosen by it: see the module docstring.
        # Never written into the request's time constraints - see the module
        # docstring: check 9 tests what the *user* asked for.
        values["earliest_feasible_start_shift_min"] = shift
    if tide is not None and tide.stretches:
        # Present only on a route that has tidal ground, so an inland plan has no key rather
        # than a zero - the distinction `expectation.py` already draws for waypoint kinds,
        # and the reason adding this half moved no golden. Once a stretch exists all three
        # are written, including the zeroes: `tide_conflicts: 0` beside
        # `tide_stretches_unchecked: 0` is the "measured as none" answer, and it must be
        # tellable from the stretch nobody could check.
        values["tidal_stretches"] = tide.stretches
        values["tide_conflicts"] = tide.conflicts
        values["tide_stretches_unchecked"] = tide.unchecked
        if tide.wait_min is not None:
            # How long to wait at the edge of it, for a runner who is there. Not a shift of the
            # start (ADR 0042): the ground is clear hours before the low.
            values["tide_wait_to_low_water_min"] = tide.wait_min
    result.measurements.append(
        SegmentMeasurement(segment_id=ROUTE_SUMMARY_ID, values=values, confidence=1.0)
    )
    return result


def _no_agency_reason(scan: JurisdictionScan) -> str:
    """Why no agency was asked, distinguishing two different facts.

    A route over no managed land at all is an all-clear. A route over parks whose manager
    this data cannot name is not - it is a gap, and scope 12's "unknown, not absent" applies
    to the owner of a park exactly as it does to a missing OSM tag.
    """
    if scan.unattributed_parks:
        return (
            f"{scan.unattributed_parks} park polygon(s) on this route name no managing "
            f"agency, so there was nobody to ask"
        )
    return "no gated land on this route"


score = access_hours

__all__ = [
    "CLOSED_SEVERITY",
    "GATE_REACH_M",
    "TIDE_CONFLICT_SEVERITY",
    "TIDE_TIER",
    "TIDE_UNKNOWN_SEVERITY",
    "UNKNOWN_TIME_SEVERITY",
    "access_hours",
    "name",
    "score",
    "shift_to_open",
]
