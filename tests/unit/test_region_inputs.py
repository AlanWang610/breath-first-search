"""Fetching a region's inputs, and saying which are past their cadence (ADR 0088).

Nothing is downloaded: `get` is a function that writes what it was told to.
"""

from __future__ import annotations

import json
import os
import zipfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from longrun.cli.main import app
from longrun.core.data.gtfs import FeedSource
from longrun.regions import freshness, inputs
from longrun.regions.build import RegionSpec

BOX = (0.0, 0.0, 1.0, 1.0)


def _polygon(path: Path, side: float = 1.0) -> Path:
    ring = [[0, 0], [side, 0], [side, side], [0, side], [0, 0]]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"type": "Polygon", "coordinates": [ring]}), encoding="utf-8")
    return path


def _spec(tmp_path: Path, **extra: Any) -> RegionSpec:
    return RegionSpec(name="here", polygon=_polygon(tmp_path / "here.geojson"), **extra)


# --- the extract -------------------------------------------------------------


@pytest.fixture
def clips(monkeypatch: pytest.MonkeyPatch) -> list[tuple[list[str], tuple[float, ...]]]:
    from longrun.regions import clip

    done: list[tuple[list[str], tuple[float, ...]]] = []

    def fake(sources: list[Path], out: Path, box: Any, **_: Any) -> None:
        done.append(([s.name for s in sources], tuple(box)))
        out.write_bytes(b"clipped")

    monkeypatch.setattr(clip, "clip_extracts", fake)
    return done


def _get(changed: bool = True) -> Any:
    def get(url: str, target: Path, *, md5_url: str | None = None) -> bool:
        if changed or not target.exists():
            target.write_bytes(url.encode())
            return True
        return False

    return get


def test_a_missing_extract_is_downloaded_and_clipped(tmp_path: Path, clips: list) -> None:
    spec = _spec(
        tmp_path,
        osm_extract=tmp_path / "here.osm.pbf",
        osm_sources=["https://x.invalid/a-latest.osm.pbf", "https://x.invalid/b-latest.osm.pbf"],
    )
    assert inputs.fetch_extract(spec, log=lambda _: None, get=_get())
    assert clips == [(["a-latest.osm.pbf", "b-latest.osm.pbf"], BOX)]
    assert (tmp_path / "here.osm.pbf").read_bytes() == b"clipped"
    # And one that is here is left alone, unless a refresh asks.
    assert not inputs.fetch_extract(spec, log=lambda _: None, get=_get())
    assert len(clips) == 1


def test_a_refresh_clips_again_only_when_the_source_moved(tmp_path: Path, clips: list) -> None:
    spec = _spec(
        tmp_path,
        osm_extract=tmp_path / "here.osm.pbf",
        osm_sources=["https://x.invalid/a-latest.osm.pbf"],
        osm_bbox=(-1.0, -1.0, 2.0, 2.0),
    )
    inputs.fetch_extract(spec, log=lambda _: None, get=_get())
    assert clips[0][1] == (-1.0, -1.0, 2.0, 2.0), "the spec's wider box, not the polygon's"
    assert not inputs.fetch_extract(spec, refresh=True, log=lambda _: None, get=_get(changed=False))
    assert inputs.fetch_extract(spec, refresh=True, log=lambda _: None, get=_get())
    assert len(clips) == 2


def test_a_feed_that_fails_keeps_the_zip_it_had(tmp_path: Path) -> None:
    old = tmp_path / "bus.zip"
    with zipfile.ZipFile(old, "w") as archive:
        archive.writestr("stops.txt", "stop_id\n1\n")
    before = old.read_bytes()
    spec = _spec(tmp_path, gtfs={"bus": FeedSource(path=old, url="https://x.invalid/bus.zip")})

    failed = inputs.fetch_feeds(spec, refresh=True, log=lambda _: None, get=_get())
    assert len(failed) == 1 and "the older copy stays" in failed[0]
    assert old.read_bytes() == before
    assert [p.name for p in tmp_path.glob("~*")] == []


def test_a_dead_address_falls_back_to_the_catalogs_copy(tmp_path: Path) -> None:
    """Columbia, Missouri's feed is active in the catalog and 404 at the city's own site."""
    import httpx

    asked: list[str] = []

    def get(url: str, target: Path, **_: Any) -> bool:
        asked.append(url)
        if "city" in url:
            raise httpx.HTTPError("404 Not Found\nFor more information check: https://x.invalid")
        with zipfile.ZipFile(target, "w") as archive:
            for member in ("stops.txt", "trips.txt", "stop_times.txt", "routes.txt"):
                archive.writestr(member, "x\n")
        return True

    said: list[str] = []
    here = tmp_path / "bus.zip"
    urls = ["https://city.invalid/g.zip", "https://mirror.invalid/latest.zip"]
    assert inputs.fetch_feed("bus", urls, here, log=said.append, get=get) is None
    assert asked == urls and here.exists() and "from the mirror" in said[0]

    why = inputs.fetch_feed("bus", urls[:1], tmp_path / "none.zip", log=said.append, get=get)
    assert why is not None and "\n" not in why


# --- age ---------------------------------------------------------------------


class _Cursor:
    def __init__(self, rows: list[Any]) -> None:
        self.rows, self.sql = rows, ""

    def __enter__(self) -> _Cursor:
        return self

    def __exit__(self, *_: Any) -> None:
        return None

    def execute(self, sql: str, params: Any = None) -> None:
        self.sql = sql

    def fetchone(self) -> tuple[str]:
        return ("meta.layer_vintage",)

    def fetchall(self) -> list[Any]:
        return self.rows if "meta.layer_vintage" in self.sql else []


class _Connection:
    def __init__(self, *rows: Any) -> None:
        self.rows = list(rows)

    def cursor(self) -> _Cursor:
        return _Cursor(self.rows)


TODAY = date(2026, 12, 24)


def _loaded(days: int) -> datetime:
    return datetime(2026, 12, 24, 12, tzinfo=UTC) - timedelta(days=days)


def test_age_counts_from_the_data_and_not_from_when_it_was_loaded(tmp_path: Path) -> None:
    """An extract a month old that was loaded today is a month old."""
    feed = tmp_path / "bus.zip"
    feed.write_bytes(b"")
    nine = _loaded(9).timestamp()
    os.utime(feed, (nine, nine))
    spec = _spec(tmp_path, gtfs={"bus": FeedSource(path=feed)})
    found = freshness.ages(
        _Connection(
            ("osm", "openstreetmap", "2026-11-20T21:20:51Z", _loaded(0)),
            ("gtfs", "gtfs_bus", "gtfs-bus@1", _loaded(0)),
            ("tiger", "tiger", "tiger-2025", _loaded(30)),
            ("overture", "overture_buildings", "overture-2026-08-01.0", _loaded(100)),
            ("osm_lts", "lts", "whatever", _loaded(400)),
        ),
        spec,
        today=TODAY,
        terrain=tmp_path,
    )
    assert [(a.source, a.days, a.stale) for a in found if a.state != "missing"] == [
        ("osm", 34, True),
        ("gtfs", 9, True),
        ("buildings", 100, True),
        ("tiger", 30, False),
    ]
    assert "STALE" in found[0].line() and "refresh every 7" in found[0].line()
    # Review #17, item 7: what a region does not have was not mentioned, and read as fine.
    lacking = [a.source for a in found if a.state == "missing"]
    assert lacking == ["tidal_areas", "water_areas", "places", "hpms", "padus", "terrain"]
    assert freshness.resolve(["stale"], found) == [a.source for a in found if a.source != "tiger"]


def test_a_feed_the_spec_dropped_is_not_stale_for_ever_and_one_never_loaded_is_missing(
    tmp_path: Path,
) -> None:
    spec = _spec(tmp_path, gtfs={"bus": FeedSource(path=tmp_path / "bus.zip")})
    old = ("gtfs", "gtfs_tram", "gtfs-tram@1", _loaded(400))

    def gtfs(*rows: Any) -> freshness.Age:
        found = freshness.ages(_Connection(*rows), spec, today=TODAY, terrain=tmp_path)
        return next(a for a in found if a.source == "gtfs")

    assert gtfs(old).line() == "gtfs: missing, not loaded: bus"
    assert gtfs(old, ("gtfs", "gtfs_bus", "gtfs-bus@1", _loaded(0))).state == "current"


def test_a_basin_the_spec_gained_is_missing_and_one_it_dropped_is_not_old(tmp_path: Path) -> None:
    """Review #55, item 3: `region-status` called the streams of a new basin current."""
    spec = _spec(tmp_path, huc4=["1030", "1024"])

    def nhd(*rows: Any) -> freshness.Age:
        found = freshness.ages(_Connection(*rows), spec, today=TODAY, terrain=tmp_path)
        return next(a for a in found if a.source == "nhd")

    first = ("nhd", "nhd_1030", "nhd-1030@1", _loaded(1))
    second = ("nhd", "nhd_1024", "nhd-1024@1", _loaded(400))
    dropped = ("nhd", "nhd_0109", "nhd-0109@1", _loaded(900))

    assert nhd(first, dropped).line() == "nhd: missing, not loaded: 1024"
    assert nhd(first, second, dropped).days == 400
    # One row for them all, from a build before there was one for each.
    assert nhd(("nhd", "nhd", "nhd@1", _loaded(30))).state == "current"


def test_terrain_of_no_known_date_is_not_current(tmp_path: Path) -> None:
    (tmp_path / "here").mkdir()
    (tmp_path / "here" / "dem.tif").write_bytes(b"")
    dem = {"vintage": "3dep-13@1", "files": ["dem.tif"], "staged_at": None}
    (tmp_path / "here" / "index.json").write_text(
        json.dumps({"staged_at": None, "layers": {"dem": dem}}), encoding="utf-8"
    )

    found = freshness.ages(_Connection(), _spec(tmp_path), today=TODAY, terrain=tmp_path)

    assert next(a for a in found if a.source == "terrain").state != "current"


def test_staged_terrain_has_an_age(tmp_path: Path) -> None:
    (tmp_path / "here").mkdir()
    (tmp_path / "here" / "index.json").write_text(
        json.dumps(
            {
                "staged_at": "2025-12-01T00:00:00+00:00",
                "layers": {
                    "dem": {"vintage": "3dep-13@2025-01-01", "files": ["dem.tif"]},
                    "lidar": {"vintage": None, "files": []},
                },
            }
        ),
        encoding="utf-8",
    )

    def staged() -> freshness.Age:
        found = freshness.ages(_Connection(), _spec(tmp_path), today=TODAY, terrain=tmp_path)
        return next(a for a in found if a.source == "terrain")

    assert staged().state == "missing" and "dem.tif, which is not there" in staged().line()
    (tmp_path / "here" / "dem.tif").write_bytes(b"")
    age = staged()
    assert (age.source, age.days, age.stale, age.vintages) == (
        "terrain",
        388,
        True,
        ("3dep-13@2025-01-01",),
    )
    index = tmp_path / "here" / "index.json"
    index.write_text(index.read_text(encoding="utf-8")[:60], encoding="utf-8")
    assert staged().state == "missing" and "cannot be read" in staged().line()
    index.unlink()
    assert staged().state == "missing"


def test_a_source_nothing_knows_is_refused() -> None:
    with pytest.raises(ValueError, match="no source called osmm"):
        freshness.resolve(["osm", "osmm"], [])
    assert set(freshness.resolve(["all"], [])) == set(freshness.BY_NAME)


def test_the_cadences_are_scope_fives() -> None:
    cadence = {name: source.cadence_days for name, source in freshness.BY_NAME.items()}
    assert cadence["osm"] == cadence["gtfs"] == 7
    assert cadence["buildings"] == 92
    assert {cadence[n] for n in ("hpms", "padus", "nhd", "tiger", "terrain")} == {366}


# --- `build-region poly.geojson` (scope 10.1) ----------------------------------


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """A deploy tree, `region-init` and the build replaced with recorders, and no database."""
    from longrun.cli import region as cli
    from longrun.regions import build as mod

    monkeypatch.chdir(tmp_path)
    seen: dict[str, Any] = {"init": [], "built": []}

    def init(polygon: Path, **kwargs: Any) -> None:
        seen["init"].append(kwargs["name"])
        folder = Path("deploy/regions")
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{kwargs['name']}.geojson").write_bytes(polygon.read_bytes())
        (folder / f"{kwargs['name']}.yaml").write_text(
            f"name: {kwargs['name']}\npolygon: {kwargs['name']}.geojson\n", encoding="utf-8"
        )

    class _Null:
        def __enter__(self) -> _Null:
            return self

        def __exit__(self, *_: Any) -> None:
            return None

    def build(spec: Any, *_: Any, **kwargs: Any) -> Any:
        seen["built"].append((spec.name, kwargs))
        return mod.BuildManifest(region=spec.name)

    monkeypatch.setattr(cli, "region_init", init)
    monkeypatch.setattr(cli, "_connect", lambda dsn: _Null())
    monkeypatch.setattr(mod, "build_region", build)
    return seen


def test_a_polygon_alone_builds_a_region(tmp_path: Path, checkout: dict[str, Any]) -> None:
    polygon = _polygon(tmp_path / "My Town.geojson")
    result = CliRunner().invoke(app, ["build-region", str(polygon)])
    assert result.exit_code == 0, result.output
    assert checkout["init"] == ["my-town"]
    assert [name for name, _ in checkout["built"]] == ["my-town"]
    # The same polygon again is the same region, and is resumed rather than derived anew.
    assert CliRunner().invoke(app, ["build-region", str(polygon)]).exit_code == 0
    assert checkout["init"] == ["my-town"] and len(checkout["built"]) == 2


def test_another_polygon_under_a_taken_name_is_refused(
    tmp_path: Path, checkout: dict[str, Any]
) -> None:
    CliRunner().invoke(app, ["build-region", str(_polygon(tmp_path / "town.geojson"))])
    other = _polygon(tmp_path / "else" / "town.geojson", side=2.0)
    result = CliRunner().invoke(app, ["build-region", str(other)])
    assert result.exit_code == 2 and "another polygon" in result.output
    named = CliRunner().invoke(app, ["build-region", str(other), "--name", "town-two"])
    assert named.exit_code == 0, named.output
    assert checkout["init"] == ["town", "town-two"]
