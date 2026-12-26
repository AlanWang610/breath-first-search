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
from longrun.core.plan.attempts import alternative, attempt, carried, way_on
from longrun.core.plan.diff import runs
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
    # Home along the street the way out was moved off, and off it again before the start.
    home = [*_row(99, 26, 0), *_row(26, 0, -4), (0, 0)]
    straight_out = _line([*_row(0, 100, 0), *home])
    moved_out = _line([*_row(0, 20, 0), *_row(20, 32, 4), *_row(32, 100, 0), *home])
    # The rest stop 600 m up a dead-end street.
    spur = _line([*_row(0, 20, 0), *((20, n) for n in (4, 8, 12, 8, 4)), *_row(20, 40, 0)])
    total = laps.length_m
    return {
        "around a block": (out, around, (900.0, 980.0)),
        "from the other kerb": (out, kerb, (900.0, 980.0)),
        "on the way home": (there_and_back, home_by_another, (2900.0, 2980.0)),
        "up a dead end and back": (out, spur, (900.0, 1100.0)),
        "beside the way home": (moved_out, straight_out, (1300.0, 1380.0)),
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
        if case["name"] == "up a dead end and back":
            continue  # It leaves and joins at one place, within the flag.
        (option,) = case["attempts"][0]["options"]
        replacement = Route(id="o", points=normalize([(*p, None) for p in option["points"]]))
        assert splice(kept, *span, replacement).length_m > other.length_m + 500


def _tried(name: str) -> tuple[Route, Route, Attempt]:
    kept, other, _ = _cases()[name]
    (case,) = [each for each in _built() if each["name"] == name]
    return kept, other, Attempt.model_validate(case["attempts"][0])


def _put_in(kept: Route, tried: Attempt) -> tuple[float, float, float]:
    found = way_on(kept, tried.options[0], tried.start_m or 0.0, tried.end_m or 0.0)
    assert found is not None
    return found


def _since(attempts: list[Attempt]) -> str | None:
    return attempts[0].options[0].since


@pytest.mark.parametrize("name", list(_cases()))
def test_a_way_the_line_was_moved_to_is_no_longer_passed_over(name: str) -> None:
    """San Francisco to Palo Alto: "Use 6B and lock it", and 6B was still "passed over, comfort
    better", to be used and locked again (results/181)."""
    kept, _, tried = _tried(name)
    (option,) = tried.options
    leaves, joins, _ = _put_in(kept, tried)
    chosen = Route(id="o", points=normalize([(*p, None) for p in option.points]))
    moved = splice(kept, leaves, joins, chosen)

    taken = carried([tried], kept, moved)
    assert _since(taken) == "taken"
    # Put back, it is a way to choose again, and what it scored was against a line now gone twice.
    assert _since(carried(taken, moved, kept)) == "earlier"


@pytest.mark.parametrize("name", list(_cases()))
def test_a_way_put_in_makes_the_run_that_was_passed_over(name: str) -> None:
    kept, other, tried = _tried(name)
    leaves, joins, more_m = _put_in(kept, tried)
    chosen = Route(id="o", points=normalize([(*p, None) for p in tried.options[0].points]))
    made = splice(kept, leaves, joins, chosen)
    assert made.length_m == pytest.approx(kept.length_m + more_m, abs=1.0)
    assert made.length_m == pytest.approx(other.length_m, abs=60.0)


def test_a_way_that_joins_the_line_on_a_later_lap_is_not_offered() -> None:
    """Boston: 303 m, "-134 m", and taking it cut 34.6 km out of the run (results/184). A plan
    stored with such a way still has it."""
    kept, _, tried = _tried("beside the way home")
    (option,) = tried.options
    # As it was recorded: up to where the way home leaves the street, and not to where it is joined.
    short = option.model_copy(
        update={"points": [p for p in option.points if p[1] < LON + 25.5 * EAST]}
    )
    assert way_on(kept, option, 1300.0, 1380.0) is not None
    assert way_on(kept, short, 1300.0, 1380.0) is None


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


def test_a_way_with_a_point_just_as_far_off_as_the_line_reaches_is_put_in() -> None:
    kept = _line([*_row(0, 100, 0), *_row(99, 0, 0)])
    side = 25.0 / 111_195.0 / NORTH
    out = [(4, side), (4, 2 * side), *_row(5, 15, 2 * side), (16, 2 * side), (16, side)]
    other = _line([*_row(0, 4, 0), *out, *_row(16, 100, 0), *_row(99, 0, 0)])
    option = alternative("B", ("alt", kept, []), ("original", other, []))
    assert option is not None
    found = way_on(kept, option, 200.0, 800.0)
    assert found is not None
    assert found[2] == pytest.approx(other.length_m - kept.length_m, abs=60.0)


def test_a_way_of_an_out_and_back_is_not_joined_on_the_way_home() -> None:
    """San Francisco: "avoid segment 20" took 7.5 km out of an 11.7 km run, for a way beside
    1.6 km of it, once the line had been moved between its ends (results/185)."""
    kept = _line([*_row(0, 100, 0), *_row(99, 0, 0)])
    passed_over = _line([*_row(0, 4, 0), *_row(4, 16, -4), *_row(16, 100, 0), *_row(99, 0, 0)])
    tried = attempt(
        round=1,
        segment_id="s00001",
        span=(300.0, 700.0),
        kept=("original", kept, []),
        passed_over=[("alternative 1", passed_over, [])],
    )
    north = [(LAT + 4 * NORTH, LON + e * EAST, None) for e in range(12, 25)]
    moved = splice(kept, 599.0, 1201.0, Route(id="o", points=normalize(north)))
    (after,) = carried([tried], kept, moved)

    assert _since([after]) == "earlier"
    assert after.start_m is not None and after.end_m is not None
    assert (after.start_m, after.end_m) == pytest.approx((300.0, 550.0), abs=60.0)
    assert way_on(moved, after.options[0], after.start_m, after.end_m) is None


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
