"""Position weighting and arbitration (scope 8.2, 8.4).

Hand-built `ScorerResult`s, no router, no store. Arbitration semantics are where this
design is most likely to be wrong, and fake inputs are the cheapest way to find out.
"""

from __future__ import annotations

import pytest

from longrun.core.geo.segments import segment_route
from longrun.core.models.geometry import Route, RoutePoint
from longrun.core.models.measurement import Flag, FlagKind, ScorerResult, SegmentMeasurement, Tier
from longrun.core.plan.arbitrate import (
    TRADEOFF_MARGIN,
    Candidate,
    arbitrate,
    compare,
    rank_flags,
    residual_flags,
    same_flags,
    score_candidate,
    scores_better,
    spared_m,
)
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
        for name in ("segment_hostility", "crossings", "stop_density", "resupply_schedule")
    ]
    return score_candidate("x", results, SEGMENTS, length_m)


def test_metres_alone_make_no_line_better() -> None:
    hostile = _flag("segment_hostility", SEGMENTS[-2].id, Tier.SAFETY, FlagKind.HARD)
    line, way = _line(TOTAL_M, hostile), _line(TOTAL_M + 300, hostile)
    assert way.tier_key() < line.tier_key(), "or this test is about nothing"
    assert same_flags(way, line) and not scores_better(way, line)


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
