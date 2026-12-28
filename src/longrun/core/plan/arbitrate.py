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

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Literal

from pydantic import BaseModel, Field

from longrun.core.geo.segments import position_fraction
from longrun.core.models.geometry import Route, Segment
from longrun.core.models.measurement import Flag, FlagKind, ScorerResult, Tier
from longrun.core.models.plan import (
    TOO_SMALL_TO_SAY,
    ScoreDelta,
    TradeOff,
    delta_lines,
    ground_line,
    worth_saying,
)
from longrun.core.plan.diff import not_compared, score_deltas
from longrun.core.plan.lengths import hard_ground, metres
from longrun.core.plan.turns import Turns, more_turns, turns_of
from longrun.core.plan.weighting import as_counted, weighted_severity

#: Within a tier, two candidates closer than this in weighted severity are a close call
#: rather than a win: still settled by the tier key, and recorded so the sheet can say so
#: (ADR 0067). It once decided when the loop stopped to ask, and no real plan ever came
#: within it; what it decides now is only which choices the sheet calls close.
TRADEOFF_MARGIN = 0.15


#: Two lines with this nearly the same length of ground under hard flags are as good for it.
ALIKE_M = 50.0

#: How many turns more or fewer tell two lines apart (ADR 0136). They are counted from the shape
#: of a line. Of two that differ by one or two, the cue sheets had it the other way about in one
#: of five; by three or more, in five of the 231 pairs two people measured.
TURNS_APART = 3
#: What each of them weighs in comfort, past those that tell nothing. From nothing, so that a way
#: one turn over the limit and one just under it are still as close as they are.
TURN_SEVERITY = 0.05
#: And all of them together: half of the least that a bad crossing weighs, or a busy road nobody
#: has run (0.4), so that of two ways, one straighter than the line and one less so, neither is
#: taken at that price.
MOST_FOR_TURNS = 0.2

_TIERS = (Tier.SAFETY, Tier.PHYSIOLOGICAL, Tier.COMFORT)


class RankedFlag(BaseModel):
    """A flag with the position and the runner's own weight applied, ready to sort."""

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
    #: How often it turns, where that was asked.
    turns: Turns | None = Field(default=None, exclude=True, repr=False)
    #: A fingerprint of where it runs, so that two just as good are not told by their label.
    drawn: str = ""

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
                    weighted=weighted_severity(flag, fraction, result.judged_by),
                )
            )

    return sorted(ranked, key=lambda r: r.sort_key)


def score_candidate(
    label: str,
    results: Sequence[ScorerResult],
    segments: Sequence[Segment],
    total_m: float,
    route: Route | None = None,
    against: Candidate | None = None,
) -> Candidate:
    """Reduce a scored route to its per-tier summary.

    `route` is the line itself, for its turns. They weigh in its comfort by how many more it makes
    than the line it is `against`: a number of its own would be one for a line nobody could count.
    """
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
    made = Candidate(
        label=label,
        length_m=total_m,
        tiers=tiers,
        ranked=ranked,
        results=list(results),
        turns=None if route is None else turns_of(route),
    )
    if against is not None:
        tiers[int(Tier.COMFORT)].weighted_sum += sum(
            d.severity for d in _turns_apart(made, against)
        )
    return made


def _turns_apart(way: Candidate, line: Candidate) -> list[ScoreDelta]:
    """The turns `way` makes more or fewer, where they are enough to tell the two apart."""
    more = more_turns(way.turns, line.turns)
    if more is None or abs(more) < TURNS_APART:
        return []
    beyond = abs(more) - TURNS_APART + 1
    severity = round(math.copysign(min(TURN_SEVERITY * beyond, MOST_FOR_TURNS), more), 4)
    return [ScoreDelta(scorer="turns", tier=Tier.COMFORT, turns=more, severity=severity)]


def deltas(way: Candidate, line: Candidate) -> list[ScoreDelta]:
    """Everything measured that differs: `way` less `line`, its flags and then its turns."""
    return [*score_deltas(line.results, way.results), *_turns_apart(way, line)]


def compare(
    a: Candidate,
    b: Candidate,
    segment_id: str,
    describe: Callable[[Candidate, Candidate], str] | None = None,
    margin: float = TRADEOFF_MARGIN,
    settled: bool = False,
) -> Arbitration:
    """Choose between two scored alternatives, and say when it was close.

    The better tier key wins either way. Only when the candidates are separated solely
    within one tier, and by less than `margin`, does the outcome also carry a `TradeOff`:
    the comparison the sheet prints beside the choice (ADR 0067). Nothing is handed back to
    the runner. `settled` says that `a` was chosen already, and leaves only the record.
    """
    key_a, key_b = a.tier_key(), b.tier_key()

    # Identical scores: pick deterministically; there is no gap to report.
    if key_a == key_b:
        return _outcome(winner=a.label, ranked=a.ranked)

    decisive = _first_difference(key_a, key_b)
    if decisive is None or not _is_close(key_a, key_b, decisive, margin):
        winner = a if settled or key_a < key_b else b
        return _outcome(winner=winner.label, ranked=winner.ranked)

    winner, other = (a, b) if settled or key_a < key_b else (b, a)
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
    taken: str | None = None,
) -> Arbitration:
    """Choose among any number of scored candidates - scope 8.1 step 6's decision.

    `compare` is pairwise, and `_is_close` is a **local** property: A and B may be close
    enough to be a trade-off while A beats C outright. So comparing a field of four in
    arbitrary pairs gives an answer - and a record of whether it was close - that depends on
    the pairing order.

    `Candidate.tier_key()` is a total order over the whole field and settles it. `compare`
    then does the one job it was written for: deciding whether the best two were close
    enough that the sheet should say so. Ties break on the label, so a golden cannot reorder
    between runs. `taken` is the label of the one that was chosen already (`best_of`); what is
    left to say is how close the next one was.
    """
    if not candidates:
        return Arbitration()
    ordered = sorted(candidates, key=lambda c: (c.label != taken, c.tier_key(), c.label))
    if len(ordered) == 1:
        return _outcome(winner=ordered[0].label, ranked=ordered[0].ranked)
    return compare(ordered[0], ordered[1], segment_id, describe, margin, settled=taken is not None)


@dataclass(frozen=True)
class Distance:
    """How long a run is to be, for ways that nothing measured tells apart (ADR 0128)."""

    #: The distance asked for and how far off it the run may be. Nought where none was.
    target_m: float = 0.0
    allowed_m: float = 0.0
    #: The shortest it may get where no distance was asked for.
    least_m: float = 0.0
    #: Whether the line is the runner's own, which is not moved for its length alone.
    own: bool = False

    def miss_m(self, length_m: float) -> float:
        """What is wrong with a length: metres off the target, or all of them without one."""
        return abs(length_m - self.target_m) if self.target_m else length_m

    def better(self, way: Candidate, line: Candidate) -> bool:
        if self.miss_m(line.length_m) - self.miss_m(way.length_m) <= ALIKE_M:
            return False
        if self.target_m and self.miss_m(line.length_m) > self.allowed_m:
            return True
        if self.target_m:
            # As long as was asked for already: no metres are added for nothing but metres.
            return not self.own and way.length_m < line.length_m
        return not self.own and way.length_m >= self.least_m


def gains(way: Candidate, line: Candidate, distance: Distance | None = None) -> bool:
    """Whether `way` has something for it, and so may be taken instead of `line` (ADR 0128).

    It scores better; or it spares dangerous road under the same flags, for no more metres than
    that road is long; or nothing at all is against it and `distance` says its length is better.
    """
    if scores_better(way, line):
        return True
    spared = spared_m(way, line)
    if spared > 0 and way.length_m - line.length_m <= spared:
        return True
    return distance is not None and distance.better(way, line) and _nothing_against(way, line)


def best_of(ways: Sequence[Candidate], distance: Distance) -> Candidate:
    """The one to take of several that gain something, whatever order they come in.

    "Not told apart" does not carry from one pair to the next, so nothing here goes from pair to
    pair. Tier by tier, those go out that have a hard flag more, that another is milder than, that
    are told apart from the lightest, or whose dangerous road another spares for no more metres
    than it is long. What is left is as good, and the best length of it wins. Never the tier key,
    which a line's length alone moves.
    """

    def last(each: Candidate) -> tuple[float, str, str]:
        return distance.miss_m(each.length_m), each.drawn, each.label

    left = list(ways)
    for at, tier in enumerate(_TIERS):
        fewest = min(each.tier_key()[2 * at] for each in left)
        left = [each for each in left if each.tier_key()[2 * at] == fewest]
        left = _without_worse(left, partial(_milder, tier=tier))
        lightest = min(left, key=lambda each: (each.tier_key()[2 * at + 1], last(each)))
        left = [each for each in left if not _flags_apart(each, lightest, tier)]
        left = _without_worse(left, partial(_spares_road, tier=tier))
    return min(left, key=last)


def _without_worse(
    ways: list[Candidate], beats: Callable[[Candidate, Candidate], bool]
) -> list[Candidate]:
    """Those that no other beats. All of them, should each be beaten by another."""
    return [each for each in ways if not any(beats(other, each) for other in ways)] or ways


def _flags_apart(way: Candidate, line: Candidate, tier: Tier) -> list[ScoreDelta]:
    """What a sheet would say of the flags of one tier: `way` less `line`."""
    return [each for each in worth_saying(_moved(line, way)) if each.tier == tier]


def _moved(kept: Candidate, other: Candidate) -> list[ScoreDelta]:
    """`deltas`, with each flag as much as the runner has it count."""
    counted = score_deltas(as_counted(kept.results), as_counted(other.results))
    return [*counted, *_turns_apart(other, kept)]


def _milder(way: Candidate, line: Candidate, tier: Tier) -> bool:
    """Whether every scorer of the tier that tells them apart is for `way`."""
    moved = [d for d in _moved(line, way) if d.tier == tier]
    return bool(worth_saying(moved)) and all(max(d.hard, d.soft, d.severity) <= 0 for d in moved)


def _spares_road(way: Candidate, line: Candidate, tier: Tier) -> bool:
    spared = line.hard_m(tier) - way.hard_m(tier)
    return spared > ALIKE_M and way.length_m - line.length_m <= spared


def _nothing_against(way: Candidate, line: Candidate) -> bool:
    if not_compared(line.results, way.results):
        return False
    said = worth_saying(_moved(line, way))
    return all(max(d.hard, d.soft) <= 0 and d.severity < TOO_SMALL_TO_SAY for d in said) and all(
        way.hard_m(tier) - line.hard_m(tier) <= ALIKE_M for tier in _TIERS
    )


def scores_better(way: Candidate, line: Candidate) -> bool:
    """Whether `way` is the better by the first tier that something measured tells them apart in.

    A flag weighs by where it is along the run, as a share of the whole (scope 8.2). So any metres
    added near the finish make every flag before them weigh less, and a way with the same flags as
    the line scored a hair better for being longer: 261 m on an 82 km loop, for nothing (ADR 0128).
    Metres added early do the opposite to every flag after them, and that is no more a reason
    against a way than the other is one for it (ADR 0137).
    The first tier that tells the two apart decides, and has to have something for the way: a flag
    fewer or milder, or less ground under a hard one, which a count of flags does not show.
    """
    tier = decided_by(way, line)
    if tier is None:
        return False
    key = slice(2 * _TIERS.index(tier), 2 * _TIERS.index(tier) + 2)
    return way.tier_key()[key] < line.tier_key()[key] and (
        line.hard_m(tier) - way.hard_m(tier) > ALIKE_M
        or any(min(d.hard, d.soft, d.severity) < 0 for d in _flags_apart(way, line, tier))
    )


def decided_by(way: Candidate, line: Candidate) -> Tier | None:
    """The first tier that tells two lines apart, by its flags or by the ground under its hard
    ones."""
    apart = (
        tier
        for tier in _TIERS
        if _flags_apart(way, line, tier) or abs(way.hard_m(tier) - line.hard_m(tier)) > ALIKE_M
    )
    return next(apart, None)


def spared_m(way: Candidate, line: Candidate) -> float:
    """Metres under a hard flag that `way` takes off the run where the flags do not show it, or
    below zero those it adds. Nought where flags decide.

    By the tiers, like everything else: an hour's water a little further off, which is all a longer
    way may change below them, does not outweigh a highway.
    """
    tier = decided_by(way, line)
    if tier is None or not_compared(line.results, way.results) or _flags_apart(way, line, tier):
        return 0.0
    return line.hard_m(tier) - way.hard_m(tier)


def ground_to_say_m(other: Candidate, kept: Candidate) -> float:
    """Metres under hard flags that `other` has more, or fewer, than `kept` in the tier that tells
    them apart. Nought where its count of hard flags moved, which says it, or they are alike.

    Of that tier alone: 300 m of highway less and 280 m of hot road more are not 20 m less.
    """
    tier = decided_by(other, kept)
    if tier is None or other.tiers[int(tier)].hard_count != kept.tiers[int(tier)].hard_count:
        return 0.0
    more = other.hard_m(tier) - kept.hard_m(tier)
    return more if abs(more) > ALIKE_M else 0.0


def left_for_length(
    other: Candidate, kept: Candidate, distance: Distance
) -> Literal["distance", "longer"] | None:
    """Why `other` was left for `kept`, where its length is all there is against it."""
    said = worth_saying(_moved(kept, other))
    if any(max(d.hard, d.soft, d.severity) > 0 for d in said) or ground_to_say_m(other, kept) > 0:
        return None
    if abs(other.length_m - kept.length_m) <= ALIKE_M:
        return None
    if distance.miss_m(other.length_m) - distance.miss_m(kept.length_m) <= 0:
        # Nearer to the distance asked for, which the line kept is near enough to.
        return "longer" if distance.target_m and other.length_m > kept.length_m else None
    return "distance" if distance.target_m else "longer"


def in_numbers(kept: Candidate, other: Candidate) -> str:
    """The one-line comparison of scope 8.4 when no model wrote it: what the other line costs."""
    ground = ground_line(ground_to_say_m(other, kept))
    changes = "; ".join([*ground, *delta_lines(deltas(other, kept))])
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
