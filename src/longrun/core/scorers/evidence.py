"""Whether one scored line may be preferred to another (ADR 0090).

A scorer that got no answer flags nothing, and so does one that looked and found nothing. A
Phoenix loop at noon in July had 693 hard heat flags; a detour scored after Open-Meteo had
stopped answering had none, and was taken for it. So before a line, a detour or a start time
replaces the one that stands, every scorer that answered for the standing one has to have
answered for it too.

**As much of an answer, and not only some.** Compared by how many flags and segments there were
in all, a line could lose a closure and gain ten soft flags, or have a shaded half and an unread
one, and pass. So it is compared source by source, on the ground the two lines share segment by
segment, and by how much of the line a forecast or a shadow reached.

`kept.py` holds the other half of the rule, for one line scored twice: what was measured stays
until something answers again.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import TYPE_CHECKING, Protocol

from longrun.core.models.measurement import FlagKind, ScorerResult

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.coverage import CoverageEntry
    from longrun.core.models.geometry import Route, Segment

#: The reading each scorer flags on. Empty is a segment it could not judge, whatever
#: confidence the row carries: a street the map match missed has no traffic class.
READING: dict[str, str] = {
    "legality": "prohibited",
    "segment_hostility": "lts",
    "surface_profile": "surface_class",
    "crossings": "unsignalized",
    "heat_stress": "wbgt_c",
    "lighting": "lit",
}

#: The scorers that read the hour or the sun at every step of a line, and what they read. Each
#: could read all of any line, so one read less far is one less checked: a map with no tag for a
#: street has answered, and a forecast that stops half way has not.
ALL_ALONG: dict[str, str] = {
    "heat_stress": "wbgt_c",
    "microclimate": "temp_c",
    "air_quality": "us_aqi",
    "sun_exposure": "shaded_fraction",
}

#: Metres of a line that may be read no further than another's: rounding, and not a segment.
AS_FAR_M = 1.0


class Line(Protocol):
    """A line and what its scorers said, which a scored pass and a stored plan both are."""

    @property
    def route(self) -> Route: ...
    @property
    def segments(self) -> Sequence[Segment]: ...
    @property
    def results(self) -> Sequence[ScorerResult]: ...


def scored(result: ScorerResult | None) -> bool:
    """Whether a scorer measured anything, so that no flags means it found nothing.

    One out of time leaves an empty result, and one whose every source was down can leave
    zeros with no coverage entry checked, or a row for every segment and no confidence in any.
    """
    if result is None or not (result.measurements or result.flags):
        return False
    if result.flags:
        return True
    if all(m.confidence == 0.0 for m in result.measurements):
        return False
    return not result.coverage or any(entry.checked for entry in result.coverage)


def unanswered(standing: Line, other: Line) -> list[str]:
    """The scorers that answered for the standing line and not, or not as fully, for the other."""
    theirs = {result.name: result for result in other.results}
    shared = _shared_ground(standing, other)
    return [
        was.name
        for was in standing.results
        if _quieter(was, standing.segments, theirs.get(was.name), other.segments, shared)
    ]


def _quieter(
    was: ScorerResult,
    was_on: Sequence[Segment],
    now: ScorerResult | None,
    now_on: Sequence[Segment],
    shared: Sequence[tuple[str, str]],
) -> bool:
    if not scored(was):
        # It may still have looked and had nothing to measure: an all-clear is an answer.
        return _checked(was) and not (_checked(now) or scored(now))
    if now is None or not scored(now):
        return True
    if _rows(was, was_on) and not _rows(now, now_on):
        return True
    return (
        _lost_a_source(was, now)
        or _lost_a_reading(was, now, shared)
        or _less_far(was, was_on, now, now_on)
        or _hidden(was, was_on, now, now_on)
    )


def _shared_ground(standing: Line, other: Line) -> list[tuple[str, str]]:
    """Each segment of the standing line with the other line's over the same ground.

    By where they begin and end. A detour moves everything after it along the line, and what
    comes after is the same street.
    """

    def places(line: Line) -> dict[tuple[float, ...], list[str]]:
        found: dict[tuple[float, ...], list[str]] = {}
        points = line.route.points
        for segment in line.segments:
            if segment.end_idx >= len(points):
                continue
            a, b = points[segment.start_idx], points[segment.end_idx]
            key = tuple(round(v, 5) for v in (a.lat, a.lon, b.lat, b.lon))
            found.setdefault(key, []).append(segment.id)
        return found

    theirs = places(other)
    return [
        pair
        for key, ours in places(standing).items()
        for pair in zip(ours, theirs.get(key, ()), strict=False)
    ]


def _checked(result: ScorerResult | None) -> bool:
    return result is not None and any(entry.checked for entry in result.coverage)


def _rows(result: ScorerResult, segments: Sequence[Segment]) -> bool:
    """Whether any segment was measured with any confidence; a route total is not one."""
    ids = {segment.id for segment in segments}
    return any(m.segment_id in ids and m.confidence > 0.0 for m in result.measurements)


def _lost_a_source(was: ScorerResult, now: ScorerResult) -> bool:
    """Whether a question that was answered was asked again here, and got nothing, or got less.

    One that is not asked at all is ground this line does not cross. Where a jurisdiction has
    several feeds its entry stays checked when one of them fails, and names it. Whatever else
    the line is flagged for, what only that feed publishes is not known of it.
    """
    here: dict[tuple[str, str | None], list[CoverageEntry]] = {}
    before: dict[tuple[str, str | None], set[str]] = {}
    for entry in now.coverage:
        here.setdefault((entry.kind, entry.jurisdiction), []).append(entry)
    for entry in was.coverage:
        before.setdefault((entry.kind, entry.jurisdiction), set()).update(_said(entry))
    for entry in was.coverage:
        about = (entry.kind, entry.jurisdiction)
        asked = here.get(about)
        if not entry.checked or not asked:
            continue
        if not any(e.checked for e in asked):
            return True
        if entry.jurisdiction is not None and any(_said(e) - before[about] for e in asked):
            return True
    return False


def _said(entry: CoverageEntry) -> set[str]:
    """What an entry says of its sources, one thing at a time: a caveat, or one that failed."""
    return {part for part in re.split(r"; |\. ", entry.reason or "") if part}


def _lost_a_reading(
    was: ScorerResult, now: ScorerResult, shared: Sequence[tuple[str, str]]
) -> bool:
    """Whether ground both lines run was read for the one and not for the other."""
    ours, theirs = _read(was), _read(now)
    return any(mine in ours and yours not in theirs for mine, yours in shared)


def _less_far(
    was: ScorerResult, was_on: Sequence[Segment], now: ScorerResult, now_on: Sequence[Segment]
) -> bool:
    """Whether a forecast or a shadow stopped short on more of this line than of the other.

    A shadow read with no confidence did not stop short: the surface model has nothing there,
    for any line and at any time, and a detour that is longer on such ground is as well checked
    as one can be. Ground left when the time was going has no reading at all.
    """
    key = ALL_ALONG.get(was.name)
    if key is None:
        return False

    def unread_m(result: ScorerResult, segments: Sequence[Segment]) -> float:
        read = {m.segment_id for m in result.measurements if m.values.get(key) is not None}
        return sum(s.length_m for s in segments if s.id not in read)

    return unread_m(now, now_on) > unread_m(was, was_on) + AS_FAR_M


def _hidden(
    was: ScorerResult,
    was_on: Sequence[Segment],
    now: ScorerResult,
    now_on: Sequence[Segment],
) -> bool:
    """Whether the hard flags that went could all be on ground nobody could read this time.

    A segment or two of an untagged street does not cost a detour that clears a kilometre of
    highway; a detour whose whole gain is unread ground has shown none.
    """
    gone = len(_hard(was)) - len(_hard(now))
    return 0 < gone <= _unread(now, now_on) - _unread(was, was_on)


def _hard(result: ScorerResult) -> set[str]:
    return {flag.segment_id for flag in result.flags if flag.kind is FlagKind.HARD}


def _unread(result: ScorerResult, segments: Sequence[Segment]) -> int:
    read = _read(result)
    return sum(1 for segment in segments if segment.id not in read)


def _read(result: ScorerResult) -> set[str]:
    """The segments a scorer had something to go by on."""
    key = READING.get(result.name) or ALL_ALONG.get(result.name)
    return {
        m.segment_id
        for m in result.measurements
        if m.confidence > 0.0 and (key is None or m.values.get(key) is not None)
    }


__all__ = ["ALL_ALONG", "READING", "Line", "scored", "unanswered"]
