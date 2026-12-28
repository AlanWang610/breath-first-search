"""What the plan sheet says beyond a list of flags (scope 9, M34).

Each of these is a scope 9 clause that the sheet either left out or got wrong: what was
tried, what a flag cannot say because nothing measured it, and what a plan was allowed to
spend beside what it spent.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Any

import pytest

from longrun.core.export.sheet_html import render_html
from longrun.core.export.sheet_md import render_markdown
from longrun.core.geo.dem import ElevationProfile
from longrun.core.models.context import DEADLINE_REASON, Budget
from longrun.core.models.coverage import CoverageEntry, CoverageManifest
from longrun.core.models.geometry import LatLon, Route, RoutePoint, Segment
from longrun.core.models.measurement import (
    Flag,
    FlagKind,
    ScorerResult,
    SegmentMeasurement,
    Tier,
)
from longrun.core.models.plan import (
    Alternative,
    Attempt,
    Manifest,
    Observation,
    Plan,
    ScoreDelta,
    delta_lines,
)
from longrun.core.models.request import PlanRequest, TimeConstraints, TimeWindow
from longrun.core.models.verification import CheckResult, VerifyReport
from longrun.core.plan.pipeline import record_spend
from longrun.core.plan.warnings import (
    CHECK_SAID,
    CLOSED_SAID,
    HEAT_SAID,
    OFFLINE_SAID,
    SHUT_SAID,
    closed_first,
    closed_to_runners,
    explicit_warnings,
    with_failed_checks,
)

START = datetime(2026, 3, 15, 7, 30)

SEGMENTS = [
    Segment(
        id=f"s{i:05d}",
        index=i,
        start_idx=i * 5,
        end_idx=i * 5 + 5,
        cum_start_m=i * 500.0,
        length_m=500.0,
    )
    for i in range(4)
]


def _plan(**update: object) -> Plan:
    points = [
        RoutePoint(lat=37.77 + i * 0.0009, lon=-122.4, cum_dist_m=i * 100.0, ele_m=float(i))
        for i in range(21)
    ]
    fields: dict[str, object] = {
        "id": "p1",
        "request": PlanRequest(
            date=date(2026, 3, 15),
            start=LatLon(lat=37.77, lon=-122.4),
            end=LatLon(lat=37.79, lon=-122.4),
        ),
        "route": Route(id="alt-0", points=points),
        "segments": SEGMENTS,
        "etas": [START + timedelta(seconds=36 * i) for i in range(21)],
        **update,
    }
    return Plan(**fields)  # type: ignore[arg-type]


def _surface(*sidewalks: str | None) -> ScorerResult:
    return ScorerResult(
        name="surface_profile",
        measurements=[
            SegmentMeasurement(
                segment_id=s.id,
                values={"sidewalk": side, "on_shoulder": None if side is None else False},
            )
            for s, side in zip(SEGMENTS, sidewalks, strict=True)
        ],
    )


# --- warnings ---------------------------------------------------------------


def test_missing_sidewalk_data_is_a_warning_with_its_length() -> None:
    (warning,) = explicit_warnings(
        [_surface("both", None, None, "left")], SEGMENTS, CoverageManifest()
    )
    assert warning.startswith("Sidewalk data is missing on 1.0 of 2.0 km (50%)")
    assert "unknown, not safe" in warning


def test_a_few_untagged_metres_are_not_said_as_nought_kilometres() -> None:
    short = [SEGMENTS[0].model_copy(update={"length_m": 40.0}), *SEGMENTS[1:]]
    results = [_surface(None, "both", "no", "left")]
    assert explicit_warnings(results, short, CoverageManifest()) == []


def test_a_route_whose_sidewalks_are_all_tagged_warns_of_nothing() -> None:
    results = [_surface("both", "both", "no", "left")]
    assert explicit_warnings(results, SEGMENTS, CoverageManifest()) == []


def _no_sidewalk(*unmapped: bool | None) -> ScorerResult:
    """A road with no sidewalk where it is a bool, and one nobody tagged where it is None."""
    rows = []
    for segment, each in zip(SEGMENTS, unmapped, strict=True):
        values: dict[str, bool | None] = {"sidewalk": None if each is None else False}
        values["on_shoulder"] = None
        rows.append(
            SegmentMeasurement(
                segment_id=segment.id,
                values=values | ({"shoulder_unmapped": True} if each else {}),
            )
        )
    return ScorerResult(name="surface_profile", measurements=rows)


def test_no_sidewalk_and_no_word_of_a_shoulder_is_a_warning_with_its_length() -> None:
    """2.4 km of Powisset Street, `sidewalk=no` and no shoulder tag, said nothing at all."""
    results = [_no_sidewalk(True, True, True, False)]
    [warning] = explicit_warnings(results, SEGMENTS, CoverageManifest())
    assert warning.startswith("Shoulder data is missing on 1.5 of 2.0 km (75%), on roads with no")
    assert "does not say whether they have a shoulder" in warning
    plan = _plan(results=results, warnings=[warning])
    for sheet in (render_markdown(plan), render_html(plan)):
        assert sheet.count(warning) == 1


def test_roads_with_no_sidewalk_and_roads_nobody_tagged_are_each_said_once() -> None:
    warnings = explicit_warnings(
        [_no_sidewalk(True, None, True, None)], SEGMENTS, CoverageManifest()
    )
    assert [text[:41] for text in warnings] == [
        "Sidewalk data is missing on 1.0 of 2.0 km",
        "Shoulder data is missing on 1.0 of 2.0 km",
    ]


def test_a_few_metres_of_it_or_a_plan_from_before_it_was_read_say_nothing() -> None:
    short = [SEGMENTS[0].model_copy(update={"length_m": 40.0}), *SEGMENTS[1:]]
    # Without the reading a road beside its own sidewalk looks the same as one with none.
    results = [_no_sidewalk(True, False, False, False)]
    assert explicit_warnings(results, short, CoverageManifest()) == []


def test_sidewalks_nobody_read_are_said_to_be_unchecked() -> None:
    (warning,) = explicit_warnings([], SEGMENTS, CoverageManifest())
    assert "Sidewalks were not checked" in warning


def test_an_unchecked_jurisdiction_is_named_once_for_what_nobody_asked_it() -> None:
    coverage = CoverageManifest()
    for place, checked in (("Alameda (06001)", False), ("Oakland (0653000)", True)):
        coverage.record(
            CoverageEntry(
                source="closures",
                kind="closures",
                jurisdiction=place,
                checked=checked,
                reason=None if checked else "no adapter",
            )
        )
    warnings = explicit_warnings([_surface("no", "no", "no", "no")], SEGMENTS, coverage)
    assert warnings == ["Nobody checked road and path closures in Alameda. Coverage says why."]


def _heat(*wbgt: float | None) -> ScorerResult:
    return ScorerResult(
        name="heat_stress",
        measurements=[
            SegmentMeasurement(
                segment_id=s.id, values={"wbgt_c": c}, confidence=0.0 if c is None else 0.9
            )
            for s, c in zip(SEGMENTS, wbgt, strict=False)
        ],
        coverage=[
            CoverageEntry(source="nws", kind="forecast", checked=False, reason="no hours then"),
            CoverageEntry(source="forecast", kind="wind", checked=False, reason="some hours calm"),
        ],
    )


@pytest.mark.parametrize(
    ("heat", "said"),
    [
        (_heat(), "HEAT WAS NOT CHECKED: no weather was read for any of this run."),
        (_heat(None, None, None, None), "HEAT WAS NOT CHECKED: no weather"),
        (_heat(20.0, None, 20.0, 20.0), "HEAT WAS NOT CHECKED on 0.5 of 2.0 km"),
        (_heat(20.0, 20.0, 20.0, 20.0), None),
    ],
)
def test_heat_nobody_read_is_said_before_the_flags_and_among_the_warnings(
    heat: ScorerResult, said: str | None
) -> None:
    """A sheet with no heat flag on it reads as a cool day, and 708 of them were missing."""
    warnings = explicit_warnings(
        [heat, _surface("no", "no", "no", "no")], SEGMENTS, CoverageManifest()
    )
    plan = _plan(results=[heat], warnings=warnings)
    for sheet, times in ((render_markdown(plan), 3), (render_html(plan), 2)):
        flags = sheet.partition("Flagged segments")[2]
        if said is None:
            assert "HEAT WAS NOT CHECKED" not in sheet
        else:
            # Before the flags, under Warnings, and on the printed sheet above the distance.
            assert said in flags[:200] and sheet.count("HEAT WAS NOT CHECKED") == times
            assert "unknown, not cool" in flags and "no hours then" in flags
            assert "some hours calm" not in " ".join(warnings), "a reading is made without wind"
    assert len(warnings) == (0 if said is None else 1)


def test_a_line_on_ground_nobody_may_run_on_says_so_before_anything_else() -> None:
    """3 km of motorway was in a list of flags and in the tenth section, after the distance."""

    def shut(at: int, kind: FlagKind = FlagKind.HARD) -> Flag:
        return Flag(
            scorer="legality",
            segment_id=f"s{at:05d}",
            kind=kind,
            tier=Tier.SAFETY,
            severity=1.0,
            reason_code="motorway",
            detail="motorway or motorway ramp: pedestrians prohibited",
        )

    def said(*flags: Flag) -> tuple[list[str], Plan]:
        results = [ScorerResult(name="legality", flags=list(flags)), _surface(*["no"] * 4)]
        warnings = explicit_warnings(results, SEGMENTS, CoverageManifest())
        return warnings, _plan(results=results, warnings=warnings)

    [first], plan = said(shut(0), shut(1), shut(3))
    assert first == (
        "DO NOT RUN THIS LINE AS IT IS. Part of it is closed to people on foot: km 0.0 to 1.0, "
        "km 1.5 to 2.0. Why: motorway or motorway ramp: pedestrians prohibited."
    )
    markdown, html = render_markdown(plan), render_html(plan)
    assert markdown.index(first) < markdown.index("- Distance:")
    assert html.index(first) < html.index("<span>Distance</span>") < html.index("<h2>Route</h2>")
    assert said(shut(0, FlagKind.SOFT))[0] == []

    # And first of the warnings, whoever adds one before it.
    caveat = "This run is longer than any you gave a time for."
    with_more = plan.model_copy(update={"warnings": closed_first(["This run got longer", first])})
    assert with_more.warnings[0] == first
    listed = render_markdown(with_more, pacing_caveats=[caveat]).partition("## Warnings")[2]
    assert listed.index(first) < listed.index(caveat) < listed.index("This run got longer")


def _summary(plan: Plan) -> str:
    return render_markdown(plan).partition("## Summary")[2].partition("\n## ")[0]


def test_what_comes_before_other_warnings_is_above_the_distance_too() -> None:
    """MADE OFFLINE was on line 492 of the sheet, below the turns."""
    motorway = Flag(
        scorer="legality",
        segment_id="s00001",
        kind=FlagKind.HARD,
        tier=Tier.SAFETY,
        severity=1.0,
        reason_code="motorway",
        detail="motorway",
    )
    results = [ScorerResult(name="legality", flags=[motorway])]
    [closed] = closed_to_runners(results, SEGMENTS)
    long = f"{SHUT_SAID} while you are on it: km 1.0, {'Construction of a bridge, ' * 20}shut."
    whole = [
        f"{OFFLINE_SAID} from before.",
        closed,
        long,
        f"{HEAT_SAID}: no weather was read.",
        f"{CHECK_SAID}7, the distance asked for: 2 km short.",
        f"{CHECK_SAID}8, no dangerous crossing: at km 1.2.",
    ]
    # Whatever order a stored plan has them in, and beside whatever else.
    mixed = ["Sidewalk data is missing.", *whole[3:], *whole[:3]]
    plan = _plan(results=results, warnings=mixed)
    above = _summary(plan)
    at = [above.index(line[:60]) for line in whole]
    assert at == sorted(at) and at[-1] < above.index("- Distance:")
    assert all(line in above for line in whole if line != long)
    assert "Sidewalk" not in above and long not in above
    bold = [line for line in above.splitlines() if line.startswith("**")]
    assert len(bold) == len(whole) and all(line.endswith("**") for line in bold)
    cut = bold[2].strip("*")
    assert cut.endswith(" … (in full under Warnings, below)") and len(cut) <= 200
    assert long in render_markdown(plan).partition("## Warnings")[2]

    # The page has its Warnings right under the distance: only closed ground is above it.
    page = render_html(plan)
    top = page.partition("<h1>")[2].partition("<h2>")[0]
    assert closed in top and not any(line[:60] in top for line in whole if line != closed)
    assert page.partition("</h2>")[0].endswith("<h2>Warnings")
    listed = page.partition("<h2>Warnings</h2>")[2].partition("<h2>")[0]
    assert [listed.index(line[:60]) for line in whole] == sorted(
        listed.index(line[:60]) for line in whole
    )


def test_a_plan_with_nothing_of_that_sort_has_the_summary_it_had() -> None:
    plain, warned = _plan(), _plan(warnings=["Sidewalk data is missing.", "Checks not made: 2."])
    assert _summary(plain) == _summary(warned)
    assert _summary(plain).startswith("\n\n- Distance: 2.0 km\n")


_CLOSED = f"{CLOSED_SAID} Part of it is closed to people on foot: "


@pytest.mark.parametrize(
    ("ground", "code", "said"),
    [
        ((0.0, 35.0), "access_private", "This run starts with 35 m on a private way (why)."),
        ((1958.0, 2000.0), "foot_private", "This run ends with 42 m on a private way (why)."),
        (
            (0.0, 35.0),
            "motorway",
            _CLOSED + "the first 35 m.",
        ),
        (
            (1000.0, 1035.0),
            "access_private",
            _CLOSED + "35 m at km 1.0.",
        ),
        (
            (0.0, 400.0),
            "access_private",
            _CLOSED + "km 0.0 to 0.4.",
        ),
    ],
)
def test_a_runners_own_drive_is_not_said_like_a_motorway(
    ground: tuple[float, float], code: str, said: str
) -> None:
    """Every run from a house with a private drive said DO NOT RUN, at "km 0.0 to 0.0"."""
    flag = Flag(
        scorer="legality",
        segment_id="s00000",
        kind=FlagKind.HARD,
        tier=Tier.SAFETY,
        severity=1.0,
        reason_code=code,
        detail="why",
        ground_m=(ground,),
    )
    results = [ScorerResult(name="legality", flags=[flag]), _surface(*["no"] * 4)]
    [line] = explicit_warnings(results, SEGMENTS, CoverageManifest())
    assert line.startswith(said)


@pytest.mark.parametrize(
    ("pieces", "said"),
    [
        ([(0.0, 10.0), (180.0, 200.0)], "This run starts with 30 m on a private way"),
        ([(0.0, 30.0), (190.0, 220.0)], "This run starts with 60 m on a private way"),
        ([(0.0, 30.0), (190.0, 220.0), (400.0, 430.0)], CLOSED_SAID),
    ],
)
def test_only_the_private_part_of_a_drive_is_counted(
    pieces: list[tuple[float, float]], said: str
) -> None:
    flag = Flag(
        scorer="legality",
        segment_id="s00000",
        kind=FlagKind.HARD,
        tier=Tier.SAFETY,
        severity=1.0,
        reason_code="access_private",
        ground_m=tuple(pieces),
    )
    results = [ScorerResult(name="legality", flags=[flag]), _surface(*["no"] * 4)]
    [line] = explicit_warnings(results, SEGMENTS, CoverageManifest())
    assert line.startswith(said)


def test_a_closure_nobody_asked_about_again_says_when_it_was_known() -> None:
    flag = Flag(
        scorer="closures",
        segment_id="s00001",
        kind=FlagKind.HARD,
        tier=Tier.SAFETY,
        severity=1.0,
        reason_code="closed",
        detail="bridge out",
        measured_for=datetime(2026, 3, 10, 7, 0),
    )
    [line] = closed_to_runners([ScorerResult(name="closures", flags=[flag])], SEGMENTS)
    assert "bridge out (as of 2026-03-10 07:00, not checked again)." in line


def _hostile(segment: Segment, severity: float = 1.0, kind: FlagKind = FlagKind.HARD) -> Flag:
    return Flag(
        scorer="segment_hostility",
        segment_id=segment.id,
        kind=kind,
        tier=Tier.SAFETY,
        severity=severity,
        reason_code="lts_4",
    )


def test_every_dangerous_road_left_on_a_line_is_named_and_the_longest_first() -> None:
    """Portland, 100 km: the five named were 700 m together, and 2.4 km of a 45 mph road was on
    neither sheet (results/180)."""
    segments = [
        Segment(
            id=f"s{i:05d}",
            index=i,
            start_idx=i,
            end_idx=i + 1,
            cum_start_m=i * 100.0,
            length_m=100.0,
        )
        for i in range(20)
    ]
    short = [0, 2, 4, 6, 8, 10]
    flags = [_hostile(segments[i]) for i in [*short, 14, 15, 16]]
    flags.append(_hostile(segments[18], 0.4, FlagKind.SOFT))
    plan = _plan(segments=segments, results=[ScorerResult(name="segment_hostility", flags=flags)])
    for sheet in (render_markdown(plan), render_html(plan)):
        listed = sheet.partition("Flagged segments")[2]
        assert 0 < listed.index("s00014 to s00016") < listed.index("s00000")
        assert "and 2 more hard: 0.8 km, 1.0 km, and 1 more soft" in listed


def test_a_course_says_where_each_dangerous_road_and_crossing_begins() -> None:
    """Boston, 100 km: 35 hazards in the GPX, all culverts and railways, and none of the seven
    crossings of a primary nor the 18 stretches of dangerous road (results/183)."""
    from longrun.core.export.formats import gpx_waypoints

    crossing = _hostile(SEGMENTS[3]).model_copy(
        update={
            "scorer": "crossings",
            "reason_code": "unsignalized_primary_crossing",
            "detail": "unsignalized crossing of primary",
            "ground_m": ((1740.0, 1760.0),),
        }
    )
    roads = [_hostile(SEGMENTS[0]), _hostile(SEGMENTS[1])]
    soft = _hostile(SEGMENTS[2], 0.4, FlagKind.SOFT)
    plan = _plan(
        results=[
            ScorerResult(name="crossings", flags=[crossing]),
            ScorerResult(name="segment_hostility", flags=[*roads, soft]),
        ]
    )
    told = [(label, detail) for _, label, kind, detail in gpx_waypoints(plan) if kind == "hazard"]
    assert told == [
        ("Dangerous road for 1.0 km", "lts_4"),
        ("Dangerous crossing", "unsignalized crossing of primary"),
    ]


def test_nobody_is_told_to_look_for_a_way_round_a_flood_warning() -> None:
    flood = _hostile(SEGMENTS[1]).model_copy(
        update={"scorer": "hazards", "reason_code": "flood_warning"}
    )
    plan = _plan(residual_flags=[flood], results=[ScorerResult(name="hazards", flags=[flood])])
    assert "no way round looked for" not in render_markdown(plan)


def test_nobody_is_told_to_look_for_a_way_round_a_want_of_water() -> None:
    """Eminence, 50 km: a gap was listed with the roads that had no way round looked for, and after
    one "try 4, 5", which were for a crossing (results/180). What is looked for is a way past
    water, and where none was that is said on a line of its own (ADR 0137)."""
    dry = Flag(
        scorer="resupply_schedule",
        segment_id="s00001",
        kind=FlagKind.HARD,
        tier=Tier.PHYSIOLOGICAL,
        severity=1.0,
        reason_code="dry_gap_above_hard_floor",
        detail="348 min without open water, over the hard limit of 150 min, from 0 min in",
        ground_m=((500.0, 2000.0),),
    )
    carry = SegmentMeasurement(
        segment_id="route", values={"max_dry_gap_min": 348.0, "suggested_carry_ml": 3480.0}
    )
    result = ScorerResult(name="resupply_schedule", flags=[dry], measurements=[carry])
    tried = Attempt(
        round=1,
        segment_id="s00001",
        start_m=500.0,
        end_m=1000.0,
        scorer="crossings",
        reason_code="unsignalized_primary_crossing",
        outcome="rerouted",
    )
    warnings = explicit_warnings([result, _surface(*["no"] * 4)], SEGMENTS, CoverageManifest())
    [said] = warnings
    assert said.startswith("A long way without open water: km 0.5 to 2.0, 348 min")
    assert "Carry about 3.5 L" in said
    sheet = render_markdown(
        _plan(results=[result], residual_flags=[dry], attempts=[tried], warnings=warnings)
    )
    assert "- Longest without open water: 348 min, about 3480 ml to carry" in sheet
    assert "no way round looked for" not in sheet
    assert "**Long ways without water with no way past any looked for**, at km 0.5" in sheet
    assert "(try 1, below)" not in sheet


# --- what was tried ---------------------------------------------------------


def test_the_sheet_says_what_was_tried_and_what_it_would_have_cost() -> None:
    passed_over = Alternative(
        option="B",
        label="alternative 1",
        points=[(37.77, -122.4), (37.78, -122.39)],
        length_delta_m=240.0,
        score_deltas=[ScoreDelta(scorer="crossings", tier=Tier.SAFETY, soft=-2)],
    )
    tried = Attempt(
        round=2,
        segment_id="s00001",
        start_m=500.0,
        end_m=1000.0,
        scorer="crossings",
        reason_code="unsignalized_crossing",
        outcome="kept",
        options=[passed_over],
    )
    # Named by its try: six that rerouted nothing were six times "Round 1" (results/21, 10).
    before = tried.model_copy(update={"round": 2, "outcome": "no_alternative", "options": []})
    sheet = render_markdown(_plan(attempts=[before, tried]))
    assert "**Try 1**, 0.5-1.0" in sheet
    assert "**Try 2**, 0.5-1.0 km for `unsignalized_crossing` (crossings)" in sheet
    assert "no alternative scored better" in sheet
    assert "`2B` alternative 1, passed over: +240 m; crossings -2 soft" in sheet

    def after(since: str) -> str:
        option = passed_over.model_copy(update={"since": since})
        return render_markdown(_plan(attempts=[tried.model_copy(update={"options": [option]})]))

    assert "`1B` alternative 1, not taken then, and the line runs it now" in after("taken")
    assert "crossings -2 soft; against the line as it was then" in after("earlier")


def test_what_was_tried_says_how_the_runner_has_flags_count() -> None:
    """14 stretches of stops fewer "scored no better", with the weight on them -1 and not said."""
    flag = Flag(
        scorer="stop_density",
        segment_id="s00001",
        kind=FlagKind.SOFT,
        tier=Tier.COMFORT,
        severity=0.5,
        reason_code="stops_per_km_above_tolerance",
    )
    tried = Attempt(
        round=1,
        segment_id="s00001",
        start_m=0.0,
        end_m=500.0,
        scorer="crossings",
        reason_code="unsignalized_crossing",
        outcome="kept",
        options=[Alternative(option="B", label="alternative 1", points=[(0, 0), (0, 1)])],
    )

    def sheet(weight: float) -> str:
        judged = {"stops_tolerance": {"value": 2, "weight": weight}}
        result = ScorerResult(name="stop_density", flags=[flag], judged_by=judged)
        return render_markdown(_plan(attempts=[tried], results=[result]))

    assert "They count stops not at all. The changes here are as measured." in sheet(-1.0)
    assert "They count" not in sheet(0.0)


def test_a_hard_flag_nothing_was_tried_for_is_named_with_what_ended_the_looking() -> None:
    """Boston, 28 December: two crossings of a primary at 0.5 km, and why they were left was
    said only among the manifest's figures."""

    def flag(segment_id: str, kind: FlagKind) -> Flag:
        return Flag(
            segment_id=segment_id,
            scorer="crossings",
            kind=kind,
            tier=Tier.SAFETY,
            severity=1.0,
            reason_code="unsignalized_primary_crossing",
        )

    tried = Attempt(round=1, segment_id="s00001", start_m=500.0, end_m=1000.0, outcome="kept")
    stopped = "stopped improving after 1 stretch(es) tried, 0 rerouted: "
    stopped += "the time left would not score another candidate"
    plan = _plan(
        attempts=[tried],
        residual_flags=[
            flag("s00001", FlagKind.HARD),
            flag("s00002", FlagKind.HARD),
            flag("s00003", FlagKind.SOFT),
        ],
        manifest=Manifest(degradation=[stopped]),
    )
    said = "**Hard flags with no way round looked for**, at km 1.0"
    rounds = [tried.model_copy(update={"outcome": "rerouted"})]
    used_up = plan.model_copy(update={"attempts": rounds, "manifest": Manifest()})
    assert f"{said}: 1 other stretch(es) were rerouted first." in render_markdown(used_up)
    redrawn = used_up.route.model_copy(update={"source": "edited"})
    after = render_markdown(used_up.model_copy(update={"route": redrawn}))
    assert f"{said}: the line was changed after the rounds." in after
    assert f"{said}: the time left would not score another candidate." in render_markdown(plan)
    # Phoenix: the stretch tried ended 25 m short of the crossing it was for.
    beside = tried.model_copy(
        update={
            "end_m": 975.0,
            "scorer": "crossings",
            "reason_code": "unsignalized_primary_crossing",
        }
    )
    near = render_markdown(plan.model_copy(update={"attempts": [beside]}))
    assert "no way round" not in near
    unstopped = plan.model_copy(update={"manifest": Manifest()})
    assert f"{said}." in render_markdown(unstopped)
    # Beside the flag as well, and not of a soft one, nor where something else ended it.
    hard, soft = FlagKind.HARD, FlagKind.SOFT
    flags = [flag("s00001", hard), flag("s00002", soft), flag("s00003", hard)]
    asked = plan.model_copy(
        update={
            "results": [ScorerResult(name="crossings", flags=flags)],
            "verify": VerifyReport(
                results=[
                    CheckResult(
                        number=8, name="crossings", status="failed", offenders=["s00001", "s00003"]
                    )
                ]
            ),
        }
    )
    cut = "the search for a way round was cut short by the clock"
    lines = [x for x in render_markdown(asked).splitlines() if "unsignalized" in x]
    assert not any("cut short" in x for x in lines if "[soft" in x)
    assert [x.partition("severity 1.00")[2] for x in lines if "[HARD" in x] == [
        f" (try 1, below; {cut})",
        f" ({cut})",
    ]
    assert render_html(asked).count(f"({cut})") == 2
    (check,) = with_failed_checks(asked).warnings
    assert check == f"Failed check 8, no dangerous crossing: at km 0.5, 1.5. T{cut[1:]}."
    calls = stopped.replace("the time left would not score another candidate", "200 calls used")
    for other in (Manifest(), Manifest(degradation=[calls])):
        uncut = asked.model_copy(update={"manifest": other})
        sheets = (render_markdown(uncut), render_html(uncut), *with_failed_checks(uncut).warnings)
        assert not any("cut short" in each for each in sheets)
    ended = stopped.replace(
        "the time left would not score another candidate", f"{DEADLINE_REASON} (180 s)"
    )
    late = asked.model_copy(update={"manifest": Manifest(degradation=[ended])})
    assert render_markdown(late).count(cut) == 2
    edited = asked.route.model_copy(update={"source": "edited"})
    assert cut not in render_markdown(asked.model_copy(update={"route": edited}))
    scored_only = plan.model_copy(
        update={"attempts": [], "request": PlanRequest(mode="repair", date=date(2026, 3, 15))}
    )
    assert "no way round" not in render_markdown(scored_only)


def test_stretches_with_nothing_to_tell_them_apart_are_one_line() -> None:
    gone = Attempt(
        round=1, segment_id="s1", scorer="hazards", reason_code="ford", outcome="no_alternative"
    )
    sheet = render_markdown(_plan(attempts=[gone, gone, gone]))
    assert sheet.count("ground this line no longer covers") == 1
    assert "the router had no other (3 such stretches)." in sheet


def test_a_change_too_small_to_print_is_left_out_and_two_tiers_are_told_apart() -> None:
    """Kansas City, 4 January: "resupply_schedule +0.00 severity; ...; resupply_schedule +0.00"."""

    def delta(tier: Tier, **moved: float) -> ScoreDelta:
        return ScoreDelta(scorer="resupply_schedule", tier=tier, **moved)

    said = delta_lines([delta(Tier.PHYSIOLOGICAL, severity=0.004), delta(Tier.COMFORT, soft=1)])
    assert said == ["resupply_schedule +1 soft"]
    said = delta_lines([delta(Tier.PHYSIOLOGICAL, hard=1), delta(Tier.COMFORT, severity=-0.01)])
    assert said == [
        "resupply_schedule (physiological) +1 hard",
        "resupply_schedule (comfort) -0.01 severity",
    ]


def test_a_supplied_line_says_nothing_was_rerouted() -> None:
    plan = _plan(request=PlanRequest(mode="repair", date=date(2026, 3, 15)))
    assert "scores a line you supplied" in render_markdown(plan)
    assert "no alternative was drawn" in render_markdown(_plan())


# --- naming, elevation, imagery ---------------------------------------------


def test_an_unnamed_route_is_called_by_its_length_and_not_its_id() -> None:
    sheet = render_markdown(_plan())
    assert sheet.startswith("# Plan: 2.0 km route\n")
    assert "alt-0" not in sheet


def test_the_markdown_has_a_profile_and_a_grade_summary() -> None:
    elevation = ElevationProfile(
        gain_m=20.0,
        loss_m=0.0,
        min_ele_m=0.0,
        max_ele_m=20.0,
        grade_histogram={"-1.0": 500.0, "3.0": 1500.0},
    )
    sheet = render_markdown(_plan(elevation=elevation))
    assert "`▁" in sheet and "█`" in sheet
    assert "| flat (under 2%) | 0.5 km | 25% |" in sheet
    assert "| up (2-6%) | 1.5 km | 75% |" in sheet


def test_what_imagery_showed_is_advisory_and_says_so() -> None:
    assert "aerial imagery" not in render_markdown(_plan())
    seen = Observation(
        segment_id="s00001",
        question="Is there a sidewalk?",
        answer="Yes, on the north side.",
        confidence=0.4,
        provider="usgs-naip",
        reason="sidewalk unknown",
    )
    sheet = render_markdown(_plan(observations=[seen]))
    assert "- `s00001` (sidewalk unknown): Is there a sidewalk? Yes, on the north side." in sheet
    assert "it changed no flag" in sheet


def test_a_flag_is_placed_by_distance_and_a_silent_scorer_is_named() -> None:
    flag = Flag(
        scorer="grade_profile",
        segment_id="s00002",
        kind=FlagKind.SOFT,
        tier=Tier.PHYSIOLOGICAL,
        severity=0.5,
        reason_code="steep_grade",
    )
    measured = [SegmentMeasurement(segment_id="s00002", values={"grade_pct": 9.0})]
    results = [
        ScorerResult(name="grade_profile", measurements=measured, flags=[flag]),
        ScorerResult(name="air_quality"),
    ]
    sheet = render_markdown(_plan(results=results))
    line = next(x for x in sheet.splitlines() if "steep_grade" in x)
    assert "s00002" in line and "1.0" in line
    assert "Nothing was measured by: air_quality" in sheet


# --- the manifest and coverage ----------------------------------------------


def test_the_manifest_holds_what_was_spent_beside_what_was_allowed() -> None:
    """Scope 6.4: "budgets are recorded in the manifest"."""
    budget = Budget(latency_budget_s=180.0)
    budget.spend_api_call(3)
    budget.spend_router_call(7)
    budget.spend_model_call()
    budget.extraction_calls_used = 2
    budget.search_calls_used = 1
    budget.searched_readings_used = 1
    budget.degradation.append("ran out of time for closures")
    manifest = Manifest()
    record_spend(manifest, budget)
    record_spend(manifest, budget)  # a later reading replaces, and repeats no note

    assert manifest.model_calls_used == 5, "tier 4's readings and searches are model calls too"
    assert manifest.degradation == ["ran out of time for closures"]
    sheet = render_markdown(_plan(manifest=manifest))
    assert (
        "3 of 200 external API call(s), 7 of 1000 to this machine's router, "
        "0 of 10 imagery tile(s), 5 of 34 model call(s)" in sheet
    )


def test_a_plan_stored_before_the_caps_still_renders() -> None:
    # Nor does it say that a router here was asked nothing: such a plan has it in the first count.
    assert "- 0 external API call(s), 0 imagery tile(s)" in render_markdown(_plan())


def test_a_scraped_record_carries_its_confidence() -> None:
    """Scope 9: "extraction confidence for scraped records"."""
    entry = CoverageEntry(source="trail_status", kind="t", checked=True, tier=4, confidence=0.5)
    assert "(tier 4, confidence 0.5)" in str(entry)
    official = entry.model_copy(update={"tier": 1, "confidence": 1.0})
    assert str(official).endswith("(tier 1)")


def _air(**values: float | str | None) -> ScorerResult:
    return ScorerResult(
        name="air_quality",
        measurements=[
            SegmentMeasurement(segment_id="s00000", values=dict(values)),
            SegmentMeasurement(segment_id="route", values={"source": "AirNow forecast"}),
        ],
    )


def test_both_sheets_have_the_hours_and_the_air_though_nothing_flags_it() -> None:
    """Scope 9 asks the same contents of both formats. Air quality never flags, so the
    flagged segments could not carry it."""
    heat = ScorerResult(
        name="heat_stress",
        measurements=[
            SegmentMeasurement(segment_id="s00000", values={"wbgt_c": 27.4, "temp_c": 31.0})
        ],
    )
    air = _air(us_aqi=104.0, pm2_5_ug_m3=18.24, observed_pm2_5_ug_m3=22.0)
    plan = _plan(results=[heat, air])
    markdown, page = render_markdown(plan), render_html(plan)

    said = (
        "US AQI up to 104, from AirNow forecast; PM2.5 up to 18.2 ug/m3 expected; "
        "22.0 ug/m3 at the nearest monitor when this was planned. Measured only"
    )
    assert said in markdown and said in page.split("<script")[0] + page.split("</script>")[-1]
    row = next(line for line in markdown.splitlines() if "27.4 C" in line)
    assert row.split(" | ")[2:4] == ["31 C", "27.4 C"]
    assert "<th>Max WBGT</th>" in page and "<td>27.4 C</td>" in page


def test_an_agencys_category_is_said_beside_a_models_number() -> None:
    air = _air(us_aqi=30.0)
    air.measurements[1].values.update(
        source="Open-Meteo (CAMS model)", worst_forecast_category="Unhealthy"
    )
    said = render_markdown(_plan(results=[air]))
    assert "US AQI up to 30, from Open-Meteo (CAMS model); the agency's forecast is \"Unh" in said


@pytest.mark.parametrize(
    ("wbgt", "said"),
    [(-4.1, None), (28.0, "shorter for the heat: WBGT 28.0 C"), (None, "the heat is not known")],
)
def test_the_water_limits_say_when_heat_made_them_shorter(
    wbgt: float | None, said: str | None
) -> None:
    values: dict[str, Any] = {"max_dry_gap_min": 20.0, "wbgt_used_c": wbgt}
    water = ScorerResult(
        name="resupply_schedule",
        measurements=[SegmentMeasurement(segment_id="route", values=values)],
    )
    sheet = render_markdown(_plan(results=[water]))
    assert (said in sheet) if said else ("limits on dry gaps" not in sheet)


def test_a_carrier_with_no_signal_on_the_line_is_named_on_both_sheets() -> None:
    """An Ozarks line where one carrier of four had none for all of it, and nothing said so."""
    plan = _plan()
    km = plan.route.length_m / 1000.0
    phone = ScorerResult(
        name="cell_coverage",
        measurements=[
            SegmentMeasurement(
                segment_id="route",
                values={
                    "longest_gap_by_carrier": f"AT&T 0.0 km; T-Mobile {km - 0.5:.1f} km; "
                    f"US Cellular 0.3 km; Verizon {km:.1f} km"
                },
            )
        ],
        coverage=[CoverageEntry(source="fcc_lte", kind="self_report", checked=True)],
    )
    plan = plan.model_copy(update={"results": [phone]})
    said = (
        f"Phone signal, as the carriers filed it in May 2021: none from Verizon anywhere on this "
        f"line; T-Mobile has none for {km - 0.5:.1f} km in one stretch; "
        "AT&T, US Cellular: no gap of 1 km."
    )
    assert said in render_markdown(plan)
    assert "none from Verizon anywhere on this line" in render_html(plan)
    assert "Phone signal: not established - did not run." in render_markdown(_plan())


def test_a_carrier_whose_map_was_not_read_is_said_to_be_unknown() -> None:
    """It was left off the line, and with none read the line said the scorer "did not run"."""
    unread = CoverageEntry(source="fcc_lte", kind="cell_coverage", checked=False, reason="part of")
    for longest, lost, said in (
        (
            "AT&T 0.0 km",
            "Verizon",
            "AT&T: no gap of 1 km; Verizon: not known, that part of",
        ),
        (None, "AT&T, Verizon", "Phone signal: not established - part of."),
    ):
        values = {"longest_gap_by_carrier": longest, "carriers_not_read": lost}
        phone = ScorerResult(
            name="cell_coverage",
            measurements=[SegmentMeasurement(segment_id="route", values=values)],
            coverage=[unread],
        )
        assert said in render_markdown(_plan(results=[phone]))


def test_air_nobody_measured_is_said_to_be_not_established() -> None:
    assert "Air quality: not established." in render_markdown(_plan())
    assert "Air quality: not established." in render_markdown(_plan(results=[_air(us_aqi=None)]))


# --- the start-time table and the run's time limits (scope 6.4, 9) ----------


def _swept(hours: dict[str, tuple[float, float]], **request: Any) -> Plan:
    """Each start with its heat and its sun. The run is the twelve minutes `_plan` takes."""
    rows = [
        SegmentMeasurement(
            segment_id=f"start@{at}",
            values={"start": at, "peak_wbgt_c": heat, "sunlit_fraction": sun},
        )
        for at, (heat, sun) in hours.items()
    ]
    best = {
        "coolest_start": min(hours, key=lambda at: hours[at][0]),
        "shadiest_start": min(hours, key=lambda at: hours[at][1]),
    }
    rows.append(SegmentMeasurement(segment_id="route", values=best))
    plan = _plan(results=[ScorerResult(name="start_time_optimizer", measurements=rows)])
    return plan.model_copy(update={"request": plan.request.model_copy(update=request)})


def _table(sheet: str) -> dict[str, str]:
    """The last cell of each row of the start-time table, by its start."""
    part = sheet.split("## If you started at a different time")[1].split("\n## ")[0]
    rows = [line.strip("| ").split(" | ") for line in part.splitlines() if line.startswith("| ")]
    return {row[0].removesuffix(" <-"): row[-1] for row in rows[1:]}


HOURS = {"06:30": (20.0, 0.1), "07:30": (18.0, 0.4), "08:30": (16.0, 0.0)}


def test_a_start_that_breaks_a_time_limit_is_marked_and_is_not_the_best() -> None:
    limits = TimeConstraints(
        arrive_by=datetime(2026, 3, 15, 8, 0), earliest_start=datetime(2026, 3, 15, 7, 0)
    )
    plan = _swept(HOURS, time_constraints=limits)
    sheet = render_markdown(plan)
    assert _table(sheet) == {
        "06:30": "starts 30 min before the earliest start",
        "07:30": "kept",
        "08:30": "finishes 42 min after the arrive-by time",
    }
    assert "You asked to start no earlier than 07:00 and finish by 08:00." in sheet
    best = "of the starts that keep your time limits: coolest 07:30, shadiest 07:30."
    for each in (sheet, render_html(plan)):
        assert best in each
        assert "finishes 42 min after the arrive-by time" in each


def test_where_no_start_keeps_the_limits_none_is_the_best() -> None:
    plan = _swept(HOURS, time_constraints=TimeConstraints(total_budget=timedelta(minutes=10)))
    sheet = render_markdown(plan)
    assert set(_table(sheet).values()) == {"takes 2 min longer than the time budget"}
    assert "take no more than 0:10." in sheet
    assert "No start here keeps every time limit you gave" in sheet
    assert "Best on this route" not in sheet


def test_a_plan_with_no_limits_or_none_broken_names_the_scorers_own_best() -> None:
    plain = "Best on this route: coolest 08:30, shadiest 08:30."
    sheet = render_markdown(_swept(HOURS))
    assert plain in sheet and "time limit" not in sheet and "You asked to" not in sheet
    kept = TimeConstraints(arrive_by=datetime(2026, 3, 15, 12, 0))
    sheet = render_markdown(_swept(HOURS, time_constraints=kept))
    assert plain in sheet
    assert set(_table(sheet).values()) == {"kept"}


def test_an_hour_after_midnight_is_held_to_the_limits_on_its_own_day() -> None:
    """The window opens on the evening of the 15th, and 00:30 is on the 16th."""
    night = {"22:00": (20.0, 0.0), "00:30": (18.0, 0.0), "01:30": (16.0, 0.0)}
    plan = _swept(
        night,
        start_window=TimeWindow(earliest=time(22), latest=time(2)),
        time_constraints=TimeConstraints(arrive_by=datetime(2026, 3, 16, 1, 0)),
    )
    late = datetime(2026, 3, 16, 0, 30)
    plan = plan.model_copy(update={"etas": [late + timedelta(seconds=36 * i) for i in range(21)]})
    sheet = render_markdown(plan)
    assert _table(sheet) == {
        "22:00": "kept",
        "00:30": "kept",
        "01:30": "finishes 42 min after the arrive-by time",
    }
    assert "finish by 01:00 on 2026-03-16." in sheet
    assert "of the starts that keep your time limits: coolest 00:30, shadiest 22:00." in sheet
