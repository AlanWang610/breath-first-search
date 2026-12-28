"""What a second pass keeps of the first when it could not look again (ADR 0092).

A scorer with no layer, no answer or no time flags nothing, and written over a stored plan its
silence reads as clear ground: a refresh on a laptop with no map took a plan from 27 flags to
none. So on ground that has not moved, what was measured before stays, says when it was measured
and why it was not measured again, until something answers.

Two cases, and they differ in how much is old:

* **The scorer did not run at all.** Its stored result stands, whole.
* **It ran and one of its sources did not answer.** Its new result stands, with the flags that
  source raised brought forward. This is asked of each flag and not of the scorer.

**A flag says three things about itself, and every question here is put to those**: all the
ground it is about (`ground_m`), everybody who said so (`sources`), and which thing it is
(`about`). It is taken off a stretch of ground when the line has left it or when those who said
so have looked at it again and no longer do, and it goes when no ground is left. Whether two
flags are one is whether they are about one thing, never whether they share a code.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from longrun.core.geo.segments import home
from longrun.core.geo.unmoved import LEFT_M, Ground, Span, joined, shared, without
from longrun.core.models.coverage import CoverageEntry, whole
from longrun.core.models.features import filed_before
from longrun.core.models.measurement import Flag, FlagKind, ScorerResult, SegmentMeasurement
from longrun.core.pacing.model import eta_at_distance

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.geometry import Route, Segment
    from longrun.core.models.waypoint import PlanWaypoint

#: What each flag and each marked place is read from, by its code, where one scorer has several
#: sources. A flag that names no source and is not listed could have come from any of its
#: scorer's, and is kept when any of them is silent: a flag kept too long is a second look, and
#: one dropped is a hazard.
_READ_FROM: dict[str, tuple[str, ...]] = {
    "place_note": ("place_notes",),
    "tunnel": ("osm_hazard_tags",),
    "bridge_no_walkway": ("osm_hazard_tags",),
    "rail_at_grade": ("rail_crossings",),
    "confirmed_ford": ("water_crossings",),
    "possible_water_crossing": ("water_crossings",),
    "cattle_grid": ("cattle_grids",),
    "seasonal_snow": ("seasonal_snow",),
    "flood_warning": ("warnings",),
    "fire_weather_warning": ("warnings",),
    "flood_watch": ("warnings",),
    "fire_weather_watch": ("warnings",),
    "bridge_high_wind": ("bridge_wind", "osm_hazard_tags"),
    "unlit_in_darkness": ("lit_tags",),
    "finish_after_last_departure": ("transit_service",),
    "finish_unserved": ("transit_service",),
    "start_unserved": ("transit_service",),
    "gate_closed_at_eta": ("access_hours",),
    "gate_hours_unknown": ("access_hours",),
    "gate_shut_at_eta": ("gate_hours",),
    "gate_hours_unread": ("gate_hours",),
    "tide_conflict_at_eta": ("tidal_ground",),
    "tide_unknown": ("tidal_ground",),
    "gate": ("access_hours", "gate_hours", "osm_gate_tags"),
    "gate_locked": ("osm_gate_tags",),
    "gate_foot_no": ("osm_gate_tags",),
    "gate_foot_private": ("osm_gate_tags",),
    "gate_access_no": ("osm_gate_tags",),
    "gate_access_private": ("osm_gate_tags",),
    "bailout": ("bailout_transit",),
    "crew": ("crew_parking",),
    "medical": ("urgent_care",),
    # A signal to cross at is a crossing read with the signals that are there.
    "crossing": ("osm_crossings", "traffic_signals"),
    # Taps, toilets and shops are all points in one layer.
    "water": ("services",),
    "toilet": ("services",),
    "food": ("services",),
}

#: The reading of a segment each scorer flags on. A source can answer for a route and have
#: nothing for one street of it: a way the edited line was not matched to, an hour past the
#: end of a forecast. An empty reading there does not take away what a full one found, and a
#: line read less than another is not the better for it (`evidence.unanswered`).
READING: dict[str, str] = {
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


#: Read from the runner's own files on every pass, and named only when there is something in
#: them. One that is not named was taken back, which is an answer and not a silence.
_ALWAYS_HEARD = frozenset({"place_notes"})

#: A note on the closures that are given as points near one stretch, which can be several.
_POINTS = "closure_point_nearby"

#: Arrivals this close are one arrival: two scorers read one to different points of the line.
_SAME_ARRIVAL = timedelta(minutes=5)


def scored(result: ScorerResult | None) -> bool:
    """Whether a scorer measured anything, so that no flags means it found nothing.

    A scorer out of time or without its layer leaves an empty result, one whose every source
    was down can leave zeros with every coverage entry unchecked, and one can leave a row for
    every segment with no confidence in any. None is a clear route, and a comparison that took
    them for one said the hazards had gone.
    """
    if result is None or not (result.measurements or result.flags):
        return False
    if result.flags:
        return True
    if all(m.confidence == 0.0 for m in result.measurements):
        return False
    return not result.coverage or any(entry.checked for entry in result.coverage)


def renewed(result: ScorerResult | None) -> bool:
    """`scored`, by a pass that looked: a result kept for want of an answer is not one."""
    return scored(result) and not (result is not None and result.carried and result.not_renewed)


def attributed(result: ScorerResult, segments: Sequence[Segment] = ()) -> ScorerResult:
    """`result` with each flag saying what raised it and where, where its scorer did not.

    A scorer that asks adapters names them itself, record by record. For the rest it is the
    layers and forecasts the pass read, or the one of them that a code belongs to. A flag that
    names a segment and no ground is about all of that segment.
    """
    extent = {s.id: ((s.cum_start_m, s.cum_end_m),) for s in segments}

    def read_from(code: str) -> tuple[str, ...]:
        kinds = _READ_FROM.get(code)
        named = [e for e in result.coverage if kinds is None or e.kind in kinds]
        names = tuple(dict.fromkeys(name for entry in named for name in entry.heard))
        # Flagged from a source that is not down as checked: it answered for some of the line.
        return names or kinds or ()

    result.flags = [
        flag.model_copy(
            update={
                "sources": flag.sources or read_from(flag.reason_code),
                "ground_m": flag.ground_m or extent.get(flag.segment_id, ()),
            }
        )
        for flag in result.flags
    ]
    return result


def heard(result: ScorerResult) -> set[str]:
    """Every source that answered, under each name an earlier pass may have known it by."""
    entries = [entry for entry in result.coverage if entry.checked]
    names = {name for e in entries for name in (*e.answered, *e.providers)}
    # The question as a whole is answered when nobody asked it is still silent.
    names |= {entry.subject for entry in entries if not entry.silent}
    names |= {before for name in names if (before := filed_before(name))}
    return (names | _ALWAYS_HEARD) - _silent(result)


def _silent(result: ScorerResult) -> set[str]:
    """Every source that was asked and did not answer, under the names `heard` knows."""
    names = {name for entry in result.coverage for name in entry.silent}
    return names | {before for name in names if (before := filed_before(name))}


def _spoke(name: str, answered: Collection[str]) -> bool:
    """Whether a source answered, itself or with every other part of its question."""
    return name in answered or whole(name) in answered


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
    missed = _silent(now)
    said = {_failure(e) for e in was.coverage if not e.checked}
    # An unchecked entry about nowhere in particular is the lookup of places failing. One that
    # was there when a source answered did not stop it answering. For a source that has been
    # quiet since, the same failure over again is not news and is still the reason.
    unplaced = [e for e in now.coverage if not e.checked and e.jurisdiction is None]
    blind = {e.kind for e in unplaced if _failure(e) not in said}
    still_blind = {e.kind for e in unplaced}
    asked: dict[str, list[CoverageEntry]] = {}
    for entry in now.coverage:
        asked.setdefault(entry.subject, []).append(entry)

    out: dict[tuple[str, tuple[str, ...]], CoverageEntry] = {}
    before = [(entry, blind) for entry in was.coverage]
    before += [(entry, still_blind) for entry in was.unrenewed]
    for entry, unasked in before:
        here = asked.get(entry.subject, [])
        if _less_heard(entry, here):
            out.setdefault((entry.subject, entry.heard), entry)
            continue
        quiet = tuple(name for name in entry.heard if not _spoke(name, answered))
        if not quiet:
            continue
        in_vain = bool(here) and not any(e.checked and e.answered for e in here)
        if in_vain or entry.kind in unasked or missed & set(quiet) or (unmoved and not here):
            out.setdefault((entry.subject, quiet), _only(entry, quiet))
    return list(out.values())


def _failure(entry: CoverageEntry) -> tuple[str, tuple[str, ...] | str | None]:
    """Which failure an entry is about: by who was silent, and by its words when it names nobody.

    One silence is told in other words when a plan has stopped asking, and at other kilometres of
    a line that goes round something before it."""
    return entry.kind, entry.silent or entry.reason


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
    asked = {e.subject: len(e.heard) for e in was.coverage if e.checked}
    out = []
    for entry in silent:
        place = entry.jurisdiction or entry.source
        some = len(entry.heard) < asked.get(entry.subject, 0)
        who = ", ".join(name.replace(f"{entry.kind}@", "") for name in entry.heard)
        out.append(f"{who} for {place}" if some else place)
    return list(dict.fromkeys(out))


def keep(
    was: ScorerResult,
    old: ScorerResult,
    now: ScorerResult,
    *,
    as_of: datetime,
    route: Route,
    segments: Sequence[Segment],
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
    silent = went_silent(was, now, unmoved=unmoved)
    if not scored(was):
        # Nothing to keep. Who it was still waiting for is still waited for.
        return now.model_copy(update={"unrenewed": silent}) if silent else now
    behind = set() if unmoved else _left_behind(was, now)
    if behind:
        # Said of a whole place, and the line is in it no longer.
        about_here = [
            f for f in old.flags if f.ground_m or not f.sources or not behind >= set(f.sources)
        ]
        old = old.model_copy(update={"flags": about_here})
    if not scored(now):
        if not (old.measurements or old.flags or old.waypoints):
            return now.model_copy(update={"regrounded": old.regrounded, "unrenewed": silent})
        return _retimed(old, _reason(now), route, etas)

    since = old.carried_from or as_of
    held = _Held(now, segments, etas, {entry.kind for entry in silent})
    kept: list[tuple[Flag, Flag]] = []
    flags = list(now.flags)
    for flag in _met_now(old.flags, etas):
        left = held.of(flag)
        if left is None:
            continue
        said_by, ground = left
        flag = _less_the_given(flag, said_by, flags)
        rest = _read_again(flag, said_by, ground, flags, since)
        if rest is not None:
            if not rest:
                continue
            ground = rest
        # The same thing said again by somebody else is one flag, and it is theirs and the
        # silent one's: it goes when both have taken it back.
        for index, other in enumerate(flags):
            if not _one_thing(flag, ground, other):
                continue
            # Unless nobody can say who the old one waits for: a plan stored before flags named
            # their sources. As part of another feed's record it would go when that feed said so,
            # so it is listed beside it until everybody has answered. Such a plan has only the
            # first segment of a closure, and the record that reads the same has all of it.
            if other.about and held.waits_unnamed(flag):
                ground = tuple(joined([*ground, *other.ground_m]))
                continue
            sources = _with(other, said_by)
            whole_of_it = joined([*other.ground_m, *ground]) if flag.about else other.ground_m
            flags[index] = other.model_copy(
                update={"sources": sources, "ground_m": tuple(whole_of_it)}
            )
            ground = () if flag.about or not ground else tuple(without(ground, other.ground_m))
            if not ground:
                break
        else:
            measured = flag.measured_for or since
            home_id = _home(flag, ground, segments)
            stays = flag.model_copy(
                update={
                    "measured_for": measured,
                    "sources": said_by,
                    "ground_m": ground,
                    "segment_id": home_id,
                }
            )
            kept.append((flag, stays))

    # Whoever raised a flag that is still up is waited for, asked this time or not. Named, so
    # that a later pass knows what it is still waiting for.
    waiting = {n for f in (*flags, *(k for _, k in kept)) for n in f.sources if not held.spoke(n)}
    waiting -= {name for entry in silent for name in entry.heard}
    for entry in (*was.coverage, *was.unrenewed):
        if theirs := tuple(name for name in entry.heard if name in waiting):
            silent.append(_only(entry, theirs))
            waiting -= set(theirs)
    if not silent and not kept:
        return now

    marked = {_place(w) for w in now.waypoints}
    stands = [flag for flag, _ in kept]
    places = [
        w
        for w in old.waypoints
        if _place(w) not in marked and _still_marked(w, old, stands, held.kinds)
    ]
    quiet = names_of(silent, was)
    why = f"no answer this time from {', '.join(quiet)}" if quiet else "nothing was read there"
    return now.model_copy(
        update={
            "flags": [*flags, *(flag for _, flag in kept)],
            "waypoints": [*now.waypoints, *_places(places, since, route, etas)],
            "measurements": _filled(now.measurements, old.measurements, held.kinds),
            "unrenewed": silent,
            "not_renewed": why,
        }
    )


def nothing_kept(
    was: ScorerResult,
    old_flags: Sequence[Flag],
    now: ScorerResult,
    *,
    segments: Sequence[Segment],
    etas: Sequence[datetime],
    unmoved: bool,
) -> bool:
    """Whether `keep` would hand `now` back as it is: everything that spoke for `was` has spoken
    again, and no old flag is left standing. `old_flags` are those of `was` on this ground.

    A question asked before the rest of `was` is carried over, which is the dear part. No is
    "ask `keep`", and never wrong.
    """
    if went_silent(was, now, unmoved=unmoved):
        return False
    if not scored(was):
        return True
    if not scored(now):
        return False
    held = _Held(now, segments, etas, set())
    if any(not held.spoke(name) for flag in now.flags for name in flag.sources):
        return False
    return all(held.of(flag) is None for flag in _met_now(old_flags, etas))


def nothing_to_keep(was: ScorerResult, now: ScorerResult, *, unmoved: bool) -> bool:
    """`nothing_kept`, where that is so wherever the old flags now are: everybody who raised one
    has answered again, and there is no ground this pass has no reading of. Finding the ground
    of each on the new line is what a detour's comparison spent its time on (ADR 0129). No is
    "ask `nothing_kept`"."""
    if went_silent(was, now, unmoved=unmoved):
        return False
    if not scored(was):
        return True
    if not scored(now) or now.unread_m:
        return False
    key = READING.get(now.name)
    if key is not None and any(key in m.values and m.values[key] is None for m in now.measurements):
        return False
    answered = heard(now)
    if any(not _spoke(name, answered) for flag in now.flags for name in flag.sources):
        return False
    return all(
        flag.sources and all(_spoke(name, answered) for name in flag.sources) for flag in was.flags
    )


def _left_behind(was: ScorerResult, now: ScorerResult) -> set[str]:
    """Who answered only for places the line has left, so is not asked and never will be.

    A flag on ground goes when the line leaves that ground. One about a whole city has none, and
    waiting for the city to take it back would be waiting for good. Nobody is left behind while
    the lookup that says whose ground this is has not answered, and nobody `now` names: a state's
    feed asked for another of its cities still speaks for the state.
    """
    unplaced = {e.kind for e in now.coverage if not e.checked and e.jurisdiction is None}
    here = {(e.kind, e.jurisdiction) for e in now.coverage}
    named = heard(now) | _silent(now)
    places: dict[str, set[tuple[str, str | None]]] = {}
    for entry in (*was.coverage, *was.unrenewed):
        for name in entry.heard:
            places.setdefault(name, set()).add((entry.kind, entry.jurisdiction))
    return {
        name
        for name, where in places.items()
        if name not in named
        and not any(place is None or kind in unplaced for kind, place in where)
        and not where & here
    }


class _Held:
    """What a new pass leaves standing of an old flag: who still says it, and on what ground."""

    def __init__(
        self,
        now: ScorerResult,
        segments: Sequence[Segment],
        etas: Sequence[datetime],
        kinds: set[str],
    ) -> None:
        self.kinds = kinds
        self._etas = etas
        self._answered = heard(now)
        self._extent = {s.id: (s.cum_start_m, s.cum_end_m) for s in segments}
        self._read = now.unread_m
        key = READING.get(now.name)
        #: Ground this pass has no reading of, though its source answered.
        self._unread = self._where(now, lambda values: key in values and values[key] is None)
        self._daylight = self._where(now, lambda values: values.get("dark_fraction") == 0)

    def _where(self, now: ScorerResult, true_of: Callable[[dict[str, Any]], bool]) -> list[Span]:
        return [
            self._extent[m.segment_id]
            for m in now.measurements
            if m.segment_id in self._extent and true_of(m.values)
        ]

    def spoke(self, name: str) -> bool:
        return _spoke(name, self._answered)

    def waits_unnamed(self, flag: Flag) -> bool:
        """Whether a flag that does not say who raised it may be from somebody silent."""
        return not flag.sources and _could_be(flag.reason_code, self.kinds)

    def of(self, flag: Flag) -> tuple[tuple[str, ...], Ground] | None:
        """`(who still says it, all it is still about)`, or `None` when it is settled."""
        ground = flag.ground_m
        if not ground and flag.segment_id in self._extent:
            ground = (self._extent[flag.segment_id],)
        quiet = tuple(name for name in flag.sources if not self.spoke(name))
        waits = bool(quiet) or self.waits_unnamed(flag)
        # A record is up while any one publisher says so, so each that has taken it back is
        # off it. What was read from two layers together was said by neither alone, and is
        # settled only by both in one pass.
        said_by = quiet if quiet and flag.about else flag.sources
        if not waits:
            unread = [*self._unread, *self._blank(flag.reason_code)]
            ground = _more_than_rounding(ground, unread)
            if not ground:
                return None
        if flag.reason_code == "seasonal_snow" and _no_snow(self._etas):
            return None
        if flag.reason_code == "unlit_in_darkness":
            # No street is unlit in darkness at noon, whoever does not say how it is lit.
            ground = tuple(without(ground, self._daylight))
            if not ground:
                return None
        return said_by, ground

    def _blank(self, code: str) -> list[Span]:
        kinds = _READ_FROM.get(code, tuple(self._read))
        return [span for kind in kinds for span in self._read.get(kind, ())]


def _more_than_rounding(ground: Ground, unread: Sequence[Span]) -> Ground:
    """What of `ground` is in `unread`, without what is only the rounding between the two.

    A flag on ground that was read touches the unread stretch beside it, and by 2e-13 m it was in
    it: a first plan said that a flag was kept from an earlier one (review #145).
    """
    return tuple(
        (a, b)
        for start, end in ground
        for a, b in shared([(start, end)], unread)
        if b - a >= min(LEFT_M, (end - start) / 2.0)
    )


def _read_again(
    flag: Flag, said_by: tuple[str, ...], ground: Ground, flags: list[Flag], since: datetime
) -> Ground | None:
    """What is left to say of a published thing that somebody else has given again in this pass.

    `None` when it was not given again, and then all of it is. What was read now was read for the
    whole of this line and at these hours, which is what the silent source's own copy would have
    said. So the flag just raised stands, wherever on the line it is, and only waits for the
    silent one too. Kept beside it, one closure was two: the city's on one side of a detour and
    the state's on the other (ADR 0092).

    How many flags one thing is, is up to its scorer. A closure and a warning are one, by their
    whole content. A trail notice is one, and its pieces may be drawn by several. A gate's rules
    are one at each place the line comes to them, and another agency's rule can open it at one
    and not at the next, so there it is asked place by place.
    """
    from longrun.core.scorers.closures import CLOSED_ON_LINE

    if not flag.about:
        return None
    things = _things(flag)
    gate = flag.scorer == "access_hours"
    same = [
        i
        for i, each in enumerate(flags)
        if each.scorer == flag.scorer
        and each.about
        and not things.isdisjoint(_things(each))
        and (not gate or (each.reason_code == flag.reason_code and shared(ground, each.ground_m)))
    ]
    if more := things - {thing for i in same for thing in _things(flags[i])}:
        note = next((i for i in same if flags[i].reason_code == _POINTS), None)
        if note is None:
            return None
        flags[note] = _one_note(flag, flags[note], more, ground, said_by, since)
        return ()
    rest: Ground = ()
    if gate or flag.scorer == "trail_status":
        now = [span for i in same for span in flags[i].ground_m]
        rest = tuple(span for span in without(ground, now) if span[1] - span[0] >= LEFT_M)
    for i in same:
        again = flags[i].model_copy(update={"sources": _with(flags[i], said_by)})
        if flag.kind is FlagKind.HARD and again.reason_code == CLOSED_ON_LINE:
            # Shut there on both words, and only the silent one's may fail a route.
            here = {key: getattr(again, key) for key in ("segment_id", "ground_m", "sources")}
            again = flag.model_copy(update={**here, "measured_for": flag.measured_for or since})
        flags[i] = again
    if rest and not gate:
        whole_of_it = tuple(joined([*flags[same[0]].ground_m, *rest]))
        flags[same[0]] = flags[same[0]].model_copy(update={"ground_m": whole_of_it})
        return ()
    return rest


def _less_the_given(flag: Flag, said_by: tuple[str, ...], flags: list[Flag]) -> Flag:
    """A kept note on several points, without those that have a flag of their own now.

    A detour can bring one of them near enough for that. The note goes on about the others, and the
    new flag waits for the silent source as well, which may have been one that gave this point.
    """
    if flag.reason_code != _POINTS:
        return flag
    from longrun.core.scorers.closures import ONE_POINT, of_several

    things = _things(flag)
    given = [
        i
        for i, each in enumerate(flags)
        if each.scorer == flag.scorer and each.reason_code != _POINTS and each.about in things
    ]
    left = things - {flags[i].about or "" for i in given}
    if not given or not left:
        return flag
    detail = flag.detail or ""
    if any((flags[i].detail or "").startswith(detail.partition(ONE_POINT)[0]) for i in given):
        # A note names the nearest of its points only, and that is the one given now.
        detail = f"another closure{ONE_POINT}; an earlier reading had it, and not by name)"
    for i in given:
        flags[i] = flags[i].model_copy(update={"sources": _with(flags[i], said_by)})
    left_of_it = {"about": "+".join(sorted(left)), "detail": of_several(detail, len(left))}
    return flag.model_copy(update=left_of_it)


def _things(flag: Flag) -> set[str]:
    """The records a flag is about: one, but for a note on several points near a street."""
    if flag.reason_code == _POINTS:
        return set((flag.about or "").split("+"))
    return {flag.about or ""}


def _one_note(
    was: Flag, now: Flag, more: set[str], ground: Ground, said_by: tuple[str, ...], since: datetime
) -> Flag:
    """A note on some points, some of them given again, and the note they were given in.

    A stretch has one note on all the points near it, whoever gave them. `more` is what only the
    old one is about. It is the old one's words when that has all of them, and the new one's with
    the others counted when it does not.
    """
    from longrun.core.scorers.closures import of_several

    things = _things(now) | more
    whole = things == _things(was)
    return now.model_copy(
        update={
            "detail": was.detail if whole else of_several(now.detail or "", len(things)),
            "measured_for": (was.measured_for or since) if whole else now.measured_for,
            "severity": max(was.severity, now.severity),
            "ground_m": tuple(joined([*now.ground_m, *ground])),
            "sources": _with(now, said_by),
            "about": "+".join(sorted(things)),
        }
    )


def _with(flag: Flag, said_by: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(dict.fromkeys((*flag.sources, *said_by)))


def _one_thing(flag: Flag, ground: Ground, other: Flag) -> bool:
    """Whether a flag still standing and one just raised are about the same thing.

    A published record that says which it is has been asked about already (`_read_again`). What
    is read from a map has no name, and two of one kind on one piece of ground are the one thing.
    """
    if flag.scorer != other.scorer or flag.reason_code != other.reason_code:
        return False
    if flag.about and other.about:
        return False
    if flag.about or other.about or flag.scorer in _RECORDS or not ground:
        # Stored before a record said which it was: the same only when it reads the same.
        return flag.detail == other.detail and _meet(ground, other.ground_m)
    return _meet(ground, other.ground_m)


def _meet(some: Ground, other: Ground) -> bool:
    if not some or not other:
        return not some and not other
    size = min(sum(b - a for a, b in some), sum(b - a for a, b in other))
    both = shared(some, other)
    return bool(both) and sum(b - a for a, b in both) >= min(LEFT_M, size / 2.0)


def _home(flag: Flag, ground: Ground, segments: Sequence[Segment]) -> str:
    """The segment a flag is listed under: its own while any of its ground is there."""
    own = next((s for s in segments if s.id == flag.segment_id), None)
    if own is None or not ground or shared(ground, [(own.cum_start_m, own.cum_end_m)]):
        return flag.segment_id
    return home(ground[:1], segments).id


def _could_be(code: str, kinds: set[str]) -> bool:
    return bool(kinds) and (code not in _READ_FROM or not kinds.isdisjoint(_READ_FROM[code]))


#: The scorers whose flags are somebody's records, of which one place can have several.
_RECORDS = frozenset({"closures", "trail_status", "access_hours"})


def marks(waypoint: PlanWaypoint, flags: Sequence[Flag]) -> Flag | None:
    """The flag a place on the map was marked for, or `None` for a place that is no hazard.

    A mark has its flag's code on it, and of several with that code it is the nearest one's.
    """
    of_kind = [f for f in flags if f.reason_code in (waypoint.label, waypoint.detail)]
    at = waypoint.cum_dist_m
    return min(
        of_kind,
        key=lambda f: min((max(a - at, at - b, 0.0) for a, b in f.ground_m), default=0.0),
        default=None,
    )


def _still_marked(
    waypoint: PlanWaypoint, old: ScorerResult, kept: Sequence[Flag], kinds: set[str]
) -> bool:
    """Whether a place goes on being marked: with the flag that marked it, or its source."""
    flag = marks(waypoint, old.flags)
    if flag is None:
        return _could_be(waypoint.kind, kinds)
    return any(flag is each for each in kept)


def _met_now(flags: Sequence[Flag], etas: Sequence[datetime]) -> list[Flag]:
    """The old flags as they meet the hours of this run: a warning that ends tonight is not one
    for Saturday, and one the first start was clear of may be in force at a later."""
    from longrun.core.scorers.hazards import in_force

    return [now for flag in flags if (now := in_force(flag, etas)) is not None]


def _no_snow(etas: Sequence[datetime]) -> bool:
    from longrun.core.scorers.hazards import SNOW_MONTHS

    return bool(etas) and etas[0].month not in SNOW_MONTHS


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
    old.flags = _met_now(old.flags, etas)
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


__all__ = [
    "READING",
    "attributed",
    "heard",
    "keep",
    "marks",
    "names_of",
    "nothing_kept",
    "renewed",
    "scored",
    "went_silent",
]
