"""Whether one scored line may be preferred to another (ADR 0090).

A scorer that got no answer flags nothing, and so does one that looked and found nothing. A
Phoenix loop at noon in July had 693 hard heat flags; a detour scored after Open-Meteo had
stopped answering had none, and was taken for it. So before a line, a detour or a start time
replaces the one that stands, every scorer that answered for the standing one has to have
answered for it too.

`kept.py` holds the other half of the rule, for one line scored twice: what was measured stays
until something answers again.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from longrun.core.models.measurement import FlagKind, ScorerResult

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.coverage import CoverageEntry
    from longrun.core.models.geometry import Segment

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


def unanswered(
    standing: Sequence[ScorerResult],
    standing_on: Sequence[Segment],
    other: Sequence[ScorerResult],
    other_on: Sequence[Segment],
) -> list[str]:
    """The scorers that answered for the standing line and not, or not as fully, for the other."""
    theirs = {result.name: result for result in other}
    return [
        was.name for was in standing if _quieter(was, standing_on, theirs.get(was.name), other_on)
    ]


def _quieter(
    was: ScorerResult,
    was_on: Sequence[Segment],
    now: ScorerResult | None,
    now_on: Sequence[Segment],
) -> bool:
    if not scored(was):
        # It may still have looked and had nothing to measure: an all-clear is an answer.
        return _checked(was) and not (_checked(now) or scored(now))
    if now is None or not scored(now):
        return True
    if _rows(was, was_on) and not _rows(now, now_on):
        return True
    return _lost_a_source(was, now) or _hidden(was, was_on, now, now_on)


def _checked(result: ScorerResult | None) -> bool:
    return result is not None and any(entry.checked for entry in result.coverage)


def _rows(result: ScorerResult, segments: Sequence[Segment]) -> bool:
    """Whether any segment was measured with any confidence; a route total is not one."""
    ids = {segment.id for segment in segments}
    return any(m.segment_id in ids and m.confidence > 0.0 for m in result.measurements)


def _lost_a_source(was: ScorerResult, now: ScorerResult) -> bool:
    """Whether a question that was answered was asked again here, and got nothing.

    One that is not asked at all is ground this line does not cross. Where a jurisdiction has
    several feeds its entry stays checked when one of them fails, and names it: that is a loss
    when there are fewer flags to show for it.
    """
    here: dict[tuple[str, str | None], list[CoverageEntry]] = {}
    for entry in now.coverage:
        here.setdefault((entry.kind, entry.jurisdiction), []).append(entry)
    fewer = len(now.flags) < len(was.flags)
    for entry in was.coverage:
        asked = here.get((entry.kind, entry.jurisdiction))
        if not entry.checked or not asked:
            continue
        if not any(e.checked for e in asked):
            return True
        if (
            fewer
            and entry.jurisdiction is not None
            and any(e.reason and e.reason != entry.reason for e in asked)
        ):
            return True
    return False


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
    key = READING.get(result.name)
    read = {
        m.segment_id
        for m in result.measurements
        if m.confidence > 0.0 and (key is None or m.values.get(key) is not None)
    }
    return sum(1 for segment in segments if segment.id not in read)


__all__ = ["READING", "scored", "unanswered"]
