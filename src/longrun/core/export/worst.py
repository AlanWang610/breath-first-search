"""The worst of one scorer's flags, those on ground that runs on said as one.

`stop_density` flags every segment of a downtown, and the sheet's five lines for it were the same
hundred metres five times over: the second busiest place on the line was never on it.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from longrun.core.models.geometry import Segment
from longrun.core.models.measurement import Flag, ScorerResult


@dataclass(frozen=True)
class Stretch:
    """Segments in a row with one thing the matter, and the worst flag among them."""

    worst: Flag
    ids: tuple[str, ...]

    @property
    def detail(self) -> str:
        """What the worst flag says, and that it is the worst's and not the whole stretch's."""
        said = self.worst.detail or ""
        return f"at its worst {said}" if said and len(self.ids) > 1 else said

    @property
    def label(self) -> str:
        return self.ids[0] if len(self.ids) == 1 else f"{self.ids[0]} to {self.ids[-1]}"


def worst_stretches(result: ScorerResult, segments: Sequence[Segment], n: int = 5) -> list[Stretch]:
    """The n worst, in `ScorerResult.worst`'s order.

    A flag about one thing - a crossing, a closure, a note - is never joined to the next one's:
    it says where that thing is, and two of them are two things.
    """
    at = {segment.id: i for i, segment in enumerate(segments)}
    ordered = result.worst(len(result.flags))
    whole = [f for f in ordered if f.segment_id in at and _of_all(f, segments[at[f.segment_id]])]
    alike: dict[tuple[object, ...], dict[int, Flag]] = {}
    for flag in whole:
        alike.setdefault(_same(flag), {}).setdefault(at[flag.segment_id], flag)
    out: list[Stretch] = []
    told: set[int] = set()
    listed: set[tuple[object, ...]] = set()
    for flag in ordered:
        if id(flag) in told:
            continue
        run = [flag]
        beside = alike.get(_same(flag), {}) if flag.segment_id in at else {}
        if beside.get(at.get(flag.segment_id, -1)) is flag:
            for step in (-1, 1):
                i = at[flag.segment_id] + step
                while i in beside:
                    run.insert(0 if step < 0 else len(run), beside[i])
                    i += step
        told |= {id(each) for each in run}
        ids = tuple(each.segment_id for each in run)
        # One closure in two records, a carriageway each, is the same line of words twice.
        if (words := (ids, _same(flag), flag.detail)) in listed:
            continue
        listed.add(words)
        out.append(Stretch(flag, ids))
        if len(out) == n:
            break
    return out


def _of_all(flag: Flag, segment: Segment) -> bool:
    """Whether a flag is about its whole segment and not about one thing on it."""
    if flag.about is not None:
        return False
    return all(
        abs(start - segment.cum_start_m) < 1.0 and abs(end - segment.cum_end_m) < 1.0
        for start, end in flag.ground_m
    )


def _same(flag: Flag) -> tuple[object, ...]:
    # A runner's note is about its own place, and its words are all it is.
    words = flag.detail if flag.reason_code == "place_note" else None
    return flag.reason_code, flag.kind, flag.tier, flag.measured_for, words


__all__ = ["Stretch", "worst_stretches"]
