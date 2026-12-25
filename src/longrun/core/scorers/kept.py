"""What a second pass keeps of the first when it could not look again (ADR 0090).

A scorer with no layer, no answer or no time flags nothing, and written over a stored plan its
silence reads as clear ground: a refresh on a laptop with no map took a plan from 27 flags to
none. So on ground that has not moved, what was measured before stays, says when it was measured
and why it was not measured again, until something answers.

Two cases, and they differ in how much is old:

* **The scorer did not run at all.** Its stored result stands, whole.
* **It ran and one of its sources did not answer.** Its new result stands, with the flags that
  source raised brought forward. Every flag names its sources and every coverage entry names who
  answered and who did not, so this is asked of each flag and not of the scorer.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from longrun.core.models.coverage import CoverageEntry
from longrun.core.models.measurement import Flag, ScorerResult, SegmentMeasurement
from longrun.core.pacing.model import eta_at_distance

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.geometry import Route
    from longrun.core.models.waypoint import PlanWaypoint

#: What each flag and each marked place is read from, by its code, where one scorer has several
#: sources. A flag that names no source and is not listed could have come from any of its
#: scorer's, and is kept when any of them is silent: a flag kept too long is a second look, and
#: one dropped is a hazard.
_READ_FROM: dict[str, tuple[str, ...]] = {
    "tunnel": ("osm_hazard_tags",),
    "bridge_no_walkway": ("osm_hazard_tags",),
    "rail_at_grade": ("rail_crossings",),
    "confirmed_ford": ("water_crossings",),
    "possible_water_crossing": ("water_crossings",),
    "cattle_grid": ("cattle_grids",),
    "seasonal_snow": ("seasonal_snow",),
    "flood_warning": ("warnings",),
    "fire_weather_warning": ("warnings",),
    "unlit_in_darkness": ("lit_tags",),
    "finish_after_last_departure": ("transit_service",),
    "finish_unserved": ("transit_service",),
    "start_unserved": ("transit_service",),
    "gate_closed_at_eta": ("access_hours",),
    "gate_hours_unknown": ("access_hours",),
    "tide_conflict_at_eta": ("tidal_ground",),
    "tide_unknown": ("tidal_ground",),
    "gate": ("access_hours",),
    "bailout": ("bailout_transit",),
    "crew": ("crew_parking",),
    # Taps, toilets and shops are all points in one layer.
    "water": ("services",),
    "toilet": ("services",),
    "food": ("services",),
}

#: The reading of a segment each scorer flags on. A source can answer for a route and have
#: nothing for one street of it: a way the edited line was not matched to, an hour past the
#: end of a forecast. An empty reading there does not take away what a full one found.
_READING: dict[str, str] = {
    "legality": "prohibited",
    "segment_hostility": "lts",
    "surface_profile": "surface_class",
    "crossings": "unsignalized",
    "heat_stress": "wbgt_c",
    "lighting": "lit",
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


def attributed(result: ScorerResult) -> ScorerResult:
    """`result` with each flag saying what raised it, where its scorer did not.

    A scorer that asks adapters names them itself, record by record. For the rest it is the
    layers and forecasts the pass read, or the one of them that a code belongs to.
    """

    def read_from(code: str) -> tuple[str, ...]:
        kinds = _READ_FROM.get(code)
        named = [e for e in result.coverage if kinds is None or e.kind in kinds]
        names = tuple(dict.fromkeys(name for entry in named for name in entry.heard))
        # Flagged from a source that is not down as checked: it answered for some of the line.
        return names or kinds or ()

    result.flags = [
        flag if flag.sources else flag.model_copy(update={"sources": read_from(flag.reason_code)})
        for flag in result.flags
    ]
    return result


def heard(result: ScorerResult) -> set[str]:
    """Every source that answered, under each name an earlier pass may have known it by."""
    entries = [entry for entry in result.coverage if entry.checked]
    names = {name for e in entries for name in (*e.answered, *e.providers, e.subject)}
    return names - {name for entry in result.coverage for name in entry.silent}


def went_silent(
    was: ScorerResult, now: ScorerResult, *, unmoved: bool = False
) -> list[CoverageEntry]:
    """What answered `was` and gave `now` nothing, as it stood when it answered.

    Source by source: a jurisdiction has several, and its entry is checked when any of them
    answered. An entry here names only the ones that went quiet.

    A source `now` does not name at all may be one the line no longer comes near, or one a
    better source stood in for, and neither is a silence. It is one when the place it answered
    for was asked in vain; when it could not be asked, because what says whose ground this is
    did not answer; and when `unmoved`, both passes being over one line, `now` never named it.
    """
    answered = heard(now)
    missed = {name for entry in now.coverage for name in entry.silent}
    said = {(e.kind, e.reason) for e in was.coverage if not e.checked}
    # An unchecked entry about nowhere in particular is the lookup of places failing.
    blind = {
        e.kind
        for e in now.coverage
        if not e.checked and e.jurisdiction is None and (e.kind, e.reason) not in said
    }
    asked: dict[str, list[CoverageEntry]] = {}
    for entry in now.coverage:
        asked.setdefault(entry.subject, []).append(entry)

    out: dict[tuple[str, tuple[str, ...]], CoverageEntry] = {}
    for entry in (*was.coverage, *was.unrenewed):
        here = asked.get(entry.subject, [])
        if _less_heard(entry, here):
            out.setdefault((entry.subject, entry.heard), entry)
            continue
        quiet = tuple(name for name in entry.heard if name not in answered)
        if not quiet:
            continue
        in_vain = bool(here) and not any(e.checked and e.answered for e in here)
        if in_vain or entry.kind in blind or missed & set(quiet) or (unmoved and not here):
            out.setdefault((entry.subject, quiet), _only(entry, quiet))
    return list(out.values())


def _less_heard(entry: CoverageEntry, here: Sequence[CoverageEntry]) -> bool:
    """Whether an answer that does not say which adapters gave it may have lost one of them.

    Plans stored before `answered` say whose licence the answer was under, and name in their
    reason only the adapters that failed. One that fails now and is not named there answered
    then, or is new since; either way what it said may be among the flags.
    """
    if entry.answered or not entry.checked:
        return False
    return any(name not in (entry.reason or "") for e in here for name in e.silent)


def _only(entry: CoverageEntry, names: tuple[str, ...]) -> CoverageEntry:
    """An entry as the answer of some of its sources."""
    if entry.answered:
        return entry.model_copy(update={"answered": names, "providers": ()})
    return entry.model_copy(update={"providers": names}) if entry.providers else entry


def names_of(silent: Sequence[CoverageEntry], was: ScorerResult) -> list[str]:
    """Who went quiet, for a reader: the place, or the feed when the place has others."""
    whole = {e.subject: len(e.heard) for e in was.coverage if e.checked}
    out = []
    for entry in silent:
        place = entry.jurisdiction or entry.source
        some = len(entry.heard) < whole.get(entry.subject, 0)
        out.append(f"{', '.join(entry.heard)} for {place}" if some else place)
    return list(dict.fromkeys(out))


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

    **A flag goes when what raised it has answered again, and not before.** Another source's
    answer is not about it, whichever way it went: a state's feed does not clear a city's
    closure, and its silence does not hold one the city says is over.
    """
    if not scored(was):
        return now
    if not scored(now):
        if not (old.measurements or old.flags or old.waypoints):
            return now.model_copy(update={"regrounded": old.regrounded})
        return _retimed(old, _reason(now), route, etas)

    silent = went_silent(was, now, unmoved=unmoved)
    answered = heard(now)
    kinds = {entry.kind for entry in silent}
    unread = _unread(old, now)

    def unanswered(flag: Flag) -> bool:
        if flag.segment_id in unread:
            return True
        if flag.sources:
            return any(name not in answered for name in flag.sources)
        return _could_be(flag.reason_code, kinds)

    since = old.carried_from or as_of
    flags = [
        flag.model_copy(update={"measured_for": flag.measured_for or since})
        for flag in old.flags
        if unanswered(flag) and not _refuted(flag, now, etas) and not _repeated(flag, now)
    ]
    # Whoever raised a flag that is kept is silent, asked or not. Named, so that a later pass
    # knows what it is still waiting for.
    waiting = {name for flag in flags for name in flag.sources if name not in answered}
    waiting -= {name for entry in silent for name in entry.heard}
    for entry in (*was.coverage, *was.unrenewed):
        if theirs := tuple(name for name in entry.heard if name in waiting):
            silent.append(_only(entry, theirs))
            waiting -= set(theirs)
    if not silent and not flags:
        return now

    held = {_place(w) for w in now.waypoints}
    places = [
        w for w in old.waypoints if _place(w) not in held and _still_marked(w, was, flags, kinds)
    ]
    quiet = names_of(silent, was)
    why = f"no answer this time from {', '.join(quiet)}" if quiet else "nothing was read there"
    return now.model_copy(
        update={
            "flags": [*now.flags, *flags],
            "waypoints": [*now.waypoints, *_places(places, since, route, etas)],
            "measurements": _filled(now.measurements, old.measurements, kinds),
            "unrenewed": silent,
            "not_renewed": why,
        }
    )


def _could_be(code: str, kinds: set[str]) -> bool:
    return bool(kinds) and (code not in _READ_FROM or not kinds.isdisjoint(_READ_FROM[code]))


def _unread(old: ScorerResult, now: ScorerResult) -> set[str]:
    """Segments with a reading before and none now, from a source that did answer."""
    key = _READING.get(now.name)
    if key is None:
        return set()
    had = {m.segment_id for m in old.flags} - {
        m.segment_id for m in old.measurements if m.values.get(key) is None and key in m.values
    }
    return {m.segment_id for m in now.measurements if m.values.get(key, 0) is None} & had


#: The scorers whose flags are somebody's records, of which one place can have several.
_RECORDS = frozenset({"closures", "trail_status", "access_hours"})


def _repeated(flag: Flag, now: ScorerResult) -> bool:
    """Whether the new pass says the same of the same place, in its own words or another's.

    A published record is the same one only when it reads the same: two closures beside one
    block are two, and the agency that answered does not speak for the other.
    """
    return any(
        flag.segment_id == other.segment_id
        and flag.reason_code == other.reason_code
        and (flag.scorer not in _RECORDS or flag.detail == other.detail)
        for other in now.flags
    )


def _still_marked(
    waypoint: PlanWaypoint, was: ScorerResult, flags: Sequence[Flag], kinds: set[str]
) -> bool:
    """Whether a place goes on being marked: with the flag that marked it, or its source."""
    codes = {flag.reason_code for flag in was.flags}
    # A mark a flag makes has the flag's code on it, and goes where that goes.
    code = next((c for c in (waypoint.label, waypoint.detail) if c in codes), None)
    if code is None:
        return _could_be(waypoint.kind, kinds)
    at = waypoint.cum_dist_m
    return any(
        flag.reason_code == code
        and (flag.span_m is None or flag.span_m[0] - 1.0 <= at <= flag.span_m[1] + 1.0)
        for flag in flags
    )


def _refuted(flag: Flag, now: ScorerResult, etas: Sequence[datetime]) -> bool:
    """Whether what did answer settles it: no street is unlit in darkness at noon, and no snow
    lies in a month that has none."""
    if flag.reason_code == "seasonal_snow":
        from longrun.core.scorers.hazards import SNOW_MONTHS

        return bool(etas) and etas[0].month not in SNOW_MONTHS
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


__all__ = ["attributed", "heard", "keep", "names_of", "renewed", "scored", "went_silent"]
