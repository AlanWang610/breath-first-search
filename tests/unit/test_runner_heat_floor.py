"""A heat limit the runner tightened counts wherever a start is judged by its heat (scope 6.3).

`profile floor wbgt_hard_c 27` made 28 C a hard flag and a warning, and the hour taken from a
window, the hour offered for a shut gate and the limits printed on the HTML sheet all went by the
shipped 30 C. Each is asked here through the commands a runner types.
"""

from __future__ import annotations

import json
from datetime import date, time, timedelta
from pathlib import Path
from typing import Any

import pytest
from tests.unit.test_gates import Ground, ground
from tests.unit.test_scorers import _close_caches
from typer.testing import CliRunner

from longrun.cli.main import app
from longrun.core.data.cache import SqliteCache, args_hash
from longrun.core.data.forecast import USER_AGENT_ENV_VAR, open_meteo_args, sample_points
from longrun.core.geo.gpx import gpx_write
from longrun.core.models.measurement import Flag, FlagKind
from longrun.core.models.plan import Plan
from longrun.core.plan.warnings import HOT_SAID

__all__ = ["_close_caches", "ground"]

DAY = date(2026, 9, 4)
#: Air temperature by the local hour, under a full cloud: WBGT under 26 C at six and over 27 at
#: eight.
WARMING = {4: 25.0, 5: 25.0, 6: 25.5, 7: 27.0, 8: 29.0, 9: 30.0, 10: 30.0}


@pytest.fixture(autouse=True)
def _open_meteo_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(USER_AGENT_ENV_VAR, "")


def _longrun(*asked: str) -> str:
    made = CliRunner().invoke(app, list(asked))
    assert made.exit_code == 0, made.output
    return made.output


def _forecast(ground: Ground, by_hour: dict[int, float]) -> Path:
    """The run's weather, recorded as Open-Meteo gives it: by the hour of UTC, seven ahead."""
    cache = SqliteCache(ground.root / "cache.sqlite")
    for day in (DAY - timedelta(days=1), DAY, DAY + timedelta(days=1)):
        hourly = {
            "time": [f"{day.isoformat()}T{h:02d}:00" for h in range(24)],
            "temperature_2m": [by_hour.get((h - 7) % 24, 25.0) for h in range(24)],
            "relative_humidity_2m": [90.0] * 24,
            "wind_speed_10m": [2.0] * 24,
            "cloud_cover": [100.0] * 24,
        }
        answer = {"hourly": hourly, "hourly_units": {"wind_speed_10m": "m/s"}}
        for site in sample_points(ground.run()[0]):
            key = args_hash(open_meteo_args(site.lat, site.lon, day))
            cache.put("open_meteo.forecast", key, day.isoformat(), answer)
    cache.close()
    return ground.root / "cache.sqlite"


def _stored(ground: Ground) -> Plan:
    text = (ground.root / "out" / "plan.json").read_text(encoding="utf-8")
    return Plan.model_validate_json(text)


def _repaired(ground: Ground, by_hour: dict[int, float], window: str) -> Plan:
    ground.written()
    line = ground.root / "line.gpx"
    gpx_write(ground.run()[0], line)
    _longrun(
        *("repair", str(line), "--date", DAY.isoformat(), "--start-window", window),
        *("--score-only", "--offline", "--fixtures", str(ground.root)),
        *("--cache", str(_forecast(ground, by_hour)), "--out", str(ground.root / "out")),
    )
    return _stored(ground)


def _peaks(plan: Plan) -> dict[str, float]:
    sweep = plan.result("start_time_optimizer")
    assert sweep is not None
    rows = [m.values for m in sweep.measurements if m.segment_id.startswith("start@")]
    return {str(row["start"]): float(row["peak_wbgt_c"] or 0.0) for row in rows}


def _hard(plan: Plan) -> list[Flag]:
    heat = plan.result("heat_stress")
    assert heat is not None
    return [flag for flag in heat.flags if flag.kind is FlagKind.HARD]


def _at_the_gate(plan: Plan) -> str:
    [said] = [text for text in plan.warnings if "SHUT AT YOUR HOUR" in text]
    return said


def test_the_hour_taken_from_a_window_keeps_to_the_runners_own_limit(ground: Ground) -> None:
    """A gate that opens at eight is worth a warm hour, and not one past the runner's limit."""
    ground.gate(0, 500, opening_hours="Mo-Su 08:00-17:00")
    shipped = _repaired(ground, WARMING, "06:00-08:30")
    peaks = _peaks(shipped)
    assert peaks["06:00"] < 26.0 and 27.0 < peaks["08:00"] < 30.0
    assert shipped.etas[0].time() == time(8) and not _hard(shipped)

    _longrun("profile", "floor", "wbgt_hard_c", "27")
    plan = _repaired(ground, WARMING, "06:00-08:30")
    assert plan.start_choice is not None
    assert _peaks(plan)[f"{plan.etas[0]:%H:%M}"] <= 27.0, plan.start_choice.reason
    assert not _hard(plan) and not any(HOT_SAID in text for text in plan.warnings)
    assert "Every start that is clear is in dangerous heat" in plan.start_choice.reason
    assert _at_the_gate(plan).endswith("finds it open, but is in dangerous heat.")


def test_the_dark_does_not_settle_it_between_two_hours_over_a_low_limit(ground: Ground) -> None:
    """Under the shipped 26 C no hour is warmer than another, whatever the runner's limit is."""
    dawn = {5: 23.0, 6: 23.5, 7: 24.5, 8: 25.5}
    shipped = _repaired(ground, dawn, "05:30-07:30")
    peaks = _peaks(shipped)
    assert 22.0 < peaks["05:30"] < peaks["07:30"] - 1.0 < 25.0
    assert shipped.etas[0].time() > time(5, 30), "the dark settles it"

    _longrun("profile", "floor", "wbgt_hard_c", "22")
    assert _repaired(ground, dawn, "05:30-07:30").etas[0].time() == time(5, 30)


def test_a_refresh_offers_a_start_by_the_limit_its_heat_is_flagged_by(ground: Ground) -> None:
    """The floor was raised after the plan was made, and the refresh applies it to both."""
    ground.gate(0, 500, opening_hours="Mo-Su 08:00-17:00")
    _repaired(ground, WARMING, "06:00-08:30")
    out = ground.root / "out" / "plan.json"
    how = [
        "--offline",
        "--fixtures",
        str(ground.root),
        "--cache",
        str(ground.root / "cache.sqlite"),
    ]
    _longrun("refresh", str(out), "--start", "06:00", *how)
    assert _at_the_gate(_stored(ground)).endswith("finds it open.")

    _longrun("profile", "floor", "wbgt_hard_c", "27")
    _longrun("refresh", str(out), "--start", "06:00", *how)
    assert _at_the_gate(_stored(ground)).endswith("finds it open, but is in dangerous heat.")
    _longrun("refresh", str(out), "--start", "08:00", *how)
    assert _hard(_stored(ground))


def test_the_html_sheet_has_the_limits_the_plan_was_flagged_by(ground: Ground) -> None:
    def header(plan: Path) -> str:
        page = _longrun("export", str(plan), "--html")
        return page.split("Peak WBGT", 1)[1].split("</li>", 1)[0]

    _repaired(ground, WARMING, "06:00-08:30")
    out = ground.root / "out" / "plan.json"
    assert "soft 26 / hard 30" in header(out)
    _longrun("profile", "floor", "wbgt_hard_c", "27.5")
    assert "soft 26 / hard 30" in header(out), "a stored plan is what it was"
    _repaired(ground, WARMING, "06:00-08:30")
    assert "soft 26 / hard 27.5" in header(out)
    # A plan whose heat has no limits written down was flagged by the shipped ones.
    stored: dict[str, Any] = json.loads(out.read_text(encoding="utf-8"))
    for result in stored["results"]:
        for measured in result["measurements"]:
            for key in ("soft_threshold_c", "hard_floor_c"):
                measured["values"].pop(key, None)
    out.write_text(json.dumps(stored), encoding="utf-8")
    assert "soft 26 / hard 30" in header(out)
