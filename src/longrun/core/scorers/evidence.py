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

**Sources by their names, and never by what is said of them.** One feed that hangs says so in
other words once a plan has stopped asking it, and compared by those words every way round was
"less checked" than a line that lacked the same feed.

`kept.py` holds the other half of the rule, for one line scored twice: what was measured stays
until something answers again. What a scorer reads, whether it answered, and which source went
quiet are asked there and here with the same functions.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Protocol

from longrun.core.models.measurement import FlagKind, ScorerResult
from longrun.core.scorers.kept import READING, names_of, renewed, scored, went_silent

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.coverage import CoverageEntry
    from longrun.core.models.geometry import Route, Segment

#: The scorers that read the hour or the sun at every step of a line, and what they read. Each
#: could read all of any line, so one read less far is one less checked: a map with no tag for a
#: street has answered, and a forecast that stops half way has not.
ALL_ALONG: dict[str, str] = {
    "heat_stress": "wbgt_c",
    "microclimate": "temp_c",
    "air_quality": "us_aqi",
    "sun_exposure": "shaded_fraction",
}

#: Scorers that raise no flag and that no line or start is chosen by, so one they are silent on
#: looks no better for it (ADR 0090, addendum of 2026-12-27). The temperature has a say in a draw
#: that a remark about sun settles, and is averaged there over the ground that has one. Not
#: `services_along`, whose city lists are what the water is judged by, nor the sweep, which the
#: start is chosen by.
MEASURED_ONLY = frozenset({"air_quality", "microclimate", "crew_points"})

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
    @property
    def etas(self) -> Sequence[datetime]: ...


def unanswered(standing: Line, other: Line) -> list[str]:
    """The scorers that answered for the standing line and not, or not as fully, for the other."""
    theirs = {result.name: result for result in other.results}
    shared = _shared_ground(standing, other)
    return [
        was.name
        for was in standing.results
        if _quieter(was, standing, theirs.get(was.name), other, shared)
    ]


def hiding(standing: Line, other: Line) -> list[str]:
    """Those of `unanswered` whose silence could hide something, so that the other line or start
    may look better than it is."""
    return [name for name in unanswered(standing, other) if name not in MEASURED_ONLY]


def silent_sources(standing: Line, other: Line, names: Collection[str]) -> list[str]:
    """Who gave the other line nothing for these scorers, for a reader: `airnow (aqi forecast)`.

    A scorer has several sources, and one that is silent does not make it silent. Its own name
    where none of them gave it anything, with why, or where it did not run.
    """
    theirs = {result.name: result for result in other.results}
    out: list[str] = []
    for was in standing.results:
        if was.name not in names:
            continue
        now = theirs.get(was.name)
        gone = [] if now is None else _gone(was, now)
        for entry in gone:
            [who], what = names_of([entry], was), entry.kind.replace("_", " ")
            out.append(who if who in (entry.kind, what) else f"{who} ({what})")
        if not gone:
            why = "" if now is None else _why_not(was, now)
            out.append(f"{was.name} ({why})" if why else was.name)
    return list(dict.fromkeys(out))


def _gone(was: ScorerResult, now: ScorerResult) -> list[CoverageEntry]:
    """What answered for the one and not for the other, or says of itself that it stopped short."""
    if gone := went_silent(was.model_copy(update={"unrenewed": []}), now) or now.unrenewed:
        return list(gone)
    before = {(e.source, e.subject) for e in was.coverage if not e.checked}
    return [e for e in now.coverage if not e.checked and (e.source, e.subject) not in before]


def _why_not(was: ScorerResult, now: ScorerResult) -> str:
    """Why a result was kept from the standing line, in its sources' words, less what they said
    of that line too: a key nobody has is no news."""
    old = {part for e in was.coverage if not e.checked for part in _reasons(e.reason)}
    return "; ".join(part for part in _reasons(now.not_renewed) if part not in old)


def _reasons(said: str | None) -> list[str]:
    """The reasons of a list of them, one with a list of its own in brackets left whole."""
    out: list[str] = []
    for part in (said or "").split("; "):
        if out and out[-1].count("(") > out[-1].count(")"):
            out[-1] += f"; {part}"
        else:
            out.append(part)
    return out


def _quieter(
    was: ScorerResult,
    standing: Line,
    now: ScorerResult | None,
    other: Line,
    shared: Sequence[tuple[str, str]],
) -> bool:
    if not scored(was):
        # It may still have looked and had nothing to measure: an all-clear is an answer.
        if not _checked(was):
            return False
        return now is None or not (_checked(now) or renewed(now)) or _lost_a_source(was, now)
    # What was kept for want of an answer is an older pass's, and of the ground both lines run.
    if now is None or not renewed(now):
        return True
    if _rows(was, standing.segments) and not _rows(now, other.segments):
        return True
    if _lost_a_source(was, now):
        return True
    judged = _judged(was, standing, other)
    # The same hour ends both. Counted whole, each metre the standing line runs after it would
    # excuse a metre of the other that a forecast did reach and nobody read.
    together = [*standing.etas[:1]] == [*other.etas[:1]]
    ran = _judged(was, standing, standing) if together else {s.id for s in standing.segments}
    was_on = [segment for segment in standing.segments if segment.id in ran]
    return (
        _lost_a_reading(was, now, [pair for pair in shared if pair[1] in judged])
        or _less_far(was, was_on, now, other.segments, judged)
        or _hidden(was, was_on, now, other.segments, judged, shared)
    )


def _judged(was: ScorerResult, standing: Line, other: Line) -> set[str]:
    """The segments of the other line that something could have read, had it been the first.

    A forecast ends at an hour, for every line. Where it ended on the standing line, what the
    other runs after that hour is no less checked than the first one's end; a longer way round
    was refused for having more of it. That is of two lines begun together: another start that
    is read for less of the run is less checked, for the same reason.
    """
    every = {segment.id for segment in other.segments}
    if was.name not in ALL_ALONG or [*standing.etas[:1]] != [*other.etas[:1]] or not other.etas:
        return every
    read = _given(was)
    last = max((s.end_idx for s in standing.segments if s.id in read), default=None)
    if last is None:
        return set()
    if all(s.end_idx <= last for s in standing.segments):
        return every
    until = standing.etas[min(last, len(standing.etas) - 1)]
    ends = len(other.etas) - 1
    return {s.id for s in other.segments if other.etas[min(s.end_idx, ends)] <= until}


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
    """Whether something that answered was asked again here and gave nothing.

    By name. One that is not asked at all is ground this line does not cross. Whatever else the
    line is flagged for, what only a silent feed publishes is not known of it. What the standing
    line was itself still waiting for is not something it has.
    """
    return bool(went_silent(was.model_copy(update={"unrenewed": []}), now))


def _lost_a_reading(
    was: ScorerResult, now: ScorerResult, shared: Sequence[tuple[str, str]]
) -> bool:
    """Whether ground both lines run was read for the one and not for the other."""
    ours, theirs = _read(was), _read(now)
    return any(mine in ours and yours not in theirs for mine, yours in shared)


def _less_far(
    was: ScorerResult,
    was_on: Sequence[Segment],
    now: ScorerResult,
    now_on: Sequence[Segment],
    judged: Collection[str],
) -> bool:
    """Whether a forecast or a shadow stopped short on more of this line than of the other.

    A shadow read with no confidence did not stop short: the surface model has nothing there,
    for any line and at any time, and a detour that is longer on such ground is as well checked
    as one can be. Ground left when the time was going has no reading at all.
    """
    if was.name not in ALL_ALONG:
        return False

    def unread_m(result: ScorerResult, segments: Sequence[Segment]) -> float:
        read = _given(result)
        return sum(s.length_m for s in segments if s.id not in read)

    ours = unread_m(now, [s for s in now_on if s.id in judged])
    return ours > unread_m(was, was_on) + AS_FAR_M


def _given(result: ScorerResult) -> set[str]:
    """The segments with a reading, whatever confidence is in it."""
    key = ALL_ALONG[result.name]
    return {m.segment_id for m in result.measurements if m.values.get(key) is not None}


def _hidden(
    was: ScorerResult,
    was_on: Sequence[Segment],
    now: ScorerResult,
    now_on: Sequence[Segment],
    judged: Collection[str],
    shared: Sequence[tuple[str, str]],
) -> bool:
    """Whether the hard flags that went could all be on ground nobody could read this time.

    A segment or two of an untagged street does not cost a detour that clears a kilometre of
    highway; a detour whose whole gain is unread ground has shown none. Ground run after the
    forecast ended counts where the standing line was read there in time.
    """
    gone = len(_hard(was)) - len(_hard(now))
    known = _read(was)
    in_time = {theirs for ours, theirs in shared if ours in known}
    asked = [s for s in now_on if s.id in judged or s.id in in_time]
    return 0 < gone <= _unread(now, asked) - _unread(was, was_on)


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


__all__ = ["ALL_ALONG", "MEASURED_ONLY", "Line", "hiding", "silent_sources", "unanswered"]
