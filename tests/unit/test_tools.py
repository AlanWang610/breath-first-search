"""The MCP tool layer (scope 4.1, 7, 10.2).

The server is assembled but never run: what is worth testing is the *mapping* - which
scope 7 tools exist, which are honestly absent, and that nothing the scope names is simply
missing from the list. The wrappers themselves are thin by design, and the functions under
them have their own tests.

`mcp` is the `tools` extra, so these skip when it is not installed - the same treatment
`ingest` gets, and the reason CI now syncs the extras.
"""

from __future__ import annotations

import contextlib
import os
from pathlib import Path
from typing import Any

import pytest

from longrun.core.scorers.registry import SCORERS

mcp = pytest.importorskip("mcp.server.mcpserver", reason="the `tools` extra is not installed")


@pytest.fixture(scope="module")
def tools() -> dict[str, Any]:
    from longrun.tools.server import build_server

    server = build_server()
    return {tool.name: tool for tool in server._tool_manager.list_tools()}


#: Scope 7's own names, read off the tool tables, that this build cannot answer. They are
#: registered anyway and say why. `imagery_tile` left this set with ADR 0023, `cue_sheet` in
#: M10 by being built, `pin_waypoint` in M11 by giving a stored request an owner to be edited
#: through, `transit_at` in M26 by reading a frozen timetable (ADR 0065), `place_notes` by there
#: being somewhere to keep a note (ADR 0071), and `render` in M34 (ADR 0082). Nobody is left.
ABSENT: set[str] = set()


def test_every_scorer_is_reachable_as_a_tool(tools: dict[str, Any]) -> None:
    """Scope 3.9: a capability exists as a tool before it gets a UI control.

    Asserted against `SCORERS` rather than a hand-written list, so a scorer added in a
    later milestone and *not* exposed fails here instead of being quietly CLI-only.
    """
    missing = sorted(name for name in SCORERS if name not in tools)
    assert not missing, f"scorers with no tool: {missing}"


def test_the_tools_that_cannot_answer_are_registered_and_say_why(tools: dict[str, Any]) -> None:
    """M4's `NOT_YET_IMPLEMENTED` treatment, at the tool layer.

    A caller cannot tell a tool that is absent from the list from one that found nothing,
    so a capability the scope names and this build lacks is registered and reports the
    reason and what blocks it.
    """
    for name in ABSENT:
        assert name in tools, f"{name} should be registered and honest, not omitted"


@pytest.mark.parametrize("name", sorted(ABSENT))
def test_an_absent_tool_reports_a_reason_and_what_blocks_it(name: str) -> None:
    """This test used to require a `milestone`, and so it enforced the defect.

    It asserted every absent tool "says when it is expected" - and by the end of M7 four of
    the six were naming a milestone that had already shipped without them, to every MCP
    client that asked. A date in code is a claim with an expiry nobody tracks. What blocks
    a tool does not expire, so that is what is required now, from a closed vocabulary.
    """
    from typing import get_args

    from longrun.tools.base import Blocker
    from longrun.tools.server import build_server

    server = build_server()
    tool = next(t for t in server._tool_manager.list_tools() if t.name == name)
    answer = tool.fn()

    assert answer["checked"] is False
    assert answer["reason"], "an absent capability explains itself"
    assert answer.get("blocked_on") in get_args(Blocker), "and says what stands in the way"
    assert "milestone" not in answer, "a promise of when goes stale once its date passes"


def test_the_routing_and_editing_tools_the_scope_names_are_present(tools: dict[str, Any]) -> None:
    """The five that landed here because scope 9 and 10.1 already promised them."""
    for name in (
        "route",
        "alternatives",
        "map_match",
        "elevation_profile",
        "pacing_model",
        "import_route",
        "lock_segment",
        "route_diff",
        "distance_markers",
        "refresh_plan",
        "gpx_read",
        "gpx_write",
        "gpx_verify",
    ):
        assert name in tools


def test_the_agents_door_has_no_way_to_record_a_label(tools: dict[str, Any]) -> None:
    """ADR 0048: every other capability lands here first, and this one never does.

    `tools/` is the surface the planner acts through on a person's behalf, and saying what a
    person thinks of a route is the one thing it must not do on their behalf (ADR 0022). So
    two checks, because either alone has a way round it: no tool is *named* like one, and no
    module under `tools/` *imports* the label core under any name.
    """
    import ast
    from pathlib import Path

    import longrun.tools

    named = sorted(
        name
        for name in tools
        if any(word in name for word in ("label", "verdict", "judge", "prefer", "ledger"))
    )
    assert not named, f"tools that look like a way to record a label: {named}"

    importers = []
    for path in Path(longrun.tools.__file__).parent.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            modules = (
                [alias.name for alias in node.names]
                if isinstance(node, ast.Import)
                else [node.module or ""]
                if isinstance(node, ast.ImportFrom)
                else []
            )
            if any(module.startswith("longrun.core.labels") for module in modules):
                importers.append(path.name)
    assert not importers, f"tools/ modules importing the label core: {sorted(importers)}"


def test_a_tool_answers_rather_than_raising(tmp_path: Any) -> None:
    """Scope 3.6 at the one surface where the caller is a program.

    A program reading a stack trace learns less than one reading a reason, so a bad input
    comes back as `checked: false` rather than as an exception through the transport.
    """
    from longrun.tools.server import build_server

    server = build_server()
    gpx_read = next(t for t in server._tool_manager.list_tools() if t.name == "gpx_read")

    answer = gpx_read.fn(gpx_path=str(tmp_path / "nothing-here.gpx"))

    assert answer["checked"] is False
    assert "reason" in answer


def test_the_plan_tools_answer_about_a_file_that_is_not_there(
    tools: dict[str, Any], tmp_path: Any
) -> None:
    gone, out = str(tmp_path / "gone.json"), str(tmp_path / "out.fit")
    for answer in (
        tools["export"].fn(plan_path=gone, format="fit", destination=out),
        tools["distance_markers"].fn(path=gone),
        tools["route_diff"].fn(a=gone, b=gone),
        tools["gpx_verify"].fn(gpx_path=str(tmp_path / "gone.gpx"), date="2026-03-15"),
    ):
        assert answer["checked"] is False and "gone" in answer["reason"]


def test_verifying_a_broken_file_fails_check_one_and_runs_nothing_else(
    tools: dict[str, Any], tmp_path: Any
) -> None:
    path = tmp_path / "cut.gpx"
    path.write_text('<gpx version="1.1"><trk>', encoding="utf-8")
    answer = tools["gpx_verify"].fn(gpx_path=str(path), date="2026-03-15")
    first, *rest = answer["checks"]
    assert first["status"] == "failed" and "does not parse" in first["offenders"][0]
    assert [c["number"] for c in rest] == list(range(2, 11))
    assert {c["status"] for c in rest} == {"skipped"}
    assert answer["passed"] is False


def _track(path: Any, *points: tuple[str, str], ele: str = "3") -> Any:
    path.write_text(
        '<gpx version="1.1" creator="t" xmlns="http://www.topografix.com/GPX/1/1"><trk><trkseg>'
        + "".join(f'<trkpt lat="{a}" lon="{b}"><ele>{ele}</ele></trkpt>' for a, b in points)
        + "</trkseg></trk></gpx>",
        encoding="utf-8",
    )
    return path


#: `1e400` is written as a finite number and read as infinity.
OFF = ["95", "nan", "inf", "-inf", "1e400"]


@pytest.mark.parametrize("off", OFF)
@pytest.mark.parametrize("axis", ["lat", "lon"])
@pytest.mark.parametrize("first", [False, True], ids=["later point", "first point"])
def test_a_point_off_the_globe_fails_check_one(
    tools: dict[str, Any], tmp_path: Any, off: str, axis: str, first: bool
) -> None:
    """A number that is not a latitude raised, where a word that is not a number was an answer."""
    off = "181" if (off, axis) == ("95", "lon") else off
    bad = (off, "-122.4") if axis == "lat" else ("37.1", off)
    points = [bad, ("37.1", "-122.4")] if first else [("37.1", "-122.4"), bad]
    path = _track(tmp_path / "off.gpx", *points)
    answer = tools["gpx_verify"].fn(gpx_path=str(path), date="2026-03-15")
    assert answer["passed"] is False
    assert answer["checks"][0]["status"] == "failed"
    assert any(f'{axis} "{off}"' in offender for offender in answer["checks"][0]["offenders"])
    assert tools["gpx_read"].fn(gpx_path=str(path))["checked"] is False


@pytest.mark.parametrize("off", OFF)
def test_the_shell_refuses_a_file_with_a_point_off_the_globe(tmp_path: Any, off: str) -> None:
    from typer.testing import CliRunner

    from longrun.cli.main import app

    path = _track(tmp_path / "off.gpx", ("37.1", "-122.4"), (off, "-122.4"))
    args = ["repair", str(path), "--date", "2026-09-12", "--offline", "--out", str(tmp_path / "o")]
    ran = CliRunner().invoke(app, args)
    assert ran.exit_code == 2 and isinstance(ran.exception, SystemExit), ran.output
    assert "not on the globe" in ran.output
    assert not (tmp_path / "o" / "plan.json").exists()


@pytest.mark.parametrize("ele", ["nan", "inf", "-inf"])
def test_a_height_that_is_no_number_of_metres_is_no_height(
    tools: dict[str, Any], tmp_path: Any, ele: str
) -> None:
    from longrun.core.geo.gpx import gpx_read

    path = _track(tmp_path / "off.gpx", ("37.1", "-122.4"), ("37.1005", "-122.4"), ele=ele)
    assert [p.ele_m for p in gpx_read(path).points] == [None, None]
    answer = tools["gpx_verify"].fn(gpx_path=str(path), date="2026-03-15")
    assert answer["checks"][0]["status"] == "failed"


def test_import_route_reads_a_real_gpx(tmp_path: Any) -> None:
    """`import_route` is `gpx_read` under the name scope 7.8 gives it."""
    from longrun.core.geo.gpx import gpx_write
    from longrun.core.models.geometry import Route, RoutePoint
    from longrun.tools.server import build_server

    route = Route(
        id="r",
        points=[
            RoutePoint(lat=37.77 + i * 0.001, lon=-122.41, cum_dist_m=i * 111.0) for i in range(5)
        ],
    )
    path = gpx_write(route, tmp_path / "r.gpx")

    server = build_server()
    tool = next(t for t in server._tool_manager.list_tools() if t.name == "import_route")
    answer = tool.fn(gpx_path=str(path))

    assert answer["points"] == 5
    assert answer["length_m"] > 0


def test_the_server_says_what_it_is_for() -> None:
    """The instructions are the first thing a chat client reads, and they carry the one
    rule a caller most needs: tools measure, they do not decide."""
    from longrun.tools.server import build_server

    server = build_server()
    assert "do not decide" in (server.instructions or "")


# --- imagery_tile, which left ABSENT with ADR 0023 ---------------------------------


def _imagery_tool(settings: Any = None) -> Any:
    from longrun.tools.server import build_server

    server = build_server(settings)
    return next(t for t in server._tool_manager.list_tools() if t.name == "imagery_tile")


def test_imagery_tile_returns_a_tile_and_says_when_it_clamped(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End to end through the tool, with the server faked. Asked for zoom 18, which USGS
    does not serve, it returns the zoom-16 tile and says so rather than a 404 dressed up as
    "no imagery here"."""
    import base64

    import httpx

    from longrun.tools.base import ToolSettings

    class _Ok:
        status_code = 200
        content = b"\xff\xd8 imagery"
        headers = {"content-type": "image/jpeg"}

        def raise_for_status(self) -> None:
            return None

    monkeypatch.setattr(httpx, "get", lambda url, **kwargs: _Ok())
    tool = _imagery_tool(ToolSettings(cache_path=tmp_path / "c.sqlite"))

    answer = tool.fn(lat=37.7715, lon=-122.4686, zoom=18)

    assert answer["checked"] is True
    assert (answer["z"], answer["requested_zoom"]) == (16, 18)
    assert "clamped" in answer["note"]
    assert base64.b64decode(answer["data_base64"]) == b"\xff\xd8 imagery"
    assert "The National Map" in answer["attribution"]


def test_imagery_tile_switched_off_says_it_is_a_decision(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LONGRUN_TILE_PROVIDER", "none")

    answer = _imagery_tool().fn(lat=37.77, lon=-122.47)

    assert answer["checked"] is False
    assert answer["blocked_on"] == "decision"


def test_imagery_tile_refuses_a_map_provider_rather_than_serving_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A spot-check asks what is on the ground. A topographic map answers a different
    question while looking like an answer, so it is refused, not returned."""
    monkeypatch.setenv("LONGRUN_TILE_PROVIDER", "usgs-topo")

    answer = _imagery_tool().fn(lat=37.77, lon=-122.47)

    assert answer["checked"] is False
    assert "not aerial imagery" in answer["reason"]


# --- route, drawn with the runner's vector (M24) ---------------------------------------


def test_the_route_tool_draws_with_the_runners_saved_vector(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Chat routed with no model at all until M24, so a saved fit would never have reached
    that surface - nor had `--avoid-high-stress` (scope 3.9: one surface, one vector)."""
    from longrun.core.models.profile import (
        FittedRouting,
        PreferenceEntry,
        PreferenceProfile,
        Provenance,
    )
    from longrun.core.preferences.store import save_profile
    from longrun.core.routing.custom_model import CustomModelParams, to_custom_model
    from longrun.core.routing.graphhopper import NO_FERRY
    from longrun.tools.base import ToolSettings
    from longrun.tools.server import build_server

    fitted = CustomModelParams(unpaved=2.0)
    profile = PreferenceProfile(
        routing=PreferenceEntry(
            value=FittedRouting(params=fitted, labeler="runner-1"),
            provenance=Provenance.INFERRED,
        )
    )
    path = save_profile(profile, tmp_path / "profile.yaml")
    monkeypatch.setenv("LONGRUN_PROFILE_PATH", str(path))
    sent: list[Any] = []

    class _Router:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def encoded_values(self) -> frozenset[str]:
            return frozenset()

        def paths(self, body: dict[str, Any], waypoints: list[Any]) -> list[dict[str, Any]]:
            sent.append(body.get("custom_model"))
            return [{"points": {"coordinates": body["points"]}}]

    monkeypatch.setattr("longrun.core.routing.graphhopper.GraphHopperRouter", _Router)
    server = build_server(ToolSettings(root=tmp_path, router_url="http://router.invalid"))
    tool = next(t for t in server._tool_manager.list_tools() if t.name == "route")
    ends = [[37.7955, -122.3937], [37.7715, -122.4686]]

    fitted_answer = tool.fn(points=ends)
    neutral_answer = tool.fn(points=ends, neutral=True)

    drawn = to_custom_model(fitted, profile)["priority"]
    assert sent == [{"priority": [*drawn, NO_FERRY]}, {"priority": [NO_FERRY]}]
    assert fitted_answer["drawn_with"] == "fitted for runner-1: unpaved=2"
    assert "was not used" in neutral_answer["drawn_with"]

    from longrun.core.preferences.store import state_entry

    save_profile(state_entry(PreferenceProfile(), "scenery_vs_directness", -1.0), path)
    direct = tool.fn(points=ends)
    assert sent[-1]["distance_influence"] == 350
    assert "neutral" not in direct["drawn_with"] and "for directness" in direct["drawn_with"]


# --- transit_at, which left ABSENT in M26 ------------------------------------------------


def _transit_tool(root: Any) -> Any:
    from longrun.tools.base import ToolSettings
    from longrun.tools.server import build_server

    server = build_server(ToolSettings(root=root))
    return next(t for t in server._tool_manager.list_tools() if t.name == "transit_at")


def test_transit_at_answers_with_the_boards_near_a_point(tmp_path: Any) -> None:
    """A point, a date and a time in; the nearest station's board, read at the walk, out."""
    from datetime import date

    import geopandas as gpd
    from shapely.geometry import Point

    from longrun.core.data.timetable import (
        SLICE_FILE,
        SliceFeed,
        SliceService,
        SliceStop,
        TimetableSlice,
        write_slice,
    )

    gpd.GeoDataFrame(
        {"stop_key": ["t:P1"], "feed": ["t"], "name": ["Central"]},
        geometry=[Point(-122.3970, 37.7930)],
        crs="EPSG:4326",
    ).to_file(tmp_path / "transit_stops.gpkg", driver="GPKG")
    write_slice(
        TimetableSlice(
            feeds={"t": SliceFeed(feed="t", version="1", timezone="America/Los_Angeles")},
            stops={"t:P1": SliceStop(station="t:C", name="Central", lat=37.7930, lon=-122.3970)},
            services={"t:SAT": SliceService(days="0000010")},
            patterns=[("1", "subway", "Home")],
            departures=[("t:P1", "t:SAT", 18 * 3600 + 20 * 60, 0)],
        ),
        tmp_path / SLICE_FILE,
    )

    answer = _transit_tool(tmp_path).fn(
        lat=37.7936, lon=-122.3965, date=str(date(2026, 9, 12)), time="18:00"
    )

    assert answer["checked"] is True
    (board,) = answer["boards"]
    assert board["station"] == "Central" and 50 < board["walk_m"] < 120
    assert board["summary"] == "1 to Home 18:20"


def test_transit_at_reads_the_region_a_point_is_in(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It read a frozen slice and nothing else, so on a built region it could never answer."""
    from contextlib import contextmanager

    import longrun.runtime as runtime

    asked: list[tuple[str, bool]] = []

    class Stops:
        def __init__(self, connection: Any, region: str, source: Any, budget: Any) -> None:
            assert source.region == region
            asked.append((region, connection is not None))

        def has_layer(self, layer: str) -> bool:
            return layer == "transit_stops"

        def points_in_corridor(self, *_: Any, **__: Any) -> Any:
            import geopandas as gpd

            return gpd.GeoDataFrame({"stop_key": []}, geometry=[], crs="EPSG:4326")

    @contextmanager
    def database(root: Any) -> Any:
        yield object()

    monkeypatch.setattr(runtime, "region_database", database)
    monkeypatch.setattr("longrun.core.data.live.RegionLayerStore", Stops)
    answer = _transit_tool(tmp_path).fn(lat=39.04, lon=-94.58, date="2026-09-12")
    assert asked == [("kcmetro", True)]
    assert answer["checked"] is True and answer["boards"] == []


def test_transit_at_with_no_timetable_is_a_reason_and_not_a_gap(tmp_path: Any) -> None:
    """The tool exists; this data root has no slice. `blocked_on` is for a capability the
    build lacks, so it is left off - the `gpx_read` rule in `tools/base.unavailable`."""
    answer = _transit_tool(tmp_path).fn(lat=37.79, lon=-122.40, date="2026-09-12")

    assert answer["checked"] is False
    assert "none is frozen" in answer["reason"]
    assert "blocked_on" not in answer


#: Scope 7.4 and 7.7's rows, asked over a golden's fixtures with its cassette and no network.
ENVIRONMENT = {
    "heat_stress": ("max_wbgt_c", "nws|open_meteo"),
    "air_quality": ("max_observed_pm2_5_ug_m3", "airnow"),
    "cell_coverage": ("longest_gap_by_carrier", "fcc_lte"),
}


@pytest.mark.parametrize("name", sorted(ENVIRONMENT))
def test_the_environment_tools_answer_from_their_named_sources(name: str) -> None:
    """ADR 0074-0076 through the door an agent uses, not only through `longrun repair`."""
    from pathlib import Path

    from longrun.tools.base import ToolSettings
    from longrun.tools.server import build_server

    golden = Path(__file__).resolve().parents[1] / "golden" / "routes" / "synthetic-hazards"
    settings = ToolSettings(
        root=golden / "fixtures", cache_path=golden / "cache.sqlite", offline=True
    )
    server = build_server(settings)
    tool = next(t for t in server._tool_manager.list_tools() if t.name == name)
    answer = tool.fn(gpx_path=str(golden / "route.gpx"), date="2026-09-12", start="07:00")

    measured, source = ENVIRONMENT[name]
    summary = next(m["values"] for m in answer["measurements"] if m["segment_id"] == "route")
    assert summary[measured] is not None
    assert {c["source"] for c in answer["coverage"] if c["checked"]} & set(source.split("|"))


# --- services_along (scope 7.5, ADR 0078) -----------------------------------

KC = Path(__file__).resolve().parents[1] / "golden" / "routes" / "kc-stateline"


def test_services_along_takes_the_types_and_the_reach_the_scope_gives_it() -> None:
    from longrun.tools.base import ToolSettings
    from longrun.tools.resupply import services

    settings = ToolSettings(root=KC / "fixtures", offline=True)
    gpx = str(KC / "route.gpx")
    food = services(settings, gpx, types=["food"])
    assert {w["kind"] for w in food["waypoints"]} == {"food"}
    wide = services(settings, gpx, buffer_m=400.0, types=["food"])
    assert len(wide["waypoints"]) > len(food["waypoints"])

    refused = services(settings, gpx, types=["beer"])
    assert refused["checked"] is False and "no such type: beer" in refused["reason"]
    assert "buffer_m" in services(settings, gpx, buffer_m=-1.0)["reason"]


def test_the_services_command_says_where_things_are_and_what_was_not_checked() -> None:
    from typer.testing import CliRunner

    from longrun.cli.main import app

    result = CliRunner().invoke(
        app,
        ["services", str(KC / "route.gpx"), "--types", "water,medical"]
        + ["--fixtures", str(KC / "fixtures")],
    )
    assert result.exit_code == 0, result.output
    assert "km  water" in result.output and "toilet" not in result.output
    assert "longest stretch without water" in result.output
    assert "not checked: no places layer" in result.output


# --- scope 7.1's tools hand over a line, not its length (ADR 0090) ------------------------


class _Graph:
    """A router that draws a straight line in three edges on two ways."""

    bodies: list[dict[str, Any]] = []

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        pass

    def encoded_values(self) -> frozenset[str]:
        return frozenset({"lts", "surface"})

    def paths(self, body: dict[str, Any], waypoints: list[Any]) -> list[dict[str, Any]]:
        self.bodies.append(body)
        return [
            {
                "points": {"coordinates": [[-94.6, 39.0], [-94.6, 39.001], [-94.6, 39.003]]},
                "details": {
                    "osm_way_id": [[0, 1, 11], [1, 2, 12]],
                    "lts": [[0, 1, 0], [1, 2, 3]],
                    "surface": [[0, 2, "asphalt"]],
                },
            }
        ]


@pytest.fixture
def routing_tools(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    import geopandas as gpd
    from shapely.geometry import LineString

    from longrun.tools.base import ToolSettings
    from longrun.tools.server import build_server

    ways = gpd.GeoDataFrame(
        {"way_id": [11, 12], "highway": ["residential", "secondary"], "name": [None, "Main"]},
        geometry=[
            LineString([(-94.6, 39.0), (-94.6, 39.001)]),
            LineString([(-94.6, 39.001), (-94.6, 39.003)]),
        ],
        crs="EPSG:4326",
    )
    ways.to_file(tmp_path / "ways.geojson", driver="GeoJSON")
    _Graph.bodies = []
    monkeypatch.setattr("longrun.core.routing.graphhopper.GraphHopperRouter", _Graph)
    server = build_server(ToolSettings(root=tmp_path, router_url="http://router.invalid"))
    return {t.name: t.fn for t in server._tool_manager.list_tools()}


def test_a_drawn_route_is_a_gpx_with_the_tags_and_values_of_its_ways(
    routing_tools: dict[str, Any], tmp_path: Any
) -> None:
    """Scope 7.1: "returns GPX + per-segment OSM tags and encoded values". It returned a
    length, and every other tool here asks for a GPX."""
    from longrun.core.geo.gpx import gpx_read

    out = tmp_path / "mine.gpx"
    answer = routing_tools["route"](points=[[39.0, -94.6], [39.003, -94.6]], destination=str(out))

    assert answer["gpx_path"] == str(out)
    assert gpx_read(out).length_m == pytest.approx(answer["length_m"], abs=1.0)
    first, last = answer["ways"][0], answer["ways"][-1]
    assert (first["way_id"], first["tags"]["highway"]) == (11, "residential")
    assert first["encoded"] == {"lts": None, "surface": "asphalt"}
    assert (last["way_id"], last["tags"]["name"]) == (12, "Main")
    assert last["encoded"] == {"lts": 3, "surface": "asphalt"}
    assert first["start_m"] == 0.0 and last["end_m"] == pytest.approx(answer["length_m"], abs=0.2)


def test_the_route_tool_takes_an_avoid_area_and_a_custom_model(
    routing_tools: dict[str, Any],
) -> None:
    ring = [[-94.61, 39.0], [-94.609, 39.0], [-94.609, 39.001], [-94.61, 39.001], [-94.61, 39.0]]
    ends = [[39.0, -94.6], [39.003, -94.6]]
    model = {"distance_influence": 40}

    routing_tools["route"](
        points=ends,
        avoid_polygons=[{"type": "Polygon", "coordinates": [ring]}],
        custom_model=model,
    )
    refused = routing_tools["route"](
        points=ends, avoid_polygons=[{"type": "Point", "coordinates": [0, 0]}]
    )

    sent = _Graph.bodies[0]["custom_model"]
    assert sent["distance_influence"] == 40 and len(sent["areas"]["features"]) == 1
    # Not drawn without it: the line could run through what it was told to avoid.
    assert refused["checked"] is False and "avoid polygon 1" in refused["reason"]
    assert len(_Graph.bodies) == 1


def test_alternatives_takes_a_segment_by_its_number_on_the_sheet(
    routing_tools: dict[str, Any], tmp_path: Any
) -> None:
    out = tmp_path / "mine.gpx"
    drawn = routing_tools["route"](points=[[39.0, -94.6], [39.003, -94.6]], destination=str(out))

    none = routing_tools["alternatives"](gpx_path=str(out), segment_idx=99)

    assert none["checked"] is False
    assert none["reason"] == f"no segment 99: the route has {len(drawn['ways'])}"


def test_one_other_line_can_be_asked_for(
    routing_tools: dict[str, Any], tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The router counts its first line, which is the one given, so `k=1` was answered with "the
    router has no other line" where it had one (results/158)."""
    out = tmp_path / "mine.gpx"
    routing_tools["route"](points=[[39.0, -94.6], [39.003, -94.6]], destination=str(out))

    def alternatives(self: Any, line: Any, around: Any = None, k: int = 3, **_: Any) -> list[Any]:
        return [line, _beside(line), _beside(line)][:k]

    monkeypatch.setattr(_Graph, "alternatives", alternatives, raising=False)
    for k in (1, 2):
        answer = routing_tools["alternatives"](gpx_path=str(out), k=k, neutral=True)
        assert answer["count"] == k, answer
        assert {each["id"] for each in answer["candidates"]} == {"beside"}


def test_a_tool_for_one_scorer_runs_that_one(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from longrun.core.plan import pipeline
    from longrun.core.scorers.registry import closure
    from longrun.tools.base import ToolSettings, score_with

    asked: list[Any] = []
    whole = pipeline.score_once

    def spy(*args: Any, **kwargs: Any) -> Any:
        asked.append(kwargs.get("only"))
        return whole(*args, **kwargs)

    monkeypatch.setattr(pipeline, "score_once", spy)
    line = str(KC / "route.gpx")
    answer = score_with(ToolSettings(root=tmp_path), "crossings", line, "2026-09-12", "07:00")
    assert answer["name"] == "crossings" and asked == [closure(["crossings"])]


def test_the_services_command_with_no_layers_says_so_and_does_not_crash(tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from longrun.cli.main import app

    result = CliRunner().invoke(
        app, ["services", str(KC / "route.gpx"), "--fixtures", str(tmp_path)]
    )
    assert result.exit_code == 0, result.exception
    assert "not checked: no amenities layer: services not established" in result.output


@pytest.mark.parametrize("tool", ["route", "alternatives", "map_match", "cue_sheet"])
def test_a_tool_that_routes_asks_the_router_of_the_city_it_is_in(
    tool: str, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """All four asked port 8989, the Bay Area's, whatever the city, so none answered elsewhere."""
    from longrun.core.routing.base import RouterUnavailable
    from longrun.tools.base import ToolSettings
    from longrun.tools.server import build_server

    class Asked(Exception):
        pass

    asked: list[str | None] = []

    def told(url: str | None = None, **_: Any) -> Any:
        asked.append(url)
        raise (RouterUnavailable("asked") if tool in {"route", "alternatives"} else Asked)

    monkeypatch.setattr("longrun.core.routing.graphhopper.GraphHopperRouter", told)
    # Set for the one region a machine started with, and no reason to draw Boston on it.
    monkeypatch.setenv("LONGRUN_GRAPHHOPPER_URL", "http://bayarea.test")
    monkeypatch.setenv("LONGRUN_GRAPHHOPPER_URL_BOSTON", "http://boston.test")
    boston = [[42.3522, -71.0552], [42.3656, -71.1037]]
    gpx = tmp_path / "boston.gpx"
    points = "".join(f'<trkpt lat="{lat}" lon="{lon}"/>' for lat, lon in boston)
    gpx.write_text(
        '<gpx xmlns="http://www.topografix.com/GPX/1/1" version="1.1" creator="t">'
        f"<trk><trkseg>{points}</trkseg></trk></gpx>",
        encoding="utf-8",
    )
    server = build_server(ToolSettings.from_env({"LONGRUN_DATA_DIR": str(tmp_path)} | os.environ))
    call = next(t.fn for t in server._tool_manager.list_tools() if t.name == tool)
    with contextlib.suppress(Asked):
        call(**({"points": boston} if tool == "route" else _line_of(tool, str(gpx))))

    assert asked == ["http://boston.test"]


def _line_of(tool: str, gpx: str) -> dict[str, str]:
    return {"path" if tool == "cue_sheet" else "gpx_path": gpx}


def test_the_sweep_is_of_the_window_asked_for(tmp_path: Any) -> None:
    """Scope 7.7: `start_time_optimizer(gpx, date, window)`. It took a start and no window."""
    from longrun.tools.base import ToolSettings
    from longrun.tools.server import build_server

    golden = Path("tests/golden/routes/synthetic-hazards")
    server = build_server(
        ToolSettings(root=golden / "fixtures", cache_path=golden / "cache.sqlite", offline=True)
    )
    tools = {t.name: t.fn for t in server._tool_manager.list_tools()}
    sweep = tools["start_time_optimizer"]

    answer = sweep(gpx_path=str(golden / "route.gpx"), date="2026-09-12", window="09:00-11:00")
    starts = [m["segment_id"] for m in answer["measurements"] if "@" in m["segment_id"]]
    assert starts[0] == "start@09:00"
    assert starts[-1] == "start@11:00"

    refused = sweep(gpx_path=str(golden / "route.gpx"), date="2026-09-12", window="nine")
    assert refused["checked"] is False
    assert "HH:MM-HH:MM" in refused["reason"]


def test_ground_with_no_terrain_model_has_no_gain_rather_than_none_to_climb(
    routing_tools: dict[str, Any], tmp_path: Any
) -> None:
    out = tmp_path / "mine.gpx"
    routing_tools["route"](points=[[39.0, -94.6], [39.003, -94.6]], destination=str(out))

    answer = routing_tools["elevation_profile"](gpx_path=str(out), date="2026-09-12")

    assert answer["checked"] is False
    assert "terrain" in answer["reason"]


def test_the_cue_sheet_of_a_stored_plan_says_which_signals_to_cross_at(tmp_path: Path) -> None:
    """The plan's crossings count as signalized only for whoever is told (ADR 0002)."""
    from datetime import date

    from longrun.core.models.geometry import LatLon, Route, RoutePoint
    from longrun.core.models.plan import Plan
    from longrun.core.models.request import PlanRequest
    from longrun.core.models.routing import CueSheet
    from longrun.core.models.waypoint import PlanWaypoint
    from longrun.tools.base import ToolSettings
    from longrun.tools.server import build_server

    said = "cross Main Street at the signal at km 0.05"
    plan = Plan(
        id="p",
        request=PlanRequest(mode="repair", date=date(2026, 3, 15)),
        route=Route(
            id="r",
            points=[
                RoutePoint(lat=39.0 + i * 0.0009, lon=-94.5, cum_dist_m=i * 100.0) for i in (0, 1)
            ],
        ),
        segments=[],
        etas=[],
        cues=CueSheet(checked=True),
        waypoints=[
            PlanWaypoint(
                position=LatLon(lat=39.00045, lon=-94.5),
                kind="crossing",
                label=said,
                cum_dist_m=50.0,
                scorer="crossings",
            )
        ],
    )
    path = tmp_path / "plan.json"
    path.write_text(plan.model_dump_json(), encoding="utf-8")
    server = build_server(ToolSettings(root=tmp_path, cache_path=tmp_path / "c.sqlite"))

    answer = server._tool_manager.get_tool("cue_sheet").fn(path=str(path))

    assert answer["checked"] and answer["cross_at"] == [{"cum_dist_m": 50.0, "text": said}]


def _beside(line: Any) -> Any:
    """Another line between the same ends: a block to the east first, and then this one."""
    first, rest = line.points[0], [p for p in line.points if p.lat >= 39.0008]
    out = first.model_copy(update={"lon": first.lon + 0.0006, "cum_dist_m": 52.0})
    up = out.model_copy(update={"lat": rest[0].lat, "cum_dist_m": 52.0 + rest[0].cum_dist_m})
    on = [p.model_copy(update={"cum_dist_m": p.cum_dist_m + 104.0}) for p in rest]
    return line.model_copy(update={"id": "beside", "points": [first, out, up, *on]})


def test_other_lines_for_a_plan_whose_street_had_to_be_opened(
    routing_tools: dict[str, Any], tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The plan says "No line stays off East Camelback Road", and the tool answered with nothing
    and no reason: it closed the street again and never opened it."""

    def closed(areas: list[dict[str, Any]] | None) -> bool:
        return any("multiply_by" not in area["properties"] for area in areas or [])

    def alternatives(self: Any, line: Any, *around: Any, **kwargs: Any) -> list[Any]:
        return [] if closed(kwargs["avoid_polygons"]) else [line, _beside(line)]

    monkeypatch.setattr(_Graph, "alternatives", alternatives, raising=False)
    out = tmp_path / "mine.gpx"
    routing_tools["route"](points=[[39.0, -94.6], [39.003, -94.6]], destination=str(out))

    whole = routing_tools["alternatives"](gpx_path=str(out), avoid_names=["Main Street"])
    [line] = whole["candidates"]
    assert whole["notes"][1].startswith("No line stays off Main Street")
    assert "run along Main Street, which you asked to avoid" in line["along_avoided"][0]
    assert "reason" not in whole

    other = routing_tools["alternatives"](gpx_path=str(out), avoid_names=["Highway 19"])
    assert other["count"] == 1
    said = "no street called Highway 19 was found near this route, so it was not avoided"
    assert said in other["notes"][0]

    # A part of the line has the way round the part closed as well, and that is never opened.
    part = routing_tools["alternatives"](
        gpx_path=str(out), avoid_names=["Main Street"], start_m=50, end_m=150
    )
    assert part["count"] == 0
    assert part["reason"] == (
        "the router has no other line for km 0.05 to 0.15 that stays off what it is to avoid"
    )


def test_alternatives_stay_off_what_the_plan_behind_the_line_was_to_stay_off(
    routing_tools: dict[str, Any], tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A GPX says nothing of what the runner asked for, so other lines came back along it."""
    from datetime import date

    from longrun.core.geo.gpx import gpx_read
    from longrun.core.models.plan import Manifest, Plan
    from longrun.core.models.request import PlanRequest
    from longrun.core.preferences.store import load_defaults

    asked: list[Any] = []

    def alternatives(self: Any, line: Any, *around: Any, **kwargs: Any) -> list[Any]:
        asked.append(kwargs["avoid_polygons"])
        return [_beside(line)]

    monkeypatch.setattr(_Graph, "alternatives", alternatives, raising=False)
    out = tmp_path / "mine.gpx"
    routing_tools["route"](points=[[39.0, -94.6], [39.003, -94.6]], destination=str(out))
    request = PlanRequest(mode="repair", date=date(2026, 3, 15), avoid_names=["Main Street"])
    plan = Plan(
        id="p",
        request=request,
        route=gpx_read(out),
        segments=[],
        results=[],
        manifest=Manifest(),
        profile=load_defaults(),
    )
    stored = tmp_path / "plan.json"
    stored.write_text(plan.model_dump_json(), encoding="utf-8")

    from_plan = routing_tools["alternatives"](gpx_path=str(stored))
    from_name = routing_tools["alternatives"](gpx_path=str(out), avoid_names=["Main Street"])
    routing_tools["alternatives"](gpx_path=str(out))

    for areas in asked[:2]:
        assert areas and {area["properties"]["asked"] for area in areas} == {"Main Street"}
    assert asked[2] is None, "nothing named, nothing said to the router"
    for answer in (from_plan, from_name):
        assert "avoid 'Main Street': closed to running along it" in answer["notes"][0]


# --- an argument a tool does not know (ADR 0138) ------------------------------------------


def _called(name: str, **given: Any) -> str:
    """What the server says to a call it refuses."""
    import asyncio

    from mcp.server.mcpserver.exceptions import ToolError

    from longrun.tools.server import build_server

    with pytest.raises(ToolError) as refused:
        asyncio.run(build_server().call_tool(name, given))
    return str(refused.value)


def test_every_tool_refuses_an_argument_it_does_not_know() -> None:
    """`mcp` drops one with no word. Every tool, so that a new one cannot be left out."""
    import asyncio

    from mcp.server.mcpserver.exceptions import ToolError

    from longrun.tools.server import build_server

    server = build_server()
    listed = asyncio.run(server.list_tools())
    assert len(listed) > 50
    for tool in listed:
        assert tool.input_schema["additionalProperties"] is False, tool.name
        with pytest.raises(ToolError, match=f"{tool.name} does not know 'bogus_argument'"):
            asyncio.run(server.call_tool(tool.name, {"bogus_argument": 1}))


@pytest.mark.parametrize(
    ("tool", "wrong", "right"),
    [
        ("plan", "arive_by", "arrive_by"),
        ("plan", "from", "start"),
        ("plan", "avoid_name", "avoid_names"),
        ("repair", "start", "start_time"),
        ("pacing_model", "start_time", "start"),
        ("heat_stress", "start_time", "start"),
        ("edit_plan", "start", "start_time"),
        ("transit_at", "start_time", "time"),
        # `plan` hands this path back too, and every tool but two takes the plan's.
        ("export", "scratchpad_path", "plan_path"),
        # An hour is not a distance, however alike the two are spelled.
        ("lock_segment", "start_time", None),
        ("plan", "nonsense", None),
    ],
)
def test_the_refusal_names_the_argument_that_was_meant(
    tool: str, wrong: str, right: str | None
) -> None:
    said = _called(tool, **{wrong: "x"})
    assert f"{tool} does not know {wrong!r}" in said and "nothing was done" in said
    assert ("did you mean" in said) == (right is not None)
    assert right is None or f"did you mean {right}?" in said


def test_an_argument_left_empty_is_not_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A client that fills in every argument sends null, "" and 0 for "not given"."""
    import asyncio

    from longrun.tools.server import build_server

    gpx = "tests/golden/routes/synthetic-hazards/route.gpx"
    server = build_server()
    given = {"path": gpx, "interval": None, "date": None, "start": None}
    assert not asyncio.run(server.call_tool("distance_markers", given)).is_error

    nothing = str(tmp_path / "none.json")
    empty = {"plan_path": nothing, "place": "", "points": [], "mine": False}
    lock = {"operation": "lock", "start_m": 0, "end_m": 900}
    edit = {tool.name: tool.fn for tool in server._tool_manager.list_tools()}["edit_plan"]
    refresh = {"operation": "refresh", "date": "2026-12-28", "start_m": 0}
    for asked in (empty | lock, empty | refresh):
        with pytest.raises(FileNotFoundError):  # Past the arguments, and on to the plan.
            edit(**asked)
    # And as far as the plan: every argument there is, each empty one as empty as it can be.
    from longrun.agent import chat

    asked_for: list[Any] = []
    monkeypatch.setattr(chat, "apply", lambda proposal, *_: asked_for.append(proposal) or 1 / 0)
    none = empty | {"start_m": 0, "end_m": 0, "date": "", "start_time": "", "line": ""}
    for asked in (lock, {"operation": "refresh", "date": "2026-12-28"}, {"operation": "reroute"}):
        with pytest.raises(ZeroDivisionError):
            edit(**none | asked)
    locked, refreshed, rerouted = asked_for
    assert (locked.start_m, locked.end_m, locked.line, locked.place) == (0, 900, None, None)
    assert (str(refreshed.date), refreshed.start_time, refreshed.end_m) == (
        "2026-12-28",
        None,
        None,
    )
    assert rerouted.model_dump(exclude_defaults=True) == {"operation": "reroute", "summary": ""}
    assert "lock does not use `date`" in edit(**empty, **lock, date="2026-12-28")["reason"]


@pytest.mark.parametrize(
    ("dsn", "says"),
    [
        ("postgresql://u:secret@[bad/x", "does not parse"),
        ("postgresql://u:secret@127.0.0.1:1/x", "127.0.0.1"),
    ],
)
def test_no_password_is_shown_of_a_database_that_is_not_there(
    dsn: str, says: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """To a chat client, and in the terminal, whose output is what people paste."""
    from typer.testing import CliRunner

    from longrun.cli.main import app
    from longrun.regions.status import region_statuses_now

    told = [s.now_unknown or "" for s in region_statuses_now(region="boston", dsn=dsn)]
    monkeypatch.setenv("LONGRUN_POSTGIS_DSN", dsn)
    printed = CliRunner().invoke(app, ["region-terms", "deploy/regions/boston.yaml"])
    assert printed.exit_code == 2, printed.output
    for said in (*told, printed.output):
        assert says in said and "secret" not in said


def test_what_a_driver_says_of_an_address_is_told_without_its_password() -> None:
    import psycopg

    from longrun.core.data.postgis import DEFAULT_DSN, why_not_connected

    late = psycopg.errors.ConnectionTimeout("connection timeout expired")
    said = why_not_connected("postgresql://u:secret@db.example:1/x", late)
    assert said == "db.example: connection timeout expired"
    split = psycopg.OperationalError("failed to resolve host 'ret@localhost'")
    assert "does not parse" in why_not_connected("postgresql://u:sec@ret@localhost/x", split)
    label = UnicodeError("label empty or too long")
    assert "does not parse" in why_not_connected("postgresql://u:secret@a..b/x", label)
    says = psycopg.OperationalError("no user 'u' with secret\nmore")
    assert why_not_connected("postgresql://u:secret@h/x", says) == "no user 'u' with ..."
    # The default's password is its user's name, and is in this file.
    down = psycopg.OperationalError("longrun was refused")
    assert why_not_connected(DEFAULT_DSN, down) == "longrun was refused"


def test_a_refusal_says_why_where_a_tool_did_not_expect_it() -> None:
    gpx = "tests/golden/routes/synthetic-hazards/route.gpx"
    assert "does not match format" in _called("distance_markers", path=gpx, date="")


def test_a_chat_client_reads_the_refusal(tmp_path: Path) -> None:
    """Over the protocol: an error the model is shown, and no plan."""
    import asyncio

    from mcp.client import Client

    from longrun.tools.server import build_server

    async def ask() -> Any:
        async with Client(build_server()) as client:
            asked = {"start": "42.355,-71.066", "end": "42.374,-71.119", "date": "2026-12-28"}
            asked |= {"out_dir": str(tmp_path / "out"), "arive_by": "09:05"}
            return await client.call_tool("plan", asked)

    answer = asyncio.run(ask())
    assert answer.is_error and "did you mean arrive_by?" in answer.content[0].text
    assert not (tmp_path / "out").exists()


def test_an_hour_a_tool_would_not_use_is_refused(tools: dict[str, Any], tmp_path: Path) -> None:
    """The arguments are known, and were dropped beside another."""
    gpx = "tests/golden/routes/synthetic-hazards/route.gpx"
    both = tools["start_time_optimizer"].fn(gpx, "2026-09-12", window="09:00-11:00", start="16:00")
    assert both["checked"] is False and "not both" in both["reason"]
    alone = tools["distance_markers"].fn(gpx, start="16:00")
    assert alone["checked"] is False and "date" in alone["reason"]


def test_a_stored_plans_markers_are_not_asked_for_another_hour(
    tools: dict[str, Any], tmp_path: Path
) -> None:
    from datetime import date, datetime, timedelta

    from longrun.core.geo.gpx import gpx_read
    from longrun.core.models.plan import Plan
    from longrun.core.models.request import PlanRequest

    route = gpx_read(Path("tests/golden/routes/synthetic-hazards/route.gpx"))
    began = datetime(2026, 9, 12, 7)
    plan = Plan(
        id="p",
        request=PlanRequest(mode="repair", date=date(2026, 9, 12)),
        route=route,
        etas=[began + timedelta(seconds=30 * i) for i in range(len(route.points))],
    )
    path = tmp_path / "plan.json"
    path.write_text(plan.model_dump_json(), encoding="utf-8")
    markers = tools["distance_markers"].fn
    assert markers(str(path), "1km")["markers"][0]["eta"].startswith("2026-09-12T07")
    refused = markers(str(path), "1km", date="2026-09-13", start="16:00")
    assert refused["checked"] is False and "refresh_plan" in refused["reason"]


def test_a_gpx_is_timed_by_every_tool_as_a_plan_of_it_is(tmp_path: Path) -> None:
    """Scope 7.3: every tool takes its times from the pacing model, and 6.2 and 12: with what they
    rest on. The markers had no signals and no dirt in them, urgent care no dirt."""
    import asyncio

    import geopandas as gpd
    from shapely.geometry import LineString, Point
    from typer.testing import CliRunner

    from longrun.cli.main import app
    from longrun.core.models.plan import Plan
    from longrun.tools.base import ToolSettings
    from longrun.tools.server import build_server

    def layer(file: str, geometry: list[Any], **columns: list[Any]) -> None:
        frame = gpd.GeoDataFrame(columns, geometry=geometry, crs="EPSG:4326")
        frame.to_file(tmp_path / f"{file}.geojson", driver="GeoJSON")

    lats = [38.0 + i * 0.0005 for i in range(61)]
    ways = [LineString([(-94.5, a), (-94.5, b)]) for a, b in ((38.0, 38.01), (38.01, 38.03))]
    tags = {"highway": ["track", "residential"], "surface": ["dirt", "asphalt"]}
    layer("ways", ways, way_id=[1, 2], **tags)
    layer("nodes", [Point(-94.5, 38.015)], kind=["traffic_signals"])
    layer("amenities", [Point(-94.5, 38.001)], kind=["toilets"])
    layer("places", [Point(-94.499, 38.0275)], kind=["urgent_care"], name=["Clinic"])
    gpx = tmp_path / "line.gpx"
    line = "".join(f'<trkpt lat="{lat}" lon="-94.5"/>' for lat in lats)
    gpx.write_text(f'<gpx version="1.1"><trk><trkseg>{line}</trkseg></trk></gpx>', encoding="utf-8")

    asked = ["repair", str(gpx), "--score-only", "--date", "2026-03-15", "--start", "09:00"]
    asked += ["--fixtures", str(tmp_path), "--out", str(tmp_path / "out")]
    done = CliRunner().invoke(app, asked)
    assert done.exit_code == 0, done.output
    stored = tmp_path / "out" / "plan.json"
    plan = Plan.model_validate_json(stored.read_text(encoding="utf-8"))
    assert any("1 signal" in said for said in plan.pacing_caveats)

    server = build_server(ToolSettings(root=tmp_path, offline=True))

    def call(name: str, **given: Any) -> dict[str, Any]:
        found: dict[str, Any] = asyncio.run(server.call_tool(name, given)).structured_content
        return found

    when = {"date": "2026-03-15", "start": "09:00"}
    of_plan = call("distance_markers", path=str(stored), interval="1km")
    assert len(of_plan["markers"]) == 3 and of_plan["caveats"] == plan.pacing_caveats
    assert call("distance_markers", path=str(gpx), interval="1km", **when) == of_plan
    assert call("distance_markers", path=str(gpx))["caveats"] == [], "no times, so nothing of them"

    paced = call("pacing_model", gpx_path=str(gpx), **when)
    assert (paced["finish"], paced["caveats"]) == (plan.etas[-1].isoformat(), plan.pacing_caveats)

    beside = call("services_along", gpx_path=str(gpx), types=["medical"], **when)
    [clinic] = [w for w in plan.waypoints if w.kind == "medical"]
    assert clinic.eta is not None
    assert [w["eta"] for w in beside["waypoints"]] == [clinic.eta.isoformat()]
    assert beside["caveats"] == plan.pacing_caveats
    assert "caveats" not in call("services_along", gpx_path=str(gpx), types=["medical"])
