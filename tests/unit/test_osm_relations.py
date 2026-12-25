"""A place drawn as a relation is loaded, once, at a point somebody on foot can come to (ADR 0113).

A hospital of several buildings is a multipolygon relation, and a loader that read nodes and
closed ways sent a runner 1,268 m to the University of Kansas from the door of Saint Luke's.
The extract here is written by hand, so this runs wherever osmium is.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from shapely import from_wkb

osmium = pytest.importorskip("osmium")

#: A square of 0.01 degrees with its corner at the origin, and one beside it with no door.
CORNERS = {1: (0.0, 0.0), 2: (0.01, 0.0), 3: (0.01, 0.01), 4: (0.0, 0.01)}


def _extract(
    path: Path,
    *,
    nodes: dict[int, tuple[tuple[float, float], dict[str, str]]] | None = None,
    ways: dict[int, tuple[list[int], dict[str, str]]] | None = None,
    tags: dict[str, str] | None = None,
    members: list[tuple[str, int, str]] | None = None,
) -> Path:
    from osmium.osm.mutable import Node, Relation, Way

    every: dict[int, tuple[tuple[float, float], dict[str, str]]] = {
        n: (at, {}) for n, at in CORNERS.items()
    }
    every |= nodes or {}
    lines = {10: ([1, 2, 3], {}), 11: ([3, 4, 1], {})} | (ways or {})
    writer = osmium.SimpleWriter(str(path), overwrite=True)
    for ref, (at, said) in sorted(every.items()):
        writer.add_node(Node(id=ref, location=at, tags=said))
    for ref, (line, said) in sorted(lines.items()):
        writer.add_way(Way(id=ref, nodes=line, tags=said))
    given = {"type": "multipolygon", "amenity": "hospital", "name": "Saint Luke's"}
    drawn = members or [("w", 10, "outer"), ("w", 11, "outer")]
    writer.add_relation(Relation(id=7, members=drawn, tags=given | (tags or {})))
    writer.close()
    return path


def _amenities(path: Path) -> dict[int, tuple[str, float, float]]:
    from longrun.core.data.osm import read_points

    found: dict[int, tuple[str, float, float]] = {}
    for row in read_points(path):
        if row.table == "amenities":
            at: Any = from_wkb(bytes.fromhex(row.wkb_hex))
            found[row.osm_id] = (str(row.kind), round(at.x, 6), round(at.y, 6))
    return found


def _relation_id() -> int:
    from longrun.core.data.osm import RELATION_ID_BASE

    return -(RELATION_ID_BASE + 7)


def test_a_hospital_drawn_as_a_relation_is_loaded_on_its_outline(tmp_path: Path) -> None:
    (row,) = _amenities(_extract(tmp_path / "a.osm.pbf")).items()
    ref, (kind, x, y) = row
    assert (ref, kind) == (_relation_id(), "hospital")
    assert sorted((min(x, 0.01 - x), min(y, 0.01 - y))) == [0.0, 0.005], "a side's middle"


def test_a_relations_point_is_its_emergency_door_then_its_main_one(tmp_path: Path) -> None:
    side, main, ward, shut = (0.0, 0.006), (0.004, 0.0), (0.01, 0.008), (0.005, 0.01)
    doors = {
        20: (side, {"entrance": "yes"}),
        21: (main, {"entrance": "main"}),
        22: (ward, {"emergency": "emergency_ward_entrance"}),
        23: (shut, {"entrance": "exit"}),
        24: ((0.5, 0.5), {"emergency": "emergency_ward_entrance"}),
    }

    def at(*which: int) -> tuple[float, float]:
        nodes = {n: doors[n] for n in which}
        return _amenities(_extract(tmp_path / "b.osm.pbf", nodes=nodes))[_relation_id()][1:]

    assert at(20, 21, 22, 23, 24) == ward
    assert at(20, 21, 23, 24) == main
    assert at(20, 23, 24) == side
    assert at(23, 24) not in (shut, (0.5, 0.5)), "a way out, and another building's"


def test_a_place_already_loaded_is_not_loaded_again(tmp_path: Path) -> None:
    hospital = {"amenity": "hospital", "name": "Saint Luke's"}
    inside = {30: ((0.003, 0.003), hospital)}
    path = tmp_path / "c.osm.pbf"
    assert set(_amenities(_extract(path, nodes=inside))) == {30}
    # One of its own ways carries the tags too, under another name.
    closed = {12: ([1, 2, 3, 1], {"amenity": "hospital"})}
    own = [("w", 12, "outer")]
    assert set(_amenities(_extract(path, ways=closed, members=own))) == {-12}
    # Another kind, another name and another place are not doubles of it.
    others = {
        30: ((0.003, 0.003), {"amenity": "cafe", "name": "Saint Luke's"}),
        31: ((0.004, 0.003), {"amenity": "hospital", "name": "The Annexe"}),
        32: ((0.5, 0.5), hospital),
    }
    assert set(_amenities(_extract(path, nodes=others))) == {30, 31, 32, _relation_id()}


def test_a_double_that_does_not_say_it_takes_emergencies_does_not_hide_one_that_does(
    tmp_path: Path,
) -> None:
    inside = {30: ((0.003, 0.003), {"amenity": "hospital", "name": "Saint Luke's"})}
    found = _amenities(_extract(tmp_path / "d.osm.pbf", nodes=inside, tags={"emergency": "yes"}))
    assert set(found) == {30, _relation_id()}


def test_a_relation_that_is_no_place_or_is_not_here_is_nothing(tmp_path: Path) -> None:
    path = tmp_path / "e.osm.pbf"
    assert _amenities(_extract(path, tags={"type": "route"})) == {}
    assert _amenities(_extract(path, tags={"amenity": "school"})) == {}
    assert _amenities(_extract(path, members=[("w", 99, "outer")])) == {}


def test_a_site_of_scattered_parts_is_at_one_of_them(tmp_path: Path) -> None:
    """Stanford Hospital is a `site`: members with no ring round them."""
    path = _extract(tmp_path / "f.osm.pbf", tags={"type": "site"}, members=[("n", 2, "")])
    assert _amenities(path) == {_relation_id(): ("hospital", 0.01, 0.0)}
