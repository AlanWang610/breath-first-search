"""`POST /api/plans/{id}/reroute` against a running GraphHopper (M32).

`network`-marked, and skipped when nothing is listening or the graph is not Kansas City's.
The hermetic suite reaches the endpoint with the router stubbed (`tests/unit/test_api.py`),
which proves the right question reaches the router. What only a real one can show is that
the answer honours it: a via the line now passes through, and an avoid area it now goes
around.

    uv run longrun router-serve kcmetro
    LONGRUN_GRAPHHOPPER_URL=http://localhost:8993 \\
        uv run pytest tests/contract/test_reroute_live.py -m network
"""

from __future__ import annotations

import math
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from longrun.core.models.geometry import LatLon, Route
from longrun.core.models.plan import Plan
from longrun.core.models.request import PlanRequest

pytestmark = pytest.mark.network

fastapi = pytest.importorskip("fastapi", reason="the api extra is not installed")
from fastapi.testclient import TestClient  # noqa: E402

from longrun.api.app import create_app  # noqa: E402
from longrun.jobs.runner import JobRunner, JobStore  # noqa: E402

#: kc-stateline's own ends: 47th Street, Johnson County, Kansas to Jackson County, Missouri.
WEST = LatLon(lat=39.043, lon=-94.625)
EAST = LatLon(lat=39.043, lon=-94.588)
#: Four blocks north of the straight line, so a route through it cannot be the direct one.
NORTH = LatLon(lat=39.050, lon=-94.606)
#: A scorer that reads layers and nothing live, re-run so the job still re-scores.
ONLY = {"only": ["segment_hostility"]}


@pytest.fixture(scope="module")
def router_url() -> str:
    import httpx

    from longrun.core.routing.graphhopper import url_from_env

    url = url_from_env()
    try:
        info = dict(httpx.get(f"{url}/info", timeout=5.0).json())
    except Exception as exc:  # noqa: BLE001 - any failure to reach it is a skip
        pytest.skip(f"no GraphHopper at {url}: {exc}")
        raise
    west, south, east, north = info.get("bbox") or (0, 0, 0, 0)
    for point in (WEST, EAST, NORTH):
        if not (west <= point.lon <= east and south <= point.lat <= north):
            pytest.skip(f"the graph at {url} is not Kansas City's")
    return url


@pytest.fixture
def client(tmp_path: Path, router_url: str, monkeypatch: pytest.MonkeyPatch) -> Any:
    """An app over a fresh plans directory, routing on the live router.

    Empty fixtures and one re-scored scorer (`ONLY`): what is under test is the line, and a
    full re-score would reach for a forecast and make this a test of the weather service too.
    """
    from longrun.core.routing.graphhopper import GraphHopperRouter

    monkeypatch.setenv("LONGRUN_GRAPHHOPPER_URL", router_url)
    monkeypatch.setenv("LONGRUN_FIXTURES", str(tmp_path / "empty"))
    plans = tmp_path / "plans"
    line = GraphHopperRouter(router_url).route([WEST, EAST])
    request = PlanRequest(mode="generate", date=date(2026, 9, 15), start=WEST, end=EAST)
    plan = Plan(id="kc", request=request, route=line)
    (plans / "kc").mkdir(parents=True)
    (plans / "kc" / "plan.json").write_text(plan.model_dump_json(indent=2), encoding="utf-8")

    runner = JobRunner(JobStore(plans / "jobs"))
    try:
        with TestClient(create_app(runner, plans_dir=plans)) as made:
            made.runner = runner  # type: ignore[attr-defined]
            made.stored = plans / "kc" / "plan.json"  # type: ignore[attr-defined]
            yield made
    finally:
        runner.shutdown()


def _done(client: Any, response: Any) -> Plan:
    assert response.status_code == 202, response.text
    job_id = response.json()["job_id"]
    pad = client.runner.wait(job_id, timeout=120)
    assert pad.status == "complete", [event.message for event in client.runner.events(job_id)]
    return Plan.model_validate_json(client.stored.read_text(encoding="utf-8"))


def _nearest_m(route: Route, point: LatLon) -> float:
    """Metres from `point` to the nearest vertex of `route` - coarse, and enough here."""
    scale = math.cos(math.radians(point.lat))
    return min(
        math.hypot((p.lat - point.lat) * 111_320, (p.lon - point.lon) * 111_320 * scale)
        for p in route.points
    )


def test_a_reroute_draws_the_line_through_the_via_the_map_added(client: Any) -> None:
    before = Plan.model_validate_json(client.stored.read_text(encoding="utf-8"))
    assert _nearest_m(before.route, NORTH) > 300, "the direct line already passes the via"

    _done(client, client.post("/api/plans/kc/via", json={"at": f"{NORTH.lat},{NORTH.lon}"}))
    after = _done(client, client.post("/api/plans/kc/reroute", json=ONLY))

    assert after.route.source == "edited"
    assert _nearest_m(after.route, NORTH) < 60, "the redrawn line does not pass the via"
    assert after.route.length_m > before.route.length_m


def test_a_reroute_goes_around_the_area_the_map_drew(client: Any) -> None:
    before = Plan.model_validate_json(client.stored.read_text(encoding="utf-8"))
    middle = before.route.points[len(before.route.points) // 2]
    half = 0.0015
    ring = [
        [middle.lon - half, middle.lat - half],
        [middle.lon + half, middle.lat - half],
        [middle.lon + half, middle.lat + half],
        [middle.lon - half, middle.lat + half],
        [middle.lon - half, middle.lat - half],
    ]
    polygon = {"type": "Polygon", "coordinates": [ring]}

    _done(client, client.post("/api/plans/kc/avoid", json={"polygon": polygon}))
    after = _done(client, client.post("/api/plans/kc/reroute", json=ONLY))

    inside = [
        p
        for p in after.route.points
        if abs(p.lat - middle.lat) < half * 0.8 and abs(p.lon - middle.lon) < half * 0.8
    ]
    assert not inside, f"{len(inside)} point(s) of the redrawn line inside the avoided area"
    assert after.route.length_m > before.route.length_m


def test_a_stretch_has_other_ways_past_it(client: Any, router_url: str) -> None:
    """The map's "Find other ways", as far as the router (ADR 0084).

    `k` is honoured only between two points, which the pins either side of a stretch are. The
    lines are asked for and not scored: scoring one reaches for a forecast, and
    `test_alternatives.py` covers it with the router stubbed.
    """
    from longrun.core.plan.alternatives import propose
    from longrun.core.routing.graphhopper import GraphHopperRouter

    stored = Plan.model_validate_json(client.stored.read_text(encoding="utf-8"))
    total = stored.route.length_m
    start_m, end_m = total * 0.4, total * 0.6

    lines = propose(stored, start_m, end_m, GraphHopperRouter(router_url))

    assert lines, "a street grid has more than one way past 600 m of it"
    for line in lines:
        assert line.start_m < end_m, "an alternative that starts after the stretch it is for"
        assert line.end_m > start_m, "an alternative that ends before the stretch it is for"
        middle = LatLon(
            lat=line.points[len(line.points) // 2][0], lon=line.points[len(line.points) // 2][1]
        )
        assert _nearest_m(stored.route, middle) > 5, "the same line handed back as another"
