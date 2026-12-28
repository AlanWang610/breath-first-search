"""The HTML sheet is self-contained, and stays that way (scope 9).

"No server required" is the property most easily lost by accident — one convenient CDN
link for a font or a charting library and the file silently stops working on a plane,
which is where a plan sheet is most likely to be read. So it is asserted directly rather
than trusted: no `src=`, no `href=` to anywhere, no `@import`, no `url(http`, in everything
this project writes. MapLibre's own text is carried whole and names URLs in its comments, so
what it does is asserted in a browser: `ui/gestures/sheet.spec.ts` opens the file and counts
the requests.

The rest is what a sheet has to survive: a plan where most scorers reported nothing, a
route with a name someone put an angle bracket in, and being rendered from `plan.json`
alone with the fixtures long gone.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from importlib.resources import files
from typing import Any

import pytest

from longrun.core.export.sheet_html import html_of, render_html
from longrun.core.export.sheet_md import render_markdown
from longrun.core.geo.dem import ElevationProfile
from longrun.core.models.coverage import CoverageEntry, CoverageManifest
from longrun.core.models.geometry import LatLon, Route, RoutePoint, Segment
from longrun.core.models.measurement import (
    Flag,
    FlagKind,
    ScorerResult,
    SegmentMeasurement,
    Tier,
)
from longrun.core.models.plan import Alternative, Attempt, Plan
from longrun.core.models.request import PlanRequest
from longrun.core.models.routing import Cue, CueSheet
from longrun.core.models.verification import CheckResult, VerifyReport
from longrun.core.models.waypoint import PlanWaypoint

START = datetime(2026, 9, 12, 7, 0)

#: Anything that would make the browser reach for the network.
EXTERNAL = re.compile(r"""(src\s*=|href\s*=|@import|url\(\s*['"]?http)""", re.I)


#: The library, and the data and drawing code that is ours.
LIBRARY = re.compile(r'<script id="maplibre">.*?</script>', re.S)


def _ours(html: str) -> str:
    """The page without the vendored library: every byte of it this project wrote."""
    stripped, count = LIBRARY.subn("", html)
    assert count == 1, "one library, in one element"
    return stripped


def _data(html: str) -> dict[str, Any]:
    found = re.search(r'id="sheet-data">(.*?)</script>', html, re.S)
    assert found is not None
    return dict(json.loads(found[1]))


def _plan(name: str = "Test route", *, empty: bool = False) -> Plan:
    points = [
        RoutePoint(
            lat=37.7955 + i * 0.0002,
            lon=-122.40 + i * 0.0004,
            cum_dist_m=i * 50.0,
            ele_m=10.0 + i * 2.0,
        )
        for i in range(12)
    ]
    route = Route(id="t", name=name, points=points)
    segments = [
        Segment(
            id=f"s{i:05d}",
            index=i,
            start_idx=i * 4,
            end_idx=min(i * 4 + 4, 11),
            cum_start_m=i * 200.0,
            length_m=200.0,
        )
        for i in range(3)
    ]

    results: list[ScorerResult] = []
    if not empty:
        results.append(
            ScorerResult(
                name="heat_stress",
                measurements=[
                    SegmentMeasurement(segment_id=s.id, values={"wbgt_c": 24.0 + i})
                    for i, s in enumerate(segments)
                ]
                + [SegmentMeasurement(segment_id="route", values={"max_wbgt_c": 26.0})],
                flags=[
                    Flag(
                        scorer="heat_stress",
                        segment_id="s00002",
                        kind=FlagKind.SOFT,
                        tier=Tier.PHYSIOLOGICAL,
                        severity=0.4,
                        reason_code="wbgt_above_soft_threshold",
                        detail="WBGT 26.0 C",
                    )
                ],
            )
        )
        results.append(
            ScorerResult(
                name="sun_exposure",
                measurements=[
                    SegmentMeasurement(segment_id=s.id, values={"shaded_fraction": 0.2 * i})
                    for i, s in enumerate(segments)
                ]
                + [
                    SegmentMeasurement(
                        segment_id="route",
                        values={"shaded_fraction": 0.3, "surface": "dem and canopy"},
                    )
                ],
            )
        )

    coverage = CoverageManifest()
    coverage.record(CoverageEntry(source="3dep", kind="surface_model", checked=True))
    coverage.record(
        CoverageEntry(source="closures", kind="closures", checked=False, reason="no adapter (M4)")
    )

    return Plan(
        id="plan-1",
        request=PlanRequest(mode="repair", date=date(2026, 9, 12)),
        route=route,
        segments=segments,
        results=results,
        etas=[START + timedelta(seconds=i * 30) for i in range(12)],
        residual_flags=[f for r in results for f in r.flags],
        coverage=coverage,
        elevation=ElevationProfile(gain_m=22.0, loss_m=0.0, min_ele_m=10.0, max_ele_m=32.0),
        verify=VerifyReport(
            results=[
                CheckResult(number=1, name="valid_gpx", status="passed"),
                CheckResult(
                    number=6,
                    name="no_active_closures",
                    status="skipped",
                    detail="no closures adapter",
                ),
            ]
        ),
    )


# --- self-containment -------------------------------------------------------


def test_the_sheet_reaches_for_nothing() -> None:
    """The property "no server required" actually means. Asserted, not assumed."""
    html = _ours(render_html(_plan()))
    found = EXTERNAL.search(html)
    assert found is None, (
        f"external reference: {html[max(0, found.start() - 60) : found.end() + 60]}"
    )


def test_the_sheet_is_one_document_with_its_own_styles() -> None:
    html = render_html(_plan())
    assert html.startswith("<!doctype html>")
    assert "<style>" in html
    assert "prefers-color-scheme: dark" in html, "the second theme is not optional"


def test_the_sheet_is_small_enough_to_send() -> None:
    """A sheet nobody can email is a sheet nobody reads.

    MapLibre is a megabyte of it, which is what a map with no server costs (ADR 0082).
    """
    html = render_html(_plan())
    assert len(html.encode("utf-8")) < 1_500_000
    assert len(_ours(html).encode("utf-8")) < 400_000


def test_the_map_is_in_the_file_and_the_drawing_is_too() -> None:
    """Scope 9: "embedded MapLibre map ... no server required"; SVG where there is no WebGL."""
    html = render_html(_plan())
    assert '<div id="map" hidden></div>' in html
    assert '<svg id="route-svg"' in html
    assert "sourceMappingURL" not in html, "developer tools would ask a server for it"
    data = _data(html)
    assert len(data["route"]) == 12
    assert [s["id"] for s in data["segments"]] == ["s00002"]
    assert "style" not in data, "the style is in sheet.js, and names no tiles"


def test_a_street_background_waits_to_be_asked_for() -> None:
    html = render_html(_plan())
    assert '<label class="switch" hidden><input type="checkbox" id="background">' in html
    assert "needs a connection" in html


def test_a_line_that_was_passed_over_is_dashed_on_both_maps() -> None:
    """Scope 9: "alternatives as dashed lines", under the name "What was tried" gives it."""
    option = Alternative(
        option="B",
        points=[(37.7957, -122.3996), (37.80, -122.398), (37.7965, -122.398)],
        label="alternative 1",
        length_delta_m=120.0,
    )
    tried = Attempt(round=1, segment_id="s00001", outcome="kept", options=[option])
    html = render_html(_plan().model_copy(update={"attempts": [tried]}))
    (drawn,) = _data(html)["options"]
    assert drawn["name"] == "1B"
    assert drawn["points"][1] == [-122.398, 37.8]
    assert 'stroke-dasharray="6 4"' in html
    assert "1B, not taken: +120 m" in html


# --- content ----------------------------------------------------------------


def test_segment_ids_and_reason_codes_reach_the_page() -> None:
    """Scope 9: "flagged segments with IDs". The id is how a user names one back to us."""
    html = render_html(_plan())
    assert "s00002" in html
    assert "wbgt_above_soft_threshold" in html


def test_what_was_not_checked_is_rendered_before_what_was() -> None:
    """Scope 3.6 in the place a user actually looks."""
    html = render_html(_plan())
    assert "NOT CHECKED" in html
    assert "no adapter (M4)" in html
    assert html.index("NOT CHECKED") < html.index(">checked<")


def test_a_skipped_check_is_not_shown_as_a_pass() -> None:
    html = render_html(_plan())
    assert "skipped" in html
    assert "1 passed, 0 failed, 1 skipped of 2" in html


def test_a_failed_check_names_what_failed_it() -> None:
    """Scope 7.9 asks for the offending segments, and the page gave only their number. It says them
    by kilometre: nobody can find `s00003` on a road."""
    failed = CheckResult(
        number=8,
        name="no_dangerous_crossings",
        status="failed",
        offenders=[f"s{i:05d}" for i in range(7)],
        at_m=[i * 400.0 for i in range(7)],
    )
    html = render_html(_plan().model_copy(update={"verify": VerifyReport(results=[failed])}))
    assert all(f"<li>at km {i * 0.4:.2f}</li>" in html for i in range(7))
    assert "<summary>2 more</summary>" in html


def test_a_checked_jurisdiction_is_named() -> None:
    """Two rows read "closures, closures, checked", and only the markdown said for where."""
    places = ["San Francisco (tiger:county:06075)", "San Francisco (tiger:place:0667000)"]
    entries = [
        CoverageEntry(source="closures", kind="closures", checked=yes, jurisdiction=place)
        for place, yes in zip(places, (True, False), strict=True)
    ]
    html = render_html(_plan().model_copy(update={"coverage": CoverageManifest(entries=entries)}))
    assert all(f"<td>{place}</td>" in html for place in places)


def test_attribution_is_rendered_from_the_sources_actually_used() -> None:
    assert "3DEP" in render_html(_plan()) or "public domain" in render_html(_plan())


def test_the_elevation_profile_is_drawn_from_stored_samples() -> None:
    """`plan.json` carries DEM elevations, so a sheet renders without the DEM."""
    html = render_html(_plan())
    assert "Elevation profile" in html
    assert "polyline" in html


# --- robustness -------------------------------------------------------------


def test_a_route_name_cannot_inject_markup() -> None:
    """Route names come from user-supplied GPX files."""
    html = render_html(_plan(name='<script>alert("x")</script>'))
    assert "<script>" not in _ours(html)
    assert "&lt;script&gt;" in html


def test_a_place_name_cannot_close_the_data_element() -> None:
    """A waypoint's label is whatever somebody typed into OpenStreetMap."""
    label = "</script><script>alert(1)</script>"
    tap = PlanWaypoint(
        kind="water",
        label=label,
        position=LatLon(lat=37.7960, lon=-122.399),
        cum_dist_m=100.0,
        scorer="water_distance",
    )
    html = render_html(_plan().model_copy(update={"waypoints": [tap]}))
    assert "<script>alert" not in html
    assert label in _data(html)["places"][0]["text"]


def test_both_formats_say_the_same_things() -> None:
    """Eight of the sheet's sections were in the markdown and missing here until M34."""
    plan = _plan()
    html = render_html(plan)
    headings = re.findall(r"(?m)^## (.*)$", render_markdown(plan))
    # Named differently because a page draws them rather than listing them.
    drawn = {"Summary", "Attribution"}
    missing = [h for h in headings if h not in drawn and f"<h2>{h}" not in html]
    assert not missing


def test_the_markdown_the_sheet_writes_becomes_the_same_thing_in_html() -> None:
    out = html_of(
        [
            "## Two & three",
            "",
            "- **bold** and `code <b>`",
            "  continued",
            "  - nested",
            "- after",
            "",
            "| a | b |",
            "|---|---:|",
            "| 1 | 2 |",
            "",
            "done",
        ]
    )
    assert "<h2>Two &amp; three</h2>" in out
    assert "<li><strong>bold</strong> and <code>code &lt;b&gt;</code><br>continued</li>" in out
    assert out.count("<ul>") == out.count("</ul>") == 2
    assert "<thead><tr><th>a</th><th>b</th></tr></thead>" in out
    assert "<tr><td>1</td><td>2</td></tr>" in out
    assert out.endswith("<p>done</p>")


def test_a_plan_where_nothing_ran_still_renders() -> None:
    """The M1 case, and the one a broken fixture directory produces."""
    html = render_html(_plan(empty=True))
    assert "<!doctype html>" in html
    assert "No segment was flagged" in html


def test_a_plan_with_no_elevation_still_renders() -> None:
    plan = _plan()
    stripped = plan.model_copy(update={"elevation": None})
    assert "<!doctype html>" in render_html(stripped)


@pytest.mark.parametrize("tier", list(Tier))
def test_every_tier_has_a_colour(tier: Tier) -> None:
    """A tier with no colour would draw as the default and read as unflagged."""
    from longrun.core.export.sheet_html import TIER_COLOUR

    assert tier in TIER_COLOUR


def test_a_turn_onto_a_way_with_no_name_says_what_the_way_is() -> None:
    """The Markdown sheet and the courses say it; the page a runner prints has to as well."""
    turns = [
        Cue(cum_dist_m=100.0, manoeuvre="left", street_name="State Line Road"),
        Cue(cum_dist_m=200.0, manoeuvre="right", way="sidewalk along State Line Road"),
        Cue(cum_dist_m=300.0, manoeuvre="left"),
    ]
    plan = _plan().model_copy(update={"cues": CueSheet(checked=True, cues=turns)})
    html = _ours(render_html(plan))
    table = html[html.index("sidewalk along State Line Road") - 300 :]
    assert "<td>State Line Road</td>" in table
    assert "<td>right</td><td>sidewalk along State Line Road</td>" in table
    assert "<td>unnamed way</td>" in table


def _stretched(plan: Plan, times: float) -> Plan:
    """The same plan `times` as long, as it is on the map."""
    points = [
        p.model_copy(
            update={
                "lat": 37.7955 + (p.lat - 37.7955) * times,
                "lon": -122.40 + (p.lon + 122.40) * times,
                "cum_dist_m": p.cum_dist_m * times,
            }
        )
        for p in plan.route.points
    ]
    segments = [
        s.model_copy(update={"cum_start_m": s.cum_start_m * times, "length_m": s.length_m * times})
        for s in plan.segments
    ]
    at = LatLon(lat=points[5].lat, lon=points[5].lon)
    food = PlanWaypoint(
        position=at, kind="food", label="Taqueria", cum_dist_m=250.0 * times, scorer="services"
    )
    route = plan.route.model_copy(update={"points": points})
    update = {"route": route, "segments": segments, "waypoints": [food]}
    return plan.model_copy(update=update)


def test_places_do_not_cover_the_line_of_a_long_run() -> None:
    """Acceptance #159: of a 56 km run past 757 places to eat, no pixel of the line was seen."""
    for times, under in ((1.0, False), (100.0, True)):
        drawing = _ours(render_html(_stretched(_plan(), times)))
        place, line = drawing.index("food: Taqueria"), drawing.index("<polyline")
        assert (place < line) is under


def test_the_worst_flag_is_drawn_last_and_labelled_first() -> None:
    plan = _plan()
    (soft,) = plan.residual_flags
    hard = soft.model_copy(
        update={"segment_id": "s00000", "kind": FlagKind.HARD, "tier": Tier.SAFETY}
    )
    data = _data(render_html(plan.model_copy(update={"residual_flags": [hard, soft]})))
    assert [(s["id"], s["rank"]) for s in data["segments"]] == [("s00002", 1), ("s00000", 0)]


def test_a_strip_of_one_value_is_one_bar_with_its_kilometres() -> None:
    from longrun.core.export.sheet_html import _band_svg

    plan = _stretched(_plan(), 40.0)
    flat = _band_svg(plan, "Darkness", {s.id: 0.0 for s in plan.segments}, "#000")
    assert flat.count("<rect") == 1 and "0.0 all the way" in flat and "s00000 to s00002" in flat
    assert ">2 km</text>" in flat and ">4</text>" in flat
    varied = _band_svg(plan, "WBGT", {s.id: float(s.index) for s in plan.segments}, "#000")
    assert varied.count("<rect") == 3 and "0.0 to 2.0" in varied


def test_the_background_map_goes_under_every_place() -> None:
    """Put under the ways not taken, it covered the dots a long run is opened with (results/170)."""
    script = (files("longrun.core.export") / "assets" / "sheet.js").read_text(encoding="utf-8")
    ids = [each for each in re.findall(r'id: "([a-z-]+)"', script) if each != "ground"]
    under = re.search(r'id: "tiles".*\}, "([a-z-]+)"\)', script)
    assert under is not None and under[1] == ids[0], "the lowest layer there is"


def test_the_sheets_map_keeps_a_stretch_shorter_than_a_pixel() -> None:
    script = (files("longrun.core.export") / "assets" / "sheet.js").read_text(encoding="utf-8")
    sources = script[script.index("function features(") :]
    assert "tolerance: 0" in sources[: sources.index("function boundsOf(")]


def test_a_flag_says_where_it_is_without_the_map() -> None:
    """Printed, or with no JavaScript, an ID alone finds nothing (results/172)."""
    plan = _stretched(_plan(), 40.0)
    table = _ours(render_html(plan)).split("Severity</th>")[1].split("</table>")[0]
    rows = re.findall(r"<td class='num'><code[^>]*>(s\d+)[^<]*</code><br>([\d.]+)( to| km)", table)
    starts = {s.id: f"{s.cum_start_m / 1000:.1f}" for s in plan.segments}
    assert rows and all(km == starts[segment] for segment, km, _ in rows)
