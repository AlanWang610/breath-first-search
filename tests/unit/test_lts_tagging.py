"""`regions.tags`: the level reaches the `.pbf` GraphHopper imports, and so does its date."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from longrun.regions.tags import TooFewScored, tag_extract

osmium = pytest.importorskip("osmium")

STAMP = "2026-12-17T21:20:51Z"


def _extract(path: Path) -> Path:
    from osmium.osm.mutable import Node, Way

    header = osmium.io.Header()
    header.set("osmosis_replication_timestamp", STAMP)
    header.add_box(osmium.osm.Box(0.0, 0.0, 1.0, 1.0))
    writer = osmium.SimpleWriter(str(path), header=header, overwrite=True)
    for node in (1, 2):
        writer.add_node(Node(id=node, location=(0.1 * node, 0.5), tags={}))
    for way, tags in {10: {"highway": "primary"}, 11: {"building": "yes"}}.items():
        writer.add_way(Way(id=way, nodes=[1, 2], tags=tags))
    writer.close()
    return path


def test_the_level_and_the_extracts_date_reach_the_tagged_file(tmp_path: Path) -> None:
    from longrun.core.data.osm import extract_box, extract_vintage

    out = tmp_path / "out.osm.pbf"
    done = tag_extract(_extract(tmp_path / "in.osm.pbf"), out, {10: 4}, log=lambda _: None)
    ways = {w.id: dict(w.tags) for w in osmium.FileProcessor(str(out)) if w.is_way()}
    assert ways == {10: {"highway": "primary", "lts": "4"}, 11: {"building": "yes"}}
    assert (done.roads, done.missing, done.levels[4]) == (1, 0, 1)
    assert extract_vintage(out) == STAMP
    assert extract_box(out) == (0.0, 0.0, 1.0, 1.0)


@pytest.mark.parametrize(
    ("tags", "marked"),
    [
        ({"sidewalk": "no"}, True),
        ({"sidewalk": "none"}, True),
        # Mapped as its own way, so this way has none: what the level already reads it as.
        ({"sidewalk": "separate"}, True),
        ({"sidewalk": "both"}, False),
        ({"sidewalk:right": "yes"}, False),
        # Nobody has said, which is most of them and is not "none" (scope 12).
        ({}, False),
    ],
)
def test_a_road_said_to_have_no_sidewalk_is_marked_and_an_untagged_one_is_not(
    tmp_path: Path, tags: dict[str, str], marked: bool
) -> None:
    from osmium.osm.mutable import Node, Way

    source, out = tmp_path / "in.osm.pbf", tmp_path / "out.osm.pbf"
    writer = osmium.SimpleWriter(str(source))
    for node in (1, 2):
        writer.add_node(Node(id=node, location=(0.1 * node, 0.5), tags={}))
    writer.add_way(Way(id=10, nodes=[1, 2], tags={"highway": "secondary", **tags}))
    writer.add_way(Way(id=11, nodes=[1, 2], tags={"building": "yes", **tags}))
    writer.close()

    done = tag_extract(source, out, {10: 3}, log=lambda _: None)

    ways = {w.id: dict(w.tags) for w in osmium.FileProcessor(str(out)) if w.is_way()}
    assert ways[10].get("no_sidewalk") == ("yes" if marked else None) and ways[10]["lts"] == "3"
    assert "no_sidewalk" not in ways[11], "a building is not a road without one"
    assert done.no_sidewalk == marked


def test_an_extracts_date_is_read_without_its_streets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A plain reader starts on the streets too, and freeing it waited for all of them: 6 s for
    the Bay Area, on every look at the region panel."""
    from longrun.core.data import osm

    asked: list[Any] = []
    real = osmium.io.Reader

    def reader(path: str, *entities: Any) -> Any:
        asked.append(entities)
        return real(path, *entities)

    monkeypatch.setattr(osmium.io, "Reader", reader)
    osm.extract_box(_extract(tmp_path / "in.osm.pbf"))
    osm.extract_vintage(tmp_path / "in.osm.pbf")
    assert asked == [(osmium.osm.osm_entity_bits.NOTHING,)] * 2


def test_a_table_from_another_extract_writes_nothing(tmp_path: Path) -> None:
    out = tmp_path / "out.osm.pbf"
    out.write_bytes(b"the one before")
    with pytest.raises(TooFewScored, match="different extract"):
        tag_extract(_extract(tmp_path / "in.osm.pbf"), out, {99: 1}, log=lambda _: None)
    assert out.read_bytes() == b"the one before"
    assert not (tmp_path / "~out.osm.pbf").exists()
