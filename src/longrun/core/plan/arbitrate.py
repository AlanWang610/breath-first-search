"""Arbitration between routes and between flags (scope 8.4).

Lexicographic by tier — safety, then physiological, then comfort — and only within a tier
does a weighted sum of severity apply. The ordering is the point: no weight a user can
set on shade may outrank a hard hostility flag, so the comparison is structured so that
such a trade is unrepresentable rather than merely discouraged.

The other rule with teeth: **a close call is settled, and said.** When two alternatives
are genuinely close, `compare` still picks one - the better by the tier key - and records a
`TradeOff` beside the choice, so the sheet shows the call was close and what was passed
over. Scope 8.4 had the loop stop there and hand the choice to the runner ("A adds 0.8 km
and a signalized crossing; B is fully shaded but has 600 m without sidewalk at mile 41").
The runner this tool plans for decided it never asks (ADR 0067, 2026-12-20), so the record
is what is left of that rule: nothing close is settled silently.

This module compares *already-scored* candidates and never imports a router, so the whole
of scope 8.4 is testable with hand-built `ScorerResult`s and no routing engine at all.
Proposing the candidates is the loop's job, not arbitration's: until M5.3 this docstring
claimed the module "takes `propose_alternatives` as an injected callback", which described
a parameter that did not exist anywhere in the tree.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from pydantic import BaseModel, Field

from longrun.core.geo.segments import position_fraction
from longrun.core.models.geometry import Segment
from longrun.core.models.measurement import Flag, FlagKind, ScorerResult, Tier
from longrun.core.models.plan import TradeOff, delta_lines, worth_saying
from longrun.core.plan.diff import not_compared, score_deltas
from longrun.core.plan.lengths import hard_ground, metres
from longrun.core.plan.weighting import weighted_severity

#: Within a tier, two candidates closer than this in weighted severity are a close call
#: rather than a win: still settled by the tier key, and recorded so the sheet can say so
#: (ADR 0067). It once decided when the loop stopped to ask, and no real plan ever came
#: within it; what it decides now is only which choices the sheet calls close.
TRADEOFF_MARGIN = 0.15


#: Two lines with this nearly the same length of ground under hard flags are as good for it.
ALIKE_M = 50.0


class RankedFlag(BaseModel):
    """A flag with the position weighting applied, ready to sort."""

    flag: Flag
    fraction: float = Field(ge=0.0, le=1.0)
    weighted: float = Field(ge=0.0)

    @property
    def sort_key(self) -> tuple[int, int, float, str]:
        """Lexicographic: tier first, then hard before soft, then weighted severity.

        The trailing segment id makes the order total, so a golden file cannot reorder
        between runs on ties.
        """
        return (
            int(self.flag.tier),
            -int(self.flag.kind),
            -self.weighted,
            self.flag.segment_id,
        )


class TierScore(BaseModel):
    """One tier's summary for a candidate route."""

    tier: Tier
    hard_count: int = 0
    weighted_sum: float = 0.0
    #: Metres under its hard flags. Not in the key: it is what a count of them does not say.
    hard_m: float = 0.0


class Candidate(BaseModel):
    """A scored route, reduced to what arbitration needs to compare it."""

    label: str
    length_m: float = 0.0
    tiers: dict[int, TierScore] = Field(default_factory=dict)
    ranked: list[RankedFlag] = Field(default_factory=list)
    #: What was measured, so that a scorer which never ran is not read as one that found nothing.
    results: list[ScorerResult] = Field(default_factory=list, exclude=True, repr=False)
    #: What `leaning.costs` says of this line. Never in the key: it only settles a draw.
    leans: dict[str, float] = Field(default_factory=dict)

    def tier_key(self) -> tuple[float, ...]:
        """Comparable lexicographic key: hard failures then weighted sum, per tier.

        Lower is better. Hard counts precede weighted sums within each tier, so a hard
        safety flag can never be offset by any amount of comfort improvement.
        """
        key: list[float] = []
        for tier in (Tier.SAFETY, Tier.PHYSIOLOGICAL, Tier.COMFORT):
            score = self.tiers.get(int(tier), TierScore(tier=tier))
            key.extend((float(score.hard_count), score.weighted_sum))
        return tuple(key)

    def hard_m(self, tier: Tier) -> float:
        score = self.tiers.get(int(tier))
        return 0.0 if score is None else score.hard_m

    def worst(self, n: int = 5) -> list[Flag]:
        return [r.flag for r in self.ranked[:n]]


class Arbitration(BaseModel):
    """The outcome of comparing candidates, or of ranking one route's flags.

    `winner` is set whenever there was a field to choose from: a close call is settled like
    any other comparison (ADR 0067). `trade_off` is the record that it was close.
    """

    winner: str | None = None
    trade_off: TradeOff | None = None
    ranked: list[RankedFlag] = Field(default_factory=list)
    residual: list[Flag] = Field(default_factory=list)

    @property
    def close(self) -> bool:
        """True when the winner won by less than the margin, within one tier."""
        return self.trade_off is not None


def rank_flags(
    results: Sequence[ScorerResult],
    segments: Sequence[Segment],
    total_m: float,
    exclude: frozenset[str] = frozenset(),
) -> list[RankedFlag]:
    """Order every flag across every scorer, worst first.

    `exclude` carries locked segment ids: scope 8.1 step 6 collects worst segments
    "excluding locked ranges", since there is no point proposing a fix the loop is
    forbidden to apply.
    """
    by_id = {s.id: s for s in segments}
    ranked: list[RankedFlag] = []

    for result in results:
        for flag in result.flags:
            if flag.segment_id in exclude:
                continue
            segment = by_id.get(flag.segment_id)
            fraction = position_fraction(segment, total_m) if segment else 0.0
            ranked.append(
                RankedFlag(
                    flag=flag,
                    fraction=fraction,
                    weighted=weighted_severity(flag, fraction),
                )
            )

    return sorted(ranked, key=lambda r: r.sort_key)


def score_candidate(
    label: str,
    results: Sequence[ScorerResult],
    segments: Sequence[Segment],
    total_m: float,
) -> Candidate:
    """Reduce a scored route to its per-tier summary."""
    ranked = rank_flags(results, segments, total_m)
    tiers: dict[int, TierScore] = {
        int(t): TierScore(tier=t) for t in (Tier.SAFETY, Tier.PHYSIOLOGICAL, Tier.COMFORT)
    }
    for item in ranked:
        score = tiers[int(item.flag.tier)]
        score.weighted_sum += item.weighted
        if item.flag.kind is FlagKind.HARD:
            score.hard_count += 1
    for tier in Tier:
        tiers[int(tier)].hard_m = metres(hard_ground(results, segments, tier))
    return Candidate(
        label=label, length_m=total_m, tiers=tiers, ranked=ranked, results=list(results)
    )


def compare(
    a: Candidate,
    b: Candidate,
    segment_id: str,
    describe: Callable[[Candidate, Candidate], str] | None = None,
    margin: float = TRADEOFF_MARGIN,
) -> Arbitration:
    """Choose between two scored alternatives, and say when it was close.

    The better tier key wins either way. Only when the candidates are separated solely
    within one tier, and by less than `margin`, does the outcome also carry a `TradeOff`:
    the comparison the sheet prints beside the choice (ADR 0067). Nothing is handed back to
    the runner.
    """
    key_a, key_b = a.tier_key(), b.tier_key()

    # Identical scores: pick deterministically; there is no gap to report.
    if key_a == key_b:
        return _outcome(winner=a.label, ranked=a.ranked)

    decisive = _first_difference(key_a, key_b)
    if decisive is None or not _is_close(key_a, key_b, decisive, margin):
        winner = a if key_a < key_b else b
        return _outcome(winner=winner.label, ranked=winner.ranked)

    winner, other = (a, b) if key_a < key_b else (b, a)
    comparison = (describe(a, b) if describe else "") or in_numbers(winner, other)
    return _outcome(
        winner=winner.label,
        ranked=winner.ranked,
        trade_off=TradeOff(
            segment_id=segment_id,
            option_a=a.label,
            option_b=b.label,
            comparison=comparison,
        ),
    )


def arbitrate(
    candidates: Sequence[Candidate],
    *,
    segment_id: str,
    describe: Callable[[Candidate, Candidate], str] | None = None,
    margin: float = TRADEOFF_MARGIN,
) -> Arbitration:
    """Choose among any number of scored candidates - scope 8.1 step 6's decision.

    `compare` is pairwise, and `_is_close` is a **local** property: A and B may be close
    enough to be a trade-off while A beats C outright. So comparing a field of four in
    arbitrary pairs gives an answer - and a record of whether it was close - that depends on
    the pairing order.

    `Candidate.tier_key()` is a total order over the whole field and settles it. `compare`
    then does the one job it was written for: deciding whether the best two were close
    enough that the sheet should say so. Ties break on the label, so a golden cannot reorder
    between runs.
    """
    if not candidates:
        return Arbitration()
    ordered = sorted(candidates, key=lambda c: (c.tier_key(), c.label))
    if len(ordered) == 1:
        return _outcome(winner=ordered[0].label, ranked=ordered[0].ranked)
    return compare(ordered[0], ordered[1], segment_id, describe=describe, margin=margin)


def scores_better(way: Candidate, line: Candidate) -> bool:
    """Whether `way` has the lower tier key, and because of something measured on it.

    A flag weighs by where it is along the run, as a share of the whole (scope 8.2). So any metres
    added near the finish make every flag before them weigh less, and a way with the same flags as
    the line scored a hair better for being longer: 261 m on an 82 km loop, for nothing (ADR 0128).
    The first tier that tells the two apart decides, and has to have something for the way: a flag
    fewer or milder, or less ground under a hard one, which a count of flags does not show.
    """
    if way.tier_key() >= line.tier_key():
        return False
    told_apart = worth_saying(score_deltas(line.results, way.results))
    for at, tier in enumerate((Tier.SAFETY, Tier.PHYSIOLOGICAL, Tier.COMFORT)):
        here = [each for each in told_apart if each.tier == tier]
        spared = line.hard_m(tier) - way.hard_m(tier)
        if here or abs(spared) > ALIKE_M:
            key = slice(2 * at, 2 * at + 2)
            return way.tier_key()[key] < line.tier_key()[key] and (
                spared > ALIKE_M or any(min(d.hard, d.soft, d.severity) < 0 for d in here)
            )
    return False


def same_flags(way: Candidate, line: Candidate) -> bool:
    """Whether every scorer looked at both and flags them alike."""
    return not (
        not_compared(line.results, way.results)
        or worth_saying(score_deltas(line.results, way.results))
    )


def spared_m(way: Candidate, line: Candidate) -> float:
    """Metres under a hard flag that `way` takes off the run where the flags do not show it, or
    below zero those it adds. Nought where flags decide.

    By the tiers, like everything else: an hour's water a little further off, which is all a longer
    way may change below them, does not outweigh a highway.
    """
    if not_compared(line.results, way.results):
        return 0.0
    told_apart = {each.tier for each in worth_saying(score_deltas(line.results, way.results))}
    for tier in sorted(Tier):
        spared = line.hard_m(tier) - way.hard_m(tier)
        if tier in told_apart:
            return 0.0
        if abs(spared) > ALIKE_M:
            return spared
    return 0.0


def in_numbers(kept: Candidate, other: Candidate) -> str:
    """The one-line comparison of scope 8.4 when no model wrote it: what the other line costs."""
    changes = "; ".join(delta_lines(score_deltas(kept.results, other.results)))
    said = (
        f"{other.label} is {other.length_m - kept.length_m:+.0f} m against {kept.label}; "
        f"{changes or 'the same flags, at other places on the line'}"
    )
    if apart := not_compared(kept.results, other.results):
        said += f"; not compared, for want of an answer on one of them: {', '.join(apart)}"
    return said


def _outcome(
    *,
    ranked: Sequence[RankedFlag],
    winner: str | None = None,
    trade_off: TradeOff | None = None,
) -> Arbitration:
    """An arbitration that fills the `residual` it declares.

    Scope 8.4: "residual flags are always listed". The field has existed since M1 and
    `compare` never wrote it, so every arbitration reported an empty residual - which
    reads as "nothing is wrong with the winner" rather than "nobody looked".
    """
    return Arbitration(
        winner=winner,
        trade_off=trade_off,
        ranked=list(ranked),
        residual=[item.flag for item in ranked],
    )


def _first_difference(key_a: tuple[float, ...], key_b: tuple[float, ...]) -> int | None:
    """Index of the first differing element of two tier keys."""
    for i, (x, y) in enumerate(zip(key_a, key_b, strict=True)):
        if x != y:
            return i
    return None


def _is_close(
    key_a: tuple[float, ...], key_b: tuple[float, ...], index: int, margin: float
) -> bool:
    """Whether the decisive difference is a narrow one within a single tier.

    A difference in a hard-flag count is never close: those sit at even indices and one
    hard safety failure is categorically worse than none, however small the arithmetic
    gap looks.
    """
    if index % 2 == 0:
        return False
    return abs(key_a[index] - key_b[index]) < margin


def residual_flags(
    results: Sequence[ScorerResult],
    segments: Sequence[Segment],
    total_m: float,
) -> list[Flag]:
    """Every flag that survived, worst first (scope 8.4: "always listed").

    The plan sheet prints these whether or not anything was fixed. A route that could not
    be improved is not a route without problems.
    """
    return [r.flag for r in rank_flags(results, segments, total_m)]
