"""What a second pass keeps of the first when it could not look again (ADR 0090).

A scorer with no layer, no answer or no time flags nothing, and written over a stored plan its
silence reads as clear ground: a refresh on a laptop with no map took a plan from 27 flags to
none. So on ground that has not moved, what was measured before stays, says when it was measured
and why it was not measured again, until something answers.

Two cases, and they differ in how much is old:

* **The scorer did not run at all.** Its stored result stands, whole.
* **It ran and one of its sources did not answer.** Its new result stands, with what only that
  source could have said brought forward.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Sequence
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from longrun.core.models.coverage import CoverageEntry
from longrun.core.models.measurement import Flag, ScorerResult, SegmentMeasurement
from longrun.core.pacing.model import eta_at_distance

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.geometry import Route
    from longrun.core.models.waypoint import PlanWaypoint

#: Which source a flag or a marked place came from, by its code, where one scorer has several.
#: Anything not listed could have come from any of its scorer's sources, and is kept when any
#: of them is silent: a flag kept too long is a second look, and one dropped is a hazard.
_ONLY_FROM: dict[str, str] = {
    "tunnel": "osm_hazard_tags",
    "bridge_no_walkway": "osm_hazard_tags",
    "rail_at_grade": "rail_crossings",
    "confirmed_ford": "water_crossings",
    "possible_water_crossing": "water_crossings",
    "cattle_grid": "cattle_grids",
    "seasonal_snow": "seasonal_snow",
    "flood_warning": "warnings",
    "fire_weather_warning": "warnings",
    "unlit_in_darkness": "lit_tags",
    "bailout": "bailout_transit",
    "crew": "crew_parking",
    # Taps, toilets and shops are all points in one layer.
    "water": "services",
    "toilet": "services",
    "food": "services",
}

#: Readings of the ground, by the source that gives them. They do not change with the hour, so
#: a new pass that lost the source can still hold them. Readings of the weather are not here:
#: last month's temperature in this week's table would be read as this week's.
_GROUND: dict[str, tuple[str, ...]] = {
    "lit_tags": ("lit",),
    "bailout_transit": ("transit_stop_m",),
    "bailout_roads": ("drivable_road_m",),
    "traffic_signals": ("unsignalized",),
    "crew_road_access": ("road_m",),
}


#: Arrivals this close are one arrival: two scorers read one to different points of the line.
_SAME_ARRIVAL = timedelta(minutes=5)


def scored(result: ScorerResult | None) -> bool:
    """Whether a scorer measured anything, so that no flags means it found nothing.

    A scorer out of time or without its layer leaves an empty result, and one whose every
    source was down can leave zeros with every coverage entry unchecked. Neither is a clear
    route, and a comparison that took them for one said the hazards had gone.
    """
    if result is None or not (result.measurements or result.flags):
        return False
    if result.flags or not result.coverage:
        return True
    return any(entry.checked for entry in result.coverage)


def renewed(result: ScorerResult | None) -> bool:
    """`scored`, by a pass that looked: a result kept for want of an answer is not one."""
    return scored(result) and not (result is not None and result.carried and result.not_renewed)


def went_silent(
    was: ScorerResult, now: ScorerResult, *, unmoved: bool = False
) -> list[CoverageEntry]:
    """What answered `was` and gave `now` nothing, as it stood when it answered.

    `unmoved` is whether both passes were over one line. Then a jurisdiction the second did not
    name is one it failed to ask, and otherwise it may be one the line no longer enters.
    """
    again = {(e.kind, e.jurisdiction) for e in now.coverage if e.checked}
    asked = {(e.kind, e.jurisdiction) for e in now.coverage}
    out: dict[tuple[str, str, str | None], CoverageEntry] = {}
    for entry in (*was.coverage, *was.unrenewed):
        place = (entry.kind, entry.jurisdiction)
        if entry.checked and place not in again and (unmoved or place in asked):
            out.setdefault((entry.source, *place), entry)
    return list(out.values())


def keep(
    was: ScorerResult,
    old: ScorerResult,
    now: ScorerResult,
    *,
    as_of: datetime,
    route: Route,
    etas: Sequence[datetime],
    unmoved: bool,
) -> ScorerResult:
    """`now`, with whatever of `was` it could not look at again.

    `old` is `was` carried onto this pass's ground, so anything on ground that moved has
    already gone from it: new ground nobody scored stays unscored.
    """
    if not scored(was):
        return now
    if not scored(now):
        if not (old.measurements or old.flags or old.waypoints):
            return now.model_copy(update={"regrounded": old.regrounded})
        return _retimed(old, _reason(now), route, etas)

    silent = went_silent(was, now, unmoved=unmoved)
    if not silent:
        return now
    kinds = {entry.kind for entry in silent}
    since = old.carried_from or as_of
    flags = [
        flag.model_copy(update={"measured_for": flag.measured_for or since})
        for flag in _surplus(old.flags, now.flags)
        if _could_be(flag.reason_code, kinds) and not _refuted(flag, now)
    ]
    held = {_place(w) for w in now.waypoints}
    codes = {flag.reason_code for flag in flags}
    places = [
        w
        for w in old.waypoints
        if _place(w) not in held
        # A mark `hazards` makes is labelled with its flag's code, and goes where that goes.
        and (w.label in codes if was.name == "hazards" else _could_be(w.kind, kinds))
    ]
    names = ", ".join(dict.fromkeys(e.jurisdiction or e.source for e in silent))
    return now.model_copy(
        update={
            "flags": [*now.flags, *flags],
            "waypoints": [*now.waypoints, *_places(places, since, route, etas)],
            "measurements": _filled(now.measurements, old.measurements, kinds),
            "unrenewed": silent,
            "not_renewed": f"no answer this time from {names}",
        }
    )


def _could_be(code: str, kinds: Collection[str]) -> bool:
    return code not in _ONLY_FROM or _ONLY_FROM[code] in kinds


def _surplus(was: Sequence[Flag], now: Sequence[Flag]) -> list[Flag]:
    """Flags of `was` that `now` does not repeat: by place and code, and counted.

    Counted because a stretch can have two closures beside it from two agencies, and the one
    that answered again does not speak for the other. The wording settles which is which where
    it can; it holds distances, so it is not asked to match.
    """
    left = Counter((f.segment_id, f.reason_code) for f in now)
    said = {(f.segment_id, f.reason_code, f.detail) for f in now}
    out = []
    for flag in sorted(was, key=lambda f: (f.segment_id, f.reason_code, f.detail) not in said):
        place = (flag.segment_id, flag.reason_code)
        if left[place] > 0:
            left[place] -= 1
        else:
            out.append(flag)
    return out


def _refuted(flag: Flag, now: ScorerResult) -> bool:
    """Whether what did answer settles it: no street is unlit in darkness at noon."""
    if flag.reason_code != "unlit_in_darkness":
        return False
    return any(
        m.segment_id == flag.segment_id and m.values.get("dark_fraction") == 0
        for m in now.measurements
    )


def _place(waypoint: PlanWaypoint) -> tuple[str, float, float]:
    at = waypoint.position
    return waypoint.kind, round(at.lat, 6), round(at.lon, 6)


def _filled(
    now: Sequence[SegmentMeasurement], was: Sequence[SegmentMeasurement], kinds: Collection[str]
) -> list[SegmentMeasurement]:
    keys = [key for kind in sorted(kinds) for key in _GROUND.get(kind, ())]
    before = {m.segment_id: m.values for m in was}
    out = []
    for each in now:
        known = before.get(each.segment_id, {})
        lost = {
            key: known[key]
            for key in keys
            if each.values.get(key) is None and known.get(key) is not None
        }
        out.append(each.model_copy(update={"values": {**each.values, **lost}}) if lost else each)
    return out


def _reason(now: ScorerResult) -> str:
    said = dict.fromkeys(e.reason for e in now.coverage if not e.checked and e.reason)
    return "; ".join(said) or "it did not run"


def _retimed(
    old: ScorerResult, reason: str, route: Route, etas: Sequence[datetime]
) -> ScorerResult:
    """A kept result with this pass's arrivals at its places.

    A place stays where it was and the runner may not reach it when they did: a crew sent to a
    car park by a kept result would have been sent at the old hour.
    """
    old.not_renewed = reason
    old.waypoints = _places(old.waypoints, old.carried_from, route, etas)
    if etas:
        old.measurements = [
            m.model_copy(
                update={"values": {**m.values, "runner_eta": f"{at:%H:%M}"}},
            )
            if "runner_eta" in m.values
            and isinstance(along := m.values.get("cum_dist_m"), int | float)
            and (at := eta_at_distance(route, list(etas), float(along)))
            else m
            for m in old.measurements
        ]
    return old


def _places(
    waypoints: Sequence[PlanWaypoint],
    since: datetime | None,
    route: Route,
    etas: Sequence[datetime],
) -> list[PlanWaypoint]:
    out = []
    for each in waypoints:
        if each.eta is None or not etas:
            out.append(each)
            continue
        eta = eta_at_distance(route, list(etas), each.cum_dist_m)
        if abs(eta - each.eta) <= _SAME_ARRIVAL:
            out.append(each)
            continue
        # What was said of a place at an hour - open, in service - was said of that hour.
        detail = each.detail
        if detail and since is not None and "(as of " not in detail:
            detail = f"{detail} (as of {since:%Y-%m-%d %H:%M})"
        out.append(each.model_copy(update={"eta": eta, "detail": detail}))
    return out


__all__ = ["keep", "renewed", "scored", "went_silent"]
