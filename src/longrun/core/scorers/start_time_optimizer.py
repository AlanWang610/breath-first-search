"""What the same route looks like if you leave at a different hour (scope 7.7).

Every other scorer answers "how bad is this route at the time you gave me". This one asks
the question a runner actually asks the night before — *when should I set off* — and it is
the only place in the plan where the answer is a table rather than a number.

Scope §7.7: *"sweep start times across the window; re-run time-dependent scorers; return a
table of heat, sun, daylight, service-hours, and transit outcomes"*. All five are here, with what
is shut or under the tide on arrival, and each is read from the source the scorer that owns it
reads:

| column | from | owned by |
|---|---|---|
| peak WBGT | forecast, and the sun left by the horizons | `heat` |
| sunlit fraction, mean irradiance | the corridor horizons and solar geometry | `sun_exposure` |
| minutes in darkness | solar elevation against civil twilight | `lighting` |
| water, food and toilets not shut | `opening_hours` at the shifted ETA | `resupply_schedule` |
| finish served by transit | what leaves the stops in reach of it then | `transit` |
| gates, parks, tides and closures met | those scorers' own flags | `access_hours`, `closures` |

The last is there only where some start in the table meets one (ADR 0152): each candidate's own
arrivals are put to both scorers, on records already read.

**The sweep is nearly free, and that is a design property rather than luck.** ADR 0003
chose a full horizon *profile* over a single ray partly because the profile is reusable
across start times: the skyline at a point does not change when you leave an hour later,
only the sun's place in it does. So `corridor_horizons` runs **once** and every candidate
start reuses it — which is what makes twelve candidates cost about what one does, and why
risk R5 named this scorer as the one that could have broken the ~3-minute budget.

**The window is the request's when the request gave one, and a fixed span either side
of the requested start when it did not** (M11.6, ADR 0033). A scorer receives
`(route, segments, ctx, etas)` and never the `PlanRequest`, so §6.1's `start_window`
reaches it on `ScorerContext` — the same route `utc_offset_hours` takes, and for the same
reason: it is a fact about the request that one scorer needs, and widening the scorer
contract would hand every one of them the request so that one could read one field.

The two cases are different questions and are kept apart. With no window the sweep asks
*"would earlier be better, and by how much"* around the hour the runner named. With one it
asks *"when, within the hours I can actually leave"*, and the answer must not reach outside
them — a recommendation to start at 05:30 is worth nothing to somebody who said they cannot
leave before seven.

Nothing here flags. The optimizer measures alternatives; `core/plan/start_time.py` chooses
among them when the runner gave a window (ADR 0069), and nobody does when they named an hour.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

import numpy as np

from longrun.core.data.file_store import LayerNotFound
from longrun.core.data.forecast import route_forecast
from longrun.core.data.timetable import HORIZON_MIN
from longrun.core.geo.raycast import is_sunlit
from longrun.core.geo.segments import corridor
from longrun.core.geo.solar import (
    CIVIL_TWILIGHT_DEG,
    HIGH_SUN_DEG,
    ClearSky,
    SolarPosition,
    clear_sky,
    clock_shows,
    solar_positions,
    utc_offset_for,
)
from longrun.core.geo.svf import corridor_horizons
from longrun.core.models.coverage import CoverageEntry
from longrun.core.models.geometry import Route, Segment
from longrun.core.models.measurement import ScorerResult, SegmentMeasurement
from longrun.core.models.request import TimeWindow
from longrun.core.scorers._common import ROUTE_SUMMARY_ID, eta_at
from longrun.core.scorers._hours import sun_at
from longrun.core.scorers._on_arrival import (
    Met,
    clear_starts,
    hard_in,
    just_open,
    on_arrival,
    place_of,
)
from longrun.core.scorers.base import record_coverage, unavailable
from longrun.core.scorers.heat import WEATHER, segment_altitude, segment_means, segment_wbgt
from longrun.core.scorers.resupply_schedule import resupply_schedule
from longrun.core.scorers.services import find_services, open_when
from longrun.core.scorers.sun import irradiance
from longrun.core.scorers.transit import (
    SEARCH_BUFFER_M,
    STOPS_LAYER,
    WALK_REACH_M,
    StopsInReach,
    walk_to,
)

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.context import ScorerContext

name = "start_time_optimizer"

#: How far either side of the requested start to look, and in what steps.
#:
#: Three hours each way at half-hour resolution is thirteen candidates. Wide enough that a
#: summer afternoon start can find a morning one; fine enough that the answer is actionable
#: — "an hour earlier" is advice, "somewhere between dawn and noon" is not.
WINDOW_HOURS = 3.0
STEP_MINUTES = 30.0

#: Prefix for a candidate's measurement id. Not an `s00007`-shaped segment id, and visibly
#: not one: these rows describe the whole route at an hour, not a piece of it at any hour.
CANDIDATE_PREFIX = "start@"

#: And for what the scored start finds shut, with the nearest starts that find it open.
SHUT_PREFIX = "shut@"

#: Seconds of sun below `CIVIL_TWILIGHT_DEG` that count as running in the dark.
DARK_ELEVATION_RAD = np.radians(CIVIL_TWILIGHT_DEG)


def candidate_starts(
    start: datetime,
    window_hours: float = WINDOW_HOURS,
    step_minutes: float = STEP_MINUTES,
    window: TimeWindow | None = None,
) -> list[datetime]:
    """Start times to evaluate: the request's window if it gave one, else a span either side.

    A span nobody asked for is kept on the same calendar day. A window is swept as it was
    given, past midnight when it runs past midnight: every hour asked about has its own day's
    forecast fetched (`route_forecast`'s `also`).

    A supplied window is swept from `earliest` to `latest` inclusive, at the same half-hour
    resolution — the resolution argument is about what makes an answer actionable and does
    not change with the width of the window. `latest` is always a candidate even when it
    does not land on a step, because it is a time the runner named and the sweep would
    otherwise quietly stop short of it.

    The requested start is **not** added to a supplied window. `PlanRequest` refuses a start
    time and a window together, so there is no requested start to add; the anchor the ETAs
    were built from is whatever the caller chose to stand in for one.
    """
    if step_minutes <= 0:
        return [start]
    if window is not None:
        return _across(start, window, step_minutes)
    if window_hours <= 0:
        return [start]
    steps = int(round(window_hours * 60.0 / step_minutes))
    out = []
    for index in range(-steps, steps + 1):
        candidate = start + timedelta(minutes=index * step_minutes)
        if candidate.date() == start.date():
            out.append(candidate)
    return out


def _across(start: datetime, window: TimeWindow, step_minutes: float) -> list[datetime]:
    """Every step from `window.earliest` to `window.latest`, on the day `start` belongs to.

    That is the day before for a start after midnight in a window that opens in the evening:
    once the planner has settled on 00:30, the next sweep must be of the same night.
    """
    first, last = window.on(window.day_of(start))
    out: list[datetime] = []
    candidate = first
    while candidate < last:
        out.append(candidate)
        candidate += timedelta(minutes=step_minutes)
    out.append(last)
    return out


def _shift(etas: list[datetime], to_start: datetime) -> list[datetime]:
    """The same pacing, started at a different time.

    The offsets between ETAs are the pacing model's output and do not change with the hour
    — a runner does not get faster by starting at six. Only the wall clock moves.
    """
    origin = etas[0]
    return [to_start + (eta - origin) for eta in etas]


def start_time_optimizer(
    route: Route,
    segments: list[Segment],
    ctx: ScorerContext,
    etas: list[datetime] | None = None,
) -> ScorerResult:
    """A table of what the route becomes at each candidate start time (scope 7.7)."""
    if not etas or len(etas) != len(route.points):
        return unavailable(name, "no ETA vector: a start-time sweep needs a pacing model")

    horizons = corridor_horizons(route, ctx)
    # Without a surface model the sun column is empty and the other four are not: heat,
    # darkness, opening hours and the last train do not depend on a skyline. Returning no
    # table at all left a runner with a window and no DEM the hour at the start of it.
    if not horizons.coverage.answered and ctx.start_window is None:
        return unavailable(
            name, f"no surface model: {horizons.coverage.describe()}", kind="surface_model"
        )

    lat, lon = route.points[0].lat, route.points[0].lon
    offset, how = utc_offset_for(lat, lon, etas[0], ctx.utc_offset_hours)
    day = etas[0].date()
    asked = candidate_starts(etas[0], window=ctx.start_window)
    # An hour the clocks jump over is nobody's start, unless it is all there was to choose from.
    shown = [clock_shows(start, lat, lon) for start in asked]
    starts = [start for start, seen in zip(asked, shown, strict=True) if start == seen] or shown
    # Every hour the sweep will ask about, or the evening candidates have no weather.
    latest = max(starts) + (etas[-1] - etas[0])
    forecast = route_forecast(route, ctx, day, etas=etas, also=[min(starts), latest])
    water = _water_points(route, ctx)
    finishes = [_shift(etas, start)[-1] for start in starts]
    stops = _finish_stops(route, ctx, min(finishes), max(finishes))

    result = ScorerResult(name=name)
    rows: list[dict[str, Any]] = []
    altitude = segment_altitude(route, segments)
    unread: str | None = None
    dry: list[int] = []
    for start in starts:
        shifted = _shift(etas, start)
        row, wbgt = _evaluate(route, segments, altitude, shifted, horizons, offset, forecast, water)
        served, unread = _finish_served(stops, shifted[-1])
        row["finish_served"] = served
        if not horizons.coverage.answered:
            # An open sky is what the heat is worked out under with no surface to go on, and
            # not a thing to claim about the shade.
            row["sunlit_fraction"] = None
        if ctx.start_window is not None:
            # Which side of the runner's sun pivot this hour falls on. Only with a window,
            # because only then is an hour chosen - and `_summary_values` gives the reason a
            # key may not be added to every plan.
            row["mean_temp_c"] = _mean_temp(route, shifted, forecast)
            if row["peak_wbgt_c"] is None:
                # Where the sun is stands in for a forecast nobody has made yet (ADR 0115).
                row["high_sun_minutes"] = _high_sun_minutes(shifted, lat, lon, offset)
                row["noon_sun_deg"] = _noon_sun_deg(shifted[0], lat, lon, offset)
            dry.append(_hard_dry_gaps(route, segments, ctx, shifted, wbgt))
        rows.append(row)
    if any(dry):
        for row, gaps in zip(rows, dry, strict=True):
            row["hard_dry_gaps"] = gaps

    found_shut: list[SegmentMeasurement] = []
    unjudged: str | None = None
    try:
        judged = {at: on_arrival(route, segments, ctx, _shift(etas, at)) for at in starts}
        if any(met.shut for met in judged.values()):
            for start, row in zip(starts, rows, strict=True):
                row |= _met(judged[start])
            found_shut = _ways_in(route, segments, ctx, etas, judged)
    except Exception as exc:  # noqa: BLE001 - its own scorer says so too, and the table stands
        unjudged = f"{type(exc).__name__}: {exc}"

    # One measurement per candidate rather than a table nested inside one. `values` holds
    # scalars by design - that is what keeps the plan sheet renderable and the golden
    # content hash meaningful - and a row of the table is exactly a measurement anyway.
    # The id follows the precedent `ROUTE_SUMMARY_ID` already set: a `segment_id` that
    # names something other than a segment, distinguishable at a glance from `s00007`.
    for row in rows:
        result.measurements.append(
            SegmentMeasurement(
                segment_id=f"{CANDIDATE_PREFIX}{row['start']}",
                values=dict(row),
                confidence=1.0,
            )
        )

    result.measurements += found_shut

    best = _best(rows)
    result.measurements.append(
        SegmentMeasurement(
            segment_id=ROUTE_SUMMARY_ID,
            values=_summary_values(rows, etas[0], ctx.start_window, best),
            confidence=1.0,
        )
    )

    for entry in horizons.coverage.entries():
        result.coverage.append(entry)
    record_coverage(result, source="pvlib", kind="start_time_sweep", confidence=1.0)
    if not forecast.answered:
        result.coverage.append(
            CoverageEntry(
                source="forecast",
                kind="start_time_heat",
                checked=False,
                reason="no forecast: the sweep compares the sun, the dark and what is open",
            )
        )
    if water is None:
        result.coverage.append(
            CoverageEntry(
                source="amenities",
                kind="start_time_services",
                checked=False,
                reason="no amenities layer: opening hours not compared across start times",
            )
        )
    if unjudged is not None:
        result.coverage.append(
            CoverageEntry(
                source="access_hours",
                kind="start_time_access",
                checked=False,
                reason=f"gates, tides and closures not compared across start times: {unjudged}",
            )
        )
    if all(row["finish_served"] is None for row in rows):
        why = "no transit stops layer" if stops is None else unread
        result.coverage.append(
            CoverageEntry(
                source=STOPS_LAYER,
                kind="start_time_transit",
                checked=False,
                reason=f"{why}: the finish is not compared across start times",
            )
        )
    result.coverage.append(
        CoverageEntry(
            source="pvlib",
            kind="solar_geometry",
            checked=True,
            reason=f"UTC offset {offset:+.0f} h, {how}",
            confidence=0.7 if how.startswith("derived") else 1.0,
        )
    )
    return result


def _summary_values(
    rows: list[dict[str, Any]],
    requested: datetime,
    window: TimeWindow | None,
    best: dict[str, str],
) -> dict[str, Any]:
    """The one row describing the sweep itself, in two shapes that read differently.

    **A plan with no window produces exactly the keys it produced before M11.6**, and that
    is a constraint rather than a preference: `expectation.measurements_hash` walks every
    key of every measurement, so a key added unconditionally moves the content hash of every
    golden route on a milestone that measured nothing new. It did, and the golden suite
    caught it — all six routes, on three keys whose values were `null`.

    So the window keys appear only when there *is* a window, following the rule
    `expectation._summary` already states for waypoint kinds: *"kinds with no finds are
    omitted rather than written as zero — 'no key' and 'zero' should read differently"*.
    `window_hours` present means the sweep used its own span around the requested start;
    `window_earliest` and `window_latest` present mean the runner named the hours and these
    were them. Neither shape is silent about which sweep ran, and a sheet printing
    `window_hours: 3.0` beside a 05:00–09:00 request is what this prevents.
    """
    values: dict[str, Any] = {
        "candidates": len(rows),
        "step_minutes": STEP_MINUTES,
        "requested_start": requested.strftime("%H:%M"),
        "coolest_start": best.get("coolest"),
        "shadiest_start": best.get("shadiest"),
    }
    if window is None:
        values["window_hours"] = WINDOW_HOURS
    else:
        values["window_from"] = "request"
        values["window_earliest"] = window.earliest.strftime("%H:%M")
        values["window_latest"] = window.latest.strftime("%H:%M")
    return values


def _evaluate(
    route: Route,
    segments: list[Segment],
    altitude: np.ndarray,
    etas: list[datetime],
    horizons: Any,
    offset: float,
    forecast: Any,
    water: list[tuple[float, dict[str, Any]]] | None,
) -> tuple[dict[str, Any], np.ndarray | None]:
    """One row of the table, and the heat it is the peak of. Everything here is a lookup against
    work already done."""
    lat, lon = route.points[0].lat, route.points[0].lon
    position = solar_positions(etas, lat, lon, offset)
    sky = clear_sky(etas, lat, lon, offset)
    lit = is_sunlit(horizons.horizons, position.azimuth, position.elevation)

    dark = position.elevation < DARK_ELEVATION_RAD
    minutes = (etas[-1] - etas[0]).total_seconds() / 60.0
    ghi = np.asarray(sky.ghi, dtype=float)

    wbgt = _wbgt(route, segments, altitude, etas, horizons, forecast, position, sky, lit)

    open_now = None
    if water is not None:
        # Arrival at each water point, not at the start: a shop that shuts at 18:00 is open
        # for a runner who reaches it at 17:40 and shut for one who reaches it at 18:20.
        sun = sun_at(lat, lon, offset)
        open_now = sum(
            1
            for cum_m, tags in water
            if open_when(tags, eta_at(route, etas, cum_m), sun) is not False
        )

    row = {
        "start": etas[0].strftime("%H:%M"),
        "finish": etas[-1].strftime("%H:%M"),
        "sunlit_fraction": round(float(np.mean(lit[~horizons.uncast])), 3),
        "mean_clear_sky_w_m2": round(float(np.mean(ghi)), 1),
        "dark_minutes": round(float(np.mean(dark)) * minutes, 1),
        "peak_wbgt_c": None if wbgt is None else round(float(wbgt.max()), 2),
        "water_open": open_now,
        "finish_served": None,
    }
    return row, wbgt


def _hard_dry_gaps(
    route: Route,
    segments: list[Segment],
    ctx: ScorerContext,
    etas: list[datetime],
    wbgt: np.ndarray | None,
) -> int:
    """How many stretches with no open water are past the hard limit at these hours, whose heat
    shortens it (scope 8.3). `resupply_schedule`'s own answer. Asked only in a window."""
    heat = ScorerResult(name="heat_stress")
    if wbgt is not None:
        heat.measurements += [
            SegmentMeasurement(segment_id=segment.id, values={"wbgt_c": value})
            for segment, value in zip(segments, wbgt.tolist(), strict=True)
        ]
    return hard_in(resupply_schedule(route, segments, ctx, etas, prior=[heat]).flags)


def _met(met: Met) -> dict[str, Any]:
    """What a start finds shut, for its row: in words, and as `choose_start` weighs it."""
    weighed = {
        "closed_roads": met.closed_roads,
        "tidal_severity": met.tidal,
        "shut_severity": met.severity,
    }
    return {"on_arrival": met.said, **{key: value for key, value in weighed.items() if value}}


def _ways_in(
    route: Route,
    segments: list[Segment],
    ctx: ScorerContext,
    etas: list[datetime],
    judged: dict[datetime, Met],
) -> list[SegmentMeasurement]:
    """For each thing the scored start finds shut, the nearest starts that find it open.

    To the minute where its hours say when, and each judged by its own arrivals like any other.
    Which of them the runner may take is not asked: a scorer is told of no time limit.
    """
    now = etas[0]
    if now not in judged:
        judged = {**judged, now: on_arrival(route, segments, ctx, etas)}
    days = {start.date() for start in judged}
    shut = {place_of(flag): flag for flag in judged[now].shut}
    for place, flag in shut.items():
        for start, step in just_open(flag, route, etas):
            # What is shut until a minute is often still shut in it, so the next one is asked too.
            for at in (start, start + step):
                if at.date() not in days:
                    break
                if at not in judged:
                    judged[at] = on_arrival(route, segments, ctx, _shift(etas, at))
                if not judged[at].of(place):
                    break
    out = []
    for place, flag in shut.items():
        values: dict[str, Any] = {"on_arrival": Met(shut=(flag,)).said}
        earlier, later = clear_starts(judged, now, place)
        for which, found in (("earlier", earlier), ("later", later)):
            if found is not None:
                values[which] = found.isoformat(timespec="minutes")
                values[f"{which}_meets"] = judged[found].said
        out.append(SegmentMeasurement(segment_id=f"{SHUT_PREFIX}{place}", values=values))
    return out


def _high_sun_minutes(etas: list[datetime], lat: float, lon: float, offset: float) -> float:
    """Minutes of the run with the sun above `HIGH_SUN_DEG`."""
    high = solar_positions(etas, lat, lon, offset).elevation > np.radians(HIGH_SUN_DEG)
    seconds = np.array([(eta - etas[0]).total_seconds() for eta in etas])
    # Each step of the line counts by its time and not as one point of many.
    return round(float((np.diff(seconds) * high[1:]).sum()) / 60.0, 1)


def _noon_sun_deg(start: datetime, lat: float, lon: float, offset: float) -> float:
    """How high the sun gets that day, whatever hours are asked about."""
    midnight = start.replace(hour=0, minute=0, second=0, microsecond=0)
    day = [midnight + timedelta(minutes=10 * step) for step in range(144)]
    return round(float(np.degrees(solar_positions(day, lat, lon, offset).elevation.max())), 1)


def _mean_temp(route: Route, etas: list[datetime], forecast: Any) -> float | None:
    temps = forecast.along("temp_c", [p.cum_dist_m for p in route.points], etas)
    known = temps[~np.isnan(temps)]
    return round(float(known.mean()), 1) if known.size else None


def _wbgt(
    route: Route,
    segments: list[Segment],
    altitude: np.ndarray,
    etas: list[datetime],
    horizons: Any,
    forecast: Any,
    position: SolarPosition,
    sky: ClearSky,
    lit: Any,
) -> np.ndarray | None:
    """`heat_stress`'s own figures at these hours, one a segment, from horizons already cast."""
    # `for_segments`' own places and hours, a field at a time.
    middles = [s.cum_start_m + s.length_m / 2.0 for s in segments]
    clock = np.asarray(etas, dtype="datetime64[us]")
    weather = forecast.all_along(WEATHER, middles, clock[[s.start_idx for s in segments]])
    if np.isnan(weather["temp_c"] + weather["relative_humidity_pct"]).any():
        return None  # as below, and before the dear part
    found = forecast.all_along(("cloud_cover_pct",), [p.cum_dist_m for p in route.points], clock)[
        "cloud_cover_pct"
    ]
    cloud = [None if np.isnan(value) else value for value in found.tolist()]
    direct, diffuse = irradiance(position, sky, horizons.svf, cloud, lit)
    beam, rest = (segment_means(light, segments) for light in (direct, diffuse))
    wbgt = segment_wbgt(altitude, segments, weather, beam, rest, position.elevation)["wbgt_c"]
    # The peak of part of the run is not the run's: an evening start whose last hours are past
    # the end of the forecast would read as the cool one.
    return None if not wbgt.size or np.isnan(wbgt).any() else wbgt


def _best(rows: list[dict[str, Any]]) -> dict[str, str]:
    """Which candidate wins on each axis, or nothing when the axis has no data.

    Reported rather than ranked: scope 3.2 keeps the sign out of a scorer, and "coolest"
    and "shadiest" routinely disagree. Choosing between them is arbitration's job.
    """
    out: dict[str, str] = {}
    warm = [r for r in rows if r["peak_wbgt_c"] is not None]
    if warm:
        out["coolest"] = min(warm, key=lambda r: r["peak_wbgt_c"])["start"]
    shaded = [r for r in rows if r["sunlit_fraction"] is not None]
    if shaded:
        out["shadiest"] = min(shaded, key=lambda r: r["sunlit_fraction"])["start"]
    return out


def _water_points(route: Route, ctx: ScorerContext) -> list[tuple[float, dict[str, Any]]] | None:
    """Water, food and toilets along the route as (distance, what its tags say)."""
    try:
        services = find_services(route, ctx)
    except (LayerNotFound, FileNotFoundError):
        return None
    return [(service.cum_m, service.tags) for service in services]


def _finish_stops(
    route: Route, ctx: ScorerContext, first: datetime, last: datetime
) -> StopsInReach | None:
    """The stops in reach of the finish, to be asked of every hour from `first` to `last` in one
    question, or `None` where there is no layer to look in."""
    try:
        frame = ctx.layers.points_in_corridor(
            corridor(route, buffer_m=SEARCH_BUFFER_M), [], layer=STOPS_LAYER
        )
    except (LayerNotFound, FileNotFoundError):
        return None
    finish = route.points[-1]
    until = last + walk_to(WALK_REACH_M) + timedelta(minutes=HORIZON_MIN)
    return StopsInReach(ctx, frame, route, finish.lat, finish.lon, first, until)


def _finish_served(stops: StopsInReach | None, at: datetime) -> tuple[bool | None, str | None]:
    """`transit`'s own answer for a finish at this hour, so the hour chosen for its last train is
    one the sheet then says has a train (ADR 0113)."""
    if stops is None:
        return None, None
    if not stops.within or (found := stops.leaving_at(at)) is None:
        return False, None
    return found.served, found.why


score = start_time_optimizer

__all__ = [
    "CANDIDATE_PREFIX",
    "SHUT_PREFIX",
    "STEP_MINUTES",
    "WINDOW_HOURS",
    "candidate_starts",
    "name",
    "score",
    "start_time_optimizer",
]
