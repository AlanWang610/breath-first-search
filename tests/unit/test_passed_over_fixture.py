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

import pytest

from longrun.core.geo.gpx import normalize
from longrun.core.models.geometry import Route
from longrun.core.models.plan import Attempt
from longrun.core.plan.attempts import attempt, carried
from longrun.core.plan.diff import place_along, runs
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


def _tried(name: str) -> tuple[Route, Route, Attempt]:
    kept, other, _ = _cases()[name]
    (case,) = [each for each in _built() if each["name"] == name]
    return kept, other, Attempt.model_validate(case["attempts"][0])


def _since(attempts: list[Attempt]) -> str | None:
    return attempts[0].options[0].since


@pytest.mark.parametrize("name", list(_cases()))
def test_a_way_the_line_was_moved_to_is_no_longer_passed_over(name: str) -> None:
    """San Francisco to Palo Alto: "Use 6B and lock it", and 6B was still "passed over, comfort
    better", to be used and locked again (results/181)."""
    kept, _, tried = _tried(name)
    (option,) = tried.options
    leaves = place_along(kept, *option.points[0], tried.start_m or 0.0)
    joins = place_along(kept, *option.points[-1], tried.end_m or 0.0)
    assert leaves is not None and joins is not None
    chosen = Route(id="o", points=normalize([(*p, None) for p in option.points]))
    moved = splice(kept, leaves, joins, chosen)

    taken = carried([tried], kept, moved)
    assert _since(taken) == "taken"
    # Put back, it is a way to choose again, and what it scored was against a line now gone twice.
    assert _since(carried(taken, moved, kept)) == "earlier"


@pytest.mark.parametrize("name", list(_cases()))
def test_a_change_elsewhere_leaves_a_passed_over_way_as_it_was(name: str) -> None:
    kept, _, tried = _tried(name)
    start = kept.points[2]
    aside = [(start.lat, start.lon), (start.lat - 3 * NORTH, start.lon + EAST)]
    beside = Route(id="o", points=normalize([(*p, None) for p in aside]))
    assert _since(carried([tried], kept, splice(kept, 100.0, 200.0, beside))) is None


def test_a_change_within_its_ends_makes_what_it_scored_of_an_earlier_line() -> None:
    kept, _, tried = _tried("around a block")
    between = [(LAT - 3 * NORTH, LON + e * EAST, None) for e in (15, 17)]
    below = Route(id="o", points=normalize(between))
    (after,) = carried([tried], kept, splice(kept, 740.0, 860.0, below))
    assert _since([after]) == "earlier"
    assert "against the line as it was then" in after.options[0].difference


def test_a_path_beside_the_road_is_not_the_road() -> None:
    """18 m to the side, the sheet had it that the runner was on the path (results/183)."""
    road = _line(_row(0, 40, 0))
    path = [(LAT + 0.36 * NORTH, LON + e * EAST) for e in range(10, 17)]
    assert not runs(road, [(LAT, LON + 9 * EAST), *path, (LAT, LON + 17 * EAST)])


def test_a_way_that_turns_round_sooner_is_not_taken_for_the_line_that_passes_it() -> None:
    """Every point of a shorter out-and-back is on the longer one."""
    longer = _line([*_row(0, 40, 0), *_row(39, 0, 0)])
    shorter = _line([*_row(0, 30, 0), *_row(29, 0, 0)])
    turns = [(p.lat, p.lon) for p in shorter.points[25:36]]
    assert not runs(longer, turns)
    assert runs(shorter, turns)


if __name__ == "__main__":
    FIXTURE.write_text(json.dumps(_built(), indent=1) + "\n", encoding="utf-8", newline="\n")
