"""`region-init`: a spec from a polygon, every derivation checked against a known answer (M30).

The national indexes are stood in for by hand-built payloads in their real shapes - Geofabrik's
`index-v1.json` features, the WBD service's query answer, the Mobility Database's CSV columns -
so nothing here reaches the network.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml
from shapely.geometry import box, mapping
from typer.testing import CliRunner

from longrun.cli.main import app
from longrun.regions import init as derive
from longrun.regions.build import RegionSpec
from longrun.regions.routers import load_registry

KC = (-94.80, 38.94, -94.40, 39.22)


def _extract(id_: str, bounds: tuple[float, float, float, float]) -> dict[str, Any]:
    return {
        "type": "Feature",
        "properties": {
            "id": id_,
            "urls": {"pbf": f"https://download.geofabrik.de/{id_}-latest.osm.pbf"},
        },
        "geometry": mapping(box(*bounds)),
    }


INDEX = {
    "features": [
        _extract("north-america/us", (-125, 24, -66, 50)),
        _extract("north-america/us-midwest", (-105, 35, -80, 49)),
        # Missouri stops at State Line Road (~-94.61), so it cannot hold the Kansas side.
        _extract("north-america/us/missouri", (-94.61, 35.9, -89.1, 40.7)),
        _extract("north-america/us/kansas", (-102.1, 36.9, -94.58, 40.1)),
        # No pbf: never a candidate, however small.
        {"type": "Feature", "properties": {"id": "x", "urls": {}}, "geometry": mapping(box(*KC))},
    ]
}


def test_a_region_inside_one_state_reads_that_state() -> None:
    inside_missouri = box(-94.55, 38.95, -94.45, 39.10)
    chosen = derive.choose_extracts(inside_missouri, INDEX)
    assert [e.id for e in chosen] == ["north-america/us/missouri"]


def test_a_region_across_a_state_line_reads_both_states_not_the_sub_region() -> None:
    """Kansas City's box is forty kilometres wide; `us-midwest` is 2.3 GB to read it. The
    two states are the least-area cover, and they are clipped and merged."""
    chosen = derive.choose_extracts(box(*KC), INDEX)
    assert [e.id for e in chosen] == ["north-america/us/kansas", "north-america/us/missouri"]
    assert chosen[0].md5_url.endswith("kansas-latest.osm.pbf.md5")
    assert chosen[1].filename == "missouri-latest.osm.pbf"


def test_with_one_part_allowed_the_enclosing_sub_region_is_the_answer() -> None:
    chosen = derive.choose_extracts(box(*KC), INDEX, most=1)
    assert [e.id for e in chosen] == ["north-america/us-midwest"]


def test_no_cover_is_an_empty_answer() -> None:
    assert derive.choose_extracts(box(10, 10, 11, 11), INDEX) == []


def test_a_polygon_outside_the_states_is_told_from_one_that_crosses_a_shore() -> None:
    """London was derived without a word, and the terrain step failed with an IndexError."""
    britain = _extract("europe/great-britain", (-8, 50, 2, 59))
    index = {"features": [*INDEX["features"], britain]}
    assert derive.outside_us(box(-0.2, 51.4, 0.0, 51.6), index)
    assert derive.outside_us(box(-30, 40, -29, 41), index), "open ocean"
    assert not derive.outside_us(box(*KC), index)
    assert not derive.outside_us(box(-102.3, 37, -101.1, 38), index), "a sixth of it outside"


def test_basins_come_from_the_wbd_answer_sorted_and_deduplicated() -> None:
    payload = {
        "features": [
            {"attributes": {"huc4": "1030", "name": "Lower Missouri"}},
            {"attributes": {"huc4": "1024", "name": "Missouri-Nishnabotna"}},
            {"attributes": {"huc4": "1030", "name": "Lower Missouri"}},
        ]
    }
    assert [b.huc4 for b in derive.basins_from_wbd(payload)] == ["1024", "1030"]


def test_a_wbd_error_is_raised_not_read_as_no_basins() -> None:
    with pytest.raises(ValueError, match="error"):
        derive.basins_from_wbd({"error": {"code": 400}})


def _row(
    id_: str, provider: str, bounds: tuple[float, ...], status: str = "active"
) -> dict[str, str]:
    minx, miny, maxx, maxy = bounds
    return {
        "id": id_,
        "data_type": "gtfs",
        "provider": provider,
        "status": status,
        "urls.direct_download": f"https://example.org/{id_}.zip",
        "urls.license": "",
        "location.bounding_box.minimum_longitude": str(minx),
        "location.bounding_box.minimum_latitude": str(miny),
        "location.bounding_box.maximum_longitude": str(maxx),
        "location.bounding_box.maximum_latitude": str(maxy),
    }


def test_feeds_are_active_local_and_keyed_as_a_person_would_key_them() -> None:
    rows = [
        _row("1", "Kansas City Area Transportation Authority (KCATA)", (-94.9, 38.8, -94.2, 39.4)),
        _row("2", "Johnson County Transit", (-94.9, 38.7, -94.6, 39.1)),
        _row("3", "Amtrak", (-124, 25, -68, 49)),
        _row(
            "4",
            "Kansas City Area Transportation Authority (KCATA)",
            (-94.9, 38.8, -94.2, 39.4),
            "deprecated",
        ),
        _row("5", "Somewhere Else Transit", (-80, 30, -79, 31)),
        {**_row("6", "A Realtime Feed", (-94.9, 38.8, -94.2, 39.4)), "data_type": "gtfs_rt"},
    ]
    kept, dropped = derive.feeds_from_catalog(rows, KC)
    assert [f.key for f in kept] == ["kcata", "johnson-county-transit"]
    assert any("Amtrak" in d and "intercity" in d for d in dropped)
    assert any("deprecated" in d for d in dropped)
    assert not any("Somewhere Else" in d for d in dropped), "a feed elsewhere is not news"


def test_a_citys_own_system_is_not_intercity_because_the_region_is_small() -> None:
    """Boston's region is 0.012 square degrees, and the MBTA's box is 163 times it."""
    boston = (-71.15, 42.31, -71.02, 42.40)
    rows = [
        _row(
            "437", "Massachusetts Bay Transportation Authority (MBTA)", (-71.8, 41.6, -70.6, 42.8)
        ),
        _row("11", "Amtrak", (-124, 25, -68, 49)),
    ]
    kept, dropped = derive.feeds_from_catalog(rows, boston)
    assert [f.key for f in kept] == ["mbta"]
    assert len(dropped) == 1 and "Amtrak" in dropped[0]


def test_two_feeds_with_one_name_get_two_keys() -> None:
    rows = [_row("1", "Metro (RT)", KC), _row("2", "Metro (RT)", KC)]
    kept, _ = derive.feeds_from_catalog(rows, KC)
    assert [f.key for f in kept] == ["rt", "rt-2"]


def test_the_next_port_leaves_room_for_the_admin_connector() -> None:
    assert derive.next_port([8989, 8991, 8997]) == 8999
    assert derive.next_port([]) == 8989


def test_the_heap_is_sized_by_the_extract_not_the_area() -> None:
    assert derive.heap_for(None) == derive.UNSIZED_HEAP
    assert derive.heap_for(2.0) == "1g"
    assert derive.heap_for(233.0) == "6g"


def _derived(tmp: Path) -> derive.Derived:
    return derive.Derived(
        name="kcnew",
        bounds=KC,
        extracts=[
            derive.Extract(
                id=f"north-america/us/{state}",
                url=f"https://download.geofabrik.de/north-america/us/{state}-latest.osm.pbf",
                area=1.0,
            )
            for state in ("kansas", "missouri")
        ],
        basins=[derive.Basin("1027", "Kansas"), derive.Basin("1030", "Lower Missouri")],
        feeds=[
            derive.Feed(
                key="kcata",
                provider="KCATA",
                url="https://ridekc.org/static-gtfs",
                mdb_id="9",
                licence_url="https://example.org/terms",
            )
        ],
        port=8999,
        xmx="2g",
        notes=["gtfs: Amtrak (mdb-3): an intercity operator, not loaded"],
    )


def test_names_yaml_reads_as_something_else_stay_names(tmp_path: Path) -> None:
    """Codex on #30: `on` passes the name check, and bare YAML loads it as `True`. A feed
    keyed by an acronym such as `(511)` was the same bug as a number."""
    derived = _derived(tmp_path)
    for name in ("on", "no", "null", "true"):
        derived.name = name
        derived.feeds = [
            derive.Feed(key=key, provider=key, url="https://example.org/f", mdb_id="1")
            for key in ("511", "off")
        ]
        text = derive.render_spec(derived, polygon_file="p.geojson", on=date(2026, 12, 18))
        loaded = yaml.safe_load(text)
        assert loaded["name"] == name
        assert list(loaded["gtfs"]) == ["511", "off"]


def test_a_two_line_note_stays_inside_its_comment(tmp_path: Path) -> None:
    """An HTTP error's second line became a top-level key of a real spec (ADR 0088)."""
    derived = _derived(tmp_path)
    mirror = "https://files.example.org/9/latest.zip"
    derived.feeds = [replace(derived.feeds[0], mirror_url=mirror)]
    plain = yaml.safe_load(derive.render_spec(derived, polygon_file="p", on=date(2026, 12, 24)))
    derived.notes.append(
        "gtfs: x did not download (404\nFor more information check: https://e.org)"
    )
    text = derive.render_spec(derived, polygon_file="p", on=date(2026, 12, 24))
    assert yaml.safe_load(text) == plain
    assert plain["gtfs"]["kcata"]["mirror_url"].endswith("latest.zip")


def test_a_rendered_spec_loads_as_a_region_spec(tmp_path: Path) -> None:
    (tmp_path / "kcnew.geojson").write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [{"type": "Feature", "properties": {}, "geometry": mapping(box(*KC))}],
            }
        ),
        encoding="utf-8",
    )
    spec_path = tmp_path / "kcnew.yaml"
    spec_path.write_text(
        derive.render_spec(_derived(tmp_path), polygon_file="kcnew.geojson", on=date(2026, 12, 18)),
        encoding="utf-8",
    )
    spec = RegionSpec.load(spec_path)
    assert spec.name == "kcnew"
    assert spec.huc4 == ["1027", "1030"]
    assert spec.gtfs["kcata"].url == "https://ridekc.org/static-gtfs"
    assert spec.gtfs["kcata"].redistribution is None, "a grant is a person's (ADR 0066)"
    assert spec.osm_extract is not None and spec.osm_extract.name == "kcnew.osm.pbf"
    assert spec.shape().bounds == pytest.approx(KC)
    text = spec_path.read_text(encoding="utf-8")
    assert "kansas-latest.osm.pbf" in text and "missouri-latest.osm.pbf" in text
    assert "merged" in text


runner = CliRunner()


def test_region_init_writes_spec_polygon_router_entry_and_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "deploy/regions").mkdir(parents=True)
    (tmp_path / "deploy/graphhopper").mkdir(parents=True)
    (tmp_path / "deploy/regions/routers.yaml").write_text("kcmetro:\n  port: 8993\n  xmx: 2g\n")
    national = tmp_path / "data/national"
    national.mkdir(parents=True)
    (national / "geofabrik-index-v1.json").write_text(json.dumps(INDEX))
    header = ",".join(_row("1", "x", KC))
    (national / "mdb-feeds_v2.csv").write_text(
        header
        + "\n"
        + ",".join(_row("1", "Johnson County Transit", (-94.9, 38.7, -94.6, 39.1)).values())
        + "\n"
    )

    class _Answer:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return {"features": [{"attributes": {"huc4": "1030", "name": "Lower Missouri"}}]}

    monkeypatch.setattr("httpx.get", lambda *a, **k: _Answer())
    polygon = tmp_path / "poly.geojson"
    polygon.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [{"type": "Feature", "properties": {}, "geometry": mapping(box(*KC))}],
            }
        )
    )

    result = runner.invoke(app, ["region-init", str(polygon), "--name", "kcnew"])
    assert result.exit_code == 0, result.output
    assert "north-america/us/kansas + north-america/us/missouri" in result.output
    spec = RegionSpec.load(Path("deploy/regions/kcnew.yaml"))
    assert spec.huc4 == ["1030"] and list(spec.gtfs) == ["johnson-county-transit"]
    assert '"kcnew":\n  port: 8995\n  xmx: 2g' in Path("deploy/regions/routers.yaml").read_text()
    config = Path("deploy/graphhopper/config-kcnew-lts.yml").read_text()
    assert "data/graphhopper/kcnew-lts3d-gh" in config

    again = runner.invoke(app, ["region-init", str(polygon), "--name", "kcnew"])
    assert again.exit_code == 2 and "exists" in again.output

    # A name YAML would read as a boolean: the registry must find it under its own name.
    boolean = runner.invoke(app, ["region-init", str(polygon), "--name", "on"])
    assert boolean.exit_code == 0, boolean.output
    assert RegionSpec.load(Path("deploy/regions/on.yaml")).name == "on"
    assert load_registry()["on"].port == 8997


def test_region_init_refuses_a_name_that_is_not_one(tmp_path: Path) -> None:
    result = runner.invoke(
        app, ["region-init", str(tmp_path / "p.geojson"), "--name", "Kansas City"]
    )
    assert result.exit_code == 2


# --- clipping and merging (needs the `ingest` extra) ------------------------------


def _opl(path: Path, lines: list[str]) -> Path:
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _read(path: Path) -> list[tuple[str, int, list[int]]]:
    import osmium

    found: list[tuple[str, int, list[int]]] = []
    for obj in osmium.FileProcessor(str(path)):
        if isinstance(obj, osmium.osm.Node):
            found.append(("n", obj.id, []))
        elif isinstance(obj, osmium.osm.Way):
            found.append(("w", obj.id, [ref.ref for ref in obj.nodes]))
    return found


def test_a_clip_keeps_a_crossing_way_whole(tmp_path: Path) -> None:
    """The reason the clip is not a per-node filter: a way with one node outside the box
    keeps that node, or the segment silently shortens."""
    pytest.importorskip("osmium", reason="the ingest extra is not installed")
    from longrun.regions.clip import clip_pbf

    source = _opl(
        tmp_path / "in.opl",
        [
            "n1 v1 x-94.60 y39.00",
            "n2 v1 x-94.50 y39.00",
            "n3 v1 x-93.00 y39.00",  # outside the box, on the crossing way
            "n4 v1 x-93.00 y38.00",  # outside, on nothing that enters it
            "n5 v1 x-93.10 y38.00",
            "w10 v1 Nn1,n2,n3",
            "w11 v1 Nn4,n5",
        ],
    )
    out = tmp_path / "out.osm.pbf"
    clipped = clip_pbf(source, out, (-94.8, 38.9, -94.4, 39.2), log=lambda _: None)

    found = _read(out)
    assert ("w", 10, [1, 2, 3]) in found
    assert {i for kind, i, _ in found if kind == "n"} == {1, 2, 3}
    assert not any(kind == "w" and i == 11 for kind, i, _ in found)
    assert (clipped.nodes, clipped.ways) == (3, 1)


def test_merged_parts_keep_one_copy_of_a_shared_way_in_reader_order(tmp_path: Path) -> None:
    """A way over the state line is in both states' extracts, complete, so it is in both
    clipped parts. The merge keeps one, and writes every node before any way."""
    pytest.importorskip("osmium", reason="the ingest extra is not installed")
    from longrun.regions.clip import merge_pbf

    kansas = _opl(
        tmp_path / "ks.opl",
        ["n1 v1 x-94.62 y39.04", "n2 v1 x-94.60 y39.04", "w10 v1 Nn1,n2", "w12 v1 Nn1,n2"],
    )
    missouri = _opl(
        tmp_path / "mo.opl",
        [
            "n1 v1 x-94.62 y39.04",
            "n2 v1 x-94.60 y39.04",
            "n3 v1 x-94.58 y39.04",
            "w10 v1 Nn1,n2",
            "w11 v1 Nn2,n3",
        ],
    )
    out = tmp_path / "merged.osm.pbf"
    merged = merge_pbf([kansas, missouri], out, KC, log=lambda _: None)

    found = _read(out)
    assert [(kind, i) for kind, i, _ in found] == [
        ("n", 1),
        ("n", 2),
        ("n", 3),
        ("w", 10),
        ("w", 11),
        ("w", 12),
    ]
    assert (merged.nodes, merged.ways) == (3, 3)


def test_two_extracts_are_clipped_each_merged_and_leave_no_parts(tmp_path: Path) -> None:
    """What `region-init --fetch` and `clip_pbf.py` both run for a region across a line."""
    pytest.importorskip("osmium", reason="the ingest extra is not installed")
    from longrun.regions.clip import clip_extracts

    kansas = _opl(
        tmp_path / "ks.opl",
        ["n1 v1 x-94.62 y39.04", "n2 v1 x-94.60 y39.04", "n9 v1 x-99.0 y38.0", "w10 v1 Nn1,n2"],
    )
    missouri = _opl(
        tmp_path / "mo.opl",
        [
            "n1 v1 x-94.62 y39.04",
            "n2 v1 x-94.60 y39.04",
            "n3 v1 x-94.58 y39.04",
            "w10 v1 Nn1,n2",
            "w11 v1 Nn2,n3",
        ],
    )
    out = tmp_path / "kc.osm.pbf"
    clipped = clip_extracts([kansas, missouri], out, KC, log=lambda _: None)

    assert (clipped.nodes, clipped.ways) == (3, 2), "n9 is outside the box; w10 is kept once"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["kc.osm.pbf", "ks.opl", "mo.opl"]
