"""Sun and heat by hour, from segments and their arrival times (scope 9)."""

from __future__ import annotations

from datetime import datetime, timedelta

from tests.unit.test_export_html import _plan as _any_plan

from longrun.core.export.sheet_md import render_markdown
from longrun.core.models.geometry import Segment
from longrun.core.models.measurement import ScorerResult, SegmentMeasurement
from longrun.core.models.plan import Plan
from longrun.core.plan.by_hour import by_hour


def _plan(start: datetime) -> Plan:
    """Four half-hour segments; the last knows no temperature."""
    base = _any_plan()
    segments = [
        Segment(
            id=f"s{i:05d}", index=i, start_idx=i, end_idx=i + 1, cum_start_m=i * 5e3, length_m=5e3
        )
        for i in range(4)
    ]

    def result(name: str, rows: list[dict[str, float | None]]) -> ScorerResult:
        return ScorerResult(
            name=name,
            measurements=[
                SegmentMeasurement(segment_id=s.id, values=dict(row), confidence=1.0)
                for s, row in zip(segments, rows, strict=True)
            ],
        )

    wbgt = [21.0, 25.0, 19.0, None]
    return base.model_copy(
        update={
            "segments": segments,
            "etas": [start + timedelta(minutes=30 * i) for i in range(5)],
            "results": [
                result("heat_stress", [{"wbgt_c": v, "temp_c": v} for v in wbgt]),
                result(
                    "sun_exposure",
                    [{"shaded_fraction": f, "energy_j_m2": 5e5} for f in (0.0, 0.5, 1.0, 1.0)],
                ),
                result("lighting", [{"dark_fraction": f} for f in (0.0, 0.0, 1.0, 1.0)]),
            ],
        }
    )


def test_an_hour_takes_its_worst_heat_and_its_mean_shade() -> None:
    first, second = by_hour(_plan(datetime(2026, 7, 15, 19, 0)))
    assert (first.start.hour, first.from_km, first.to_km) == (19, 0.0, 10.0)
    assert (first.max_wbgt_c, first.temp_c) == (25.0, 23.0)
    assert (first.shaded_fraction, first.energy_j_m2, first.dark_fraction) == (0.25, 1e6, 0.0)
    assert second.max_wbgt_c == 19.0, "a segment with no reading is left out, not zero"


def test_a_run_past_midnight_is_listed_in_the_order_it_is_run() -> None:
    plan = _plan(datetime(2026, 7, 15, 23, 0))
    assert [h.start for h in by_hour(plan)] == [
        datetime(2026, 7, 15, 23, 0),
        datetime(2026, 7, 16, 0, 0),
    ]
    sheet = render_markdown(plan)
    assert sheet.index("| 23:00 |") < sheet.index("| 00:00 (dark) |")
    assert "1.00 MJ/m2" in sheet


def test_no_arrival_times_is_no_table() -> None:
    plan = _plan(datetime(2026, 7, 15, 19, 0)).model_copy(update={"etas": []})
    assert by_hour(plan) == []
