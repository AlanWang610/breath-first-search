"""What a plan could not settle about a supplied line, in the words every surface uses.

A runner's own GPX may be on a prohibited way or on the street beside it, and on a road past
their traffic floor or on the path along it (`scorers.confirm`). There is no flag then, because
a flag moves the line - and so nothing that prints flags, or counts them, would say a word. Each
of those prints this as well.

A gate that the map says is closed and that may be open to people on foot is the third such thing
(ADR 0150).

Read off the measurements rather than stored, so a plan that is refreshed, edited or carried says
what it holds now.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from longrun.core.models.geometry import Segment
from longrun.core.models.measurement import ScorerResult
from longrun.core.models.plan import Plan

#: The key a scorer writes on a measurement, holding the reason code it could not settle.
UNVERIFIED = "unverified"

#: Places named before the rest are counted.
_NAMED = 4

#: What the runner may be on, by the scorer that could not tell.
_MAY_BE_ON: dict[str, str] = {
    "legality": "on a way closed to runners",
    "segment_hostility": "on a road past your traffic floor",
}


@dataclass(frozen=True)
class Unverified:
    """One stretch a scorer could not place."""

    scorer: str
    reason_code: str
    start_m: float
    end_m: float
    segment_ids: tuple[str, ...]
    #: What is said of a gate: its tags, and why nobody can tell from them. Empty for a stretch.
    gate: str = ""

    @property
    def where(self) -> str:
        if self.gate:
            return f"km {self.start_m / 1000:.2f}"
        return f"km {self.start_m / 1000:.2f} to {self.end_m / 1000:.2f}"

    @property
    def line(self) -> str:
        """For a list of one place each, where a flag would have been a line."""
        if self.gate:
            return f"legality, unverified: a gate at {self.where} may be shut to you ({self.gate})"
        return (
            f"{self.scorer.replace('_', ' ')}, unverified: {self.where} may be "
            f"{_MAY_BE_ON.get(self.scorer, 'past a limit')} ({self.reason_code}), or on the way "
            f"beside it"
        )


def unverified(results: Sequence[ScorerResult], segments: Sequence[Segment]) -> list[Unverified]:
    """Every stretch left unsettled, by scorer and then along the line."""
    out: list[Unverified] = []
    for result in results:
        codes = {
            m.segment_id: str(code)
            for m in result.measurements
            if (code := m.values.get(UNVERIFIED)) is not None
        }
        held: Unverified | None = None
        for segment in segments if codes else ():
            code = codes.get(segment.id)
            if held is not None and (code != held.reason_code or segment.cum_start_m > held.end_m):
                out.append(held)
                held = None
            if code is None:
                continue
            held = Unverified(
                scorer=result.name,
                reason_code=code,
                start_m=held.start_m if held else segment.cum_start_m,
                end_m=segment.cum_end_m,
                segment_ids=(*(held.segment_ids if held else ()), segment.id),
            )
        if held is not None:
            out.append(held)
        out += _gates(result)
    return out


def _gates(result: ScorerResult) -> list[Unverified]:
    """The gates on the line that may be shut."""
    return [
        Unverified(
            scorer=result.name,
            reason_code=str(row["reason_code"]),
            start_m=float(row["at_m"] or 0.0),
            end_m=float(row["at_m"] or 0.0),
            segment_ids=(str(row["segment"]),),
            gate=f"{row['tags']} on the map; {row['doubt']}",
        )
        for row in gate_rows(result, "doubt")
    ]


def gate_rows(result: ScorerResult, verdict: str) -> list[dict[str, Any]]:
    """What `legality` measured of the gates it found to be so, in order along the line."""
    return [m.values for m in result.measurements if m.values.get("gate") == verdict]


def places(found: Sequence[Unverified]) -> str:
    """Where, for a sentence: the first few, and how many more."""
    named = ", ".join(each.where for each in found[:_NAMED])
    rest = f" and {len(found) - _NAMED} more" if len(found) > _NAMED else ""
    return named + rest


def sentences(found: Sequence[Unverified]) -> list[str]:
    """One warning per scorer, each with its places, and one for the gates."""
    out = []
    for scorer in dict.fromkeys(each.scorer for each in found if not each.gate):
        mine = [each for each in found if each.scorer == scorer and not each.gate]
        out.append(
            f"Not verified: your line may be {_MAY_BE_ON.get(scorer, 'past a limit')} at "
            f"{places(mine)}, or on the way beside it. The router's match fits it as well, so "
            f"nothing was flagged or moved for it. Look before you run."
        )
    if gates := [each for each in found if each.gate]:
        named = "; ".join(f"{each.where} ({each.gate})" for each in gates[:_NAMED])
        rest = f"; and {len(gates) - _NAMED} more" if len(gates) > _NAMED else ""
        out.append(
            f"Not verified: {len(gates)} gate(s) on your line may be shut to you: {named}{rest}. "
            "Nothing was flagged or moved for it. Look before you run."
        )
    return out


def check_said(found: Sequence[Unverified]) -> str | None:
    """What check 5 says it could not settle, or `None` where there is nothing."""
    ways, gates = ([e for e in found if bool(e.gate) is gate] for gate in (False, True))
    said = [f"the line may be on a prohibited way at {places(ways)}, or beside it"] if ways else []
    said += [f"a gate that may be shut to the runner is at {places(gates)}"] if gates else []
    return "; ".join(said) or None


def unverified_in(plan: Plan) -> list[Unverified]:
    return unverified(plan.results, plan.segments)


__all__ = [
    "UNVERIFIED",
    "Unverified",
    "check_said",
    "gate_rows",
    "places",
    "sentences",
    "unverified",
    "unverified_in",
]
