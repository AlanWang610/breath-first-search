"""A plan on a built region reads that region's map (ADR 0090).

`longrun plan` read no OSM, parks or transit outside a fixture until M34, and said so
nowhere: an 88 km plan came back with no flags because no scorer had a layer to read.
"""

from __future__ import annotations

import socket
import time
from datetime import datetime, timedelta
from itertools import permutations
from pathlib import Path
from typing import Any

import geopandas as gpd
import pytest
from psycopg.errors import OperationalError, QueryCanceled, UndefinedTable
from shapely.geometry import LineString, Point

from longrun.core.data.cache import SqliteCache
from longrun.core.data.file_store import FileLayerStore, LayerNotFound
from longrun.core.data.frames import frame_tags, tagged_rows
from longrun.core.data.live import RegionLayerStore, RegionSource, RegionTimetable
from longrun.core.data.timetable import StopTimes
from longrun.core.geo.segments import corridor
from longrun.core.models.context import Budget
from longrun.core.models.geometry import BBox, Corridor, LatLon, Route, RoutePoint
from longrun.core.models.plan import SnapshotPins
from longrun.runtime import _layers_for, pin_snapshot, reads_files, region_database


def _route(*lons: float, lat: float = 39.0) -> Route:
    points = [
        RoutePoint(lat=lat, lon=lon, cum_dist_m=index * 1000.0) for index, lon in enumerate(lons)
    ]
    return Route(id="r", points=points)


class _Tables:
    """Stands in for `PostGISLayerStore`: one layer of points, and a log of what was fetched."""

    def __init__(self, vintage: str | None = "20261201") -> None:
        self.rows = gpd.GeoDataFrame(
            {
                "osm_id": [1, 2, 3],
                "kind": ["drinking_water", "toilets", "drinking_water"],
                "tags": [{"amenity": "drinking_water"}, {"amenity": "toilets"}, {}],
            },
            geometry=[Point(-94.500, 39.0), Point(-94.480, 39.0), Point(-94.400, 39.0)],
            crs="EPSG:4326",
        )
        self._vintage = vintage
        self.fetches: list[list[int]] = []
        self.areas: list[tuple[Any, bool]] = []

    def has_layer(self, layer: str) -> bool:
        return layer in ("amenities", "ways")

    def vintage(self, layer: str) -> str | None:
        return self._vintage

    def load_of(self, layer: str) -> dict[str, str]:
        return {"osm": "1"} if self.has_layer(layer) else {}

    def fetch(self, layer: str, area: Any, *, held: Any = None, scattered: bool = False) -> Any:
        self.areas.append((area, scattered))
        keep = self.rows.intersects(area)
        if held is not None:
            keep &= ~self.rows.intersects(held)
        found = self.rows[keep].reset_index(drop=True)
        self.fetches.append(found["osm_id"].tolist())
        return found


def _store(tables: _Tables) -> RegionLayerStore:
    store = RegionLayerStore(connection=None, region="kcmetro")
    store._db = tables  # type: ignore[assignment]
    return store


def test_ground_is_fetched_once_and_a_detour_fetches_only_what_is_new() -> None:
    tables = _Tables()
    store = _store(tables)
    here = corridor(_route(-94.505, -94.475))

    first = store.points_in_corridor(here, [])
    again = store.points_in_corridor(here, ["toilets"])
    assert first["osm_id"].tolist() == [1, 2] and again["osm_id"].tolist() == [2]
    assert tables.fetches == [[1, 2]], "the second question was answered from memory"

    longer = store.points_in_corridor(corridor(_route(-94.505, -94.395)), [])
    assert longer["osm_id"].tolist() == [1, 2, 3]
    assert tables.fetches == [[1, 2], [3]], "only the new ground was asked for"


def test_the_tiles_of_a_long_route_are_one_question_and_then_none() -> None:
    """Fifty tiles were fifty questions (ADR 0125)."""
    tables = _Tables()
    store = _store(tables)
    boxes = [
        BBox(min_lon=lon - 0.003, min_lat=38.99, max_lon=lon + 0.003, max_lat=39.01)
        for lon in (-94.5, -94.48, -94.4)
    ]
    store.hold("amenities", boxes[:2])
    assert tables.fetches == [[1, 2]] and tables.areas[0][1], "in pieces, and said to be"
    for box in boxes[:2]:
        assert (
            len(
                store.polygons_intersecting(
                    Corridor(route_id="tile", buffer_m=0.0, bbox=box), "amenities"
                )
            )
            == 1
        )
    assert len(tables.fetches) == 1
    store.hold("amenities", boxes)
    assert tables.fetches == [[1, 2], [3]]
    with pytest.raises(LayerNotFound):
        store.hold("canopy", boxes)


@pytest.mark.parametrize("gone", [False, True], ids=["too much at once", "gone"])
def test_a_read_ahead_that_fails_leaves_the_tiles_to_ask_for_themselves(gone: bool) -> None:
    """One question for every footprint of a long route was given up on, and buildings, ways and
    parks were lost with it (results/126)."""

    class Slow(_Tables):
        def fetch(self, layer: str, area: Any, *, held: Any = None, scattered: bool = False) -> Any:
            if scattered or gone:
                raise QueryCanceled("canceling statement due to statement timeout")
            return super().fetch(layer, area, held=held)

    notes: list[str] = []
    store = RegionLayerStore(None, "kcmetro", RegionSource("kcmetro", notes.append))
    store._db = Slow()  # type: ignore[assignment]
    box = BBox(min_lon=-94.503, min_lat=38.99, max_lon=-94.497, max_lat=39.01)
    tile = Corridor(route_id="tile", buffer_m=0.0, bbox=box)
    with pytest.raises(LayerNotFound):
        store.hold("amenities", [box])
    assert notes == [] and store.source.lost is None
    if gone:
        for _ in range(2):
            with pytest.raises(LayerNotFound):
                store.polygons_intersecting(tile, "amenities")
        assert len(notes) == 1 and "stopped answering" in notes[0]
    else:
        assert store.polygons_intersecting(tile, "amenities")["osm_id"].tolist() == [1]


def test_the_ways_are_read_once_for_the_line_and_for_its_crew() -> None:
    """`crew_points` looks 1,200 m either side of the line, and everybody else 400."""
    tables = _Tables()
    store = _store(tables)
    route = _route(-94.505, -94.475)
    store.ways_in_corridor(corridor(route, buffer_m=400.0))
    store.ways_in_corridor(corridor(route, buffer_m=1200.0))
    assert len(tables.areas) == 1


def test_a_layer_is_marked_before_it_is_read_and_only_when_it_is() -> None:
    """One loaded while it was read is then not the load the record names (ADR 0116)."""
    here, log = corridor(_route(-94.505, -94.475)), []

    class _Loaded(_Tables):
        def load_of(self, layer: str) -> dict[str, str]:
            log.append(layer)
            return {"osm": str(len(self.fetches))} if self.has_layer(layer) else {}

    store = _store(_Loaded())
    assert store.has_layer("amenities") and store.loads.read == {}, "being there is no reading"
    store.points_in_corridor(here, [])
    store.points_in_corridor(corridor(_route(-94.505, -94.395)), [])
    assert not store.has_layer("parks") and not store.has_layer("parks")
    assert store.loads.read == {"amenities": {"osm": "0"}, "parks": {}}
    assert log == ["amenities", "parks"], "once for each, whatever is asked"
    assert store.loads.now("amenities") == {"osm": "2"}


def test_a_layer_file_is_known_by_its_size_and_time_and_a_missing_one_is_said(
    tmp_path: Path,
) -> None:
    held = tmp_path / "parks.geojson"
    held.write_text('{"type": "FeatureCollection", "features": []}', encoding="utf-8")
    store = FileLayerStore(tmp_path)
    assert store.has_layer("parks") and not store.has_layer("ways")
    assert store.loads.read == {"ways": {}}, "being there is no reading, and not being there is one"
    store.polygons_intersecting(corridor(_route(-94.505, -94.475)), "parks")
    held.write_text('{"type":  "FeatureCollection", "features": []}', encoding="utf-8")
    assert store.loads.now("parks").keys() == store.loads.read["parks"].keys()
    assert store.loads.now("parks") != store.loads.read["parks"]


@pytest.mark.parametrize("ask", ["ways_named", "street_names", "ways_beside"])
def test_what_is_asked_of_the_database_each_time_is_marked_too(ask: str) -> None:
    class _Ways(_Tables):
        def has_layer(self, layer: str) -> bool:
            return layer == "ways"

        def load_of(self, layer: str) -> dict[str, str]:
            return {"osm": "1"}

        def __getattr__(self, name: str) -> Any:
            return lambda *_, **__: None

    store = _store(_Ways())
    more = {"ways_named": ([],), "ways_beside": (0.1,)}.get(ask, ())
    getattr(store, ask)(corridor(_route(-94.505, -94.475)), *more)
    assert store.loads.read == {"ways": {"osm": "1"}}


def test_reading_the_map_is_work_the_plan_holds() -> None:
    """A round is priced from the first pass, and an 82 km plan had 66 s left and tried none."""

    class _Slow(_Tables):
        def fetch(self, layer: str, area: Any, **how: Any) -> Any:
            time.sleep(0.05)
            return super().fetch(layer, area, **how)

    budget = Budget()
    store = RegionLayerStore(connection=None, region="kcmetro", budget=budget)
    store._db = _Slow()  # type: ignore[assignment]
    here = corridor(_route(-94.505, -94.475))

    store.points_in_corridor(here, [])
    read_s = budget.held_s
    store.points_in_corridor(here, [])

    assert read_s >= 0.05
    assert budget.held_s == read_s, "what is already held costs nothing again"


def test_a_table_another_region_filled_is_not_this_regions_layer() -> None:
    """`gtfs.stops` exists once any region loads a feed; "no stop here" would be a lie."""
    store = _store(_Tables(vintage=None))
    assert not store.has_layer("amenities")
    with pytest.raises(LayerNotFound, match="kcmetro"):
        store.points_in_corridor(corridor(_route(-94.505, -94.475)), [])


def test_tags_read_the_same_from_a_wide_layer_and_a_compact_one() -> None:
    shape = [LineString([(0, 0), (1, 1)]), LineString([(0, 0), (2, 2)])]
    wide = gpd.GeoDataFrame(
        {"way_id": [7, 8], "highway": ["primary", None], "lanes": [None, "2"]},
        geometry=shape,
        crs="EPSG:4326",
    )
    compact = gpd.GeoDataFrame(
        {"way_id": [7, 8], "tags": [{"highway": "primary", "way_id": "x"}, {"lanes": "2"}]},
        geometry=shape,
        crs="EPSG:4326",
    )
    expected = [{"highway": "primary", "way_id": 7}, {"lanes": "2", "way_id": 8}]
    assert frame_tags(wide) == expected
    assert frame_tags(compact) == expected, "the real way_id wins over a stray tag"
    assert type(frame_tags(wide)[0]["way_id"]) is int
    assert [geometry for _tags, geometry in tagged_rows(compact)] == shape


def test_a_fixture_is_read_as_it_stands(tmp_path: Path) -> None:
    assert not reads_files(tmp_path)
    (tmp_path / "ways.gpkg").write_bytes(b"")
    assert reads_files(tmp_path)

    budget = Budget()
    with _layers_for(
        _route(-94.6, -94.5), tmp_path, SnapshotPins(), False, budget, SqliteCache()
    ) as (layers, _):
        assert isinstance(layers, FileLayerStore)
    assert budget.degradation == []


def test_a_plan_with_no_map_says_so(tmp_path: Path) -> None:
    """No database here (`conftest`), and the plan has to carry that rather than look clean."""
    budget = Budget()
    with _layers_for(
        _route(-94.6, -94.5), tmp_path, SnapshotPins(), False, budget, SqliteCache()
    ) as (layers, _):
        assert isinstance(layers, FileLayerStore)
    assert len(budget.degradation) == 1 and "no map layers" in budget.degradation[0]


def test_a_plan_over_frozen_layers_reaches_no_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import psycopg

    def refuse(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("a replay opened a connection")

    monkeypatch.setenv("LONGRUN_POSTGIS_DSN", "postgresql://localhost/none")
    monkeypatch.setattr(psycopg, "connect", refuse)
    pins = SnapshotPins()
    ends = [LatLon(lat=39.0, lon=-94.6), LatLon(lat=39.1, lon=-94.5)]
    with (tmp_path / "ways.gpkg").open("wb"):  # layers frozen beside a recording
        assert pin_snapshot(pins, ends, tmp_path) is pins


def test_an_offline_plan_reads_the_map_on_this_machine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A line is kept under the name of the map it was drawn on. Offline the map was not asked
    for, so it had no name, and a plan could not find the line it had made (results/21, 10)."""
    asked: list[Any] = []

    def connect(*_: Any, **how: Any) -> Any:
        asked.append(how)
        raise OperationalError("down")

    monkeypatch.setenv("LONGRUN_POSTGIS_DSN", "postgresql://localhost/x")
    monkeypatch.setattr("psycopg.connect", connect)
    pins = SnapshotPins(region="kcmetro")
    pin_snapshot(pins, [LatLon(lat=39.0, lon=-94.6)], tmp_path)
    route, cache = _route(-94.6, -94.5), SqliteCache(offline=True)
    with _layers_for(route, tmp_path, pins, True, Budget(), cache):
        assert len(asked) == 2


def test_rows_from_several_fetches_are_one_answer_in_a_steady_order() -> None:
    """Each fetch keeps its own index, so forty tiles do not re-index the first forty times."""
    tables = _Tables()
    store = _store(tables)
    store.points_in_corridor(corridor(_route(-94.505, -94.495)), [])
    store.points_in_corridor(corridor(_route(-94.405, -94.395)), [])
    found = store.points_in_corridor(corridor(_route(-94.505, -94.395)), [])

    assert found["osm_id"].tolist() == [1, 3, 2]  # as they were brought, whoever asks
    assert found.index.is_unique
    assert found.crs == tables.rows.crs


def test_a_corridor_with_nothing_in_it_still_has_the_layers_columns() -> None:
    store = _store(_Tables())
    found = store.points_in_corridor(corridor(_route(-90.0, -89.99)), [])
    assert found.empty and "kind" in found.columns


@pytest.mark.parametrize(
    ("error", "said"),
    [
        (OperationalError("server closed the connection"), "stopped answering"),
        (UndefinedTable('relation "meta.layer_vintage" does not exist'), "no tables to read"),
    ],
)
def test_a_database_that_goes_away_leaves_what_was_read_and_says_so_once(
    error: Exception, said: str
) -> None:
    """Either one ended the plan with a traceback."""
    notes: list[str] = []
    tables = _Tables()
    source = RegionSource("kcmetro", notes.append)
    store = RegionLayerStore(connection=None, region="kcmetro", source=source)
    store._db = tables  # type: ignore[assignment]
    here = corridor(_route(-94.505, -94.475))
    assert len(store.points_in_corridor(here, [])) == 2

    asked: list[str] = []

    def gone(layer: str, *_: Any, **__: Any) -> Any:
        asked.append(layer)
        raise error

    tables.fetch = tables.has_layer = gone  # type: ignore[method-assign]
    for _ in range(2):
        with pytest.raises(LayerNotFound, match=said):
            store.points_in_corridor(corridor(_route(-94.505, -94.395)), [])
    assert not store.has_layer("parks") and store.vintage("parks") is None
    assert len(store.points_in_corridor(here, [])) == 2, "what was read is still there"
    assert asked == ["amenities"], "and nobody waits for the database again"
    assert len(notes) == 1 and said in notes[0] and "kcmetro" in notes[0]

    board = RegionTimetable(None, present=True, source=source).board(
        "kc:1", datetime(2026, 9, 5, 9), utc_offset_hours=-5
    )
    assert not board.checked and said in str(board.reason)


def test_the_stops_a_line_is_about_to_ask_for_are_read_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An hour's edit read 106 stops of Portland one at a time, seven queries to each."""
    from longrun.core.data.timetable import SliceStop, TimetableSlice

    reads: list[list[str]] = []

    def sliced(_connection: Any, stop_keys: Any, **_: Any) -> TimetableSlice:
        reads.append(list(stop_keys))
        place = {"station": "t:S", "name": "A stop", "lat": 45.5, "lon": -122.6}
        return TimetableSlice(stops={key: SliceStop(**place) for key in stop_keys})

    beside: list[str] = []
    monkeypatch.setattr(
        "longrun.core.data.gtfs.stops_beside", lambda _connection, key: beside.append(key) or []
    )
    monkeypatch.setattr("longrun.core.data.gtfs.timetable_slice", sliced)
    timetable = RegionTimetable(None, present=True)
    timetable.hold(["t:2", "t:1", "t:2"])
    timetable.hold(["t:1", "t:3"])
    for key in ("t:1", "t:2", "t:3"):
        for hour in (9, 10):
            timetable.board(key, datetime(2026, 9, 5, hour), utc_offset_hours=-7)
    assert reads == [["t:1", "t:2"], ["t:3"]]
    assert beside == ["t:1", "t:2", "t:3"], "who else calls there is asked once"

    def gone(_connection: Any, _key: str) -> list[str]:
        raise LayerNotFound("the region database stopped answering")

    monkeypatch.setattr("longrun.core.data.gtfs.stops_beside", gone)
    timetable.hold(["t:4"])
    unknown = timetable.board("t:4", datetime(2026, 9, 5, 9), utc_offset_hours=-7)
    assert not unknown.checked and "stopped answering" in str(unknown.reason)

    RegionTimetable(None, present=False).hold(["t:9"])
    assert len(reads) == 3, "a region with no timetable is not asked"


@pytest.mark.parametrize("broken", [False, True])
def test_a_database_without_the_region_in_it_is_said_and_not_a_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, broken: bool
) -> None:
    """A database somebody made and never built a region in, and one that is there but not whole."""

    class Connection:
        def cursor(self) -> Any:
            return self

        def __enter__(self) -> Any:
            return self

        def __exit__(self, *_: Any) -> None: ...

        def execute(self, sql: str, *_: Any) -> None:
            if broken or "meta.layer_vintage" in sql:
                raise UndefinedTable('relation "meta.layer_vintage" does not exist')

        def fetchone(self) -> Any:
            return (None,)

        def fetchall(self) -> list[Any]:
            return []

        def close(self) -> None: ...

    monkeypatch.setenv("LONGRUN_POSTGIS_DSN", "postgresql://localhost/empty")
    monkeypatch.setattr("psycopg.connect", lambda *_, **__: Connection())
    pins, budget = SnapshotPins(region="kcmetro"), Budget()
    ends = [LatLon(lat=39.0, lon=-94.6), LatLon(lat=39.1, lon=-94.5)]
    assert pin_snapshot(pins, ends, tmp_path) is pins
    with _layers_for(_route(-94.6, -94.5), tmp_path, pins, False, budget, SqliteCache()) as (
        layers,
        _,
    ):
        with pytest.raises(LayerNotFound):
            layers.points_in_corridor(corridor(_route(-94.505, -94.475)), [])
    assert len(budget.degradation) == 1 and "kcmetro" in budget.degradation[0]


def test_a_database_that_says_nothing_is_given_up_and_not_waited_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The connection stood open and nothing came back on it: a plan was still there at 420 s."""
    ours, theirs = socket.socketpair()

    def read() -> Any:
        if not ours.recv(1):
            raise OperationalError("server closed the connection unexpectedly")

    monkeypatch.setattr("longrun.core.data.live.ANSWER_LIMIT_S", 0.2)
    notes: list[str] = []
    source = RegionSource("kcmetro", notes.append, ours)
    with ours, theirs:
        assert source.ask(lambda: "at once") == "at once"
        for _ in range(2):
            with pytest.raises(LayerNotFound, match="did not answer in"):
                source.ask(read)
    assert len(notes) == 1 and "kcmetro did not answer in" in notes[0]


def test_two_scorers_with_hours_of_their_own_do_not_have_the_stops_read_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One asks about the hours before the start and one about the run, in every round. Only the
    last hours were held, so 800 stops were read again each time (ADR 0125)."""
    read: list[tuple[int, datetime, datetime]] = []

    def times(_self: Any, keys: list[str], start: datetime, end: datetime, _: Any) -> Any:
        read.append((len(keys), start, end))
        return {key: StopTimes((start, end)) for key in keys}

    monkeypatch.setattr(RegionTimetable, "_read_times", times)
    table = RegionTimetable(None, present=True)
    seven = datetime(2026, 12, 28, 7, 0)

    def asked(keys: list[str], start: datetime, hours: float) -> dict[str, StopTimes]:
        return table.leaving(keys, start, start + timedelta(hours=hours), utc_offset_hours=-8.0)

    for late_min in (0, 7):
        before = asked(["t:1"], seven - timedelta(hours=2), 2)
        during = asked(["t:1", "t:2"], seven, 15 + late_min / 60)
        assert before["t:1"].times[0] == seven - timedelta(hours=3)
        assert during["t:1"].times[0] == seven - timedelta(hours=1)
    assert [n for n, *_ in read] == [1, 2]

    asked(["t:3"], seven, 15)
    assert [n for n, *_ in read] == [1, 2, 1], "a new stop is asked about alone"
    asked(["t:1"], seven, 17)
    assert [n for n, *_ in read] == [1, 2, 1, 1], "past the hours held, it is read again"


def test_the_server_is_told_how_long_one_statement_may_take(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: dict[str, Any] = {}

    def connect(*_: Any, **how: Any) -> Any:
        asked.update(how)
        raise OperationalError("down")

    monkeypatch.setenv("LONGRUN_POSTGIS_DSN", "postgresql://localhost/x")
    monkeypatch.setattr("psycopg.connect", connect)
    with region_database(tmp_path) as connection:
        assert connection is None
    assert "statement_timeout=20000" in asked["options"]
    # A plan made for any place at all took the signals of 100 km from a quarter of a second to
    # past the limit, from the eleventh asking on (ADR 0125).
    assert "plan_cache_mode=force_custom_plan" in asked["options"]
    assert "-c jit=off " in asked["options"]


def test_the_same_question_has_its_rows_in_the_same_order() -> None:
    """The server has none of its own, and a crossing between two carriageways of two names was
    called by whichever came first (ADR 0116)."""
    from longrun.core.data.postgis import _in_one_order

    ways = [(7, "NE Glisan Street", b"b"), (3, "I 84", b"c"), (5, None, b"a")]
    nodes = [("signal", b"b"), ("stop", b"a"), (None, b"b")]
    for rows, names, first in (
        (ways, ["way_id", "name", "wkb"], 3),
        (nodes, ["kind", "wkb"], "stop"),
    ):
        said = [_in_one_order(list(some), names) for some in permutations(rows)]
        assert all(each == said[0] for each in said) and said[0][0][0] == first
        assert sorted(said[0], key=repr) == sorted(rows, key=repr)


@pytest.mark.parametrize(
    "dsn", ["postgresql://u:secret@[bad/x", "host=localhost password=a secret"]
)
def test_an_address_that_does_not_parse_is_no_database_and_is_not_quoted(
    dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`longrun plan` ended in a traceback with the password in it."""
    monkeypatch.setenv("LONGRUN_POSTGIS_DSN", dsn)
    with region_database(tmp_path) as connection:
        assert connection is None
