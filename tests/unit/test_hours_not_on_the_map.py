"""A place whose hours the map does not have is not called open (scope 3.3, 7.5, 12; ADR 0153).

Through `longrun repair` and `longrun services`, over a street due north: at three in the morning
137 places to eat, 4 toilets and 25 taps of a Boston plan were each "open at arrival".
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import geopandas as gpd
import pytest
from shapely.geometry import Point
from typer.testing import CliRunner

from longrun.cli.main import app
from longrun.core.export.sheet_html import render_html
from longrun.core.export.sheet_md import render_markdown
from longrun.core.export.tcx import tcx_course
from longrun.core.geo.gpx import densify, normalize
from longrun.core.models.geometry import Route
from longrun.core.models.plan import Plan
from longrun.core.plan.explain import explain_topic
from longrun.core.scorers._common import ROUTE_SUMMARY_ID
from longrun.core.scorers.services import NO_HOURS, OPEN_IN_PASSING, UNREAD_HOURS

LAT0, LON0 = 38.0, -94.5
NORTH, EAST = 1 / 111_195.0, 1 / 87_622.0
DAY = "Mo-Su 08:00-20:00"


def _street(length_m: float) -> Route:
    ends = [(LAT0, LON0, None), (LAT0 + length_m * NORTH, LON0, None)]
    return Route(id="street", points=densify(normalize(ends), 50), source="imported")


def _map(root: Path, *places: tuple[str, float, float, str | None], **more: Any) -> None:
    """`(kind, metres along the street, metres off it, opening hours)`."""
    layer = more.get("layer", "amenities")
    names = more.get("names", [f"{kind} {at}" for kind, at, *_ in places])
    gpd.GeoDataFrame(
        {"kind": [p[0] for p in places], "opening_hours": [p[3] for p in places], "name": names},
        geometry=[Point(LON0 + p[2] * EAST, LAT0 + p[1] * NORTH) for p in places],
        crs="EPSG:4326",
    ).to_file(root / f"{layer}.gpkg", driver="GPKG")


def _gpx(root: Path, length_m: float) -> Path:
    points = "".join(f'<trkpt lat="{p.lat}" lon="{p.lon}"/>' for p in _street(length_m).points)
    path = root / "line.gpx"
    path.write_text(
        '<gpx version="1.1" creator="t" xmlns="http://www.topografix.com/GPX/1/1">'
        f"<trk><trkseg>{points}</trkseg></trk></gpx>",
        encoding="utf-8",
    )
    return path


def _score(root: Path, start: str, length_m: float = 10_000) -> tuple[Plan, str, str]:
    """The plan, its sheet and its GPX."""
    out = root / "out"
    asked = ["repair", str(_gpx(root, length_m)), "--score-only", "--date", "2026-03-15"]
    asked += ["--start", start, "--fixtures", str(root), "--out", str(out)]
    result = CliRunner().invoke(app, asked)
    assert result.exit_code == 0, result.output
    plan = Plan.model_validate_json((out / "plan.json").read_text(encoding="utf-8"))
    sheet = (out / "sheet.md").read_text(encoding="utf-8")
    return plan, sheet, (out / "course.gpx").read_text(encoding="utf-8")


def _said(plan: Plan, kind: str) -> list[str | None]:
    return [w.detail for w in plan.waypoints if w.kind == kind]


def _summary(plan: Plan, scorer: str = "resupply_schedule") -> dict[str, Any]:
    result = plan.result(scorer)
    assert result is not None
    return next(m.values for m in result.measurements if m.segment_id == ROUTE_SUMMARY_ID)


def test_at_night_nothing_without_hours_is_called_open_on_any_surface(tmp_path: Path) -> None:
    _map(
        tmp_path,
        ("drinking_water", 5_000, 0, None),
        ("toilets", 2_000, 0, None),
        ("toilets", 6_000, 0, "24/7"),
        *(("cafe", at, 0, None) for at in range(1_000, 10_000, 1_000)),
        ("cafe", 5_500, 0, "24/7"),
        ("cafe", 7_500, 0, DAY),
    )
    plan, sheet, course = _score(tmp_path, "03:00")

    assert _said(plan, "water") == [NO_HOURS], "a tap counts, and says that it has none"
    assert _said(plan, "toilet") == [NO_HOURS, "open at arrival"]
    assert sorted(str(each) for each in _said(plan, "food")) == [NO_HOURS] * 9 + ["open at arrival"]
    assert course.count("open at arrival") == 2 and course.count(NO_HOURS) == 11
    watch, _ = tcx_course(plan.route, plan.waypoints, etas=plan.etas)
    assert watch.count("open at arrival") == 2 and watch.count(NO_HOURS) == 11
    assert NO_HOURS in render_html(plan)

    values = _summary(plan)
    assert values["services_with_unreadable_hours"] == 0
    assert (values["food_places"], values["food_without_hours"]) == (10, 9)
    assert values["max_food_gap_min"] < 10 < 30 < values["max_food_gap_known_open_min"]
    counted = (
        "No hours on the map for 1 of 1 tap, 1 of 2 toilets, 9 of 10 places selling food: they "
        "may be shut, and are counted as open except where this says otherwise"
    )
    far, near = values["max_food_gap_known_open_min"], values["max_food_gap_min"]
    food = (
        f"{far:.0f} min counting the places known to be open, {near:.0f} min if those whose hours "
        "are not known are open too"
    )
    assert f"- {counted}\n" in sheet and f"- Longest with no **open food**: {food}\n" in sheet
    told = explain_topic(plan, "resupply_schedule")
    assert f"{counted}." in told and f"Longest without food: {food}." in told
    # Nobody has written down a tap's hours, and that is no reason to doubt the whole run.
    result = plan.result("resupply_schedule")
    assert result is not None and {m.confidence for m in result.measurements} == {1.0}


def test_by_day_the_wait_for_food_is_one_figure(tmp_path: Path) -> None:
    """Beside the cafes that say they are open, those that say nothing change it by a minute."""
    every = range(500, 10_000, 1_000)
    _map(
        tmp_path,
        *(("cafe", at, 0, DAY) for at in every),
        *(("cafe", at + 500, 0, None) for at in every),
    )
    plan, sheet, _ = _score(tmp_path, "12:00")
    values = _summary(plan)
    assert values["max_food_gap_known_open_min"] > values["max_food_gap_min"]
    assert f"- Longest with no **open food**: {values['max_food_gap_min']:.0f} min\n" in sheet


def test_with_none_known_to_be_open_the_sheet_says_that(tmp_path: Path) -> None:
    _map(tmp_path, *(("cafe", at, 0, None) for at in range(1_000, 10_000, 1_000)))
    _, sheet, _ = _score(tmp_path, "03:00")
    assert "are open; none on the way is known to be open when you pass" in sheet


def test_hours_that_cannot_be_read_are_not_hours_that_are_missing(tmp_path: Path) -> None:
    _map(tmp_path, ("toilets", 2_000, 0, "Th[4] 09:00-18:00"), ("toilets", 4_000, 0, None))
    plan, sheet, _ = _score(tmp_path, "12:00")
    assert _said(plan, "toilet") == [UNREAD_HOURS, NO_HOURS]
    values = _summary(plan)
    assert (values["services_with_unreadable_hours"], values["toilet_without_hours"]) == (1, 1)
    assert "No hours on the map for 1 of 2 toilets:" in sheet
    assert "- 1 place(s) had opening hours this build cannot parse" in sheet


def test_a_dry_gap_and_a_carry_say_when_they_lean_on_shops_without_hours(tmp_path: Path) -> None:
    """The gap itself is of taps, and is the same with the shops and without."""
    long_m = 26_000
    _map(tmp_path, ("toilets", 100, 0, None))
    bare = _summary(_score(tmp_path, "03:00", long_m)[0])
    shops = [("cafe", at, 0.0, None) for at in range(2_000, long_m, 2_000)]
    _map(tmp_path, *shops, ("cafe", 13_000, 0, "24/7"))
    plan, sheet, _ = _score(tmp_path, "03:00", long_m)

    assert _summary(plan)["max_dry_gap_min"] == bare["max_dry_gap_min"]
    assert _summary(plan)["suggested_carry_ml"] == bare["suggested_carry_ml"]
    result = plan.result("resupply_schedule")
    assert result is not None
    [gap] = [f for f in result.flags if f.reason_code == "dry_gap_above_hard_floor"]
    assert "13 places selling food on the way" in (gap.detail or "")
    assert "min apart if all are open, and 1 is known to be" in (gap.detail or "")
    [warning] = [w for w in plan.warnings if w.startswith("A long way without open water")]
    assert "and 1 is known to be" in warning
    [carry] = [line for line in sheet.splitlines() if "With water bought" in line]
    assert carry.endswith("ml** counting only those known to be open")

    # And where every one is known to be open, nothing is added.
    _map(tmp_path, *((kind, at, off, "24/7") for kind, at, off, _ in shops))
    plan, sheet, _ = _score(tmp_path, "03:00", long_m)
    assert "known to be" not in sheet


@pytest.mark.parametrize(
    ("start", "named", "shut"), [("03:00", "Far ER", True), ("12:00", "Near Clinic", False)]
)
def test_an_urgent_care_that_is_shut_is_not_the_nearest(
    tmp_path: Path, start: str, named: str, shut: bool
) -> None:
    _map(tmp_path, ("toilets", 100, 0, None))
    _map(
        tmp_path,
        ("urgent_care", 1_000, 100, DAY),
        ("urgent_care", 3_000, 700, "24/7"),
        ("urgent_care", 6_000, 900, None),
        layer="places",
        names=["Near Clinic", "Far ER", "Quiet Clinic"],
    )
    plan, sheet, _ = _score(tmp_path, start)
    [line] = [each for each in sheet.splitlines() if "Nearest urgent care" in each]
    assert line.startswith(f"**Nearest urgent care:** {named}, ")
    assert f"km, {OPEN_IN_PASSING}; 2 more within 2 km of the route" in line
    marked = {w.label: w.detail or "" for w in plan.waypoints if w.kind == "medical"}
    assert ("Near Clinic" not in marked) is shut
    assert marked["Quiet Clinic"].endswith(f"; {NO_HOURS}")
    if shut:
        assert "route, 1 of them shut when you pass." in line
        nearer = "Nearer, Near Clinic, 100 m from the route at 1.0 km, is shut when you pass at "
        assert nearer in line and line.endswith(" and opens at 08:00.")
    else:
        assert "shut" not in line


def test_with_every_urgent_care_shut_the_sheet_says_so_and_names_the_nearest(
    tmp_path: Path,
) -> None:
    _map(tmp_path, ("toilets", 100, 0, None))
    _map(tmp_path, ("urgent_care", 1_000, 100, DAY), layer="places", names=["Near Clinic"])
    plan, sheet, _ = _score(tmp_path, "03:00")
    assert (
        "**No urgent care within 2 km of the route is open when you pass.** The nearest, "
        "Near Clinic, 100 m from the route at 1.0 km, is shut when you pass at 03:0" in sheet
    )
    assert " and opens at 08:00." in sheet
    assert _said(plan, "medical") == [] and _summary(plan, "services_along")["medical_count"] == 1


@pytest.mark.parametrize("quiet", [1, 7])
def test_the_nearest_known_to_be_open_is_named_past_those_without_hours(
    tmp_path: Path, quiet: int
) -> None:
    """At three in the morning a clinic that may be shut is not all the sheet has to say, and
    the hospital is on the map however many of those are nearer."""
    clinics = [("urgent_care", 1_000.0 + i * 500, 100.0 + i * 50, None) for i in range(quiet)]
    _map(tmp_path, ("toilets", 100, 0, None))
    _map(
        tmp_path,
        *clinics,
        ("urgent_care", 6_000, 900, "24/7"),
        layer="places",
        names=[*(f"Quiet {i}" for i in range(quiet)), "Far ER"],
    )
    plan, sheet, _ = _score(tmp_path, "03:00")
    [line] = [each for each in sheet.splitlines() if "Nearest urgent care" in each]
    assert line.startswith("**Nearest urgent care:** Quiet 0, ") and NO_HOURS in line
    assert line.endswith(
        " The nearest known to be open when you pass: Far ER, 901 m from the route at 6.0 km."
    )
    marked = [w.label for w in plan.waypoints if w.kind == "medical"]
    assert "Far ER" in marked and len(marked) == min(quiet + 1, 5)


def test_the_tool_reads_urgent_care_at_the_start_it_is_given(tmp_path: Path) -> None:
    from longrun.tools.base import ToolSettings
    from longrun.tools.resupply import services

    _map(tmp_path, ("toilets", 100, 0, None))
    _map(tmp_path, ("urgent_care", 1_000, 100, DAY), layer="places", names=["Near Clinic"])
    settings, gpx = ToolSettings(root=tmp_path, offline=True), str(_gpx(tmp_path, 10_000))

    def asked(start: str | None) -> tuple[list[str], dict[str, Any]]:
        found = services(settings, gpx, types=["medical"], day="2026-03-15", start=start)
        [summary] = [m for m in found["measurements"] if m["segment_id"] == ROUTE_SUMMARY_ID]
        return [w["detail"] for w in found["waypoints"]], summary["values"]

    details, values = asked("03:00")
    assert details == [] and values["nearest_shut_medical"] == "Near Clinic"
    assert values["nearest_shut_medical_opens"] == "08:00"
    assert asked("12:00")[0] == [f"urgent care, 100 m from the route; {OPEN_IN_PASSING}"]
    assert asked(None)[0] == ["urgent care, 100 m from the route"]


def test_with_no_hour_to_ask_about_only_missing_hours_are_said(tmp_path: Path) -> None:
    """`longrun services` has a line and no start."""
    _map(tmp_path, ("toilets", 100, 0, None))
    _map(
        tmp_path,
        ("urgent_care", 1_000, 100, DAY),
        ("urgent_care", 6_000, 900, None),
        layer="places",
        names=["Near Clinic", "Quiet Clinic"],
    )
    asked = ["services", str(_gpx(tmp_path, 10_000)), "--fixtures", str(tmp_path)]
    said = CliRunner().invoke(app, asked).output
    assert "(urgent care, 100 m from the route)" in said
    assert f"(urgent care, 901 m from the route; {NO_HOURS})" in said


def test_the_sheet_of_a_plan_stored_before_the_count_is_as_it_was(tmp_path: Path) -> None:
    _map(tmp_path, *(("cafe", at, 0, None) for at in range(1_000, 10_000, 1_000)))
    plan, *_ = _score(tmp_path, "03:00")
    for result in plan.results:
        for each in result.measurements:
            for key in [k for k in each.values if "known_open" in k or k.endswith("_hours")]:
                del each.values[key]
    sheet = render_markdown(plan)
    assert "No hours on the map" not in sheet and "known to be" not in sheet


def test_the_words_a_watch_ranks_by_are_those_the_scorer_writes() -> None:
    from longrun.core.export.course import _LESS_USE, _NO_HOURS

    assert _NO_HOURS == NO_HOURS
    assert any(words in UNREAD_HOURS for words in _LESS_USE)
