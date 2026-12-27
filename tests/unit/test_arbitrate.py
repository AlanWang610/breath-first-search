"""Position weighting and arbitration (scope 8.2, 8.4).

Hand-built `ScorerResult`s, no router, no store. Arbitration semantics are where this
design is most likely to be wrong, and fake inputs are the cheapest way to find out.
"""

from __future__ import annotations

import itertools
import random
from dataclasses import replace

import pytest

from longrun.core.geo.segments import segment_route
from longrun.core.models.geometry import Route, RoutePoint
from longrun.core.models.measurement import Flag, FlagKind, ScorerResult, SegmentMeasurement, Tier
from longrun.core.models.plan import worth_saying
from longrun.core.plan.arbitrate import (
    TRADEOFF_MARGIN,
    Candidate,
    Distance,
    arbitrate,
    best_of,
    compare,
    gains,
    ground_to_say_m,
    left_for_length,
    rank_flags,
    residual_flags,
    score_candidate,
    scores_better,
    spared_m,
)
from longrun.core.plan.diff import score_deltas
from longrun.core.plan.weighting import (
    FLAT_BY_DEFAULT,
    FLAT_FRACTION,
    HEAT_MAX_WEIGHT,
    MAX_WEIGHT,
    MEASUREMENT_ONLY,
    NEVER_WEIGHTED,
    POSITION_WEIGHTED,
    position_weight,
    weight_for,
    weighted_severity,
    weights_said,
)


def _route(n: int = 101, spacing_m: float = 100.0) -> Route:
    return Route(
        id="r",
        points=[
            RoutePoint(lat=37.77 + i * 0.0009, lon=-122.4, cum_dist_m=i * spacing_m)
            for i in range(n)
        ],
    )


ROUTE = _route()
SEGMENTS = segment_route(ROUTE, max_len_m=1000.0)
TOTAL_M = ROUTE.length_m


def _flag(
    scorer: str,
    segment_id: str,
    tier: Tier,
    kind: FlagKind = FlagKind.SOFT,
    severity: float = 0.5,
) -> Flag:
    return Flag(
        scorer=scorer,
        segment_id=segment_id,
        kind=kind,
        tier=tier,
        severity=severity,
        reason_code="rc",
    )


# --- w(d) shape (scope 8.2) -------------------------------------------------


def test_weight_is_flat_through_the_first_forty_percent() -> None:
    assert position_weight(0.0) == 1.0
    assert position_weight(0.2) == 1.0
    assert position_weight(FLAT_FRACTION) == 1.0


def test_weight_reaches_the_ceiling_at_the_finish() -> None:
    assert position_weight(1.0) == pytest.approx(MAX_WEIGHT)


def test_weight_rises_linearly_after_the_knee() -> None:
    assert position_weight(0.7) == pytest.approx(1.5)


def test_weight_is_continuous_so_the_optimizer_cannot_game_a_step() -> None:
    """Scope 8.2: a stepped weight invites shoving a hostile segment before the step."""
    previous = position_weight(0.0)
    for i in range(1, 1001):
        current = position_weight(i / 1000)
        assert current - previous < 0.01
        previous = current


def test_weight_is_monotonic() -> None:
    values = [position_weight(i / 100) for i in range(101)]
    assert values == sorted(values)


def test_fraction_is_clamped() -> None:
    assert position_weight(-0.5) == 1.0
    assert position_weight(1.5) == pytest.approx(MAX_WEIGHT)


def test_heat_uses_a_lower_ceiling_than_hostility() -> None:
    """The ETA vector already carries time of day; the full ramp would double-count."""
    assert weight_for("heat_stress", 1.0) == pytest.approx(HEAT_MAX_WEIGHT)
    assert weight_for("segment_hostility", 1.0) == pytest.approx(MAX_WEIGHT)


def test_legality_is_never_position_weighted() -> None:
    """An illegal segment is illegal at km 2 and at km 80 (scope 8.2)."""
    assert weight_for("legality", 0.0) == 1.0
    assert weight_for("legality", 1.0) == 1.0
    assert weight_for("hazards", 1.0) == 1.0


def test_unknown_scorer_is_not_weighted() -> None:
    assert weight_for("something_new", 1.0) == 1.0


def test_every_scorer_has_a_declared_weighting() -> None:
    """A scorer in neither collection falls through to 1.0 and *behaves* as never-weighted
    while being documented as neither. `trail_status` did exactly that until M4 - it was
    absent from both, so nobody had decided whether a trail alert compounds with fatigue,
    and the default quietly decided it did not.

    Imported inside the test rather than at module scope because the registry is a dict
    of module *paths* and resolving them is `load_scorer`'s job. Until M5.1 the import had
    a second reason: the list lived in `cli/`, which `core/` may not import (scope 4.1).
    It lives in `core/` now, and this test is one of the three that said otherwise.
    """
    from longrun.core.scorers.registry import SCORERS

    declared = NEVER_WEIGHTED | set(POSITION_WEIGHTED) | MEASUREMENT_ONLY | FLAT_BY_DEFAULT
    undeclared = sorted(name for name in SCORERS if name not in declared)
    assert not undeclared, (
        f"these scorers fall through to the default weight without anyone having chosen "
        f"it: {undeclared}. Put each in NEVER_WEIGHTED, POSITION_WEIGHTED, MEASUREMENT_ONLY "
        f"or FLAT_BY_DEFAULT - the last one is still a decision, just a recorded one."
    )


def test_the_weighting_collections_do_not_overlap() -> None:
    """A name in two of them is a contradiction `weight_for` resolves silently, by order."""
    groups = {
        "never": NEVER_WEIGHTED,
        "position": set(POSITION_WEIGHTED),
        "measurement_only": MEASUREMENT_ONLY,
        "flat_by_default": FLAT_BY_DEFAULT,
    }
    for a, b in ((a, b) for a in groups for b in groups if a < b):
        assert not (groups[a] & groups[b]), f"{a} and {b} both claim {groups[a] & groups[b]}"


def test_measurement_only_scorers_really_emit_no_flags() -> None:
    """The claim `MEASUREMENT_ONLY` makes is checkable, so check it rather than trusting the
    comment: a scorer that grows its first flag must not keep a weighting exemption granted
    on the grounds that it had none."""
    import ast
    from pathlib import Path

    from longrun.core.scorers.registry import SCORERS

    for name in sorted(MEASUREMENT_ONLY):
        module = SCORERS[name]
        path = Path(*module.split(".")).with_suffix(".py")
        source = (Path(__file__).resolve().parents[2] / "src" / path).read_text(encoding="utf-8")
        calls = {
            node.func.id
            for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        }
        assert "Flag" not in calls, (
            f"{name} is listed as MEASUREMENT_ONLY but constructs a Flag; it now needs a "
            f"position weighting decision"
        )


def test_a_trail_alert_compounds_with_fatigue_but_a_closed_road_does_not() -> None:
    """The M4 split, stated as behaviour. Mud at kilometre 80 is worse than mud at
    kilometre 2; a road closed to pedestrians is equally closed at both."""
    assert weight_for("trail_status", 1.0) > weight_for("trail_status", 0.0)
    assert weight_for("closures", 1.0) == 1.0
    assert weight_for("access_hours", 1.0) == 1.0


def test_weighted_severity_grows_with_position() -> None:
    flag = _flag("segment_hostility", "s0", Tier.COMFORT, severity=0.5)
    assert weighted_severity(flag, 0.0) == pytest.approx(0.5)
    assert weighted_severity(flag, 1.0) == pytest.approx(1.0)


# --- ranking ----------------------------------------------------------------


def test_ranking_puts_safety_before_comfort_regardless_of_severity() -> None:
    results = [
        ScorerResult(name="x", flags=[_flag("stop_density", "s00000", Tier.COMFORT, severity=1.0)]),
        ScorerResult(name="y", flags=[_flag("legality", "s00009", Tier.SAFETY, severity=0.01)]),
    ]
    ranked = rank_flags(results, SEGMENTS, TOTAL_M)
    assert ranked[0].flag.tier is Tier.SAFETY


def test_ranking_puts_hard_before_soft_within_a_tier() -> None:
    results = [
        ScorerResult(
            name="x",
            flags=[
                _flag("segment_hostility", "s00000", Tier.SAFETY, FlagKind.SOFT, 0.9),
                _flag("segment_hostility", "s00001", Tier.SAFETY, FlagKind.HARD, 0.1),
            ],
        )
    ]
    ranked = rank_flags(results, SEGMENTS, TOTAL_M)
    assert ranked[0].flag.kind is FlagKind.HARD


def test_a_late_segment_outranks_an_identical_early_one() -> None:
    """The whole point of scope 8.2."""
    results = [
        ScorerResult(
            name="x",
            flags=[
                _flag("segment_hostility", SEGMENTS[0].id, Tier.COMFORT, severity=0.5),
                _flag("segment_hostility", SEGMENTS[-1].id, Tier.COMFORT, severity=0.5),
            ],
        )
    ]
    ranked = rank_flags(results, SEGMENTS, TOTAL_M)
    assert ranked[0].flag.segment_id == SEGMENTS[-1].id
    assert ranked[0].weighted > ranked[1].weighted


def test_locked_segments_are_excluded_from_ranking() -> None:
    """Scope 8.1 step 6: no point proposing a fix the loop may not apply."""
    results = [
        ScorerResult(
            name="x",
            flags=[
                _flag("segment_hostility", SEGMENTS[0].id, Tier.SAFETY),
                _flag("segment_hostility", SEGMENTS[1].id, Tier.SAFETY),
            ],
        )
    ]
    ranked = rank_flags(results, SEGMENTS, TOTAL_M, exclude=frozenset({SEGMENTS[0].id}))
    assert [r.flag.segment_id for r in ranked] == [SEGMENTS[1].id]


def test_ranking_is_stable_across_input_order() -> None:
    """A golden expected.json must not reorder between runs."""
    flags = [
        _flag("segment_hostility", SEGMENTS[i].id, Tier.SAFETY, severity=0.5) for i in range(4)
    ]
    forward = rank_flags([ScorerResult(name="x", flags=flags)], SEGMENTS, TOTAL_M)
    backward = rank_flags([ScorerResult(name="x", flags=list(reversed(flags)))], SEGMENTS, TOTAL_M)
    assert [r.flag.segment_id for r in forward] == [r.flag.segment_id for r in backward]


def test_flag_on_an_unknown_segment_does_not_crash_ranking() -> None:
    results = [ScorerResult(name="x", flags=[_flag("legality", "ghost", Tier.SAFETY)])]
    assert len(rank_flags(results, SEGMENTS, TOTAL_M)) == 1


def test_residual_flags_are_always_listed() -> None:
    """Scope 8.4: a route that could not be improved is not a route without problems."""
    results = [ScorerResult(name="x", flags=[_flag("surface_profile", "s00000", Tier.COMFORT)])]
    assert len(residual_flags(results, SEGMENTS, TOTAL_M)) == 1


# --- comparing alternatives -------------------------------------------------


def _candidate(label: str, flags: list[Flag]) -> object:
    return score_candidate(label, [ScorerResult(name="x", flags=flags)], SEGMENTS, TOTAL_M)


def test_a_hard_safety_flag_loses_to_anything_however_shady() -> None:
    """Scope 8.4: the ordering makes this trade unrepresentable, not merely discouraged."""
    unsafe = _candidate(
        "A", [_flag("segment_hostility", "s00000", Tier.SAFETY, FlagKind.HARD, 0.1)]
    )
    ugly = _candidate(
        "B",
        [_flag("surface_profile", f"s0000{i}", Tier.COMFORT, FlagKind.SOFT, 1.0) for i in range(5)],
    )
    assert compare(unsafe, ugly, segment_id="s00000").winner == "B"


def test_fewer_hard_flags_wins_outright() -> None:
    two = _candidate(
        "A",
        [
            _flag("legality", "s00000", Tier.SAFETY, FlagKind.HARD),
            _flag("legality", "s00001", Tier.SAFETY, FlagKind.HARD),
        ],
    )
    one = _candidate("B", [_flag("legality", "s00000", Tier.SAFETY, FlagKind.HARD)])
    assert compare(two, one, segment_id="s00000").winner == "B"


def test_a_hard_flag_difference_is_never_a_trade_off() -> None:
    """Even a one-flag gap is categorical, not a matter of taste."""
    unsafe = _candidate("A", [_flag("legality", "s00000", Tier.SAFETY, FlagKind.HARD)])
    safe = _candidate("B", [])
    result = compare(unsafe, safe, segment_id="s00000")
    assert result.winner == "B"
    assert result.trade_off is None


def test_a_clear_within_tier_win_is_decided() -> None:
    mild = _candidate("A", [_flag("surface_profile", "s00000", Tier.COMFORT, severity=0.1)])
    severe = _candidate("B", [_flag("surface_profile", "s00000", Tier.COMFORT, severity=0.9)])
    assert compare(mild, severe, segment_id="s00000").winner == "A"


def test_a_close_within_tier_call_is_settled_and_recorded() -> None:
    """Scope 8.4: same-tier conflicts are not resolved silently - and not asked (ADR 0067).

    The tier key still takes the better of the two; the call is kept as a trade-off so the
    sheet says what was passed over.
    """
    a = _candidate("A", [_flag("surface_profile", "s00000", Tier.COMFORT, severity=0.50)])
    b = _candidate("B", [_flag("surface_profile", "s00000", Tier.COMFORT, severity=0.55)])
    result = compare(a, b, segment_id="s00000")
    assert result.winner == "A"
    assert result.close
    assert result.trade_off is not None
    assert result.trade_off.segment_id == "s00000"


def test_the_trade_off_carries_a_human_comparison() -> None:
    a = _candidate("A", [_flag("surface_profile", "s00000", Tier.COMFORT, severity=0.50)])
    b = _candidate("B", [_flag("surface_profile", "s00000", Tier.COMFORT, severity=0.55)])
    result = compare(
        a,
        b,
        segment_id="s00000",
        describe=lambda x, y: "A adds 0.8 km; B is shaded but lacks sidewalk at mile 41",
    )
    assert result.trade_off is not None
    assert "sidewalk" in result.trade_off.comparison


def test_identical_candidates_do_not_record_a_pointless_close_call() -> None:
    flags = [_flag("surface_profile", "s00000", Tier.COMFORT, severity=0.5)]
    result = compare(_candidate("A", flags), _candidate("B", list(flags)), "s00000")
    assert result.winner == "A"
    assert result.trade_off is None


def test_margin_is_configurable() -> None:
    a = _candidate("A", [_flag("surface_profile", "s00000", Tier.COMFORT, severity=0.50)])
    b = _candidate("B", [_flag("surface_profile", "s00000", Tier.COMFORT, severity=0.55)])
    assert not compare(a, b, "s00000", margin=0.0).close
    assert compare(a, b, "s00000", margin=TRADEOFF_MARGIN).close


def test_a_higher_tier_difference_beats_a_close_lower_tier_one() -> None:
    """Physiological separation settles it even if comfort is a coin flip."""
    thirsty = _candidate(
        "A", [_flag("resupply_schedule", "s00000", Tier.PHYSIOLOGICAL, severity=0.8)]
    )
    fine = _candidate("B", [_flag("surface_profile", "s00000", Tier.COMFORT, severity=0.79)])
    assert compare(thirsty, fine, "s00000").winner == "B"


def test_candidate_worst_returns_the_top_flags() -> None:
    flags = [
        _flag("segment_hostility", SEGMENTS[i].id, Tier.COMFORT, severity=0.1 * i)
        for i in range(1, 6)
    ]
    assert len(_candidate("A", flags).worst(3)) == 3


def test_an_empty_route_scores_cleanly() -> None:
    empty = score_candidate("A", [], SEGMENTS, TOTAL_M)
    assert empty.tier_key() == (0.0, 0.0, 0.0, 0.0, 0.0, 0.0)


def test_a_clean_route_beats_a_flagged_one() -> None:
    clean = _candidate("A", [])
    flagged = _candidate("B", [_flag("surface_profile", "s00000", Tier.COMFORT, severity=0.9)])
    assert compare(clean, flagged, "s00000").winner == "A"


# --- arbitrating a field, not a pair ----------------------------------------


def test_a_third_candidate_that_beats_both_is_not_recorded_as_close() -> None:
    """`compare` is pairwise and "close" is a local property, so pairing order decides.

    A and B are within the margin of each other; C beats both outright. Comparing the
    first pair that comes to hand records a close call and never looks at C - the sheet
    would say A was kept over B when a better route was on the table. `tier_key` is a
    total order over the field, so the driver ranks first and compares second.
    """
    a = _candidate("A", [_flag("surface_profile", "s00000", Tier.COMFORT, severity=0.50)])
    b = _candidate("B", [_flag("surface_profile", "s00000", Tier.COMFORT, severity=0.55)])
    c = _candidate("C", [])

    assert compare(a, b, segment_id="s00000").close, "the pair really is a close call"

    outcome = arbitrate([a, b, c], segment_id="s00000")
    assert outcome.winner == "C"
    assert not outcome.close


def test_a_field_whose_best_two_are_close_still_records_the_call() -> None:
    """The driver must not hide a genuine same-tier conflict by ranking it away."""
    a = _candidate("A", [_flag("surface_profile", "s00000", Tier.COMFORT, severity=0.50)])
    b = _candidate("B", [_flag("surface_profile", "s00000", Tier.COMFORT, severity=0.55)])
    worse = _candidate("C", [_flag("surface_profile", "s00000", Tier.COMFORT, FlagKind.HARD, 1.0)])

    outcome = arbitrate([a, b, worse], segment_id="s00000")

    assert outcome.winner == "A"
    assert outcome.close
    assert outcome.trade_off is not None
    assert {outcome.trade_off.option_a, outcome.trade_off.option_b} == {"A", "B"}


def test_arbitration_lists_the_flags_the_winner_still_carries() -> None:
    """Scope 8.4: "residual flags are always listed".

    `Arbitration.residual` has existed since M1 and `compare` never wrote it, so every
    arbitration reported an empty residual - which reads as "nothing is wrong with the
    winner" rather than "nobody looked".
    """
    clean = _candidate("A", [])
    flagged = _candidate("B", [_flag("surface_profile", "s00000", Tier.COMFORT, severity=0.9)])

    assert arbitrate([clean], segment_id="s00000").residual == []
    assert [f.scorer for f in arbitrate([flagged], segment_id="s00000").residual] == [
        "surface_profile"
    ]


def test_arbitrating_nothing_chooses_nothing() -> None:
    """A round that produced no candidates is not a round that chose the original."""
    outcome = arbitrate([], segment_id="s00000")
    assert outcome.winner is None
    assert not outcome.close


# --- what a longer line does to every flag before it (ADR 0128) ---


def _line(length_m: float, *flags: Flag) -> Candidate:
    """These flags, on these segments, on a run that goes on to `length_m`."""
    by_scorer: dict[str, list[Flag]] = {}
    for flag in flags:
        by_scorer.setdefault(flag.scorer, []).append(flag)
    results = [
        ScorerResult(
            name=name,
            flags=by_scorer.get(name, []),
            measurements=[SegmentMeasurement(segment_id=SEGMENTS[0].id, values={"seen": 1})],
        )
        for name in (
            "segment_hostility",
            "crossings",
            "heat_stress",
            "resupply_schedule",
            "stop_density",
        )
    ]
    return score_candidate("x", results, SEGMENTS, length_m)


def test_metres_alone_make_no_line_better() -> None:
    hostile = _flag("segment_hostility", SEGMENTS[-2].id, Tier.SAFETY, FlagKind.HARD)
    line, way = _line(TOTAL_M, hostile), _line(TOTAL_M + 300, hostile)
    assert way.tier_key() < line.tier_key(), "or this test is about nothing"
    assert not gains(way, line, Distance()) and not gains(line, way)


def test_a_tier_nobody_tells_apart_decides_nothing() -> None:
    """More to drink from is lost and stops are gained: what the longer line does to the hostile
    road before both is not a reason to take it."""
    hostile = _flag("segment_hostility", SEGMENTS[-2].id, Tier.SAFETY, FlagKind.HARD)
    dry = _flag("resupply_schedule", SEGMENTS[0].id, Tier.PHYSIOLOGICAL)
    stop = _flag("stop_density", SEGMENTS[0].id, Tier.COMFORT)
    line = _line(TOTAL_M, hostile, stop)
    assert not scores_better(_line(TOTAL_M + 300, hostile, dry), line)
    assert scores_better(_line(TOTAL_M + 300, hostile), line), "a stop fewer is a reason"
    noisy = [_flag("crossings", SEGMENTS[0].id, Tier.COMFORT)] * 3
    assert not scores_better(_line(TOTAL_M + 300, hostile, *noisy), line), "for three crossings"


def test_metres_that_tell_a_higher_tier_apart_do_not_hide_what_a_lower_one_gains() -> None:
    """A way past water near the start of 40 km in Phoenix moved the same hostile road later in the
    run, where it weighs more, and lost to two and a half hours without water for it (ADR 0137)."""
    hostile = _flag("segment_hostility", SEGMENTS[-2].id, Tier.SAFETY, FlagKind.HARD)
    dry = _flag("resupply_schedule", SEGMENTS[0].id, Tier.PHYSIOLOGICAL, FlagKind.HARD)
    line, way = _line(TOTAL_M + 300, hostile, dry), _line(TOTAL_M, hostile)
    assert way.tier_key() > line.tier_key(), "or this test is about nothing"
    assert scores_better(way, line) and not scores_better(line, way)


def test_a_tier_that_is_worse_is_not_made_better_by_metres() -> None:
    hostile = _flag("segment_hostility", SEGMENTS[-2].id, Tier.SAFETY, FlagKind.HARD, 0.9)
    worse = _flag("segment_hostility", SEGMENTS[-2].id, Tier.SAFETY, FlagKind.HARD, 0.91)
    line, way = _line(TOTAL_M, hostile), _line(TOTAL_M + 300, worse)
    assert way.tier_key() < line.tier_key() and not scores_better(way, line)


def test_metres_are_spared_only_where_the_flags_are_the_same() -> None:
    """900 m of highway for 400 is a gain. With one more crossing to get over it is not settled by
    the metres, and with crossings read on one line alone it is not known."""

    def highway(m: float) -> Flag:
        return _flag("segment_hostility", SEGMENTS[-2].id, Tier.SAFETY, FlagKind.HARD).model_copy(
            update={"ground_m": [(SEGMENTS[-2].cum_start_m, SEGMENTS[-2].cum_start_m + m)]}
        )

    crossing = _flag("crossings", SEGMENTS[0].id, Tier.SAFETY, FlagKind.HARD)
    dry = _flag("resupply_schedule", SEGMENTS[0].id, Tier.PHYSIOLOGICAL)
    line = _line(TOTAL_M, highway(900.0))
    assert spared_m(_line(TOTAL_M + 300, highway(400.0)), line) == pytest.approx(500.0)
    assert spared_m(line, _line(TOTAL_M + 300, highway(400.0))) == pytest.approx(-500.0)
    assert spared_m(_line(TOTAL_M + 300, highway(400.0), dry), line) == pytest.approx(500.0)
    assert spared_m(_line(TOTAL_M + 300, highway(400.0), crossing), line) == 0.0
    way = _line(TOTAL_M + 300, highway(400.0))
    unread = [each for each in way.results if each.name != "crossings"]
    assert spared_m(score_candidate("x", unread, SEGMENTS, TOTAL_M + 300), line) == 0.0


# --- of several ways, whatever order they come in (ADR 0128, results/142) ---


def _road(m: float, at: int = -2, severity: float = 0.5) -> Flag:
    here = SEGMENTS[at]
    return _flag("segment_hostility", here.id, Tier.SAFETY, FlagKind.HARD, severity).model_copy(
        update={"ground_m": [(here.cum_start_m, here.cum_start_m + m)]}
    )


def test_a_danger_at_another_place_on_the_run_is_no_reason() -> None:
    """The key has it, by where a flag is along the run. Nothing about the road is any better."""
    early, late = _line(TOTAL_M, _road(200.0, at=0)), _line(TOTAL_M, _road(200.0, at=-1))
    assert early.tier_key() < late.tier_key(), "or this test is about nothing"
    assert not gains(early, late, Distance()) and not gains(late, early, Distance())
    assert gains(_line(TOTAL_M - 300, _road(200.0, at=-1)), early, Distance()), "but its length is"


def test_the_way_taken_does_not_depend_on_the_order_they_come_in() -> None:
    """Fields with a difference in every tier, and with differences near what tells two apart: 0, 40
    and 80 m of road are each like the next, and the first is not like the last."""
    rng = random.Random(143)
    decided = set()
    for _ in range(150):
        distance = Distance(target_m=rng.choice([0.0, TOTAL_M + 400.0]), allowed_m=500.0)
        ways = []
        for n in range(4):
            flags = [_road(300.0 + 40.0 * rng.randrange(5), severity=rng.choice([0.5, 0.503]))]
            flags += [_flag("crossings", SEGMENTS[3].id, Tier.SAFETY)] * rng.randrange(2)
            flags += [_flag("stop_density", SEGMENTS[0].id, Tier.COMFORT)] * rng.randrange(3)
            length_m = TOTAL_M + 40.0 * rng.randrange(20)
            ways.append(_line(length_m, *flags).model_copy(update={"drawn": f"way {n}"}))
        picked = set()
        for order in itertools.permutations(ways):
            named = [
                w.model_copy(update={"label": f"alternative {n}"}) for n, w in enumerate(order)
            ]
            picked.add(best_of(named, distance).drawn)
        assert len(picked) == 1
        best = next(way for way in ways if way.drawn in picked)
        as_good = [w for w in ways if not worth_saying(score_deltas(best.results, w.results))]
        roads = [way.hard_m(Tier.SAFETY) for way in ways]
        if max(roads) - min(roads) <= 50.0:  # else a third may spare what the other has
            assert distance.miss_m(best.length_m) == min(
                distance.miss_m(each.length_m) for each in as_good
            )
        decided.add(len(as_good))
    assert len(decided) > 1, "some are settled by their flags and some by their length"


def test_of_ways_that_gain_the_tiers_come_before_the_length() -> None:
    stop = _flag("stop_density", SEGMENTS[0].id, Tier.COMFORT)
    crossing = _flag("crossings", SEGMENTS[0].id, Tier.SAFETY)
    short = _line(TOTAL_M, _road(300.0), stop)
    quiet = _line(TOTAL_M + 600, _road(300.0))
    assert best_of([short, quiet], Distance()) is quiet, "a stop fewer"
    assert best_of([_line(TOTAL_M, _road(300.0), crossing), short], Distance()) is short
    safer = _line(TOTAL_M + 150, _road(100.0), stop, stop, stop)
    assert best_of([short, safer], Distance()) is safer, "200 m less of such road for 150"
    dear = _line(TOTAL_M + 900, _road(100.0), stop)
    assert best_of([short, dear], Distance()) is short, "and not for 900"
    # The longer line weighs the flag after the change less, and that is all there is to it.
    milder = _line(TOTAL_M, _road(300.0, severity=0.49))
    assert _line(TOTAL_M + 900, _road(300.0)).tier_key() < milder.tier_key()
    assert best_of([_line(TOTAL_M + 900, _road(300.0)), milder], Distance()) is milder


def test_of_ways_with_other_flags_the_count_of_hard_ones_decides_and_then_their_weight() -> None:
    """One scorer is for the one way and one for the other, so neither is simply milder."""
    here = SEGMENTS[0].id
    crossing = _flag("crossings", here, Tier.SAFETY, FlagKind.HARD, 1.0)
    road = _flag("segment_hostility", here, Tier.SAFETY, FlagKind.HARD, 0.3)
    one, two = _line(TOTAL_M + 400, crossing), _line(TOTAL_M, road, road)
    assert best_of([one, two], Distance()) is one
    heavy = _line(TOTAL_M, _flag("crossings", here, Tier.SAFETY, severity=0.5))
    light = _line(TOTAL_M + 400, _flag("segment_hostility", here, Tier.SAFETY, severity=0.4))
    assert best_of([heavy, light], Distance()) is light


def test_the_length_a_run_is_to_have() -> None:
    line, shorter = _line(TOTAL_M), _line(TOTAL_M - 300)
    assert Distance().better(shorter, line) and not Distance().better(line, shorter)
    assert not Distance().better(_line(TOTAL_M - 50), line), "nobody would notice"
    assert not Distance(least_m=TOTAL_M - 200).better(shorter, line)
    assert not Distance(own=True).better(shorter, line)
    asked = Distance(target_m=TOTAL_M, allowed_m=1000.0)
    assert not asked.better(shorter, line), "it is not moved away from what was asked"
    assert not asked.better(line, shorter), "nor made longer, when it is long enough"
    assert asked.better(line, _line(TOTAL_M + 300)), "though what is over may go"
    assert replace(asked, allowed_m=100.0).better(line, shorter), "it was off the distance"
    own = Distance(target_m=TOTAL_M, allowed_m=100.0, own=True)
    assert own.better(line, shorter), "a runner's own line is off the distance they asked for"
    assert not replace(own, allowed_m=1000.0).better(line, shorter)


def test_the_metres_said_are_those_of_the_tier_that_tells_two_lines_apart() -> None:
    hot = _flag("heat_stress", SEGMENTS[0].id, Tier.PHYSIOLOGICAL, FlagKind.HARD)

    def line(road: float, hot_m: float | None, *more: Flag) -> Candidate:
        heat = [] if hot_m is None else [hot.model_copy(update={"ground_m": [(0.0, hot_m)]})]
        return _line(TOTAL_M, _road(road), *heat, *more)

    assert ground_to_say_m(line(600, 100), line(300, 380)) == pytest.approx(300.0)
    assert ground_to_say_m(line(600, None), line(300, 380)) == pytest.approx(300.0)
    assert ground_to_say_m(line(300, 380), line(300, 100)) == pytest.approx(280.0)
    assert ground_to_say_m(line(300, 380), line(300, None)) == 0.0, "a hard flag more says it"
    assert ground_to_say_m(line(600, 100, _road(100.0, at=0)), line(300, 380)) == 0.0
    assert ground_to_say_m(line(340, 100), line(300, 100)) == 0.0
    soft = _flag("crossings", SEGMENTS[0].id, Tier.SAFETY)
    assert ground_to_say_m(line(600, 100, soft), line(300, 100)) == pytest.approx(300.0)


def test_a_way_left_for_its_length_is_said_to_be_where_nothing_else_is() -> None:
    kept, stop = _line(TOTAL_M, _road(300.0)), _flag("stop_density", SEGMENTS[0].id, Tier.COMFORT)
    longer = _line(TOTAL_M + 400, _road(300.0))
    assert left_for_length(longer, kept, Distance()) == "longer"
    assert left_for_length(longer, kept, Distance(target_m=TOTAL_M)) == "distance"
    assert left_for_length(longer, kept, Distance(target_m=TOTAL_M + 400)) == "longer"
    assert left_for_length(kept, longer, Distance(target_m=TOTAL_M)) is None
    alike = _line(TOTAL_M + 40, _road(300.0))
    assert left_for_length(alike, kept, Distance()) is None, "said to be longer, at +0 m"
    assert left_for_length(_line(TOTAL_M + 400, _road(300.0), stop), kept, Distance()) is None
    assert left_for_length(_line(TOTAL_M + 400, _road(500.0)), kept, Distance()) is None
    dear = _line(TOTAL_M + 400, _road(200.0))
    assert left_for_length(dear, kept, Distance()) == "longer", "100 m less road for 400 more"


# --- the runner's own weight (scope 8.4, ADR 0132) --------------------------------------


def _weighed(
    scorer: str,
    reason: str,
    axis: str | None,
    weight: float = 0.0,
    *,
    severity: float = 0.5,
    kind: FlagKind = FlagKind.SOFT,
    tier: Tier = Tier.COMFORT,
    count: int = 1,
) -> ScorerResult:
    """One scorer's flags on the first segments, as judged by an entry of this weight."""
    flags = [
        _flag(scorer, s.id, tier, kind, severity).model_copy(update={"reason_code": reason})
        for s in SEGMENTS[:count]
    ]
    ran = [SegmentMeasurement(segment_id=s.id, values={}) for s in SEGMENTS]
    judged = {} if axis is None else {axis: {"value": 1, "weight": weight}}
    return ScorerResult(name=scorer, flags=flags, measurements=ran, judged_by=judged)


_STOPS = ("stop_density", "stops_per_km_above_tolerance", "stops_tolerance")
_DRY = ("resupply_schedule", "dry_gap_above_tolerance", "water_gap_max_min")


def _line_of(label: str, *results: ScorerResult) -> Candidate:
    return score_candidate(label, results, SEGMENTS, TOTAL_M)


@pytest.mark.parametrize(("weight", "times"), [(0.0, 1.0), (1.0, 2.0), (-0.5, 0.5), (-1.0, 0.0)])
def test_a_soft_flag_counts_by_the_weight_of_the_entry_it_answers_to(
    weight: float, times: float
) -> None:
    made = _line_of("line", _weighed(*_STOPS, weight))
    assert made.tiers[int(Tier.COMFORT)].weighted_sum == pytest.approx(0.5 * times)
    assert [r.flag.severity for r in made.ranked] == [0.5], "what was measured is as it was"


def test_a_weight_cannot_touch_a_hard_flag_or_take_from_a_safety_matter() -> None:
    hard = _weighed(*_DRY, -1.0, kind=FlagKind.HARD, tier=Tier.PHYSIOLOGICAL)
    assert _line_of("line", hard).tier_key()[2:4] == (1.0, 0.5)
    double = _weighed(*_DRY, 1.0, kind=FlagKind.HARD, tier=Tier.PHYSIOLOGICAL)
    assert _line_of("line", double).tier_key()[2:4] == (1.0, 0.5)
    # A file kept by hand can hold what `profile set` refuses.
    less, more = (
        _line_of("line", _weighed(*_DRY, w, tier=Tier.PHYSIOLOGICAL)).tier_key()[3] for w in (-1, 1)
    )
    assert (less, more) == (0.5, 1.0)


def test_a_strength_that_is_in_the_severity_is_not_counted_again() -> None:
    for scorer, reason, axis in (
        ("surface_profile", "sustained_unpaved", "surface"),
        ("sun_exposure", "exposed_against_preference", "sun"),
        ("scenery", "street_against_preference", "scenery_vs_directness"),
        ("grade", "hilly_against_preference", "grade"),
        ("segment_hostility", "place_note", "traffic_tolerance"),
    ):
        made = _line_of("line", _weighed(scorer, reason, axis, 1.0))
        assert made.tiers[int(Tier.COMFORT)].weighted_sum == 0.5, scorer


def test_a_weight_decides_between_two_lines_and_what_is_taken() -> None:
    """Stops on one, a dark stretch on the other: which is better is the runner's to say."""

    def lines(stops: float) -> tuple[Candidate, Candidate]:
        dark = ("lighting", "unlit_in_darkness", "darkness_tolerance")
        with_stops = _line_of("line", _weighed(*_STOPS, stops), _weighed(*dark, count=0))
        with_dark = _line_of(
            "way", _weighed(*_STOPS, stops, count=0), _weighed(*dark, severity=0.7)
        )
        return with_stops, with_dark

    line, way = lines(0.0)
    assert not gains(way, line) and gains(line, way)
    assert arbitrate([line, way], segment_id="s").winner == "line"
    line, way = lines(1.0)
    assert gains(way, line) and not gains(line, way)
    assert arbitrate([line, way], segment_id="s").winner == "way"
    assert best_of([line, way], Distance()).label == "way"


def test_a_flag_that_counts_for_nothing_makes_no_way_better() -> None:
    """Two stops fewer and a few metres more: the metres alone lower every flag before them."""
    other = _weighed("lighting", "unlit_in_darkness", "darkness_tolerance", count=9)
    line = score_candidate("line", [_weighed(*_STOPS, -1.0, count=3), other], SEGMENTS, TOTAL_M)
    way = score_candidate("way", [_weighed(*_STOPS, -1.0), other], SEGMENTS, TOTAL_M + 261)
    assert way.length_m > line.length_m and not gains(way, line)
    counted = [_weighed(*_STOPS, 0.0, count=n) for n in (3, 1)]
    line, way = (_line_of(str(i), each, other) for i, each in enumerate(counted))
    assert gains(way, line), "it would be, if stops counted"
    # They are listed for all that, last (scope 8.4: what is left is always listed).
    results = [_weighed(*_STOPS, -1.0, severity=0.9), _weighed("scenery", "x", None, severity=0.1)]
    assert [f.scorer for f in residual_flags(results, SEGMENTS, TOTAL_M)] == [
        "scenery",
        "stop_density",
    ]


def test_a_shoulder_is_said_and_no_way_is_taken_or_left_for_it() -> None:
    """The road under it is weighed by its traffic already (ADR 0141)."""
    flag = ("surface_profile", "sustained_shoulder_running", None)
    line, way = (_line_of(label, _weighed(*flag, count=n)) for label, n in (("a", 3), ("b", 0)))
    assert not gains(way, line) and not gains(line, way)
    assert line.tier_key() == way.tier_key()
    assert len(residual_flags(line.results, SEGMENTS, TOTAL_M)) == 3, "and each is listed"
    assert weights_said(line.results) is None, "it is no weight of the runner's"
    roadway = ("surface_profile", "sustained_roadway_running", None)
    line, way = (_line_of(label, _weighed(*roadway, count=n)) for label, n in (("a", 1), ("b", 0)))
    assert gains(way, line)


def test_every_entry_has_a_weight_that_counts_or_says_why_it_has_none() -> None:
    from longrun.core.plan.weighting import ANSWERS_TO
    from longrun.core.preferences.store import STATABLE
    from longrun.core.preferences.wording import NO_WEIGHT, WEIGHT_MEANINGS
    from longrun.core.scorers.rests_on import RESTS_ON

    assert set(WEIGHT_MEANINGS) | set(NO_WEIGHT) == set(STATABLE)
    assert not set(WEIGHT_MEANINGS) & set(NO_WEIGHT)
    assert set(ANSWERS_TO.values()) == set(WEIGHT_MEANINGS) - {"surface"}
    for (scorer, _), axis in ANSWERS_TO.items():
        assert axis in RESTS_ON[scorer], "or the result would not hold the weight"
