"""Static map images (scope 7.9, ADR 0082): what is in the pixels, and what may be missing.

No network: `httpx.get` answers with a tile of one colour, drawn by the same code that has to
read it, so a test can say which pixels are background and which are the plan's.
"""

from __future__ import annotations

import base64
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from typer.testing import CliRunner

from longrun.cli.main import app
from longrun.core.data.cache import SqliteCache
from longrun.core.export import render
from longrun.core.export.render import HEIGHT, WIDTH, pixels_of, render_route, sheet_segments
from longrun.core.geo.gpx import gpx_places, gpx_write
from longrun.core.models.context import Budget
from longrun.core.models.geometry import Route, RoutePoint, Segment
from longrun.core.models.measurement import Flag, FlagKind, ScorerResult, Tier
from longrun.core.models.plan import Alternative, Attempt, Plan
from longrun.core.models.request import PlanRequest

GREEN = (20, 200, 40)
RED = (192, 57, 43)  # The safety tier's.
PURPLE = (122, 94, 168)  # A line that was passed over.


def _tile(colour: tuple[int, int, int] = GREEN) -> bytes:
    flat = np.empty((256, 256, 3), dtype=np.float32)
    flat[:] = colour
    return bytes(render._png(flat))


class _Response:
    def __init__(self, status: int, content: bytes) -> None:
        self.status_code, self.content = status, content
        self.headers = {"content-type": "image/png"}

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


@pytest.fixture
def tiles(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    import httpx

    asked: list[str] = []

    def fake_get(url: str, **kwargs: Any) -> _Response:
        asked.append(url)
        return _Response(200, _tile())

    monkeypatch.setattr(httpx, "get", fake_get)
    return asked


def _route() -> Route:
    points = [RoutePoint(lat=39.04, lon=-94.6 + i * 0.001, cum_dist_m=i * 86.4) for i in range(21)]
    return Route(id="r", points=points, source="generated")


def _plan() -> Plan:
    route = _route()
    segments = [
        Segment(
            id=f"s{i:05d}",
            index=i,
            start_idx=i * 5,
            end_idx=i * 5 + 5,
            cum_start_m=i * 432.0,
            length_m=432.0,
        )
        for i in range(4)
    ]
    flag = Flag(
        scorer="crossings",
        segment_id="s00002",
        kind=FlagKind.HARD,
        tier=Tier.SAFETY,
        severity=0.9,
        reason_code="unsignalized_crossing",
    )
    option = Alternative(
        option="B",
        label="alternative 1",
        points=[(39.04, -94.6), (39.043, -94.59), (39.04, -94.58)],
    )
    return Plan(
        id="p1",
        request=PlanRequest(mode="repair", date=date(2026, 9, 12)),
        route=route,
        segments=segments,
        results=[ScorerResult(name="crossings", flags=[flag])],
        residual_flags=[flag],
        attempts=[Attempt(round=1, segment_id="s00002", outcome="kept", options=[option])],
    )


def _draw(**kwargs: Any) -> tuple[Any, render.Rendered]:
    with SqliteCache(":memory:") as cache:
        drawn = render_route(
            kwargs.pop("route", _route()),
            cache=cache,
            budget=kwargs.pop("budget", Budget(imagery_tiles_max=render.TILES_PER_IMAGE)),
            **kwargs,
        )
    return pixels_of(drawn.png), drawn


def _has(pixels: Any, colour: tuple[int, int, int]) -> int:
    return int((np.abs(pixels - np.array(colour)).max(axis=-1) <= 1).sum())


def test_a_route_is_drawn_over_the_configured_background(tiles: list[str]) -> None:
    pixels, drawn = _draw()
    assert pixels.shape == (HEIGHT, WIDTH, 3)
    assert _has(pixels, GREEN) > WIDTH * HEIGHT / 2
    assert "National Map" in drawn.credit
    assert drawn.notes == ()
    assert 0 < len(tiles) <= render.TILES_PER_IMAGE


def test_a_plan_draws_its_flags_and_the_lines_it_passed_over(tiles: list[str]) -> None:
    plan = _plan()
    pixels, drawn = _draw(route=plan.route, plan=plan)
    assert _has(pixels, RED) and _has(pixels, PURPLE)
    assert "OpenStreetMap" in drawn.credit, "a drawn line is ODbL data in a picture"

    bare, _ = _draw(route=plan.route, plan=plan, layers=["basemap"])
    assert not _has(bare, RED) and not _has(bare, PURPLE)


def test_places_are_under_the_line_of_a_run_seen_whole(tiles: list[str]) -> None:
    from longrun.core.export.render import Dot, Stroke, draw

    def shown(spread: float) -> int:
        line = [(39.04, -94.6), (39.04, -94.6 + spread)]
        dots = [Dot(39.04, -94.6 + spread * i / 200, "#7a5ea8", place=True) for i in range(200)]
        with SqliteCache(":memory:") as cache:
            drawn = draw(
                [Stroke(line, "#c0392b", 6.0)],
                dots,
                line,
                provider=None,
                cache=cache,
                budget=Budget(),
            )
        return _has(pixels_of(drawn.png), RED)

    assert shown(0.5) > 1000, "forty kilometres: the line is what is seen"
    assert shown(0.01) == 0, "one kilometre: the places are"


def test_no_tile_costs_the_background_and_not_the_map(monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    def refuse(url: str, **kwargs: Any) -> _Response:
        raise httpx.ConnectError("no route to host")

    monkeypatch.setattr(httpx, "get", refuse)
    plan = _plan()
    pixels, drawn = _draw(route=plan.route, plan=plan)
    assert _has(pixels, RED)
    assert drawn.notes[0].startswith("no background (ConnectError")
    assert "National Map" not in drawn.credit, "credit for what was drawn, and only that"


def test_a_budget_that_runs_out_says_how_much_is_missing(tiles: list[str]) -> None:
    _, drawn = _draw(budget=Budget(imagery_tiles_max=2))
    assert len(tiles) == 2
    assert "tiles missing (BudgetExceeded" in drawn.notes[0]


def test_tiles_switched_off_is_said_and_asks_nobody(
    tiles: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LONGRUN_TILE_PROVIDER", "none")
    _, drawn = _draw()
    assert tiles == []
    assert "LONGRUN_TILE_PROVIDER=none" in drawn.notes[0]


def test_imagery_is_the_half_metre_kind(tiles: list[str]) -> None:
    _draw(layers=["imagery"], span=(400.0, 900.0))
    assert all("USGSNAIPImagery" in url for url in tiles)


def test_an_unknown_layer_is_refused_by_name() -> None:
    with pytest.raises(ValueError, match="heatmap.*choose from basemap"):
        _draw(layers=["heatmap"])


def test_a_long_credit_is_wrapped_and_not_cut() -> None:
    flat = np.zeros((HEIGHT, WIDTH, 3), dtype=np.float32)
    top = render._text(flat, "word " * 60, right=WIDTH - 6, bottom=HEIGHT - 6)
    assert HEIGHT - 6 - top == 4 * 14 + 4


# --- the surfaces -----------------------------------------------------------


def test_the_command_draws_one_image_for_each_segment_the_sheet_lists(
    tiles: list[str], tmp_path: Path
) -> None:
    plan = _plan()
    assert sheet_segments(plan) == ["s00002"]
    stored = tmp_path / "plan.json"
    stored.write_text(plan.model_dump_json(), encoding="utf-8")
    out = tmp_path / "maps"

    result = CliRunner().invoke(app, ["render", str(stored), "--flagged", "--out", str(out)])
    assert result.exit_code == 0, result.output
    assert [p.name for p in out.iterdir()] == ["s00002.png"]

    result = CliRunner().invoke(app, ["render", str(stored), "--segment", "s9", "--out", str(out)])
    assert result.exit_code == 2
    assert "no such segment: s9" in result.output


def _tool(name: str) -> Any:
    from longrun.tools.server import build_server

    return next(t for t in build_server()._tool_manager.list_tools() if t.name == name)


def test_the_tool_returns_the_image_or_writes_it(tiles: list[str], tmp_path: Path) -> None:
    line = gpx_write(_route(), tmp_path / "line.gpx")
    answer = _tool("render").fn(path=str(line), start_m=0.0, end_m=500.0)
    assert answer["checked"] is True
    assert base64.b64decode(answer["data_base64"]).startswith(b"\x89PNG")

    target = tmp_path / "maps" / "line.png"
    assert _tool("render").fn(path=str(line), destination=str(target))["wrote"] == str(target)
    assert target.read_bytes().startswith(b"\x89PNG")

    refused = _tool("render").fn(path=str(line), segment="s00001")
    assert refused["checked"] is False


def test_gpx_write_takes_waypoints_and_gpx_read_gives_them_back(tmp_path: Path) -> None:
    """Scope 7.9 spells both: `gpx_write(route, waypoints)`, and a read that parses them."""
    line = gpx_write(_route(), tmp_path / "line.gpx")
    out = tmp_path / "out.gpx"
    tap = {"lat": 39.041, "lon": -94.59, "label": "Tap", "kind": "water", "detail": "summer only"}
    assert _tool("gpx_write").fn(str(line), str(out), [tap])["waypoints"] == 1
    assert _tool("gpx_read").fn(str(out))["waypoints"] == [tap]

    bad = _tool("gpx_write").fn(str(line), str(out), [{**tap, "kind": "beer"}])
    assert "'beer' is not one of water" in bad["reason"]
    assert gpx_places(out)[0]["label"] == "Tap"
