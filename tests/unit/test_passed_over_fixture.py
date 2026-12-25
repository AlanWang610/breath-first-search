"""The passed-over lines the map's own tests read are ones `attempt()` made.

`ui/src/lib/alternatives.ts` splices one of these into the line, and a record written by hand
agreed with it about a shape the loop does not write: `Attempt.start_m`/`end_m` is the flagged
stretch, and an option's points run from where it leaves the line to where it rejoins, which
is further. So the browser's fixture is generated here and held to what the loop writes now.

To write it again: `uv run python tests/unit/test_passed_over_fixture.py`
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from longrun.core.geo.gpx import normalize
from longrun.core.models.geometry import Route
from longrun.core.plan.attempts import attempt
from longrun.core.plan.edits import splice

FIXTURE = Path(__file__).parents[2] / "ui" / "src" / "lib" / "fixtures" / "passed-over.json"

LAT, LON = 39.0997, -94.5786
EAST, NORTH = 0.000579, 0.00045  # 50 m of each at this latitude


def _line(steps: list[tuple[float, float]]) -> Route:
    """A route through (east, north) marks, in units of 50 m."""
    points = [(round(LAT + n * NORTH, 6), round(LON + e * EAST, 6), None) for e, n in steps]
    return Route(id="r", points=normalize(points), source="generated")


def _row(begin: int, end: int, north: float) -> list[tuple[float, float]]:
    step = 1 if end >= begin else -1
    return [(e, north) for e in range(begin, end + step, step)]


def _cases() -> dict[str, tuple[Route, Route, tuple[float, float]]]:
    """The line kept, the line passed over, and the flagged stretch on the first."""
    out = _line(_row(0, 40, 0))
    around = _line([*_row(0, 12, 0), *_row(12, 28, 5), *_row(28, 40, 0)])
    # The router's line along the other kerb: 18 m off, which is still "on the line".
    kerb = _line(
        [
            *_row(0, 8, 0),
            *_row(9, 12, 0.36),
            *_row(12, 28, 5),
            *_row(28, 31, 0.36),
            *_row(32, 40, 0),
        ]
    )
    there_and_back = _line([*_row(0, 40, 0), *_row(39, 0, 0)])
    home_by_another = _line([*_row(0, 40, 0), *_row(39, 28, 0), *_row(28, 12, 5), *_row(12, 0, 0)])
    lap = [*_row(0, 40, 0), *_row(40, 0, 8)]
    laps = _line([*lap, *lap, (0, 0)])
    second_lap = _line(
        [*lap, *_row(0, 12, 0), *_row(12, 28, 5), *_row(28, 40, 0), *lap[41:], (0, 0)]
    )
    total = laps.length_m
    return {
        "around a block": (out, around, (900.0, 980.0)),
        "from the other kerb": (out, kerb, (900.0, 980.0)),
        "on the way home": (there_and_back, home_by_another, (2900.0, 2980.0)),
        "on the second lap": (laps, second_lap, (total / 2 + 900.0, total / 2 + 980.0)),
    }


def _built() -> list[dict[str, Any]]:
    cases = []
    for name, (kept, other, span) in _cases().items():
        record = attempt(
            round=1,
            segment_id="s00001",
            span=span,
            kept=("original", kept, []),
            passed_over=[("alternative 1", other, [])],
        )
        cases.append(
            {
                "name": name,
                "route": kept.model_dump(mode="json"),
                "attempts": [record.model_dump(mode="json")],
                "passed_over_length_m": round(other.length_m, 1),
            }
        )
    return cases


def test_the_browsers_fixture_is_what_the_loop_records() -> None:
    assert json.loads(FIXTURE.read_text(encoding="utf-8")) == json.loads(json.dumps(_built()))


def test_the_fixture_shows_the_difference_it_is_for() -> None:
    """Spliced over the flagged stretch, each option goes over some of the line twice."""
    for case, (kept, other, span) in zip(_built(), _cases().values(), strict=True):
        (option,) = case["attempts"][0]["options"]
        replacement = Route(id="o", points=normalize([(*p, None) for p in option["points"]]))
        assert splice(kept, *span, replacement).length_m > other.length_m + 500


if __name__ == "__main__":
    FIXTURE.write_text(json.dumps(_built(), indent=1) + "\n", encoding="utf-8", newline="\n")
