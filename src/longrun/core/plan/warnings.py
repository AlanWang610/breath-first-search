"""Scope 9's explicit warnings: missing sidewalk data, and jurisdictions nobody checked.

`Plan.warnings` was declared in M1, rendered on both sheets and in the UI, and written by
nothing until M34. Both facts were in the plan all along - an untagged way as a `None` in
`surface_profile`, an unread jurisdiction as a line among forty in the coverage manifest -
and neither is one a runner finds by reading either.

The pacing extrapolation warning is the third the scope names; the pacing model writes that
one itself, in `Plan.pacing_caveats`.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import TYPE_CHECKING

from longrun.core.models.coverage import CoverageManifest
from longrun.core.models.geometry import Route, RoutePoint, Segment
from longrun.core.models.measurement import Flag, FlagKind, ScorerResult
from longrun.core.models.routing import CueSheet
from longrun.core.plan.lengths import SHUT_SCORERS
from longrun.core.plan.unverified import sentences, unverified

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.context import ScorerContext

#: What each jurisdiction-scoped source would have told the runner, in a reader's words.
_ASKED: dict[str, str] = {
    "closures": "road and path closures",
    "trail_status": "trail conditions",
    "access_hours": "opening hours",
}

#: How a request's reading of a clock time as the next day is worded, and found again.
_NEXT_DAY = "is not after the start, so it was taken as"

#: Jurisdictions named before the rest are counted. The coverage section lists them all.
_NAMED = 4


def next_day(arrive_by: datetime) -> str:
    """A limit given as a clock that is before the start: which day it was read as."""
    return f"arrive by {arrive_by:%H:%M} {_NEXT_DAY} {arrive_by:%Y-%m-%d}, the next day"


def less_checked(scorers: Sequence[str], *, edited: bool) -> str:
    """What a new line or a new day lost of what was known (`evidence.unanswered`)."""
    than = "on this line than on the one it replaced" if edited else "this time than before"
    return (
        f"Less was checked {than}: {', '.join(name.replace('_', ' ') for name in scorers)}. A flag "
        f"that went from there may still be true."
    )


def said_of_the_start(warnings: Sequence[str]) -> list[str]:
    """What a stored plan says of how its request was read. No scoring pass can say it again,
    and it is true for as long as the plan starts when it did."""
    return [text for text in warnings if _NEXT_DAY in text]


def explicit_warnings(
    results: Sequence[ScorerResult], segments: Sequence[Segment], coverage: CoverageManifest
) -> list[str]:
    """Everything a runner must be told that no flag can say, because no scorer measured it."""
    return [
        *closed_to_runners(results, segments),
        *private_ends(results, segments),
        *heat_unread(results, segments),
        *_old(results),
        *sentences(unverified(results, segments)),
        *_sidewalks(results, segments),
        *_jurisdictions(coverage, results),
    ]


#: How the line that comes before every other begins. The web page looks for it too.
CLOSED_SAID = "DO NOT RUN THIS LINE AS IT IS."

#: Stretches closer than this are said as one: a ramp's end between two parts of a motorway.
_ONE_STRETCH_M = 200.0

#: Private ground this long at the most, at the very start or finish, may be the runner's own
#: drive. A hotel's or a block of flats' is as long.
_OWN_DRIVE_M = 200.0

#: How far in from there its pieces may be: a drive, the street, and the path across it.
_DRIVE_WITHIN_M = 400.0
_AT_THE_END_M = 25.0
_PRIVATE = frozenset({"access_private", "foot_private"})

#: Shorter than this, kilometres to one place say nothing: "km 0.0 to 0.0".
_IN_METRES_M = 100.0


@dataclass(frozen=True)
class _Shut:
    start_m: float
    end_m: float
    codes: frozenset[str]
    why: tuple[str, ...]
    #: Of it, what is shut: the pieces, and not the street between them.
    shut_m: float


#: How the warning about a plan made offline begins. Every other line is only as good as it is.
OFFLINE_SAID = "MADE OFFLINE:"


def closed_first(warnings: Iterable[str]) -> list[str]:
    """Warnings with how old they are first, then closed ground, whoever added theirs last."""
    first = (OFFLINE_SAID, CLOSED_SAID)

    def place(text: str) -> int:
        return next((at for at, said in enumerate(first) if text.startswith(said)), len(first))

    return sorted(warnings, key=place)


def made_offline(ctx: ScorerContext) -> list[str]:
    """What to say, before anything else, of a plan nobody was asked anything for.

    Its sheet read like one made that hour: closures "checked", no alert in force, and nothing to
    say that the answers were a day old (ADR 0116). A replay of a recording says nothing.
    """
    from longrun.core.data.offline import answers_span, given_when

    if not ctx.from_own_cache:
        return []
    span = answers_span(given_when(ctx))
    return [
        f"{OFFLINE_SAID} from what this machine was told before. "
        + (
            "It has no answer about closures, weather or alerts for this day."
            if span is None
            else f"What it says of closures, weather and alerts was fetched {span}, and what has "
            "changed since is not in it."
        )
    ]


def closed_to_runners(results: Sequence[ScorerResult], segments: Sequence[Segment]) -> list[str]:
    """What to say, before anything else, where the line is on ground nobody may run on.

    A plan for Phoenix kept 3 km of motorway. Its sheet had that in a list of flags and in the
    tenth section, and the terminal had nothing: the distance and the finish time came first.
    """
    shut = [s for s in _shut(results, segments) if not _own_drive(s, segments)]
    if not shut:
        return []
    named = [_place(s.start_m, s.end_m, segments) for s in shut[:_NAMED]]
    if len(shut) > _NAMED:
        named.append(f"{len(shut) - _NAMED} more")
    why = "; ".join(list(dict.fromkeys(each for s in shut for each in s.why))[:_NAMED])
    return [
        f"{CLOSED_SAID} Part of it is closed to people on foot: "
        f"{', '.join(named)}. Why: {why.rstrip('.')}."
    ]


def private_ends(results: Sequence[ScorerResult], segments: Sequence[Segment]) -> list[str]:
    """What to say of a short private way the run starts or finishes on.

    It is the runner's own drive more often than not, and "do not run" on every run from home
    is a warning nobody reads when it is about a motorway.
    """
    return [
        f"This run {'starts' if s.start_m <= _AT_THE_END_M else 'ends'} with "
        f"{max(1, round(s.shut_m))} m on a private way ({'; '.join(s.why)}). That is "
        "fine if it is yours or you may use it. If not, use the street."
        for s in _shut(results, segments)
        if _own_drive(s, segments)
    ]


def _shut(results: Sequence[ScorerResult], segments: Sequence[Segment]) -> list[_Shut]:
    """The stretches nobody may run on, those near each other as one."""
    extent = {s.id: (s.cum_start_m, s.cum_end_m) for s in segments}
    found = sorted(
        (*span, flag.reason_code, _reason(flag))
        for result in results
        if result.name in SHUT_SCORERS
        for flag in result.flags
        if flag.kind is FlagKind.HARD
        for span in (flag.ground_m or [extent.get(flag.segment_id)])
        if span is not None
    )
    out: list[_Shut] = []
    for start, end, code, why in found:
        if out and start - out[-1].end_m <= _ONE_STRETCH_M:
            last = out.pop()
            shut_m = last.shut_m + max(0.0, end - max(start, last.end_m))
            start, end = last.start_m, max(end, last.end_m)
            codes, whys = last.codes | {code}, tuple(dict.fromkeys([*last.why, why]))
        else:
            codes, whys, shut_m = frozenset({code}), (why,), end - start
        out.append(_Shut(start, end, codes, whys, shut_m))
    return out


def _reason(flag: Flag) -> str:
    why = flag.detail or flag.reason_code.replace("_", " ")
    if flag.measured_for is None:
        return why
    return f"{why.rstrip('.')} (as of {flag.measured_for:%Y-%m-%d %H:%M}, {_NOT[:-1]})"


def _own_drive(shut: _Shut, segments: Sequence[Segment]) -> bool:
    at_an_end = (
        shut.start_m <= _AT_THE_END_M or shut.end_m >= segments[-1].cum_end_m - _AT_THE_END_M
    )
    near = shut.end_m - shut.start_m <= _DRIVE_WITHIN_M
    return at_an_end and near and shut.codes <= _PRIVATE and shut.shut_m <= _OWN_DRIVE_M


def _place(start_m: float, end_m: float, segments: Sequence[Segment]) -> str:
    """A stretch as a runner would find it."""
    long_m = end_m - start_m
    if long_m >= _IN_METRES_M:
        return f"km {start_m / 1000:.1f} to {end_m / 1000:.1f}"
    metres = f"{max(1, round(long_m))} m"
    if start_m <= _AT_THE_END_M:
        return f"the first {metres}"
    if end_m >= segments[-1].cum_end_m - _AT_THE_END_M:
        return f"the last {metres}"
    return f"{metres} at km {start_m / 1000:.1f}"


#: What a heat reading is made without, and says so. Neither is why there is no reading.
_HEAT_DOES_WITHOUT = frozenset({"wind", "shade"})


def heat_unread(results: Sequence[ScorerResult], segments: Sequence[Segment]) -> list[str]:
    """What to say, first and in capitals, where nobody read the heat of a run.

    A loop in Phoenix in July had 708 hard heat flags, and none when it began a quarter of an
    hour later: its last hour had no forecast, and that took the rest with it (ADR 0090). A
    sheet with no heat flag on it reads as a cool day.
    """
    heat = next((r for r in results if r.name == "heat_stress"), None)
    if heat is None:
        return []
    read = {m.segment_id for m in heat.measurements if m.values.get("wbgt_c") is not None}
    total_m = sum(s.length_m for s in segments)
    unread_m = sum(s.length_m for s in segments if s.id not in read)
    if unread_m <= 0:
        return []
    why = "; ".join(
        dict.fromkeys(
            e.reason
            for e in heat.coverage
            if not e.checked and e.reason and e.kind not in _HEAT_DOES_WITHOUT
        )
    )
    tail = "No heat flag there means unknown, not cool." + (f" Why: {why}." if why else "")
    if read.isdisjoint(s.id for s in segments):
        return [f"HEAT WAS NOT CHECKED: no weather was read for any of this run. {tail}"]
    return [
        f"HEAT WAS NOT CHECKED on {unread_m / 1000:.1f} of {total_m / 1000:.1f} km: no weather "
        f"was read there. {tail}"
    ]


def no_turns(cues: CueSheet) -> list[str]:
    """What to say where a plan has no turn list. It was in the cue section and in no other
    place, so a runner loaded a course with no turns and met that at the first corner."""
    if cues.checked:
        return []
    return [
        "NO TURN LIST: this plan does not say where to turn, and neither will a watch course made "
        f"from it. Follow the line on the map. Why: {cues.reason or 'none was recorded'}."
    ]


#: How the warning about a day that is over begins, for the terminal to find it.
PAST_SAID = "THIS DATE HAS PASSED:"


def past_day(
    day: date, made_at: datetime | None, place: RoutePoint, again_at: datetime | None = None
) -> list[str]:
    """What to say of a plan for a day that is over where it is run. `made_at` is `None` in a
    replay of a recording, which has no today. A plan made again offline, at `again_at`, was still
    made when it was first."""
    from longrun.core.geo.solar import local_day

    if made_at is None or day >= local_day(again_at or made_at, place.lat, place.lon):
        return []
    made = local_day(made_at, place.lat, place.lon)
    return [
        f"{PAST_SAID} the plan is for {day:%Y-%m-%d} and was made on {made:%Y-%m-%d}. Closures, "
        "trail conditions and weather warnings are what was published on the day it was made, "
        "not what held on the day of the run."
    ]


def kept_line(result: ScorerResult) -> str | None:
    """What of a result is an earlier pass's, from when, and why it was not measured again."""
    if result.not_renewed is None:
        return None
    if result.kept:
        flags = f" with {len(result.flags)} flag(s)" if result.flags else ""
        return (
            f"measured for {result.carried_from:%Y-%m-%d %H:%M}{flags}, {_NOT} {result.not_renewed}"
        )
    codes = Counter(
        f"{f.reason_code} from {f.measured_for:%Y-%m-%d %H:%M}" for f in result.old_flags
    )
    kept = ", ".join(f"{count} {code}" for code, count in codes.items())
    return f"{result.not_renewed}" + (f"; still flagged, {_NOT} {kept}" if kept else "")


_NOT = "not checked again:"


def _old(results: Sequence[ScorerResult]) -> list[str]:
    """Said first: everything else on the sheet reads as if it were about today."""
    old = [r for r in results if r.kept or r.old_flags]
    if not old:
        return []
    names = ", ".join(r.name.replace("_", " ") for r in old)
    flags = sum(len(r.old_flags) for r in old)
    return [
        f"Not everything here was checked for this start. From an earlier one: {names}"
        + (f", with {flags} flag(s) that may or may not still hold" if flags else "")
        + "."
    ]


#: Less than this is "0.0 km" on the sheet.
_SAID_FROM_M = 50.0


def _sidewalks(results: Sequence[ScorerResult], segments: Sequence[Segment]) -> list[str]:
    surface = next((r for r in results if r.name == "surface_profile"), None)
    if surface is None or not surface.measurements:
        return ["Sidewalks were not checked: no way tags were read for this route."]
    lengths = {s.id: s.length_m for s in segments}
    # `on_shoulder` is `None` only on a road whose tags do not settle it; a separated path is
    # `False` and needs no sidewalk. So this counts roads, not every untagged footway.
    unknown_m = sum(
        lengths.get(m.segment_id, 0.0)
        for m in surface.measurements
        if m.segment_id in lengths
        and m.values.get("on_shoulder") is None
        and m.values.get("sidewalk") is None
    )
    total_m = sum(lengths.values())
    if total_m <= 0 or unknown_m < _SAID_FROM_M:
        return []
    return [
        f"Sidewalk data is missing on {unknown_m / 1000:.1f} of {total_m / 1000:.1f} km "
        f"({unknown_m / total_m:.0%}): OpenStreetMap does not say whether those roads have a "
        f"sidewalk. No flag there means unknown, not safe."
    ]


def _jurisdictions(coverage: CoverageManifest, results: Sequence[ScorerResult]) -> list[str]:
    out = []
    # "Nobody checked" is about this pass; what an earlier one found is still on the sheet.
    kept = {r.name for r in results if r.kept}
    for source, asked in _ASKED.items():
        entries = [e for e in coverage.entries if e.source == source]
        answered = {e.jurisdiction for e in entries if e.checked}
        missing = [e for e in entries if not e.checked and e.jurisdiction not in answered]
        if not missing:
            continue
        again = " for this start" if source in kept else ""
        # The id in brackets is for the coverage section; a warning names the place.
        places = sorted({e.jurisdiction.partition(" (")[0] for e in missing if e.jurisdiction})
        if places:
            named = ", ".join(places[:_NAMED])
            rest = f" and {len(places) - _NAMED} more" if len(places) > _NAMED else ""
            out.append(f"Nobody checked {asked} in {named}{rest}{again}. Coverage says why.")
        elif not answered:
            out.append(
                f"Nobody checked {asked} anywhere on this route{again}: {missing[0].reason}."
            )
    return out


def clock_change(route: Route, etas: Sequence[datetime]) -> list[str]:
    """What to know when the clocks change while the run is out.

    Times on a plan are the start plus the time taken, on the clock the run starts by, so the
    sun and the weather are read at the right moment and only the hour printed is out.
    """
    from longrun.core.geo.solar import wall_clock

    if len(etas) < 2:
        return []
    # One place, the start: a long line can cross into another zone, and that is not a clock
    # being changed.
    start, finish = route.points[0], etas[-1]
    wall = wall_clock(etas[0], finish, start.lat, start.lon)
    if wall == finish:
        return []
    way = "forward" if wall > finish else "back"
    return [
        f"The clocks go {way} during this run. Times here are by the clock it starts on: it "
        f"finishes at {wall:%H:%M} by the new one, not {finish:%H:%M}, and an arrive-by time "
        f"is checked against the new one."
    ]


__all__ = [
    "OFFLINE_SAID",
    "PAST_SAID",
    "clock_change",
    "closed_first",
    "closed_to_runners",
    "explicit_warnings",
    "heat_unread",
    "kept_line",
    "less_checked",
    "made_offline",
    "next_day",
    "no_turns",
    "past_day",
    "private_ends",
    "said_of_the_start",
]
