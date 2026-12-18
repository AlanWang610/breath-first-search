"""`region-init`: a spec from a polygon, every derivation checked against a known answer (M30).

The national indexes are stood in for by hand-built payloads in their real shapes - Geofabrik's
`index-v1.json` features, the WBD service's query answer, the Mobility Database's CSV columns -
so nothing here reaches the network.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from shapely.geometry import box, mapping
from typer.testing import CliRunner

from longrun.cli.main import app
from longrun.regions import init as derive
from longrun.regions.build import RegionSpec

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


def test_the_smallest_extract_containing_the_region_is_chosen() -> None:
    inside_missouri = box(-94.55, 38.95, -94.45, 39.10)
    assert derive.choose_extract(inside_missouri, INDEX).id == "north-america/us/missouri"


def test_a_region_across_a_state_line_reads_the_sub_region_holding_both() -> None:
    chosen = derive.choose_extract(box(*KC), INDEX)
    assert chosen is not None and chosen.id == "north-america/us-midwest"
    assert chosen.md5_url.endswith("us-midwest-latest.osm.pbf.md5")
    assert chosen.filename == "us-midwest-latest.osm.pbf"


def test_no_extract_containing_the_region_is_none() -> None:
    assert derive.choose_extract(box(10, 10, 11, 11), INDEX) is None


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
        extract=derive.Extract(
            id="north-america/us-midwest",
            url="https://download.geofabrik.de/north-america/us-midwest-latest.osm.pbf",
            area=1.0,
        ),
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
    assert "us-midwest" in result.output
    spec = RegionSpec.load(Path("deploy/regions/kcnew.yaml"))
    assert spec.huc4 == ["1030"] and list(spec.gtfs) == ["johnson-county-transit"]
    assert "kcnew:\n  port: 8995\n  xmx: 2g" in Path("deploy/regions/routers.yaml").read_text()
    config = Path("deploy/graphhopper/config-kcnew-lts.yml").read_text()
    assert "data/graphhopper/kcnew-lts-gh" in config

    again = runner.invoke(app, ["region-init", str(polygon), "--name", "kcnew"])
    assert again.exit_code == 2 and "exists" in again.output


def test_region_init_refuses_a_name_that_is_not_one(tmp_path: Path) -> None:
    result = runner.invoke(
        app, ["region-init", str(tmp_path / "p.geojson"), "--name", "Kansas City"]
    )
    assert result.exit_code == 2
