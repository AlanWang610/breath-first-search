"""A plan's layers, read from the region a build loaded (scope 4, 4.4, 13).

Until M34 `open_context` built a `FileLayerStore` and nothing else, so `longrun plan` on a
freshly built region read no ways, amenities, parks or stops at all: PostGIS was reached only
by `freeze-fixture`, and a live 88 km plan came back in under a minute with **no flags**,
because no scorer had a map to read (ADR 0090). This is the store that closes that.

**One plan reads each piece of ground once.** Twenty-one scorers each open a corridor query,
and scope 8.1 step 6 asks them again for every candidate, so a store that sent each query to
the database would run the same intersection over a hundred kilometres a hundred times. What
is fetched is held in memory, and a query for ground not yet held fetches only the part that
is missing - a detour is a few hundred metres of new city, not a new route.

**A layer is there only if this region loaded it.** The tables are shared between regions
(ADR 0010), so a table's existence says nothing about Kansas City when Portland filled it:
`gtfs.stops` exists and holds no Kansas City feed. "No stop in the corridor" and "nobody
loaded this region's stops" are different claims (scope 3.6), and `meta.layer_vintage` is
what tells them apart.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from longrun.core.data.file_store import LayerNotFound
from longrun.core.data.postgis import DEFAULT_LAYER_TABLES, GRAPH_SCHEMA, PostGISLayerStore
from longrun.core.data.timetable import TimetableSlice, _Index, board
from longrun.core.geo.segments import corridor_polygon

if TYPE_CHECKING:  # pragma: no cover
    from datetime import datetime

    from geopandas import GeoDataFrame

    from longrun.core.data.realtime import LiveTransit
    from longrun.core.models.geometry import Corridor, Route
    from longrun.core.models.plan import SnapshotPins
    from longrun.core.models.transit import DepartureBoard

#: How far past a query the first fetch reaches, in degrees (~550 m of latitude). Most detours
#: stay inside it, so most rounds of the loop cost no second trip to the database.
FETCH_MARGIN_DEG = 0.005

#: Simplification of the fetched area, in degrees (~55 m). The area is a cache boundary, not a
#: question: an exact predicate runs against the *query's* polygon in memory, so a coarse area
#: costs a few extra rows and saves an intersection against thousands of vertices.
AREA_TOLERANCE_DEG = 0.0005


class RegionLayerStore:
    """Vector layers for one plan, read from PostGIS. Satisfies `core.data.base.LayerStore`."""

    def __init__(self, connection: Any, region: str) -> None:
        self.region = region
        self._db = PostGISLayerStore(connection, region=region)
        self._frames: dict[str, GeoDataFrame] = {}
        self._areas: dict[str, Any] = {}
        self._present: dict[str, bool] = {}

    # --- what this region has -------------------------------------------------

    def has_layer(self, layer: str) -> bool:
        if layer not in self._present:
            self._present[layer] = self._db.has_layer(layer) and self._db.vintage(layer) is not None
        return self._present[layer]

    def vintage(self, layer: str) -> str | None:
        return self._db.vintage(layer)

    def set_vintage(self, layer: str, vintage: str) -> None:
        self._db.set_vintage(layer, vintage)

    # --- queries ---------------------------------------------------------------

    def ways_in_corridor(self, corridor: Corridor) -> GeoDataFrame:
        return self._clip("ways", corridor_polygon(corridor))

    def points_in_corridor(
        self, corridor: Corridor, kinds: list[str], layer: str = "amenities"
    ) -> GeoDataFrame:
        frame = self._clip(layer, corridor_polygon(corridor))
        if kinds and "kind" in frame.columns:
            frame = frame[frame["kind"].isin(kinds)]
        return frame

    def polygons_intersecting(self, corridor: Corridor, layer: str) -> GeoDataFrame:
        return self._clip(layer, corridor_polygon(corridor))

    def lines_crossing(self, route: Route, layer: str) -> GeoDataFrame:
        from shapely.geometry import LineString

        return self._clip(layer, LineString([(p.lon, p.lat) for p in route.points]))

    def _clip(self, layer: str, geometry: Any) -> GeoDataFrame:
        import numpy as np

        frame = self._holding(layer, geometry)
        if frame.empty:
            return frame
        # Sorted, so a scorer that walks the rows sees them in one order whichever fetch
        # brought them: the tree answers in its own order, and a tie broken by row order
        # would otherwise move between two runs of one plan.
        return frame.iloc[np.sort(frame.sindex.query(geometry, predicate="intersects"))]

    def _holding(self, layer: str, geometry: Any) -> GeoDataFrame:
        """The layer in memory, holding at least everything `geometry` can touch."""
        if not self.has_layer(layer):
            raise LayerNotFound(f"region {self.region!r} loaded no {layer!r} layer")
        area = self._areas.get(layer)
        if area is not None and area.covers(geometry):
            return self._frames[layer]

        wanted = geometry.buffer(FETCH_MARGIN_DEG, quad_segs=2).simplify(AREA_TOLERANCE_DEG)
        fresh = self._db.fetch(layer, wanted, held=area)
        if area is None:
            self._frames[layer], self._areas[layer] = fresh, wanted
        else:
            import pandas as pd

            held = self._frames[layer]
            if len(fresh):
                self._frames[layer] = pd.concat([held, fresh], ignore_index=True)
            self._areas[layer] = area.union(wanted)
        return self._frames[layer]


class RegionTimetable:
    """The `Timetable` a live plan reads: each asked stop's departures, sliced on demand.

    Satisfies `core.data.base.Timetable`. A freeze slices a whole corridor because a fixture
    has to hold everything a later plan might ask; a live plan knows which stop it is asking
    about, and a hundred kilometres of a city's stops is most of its timetable.
    """

    def __init__(self, connection: Any, present: bool, live: LiveTransit | None = None) -> None:
        self._connection = connection
        self._present = present
        self._live = live
        self._held: dict[str, _Index] = {}

    def has_timetable(self) -> bool:
        return self._present

    def vintage(self) -> str | None:
        feeds = {k: feed for held in self._held.values() for k, feed in held.slice.feeds.items()}
        return "+".join(feeds[name].vintage for name in sorted(feeds)) or None

    def _index(self, stop_key: str) -> _Index:
        if stop_key not in self._held:
            from longrun.core.data.gtfs import timetable_slice

            found = timetable_slice(self._connection, [stop_key])
            self._held[stop_key] = _Index(found if found.stops else TimetableSlice())
        return self._held[stop_key]

    def board(
        self, stop_key: str, arrive_at: datetime, *, utc_offset_hours: float | None
    ) -> DepartureBoard:
        held = self._index(stop_key) if self._present else None
        return board(held, stop_key, arrive_at, utc_offset_hours=utc_offset_hours, live=self._live)


def pin_region(snapshot: SnapshotPins, connection: Any, region: str) -> SnapshotPins:
    """What this region's database holds, written into the plan's snapshot (scope 6.4).

    A pin somebody supplied is kept. `graph` is the one that matters beyond the manifest: it
    is what a recorded route is keyed on, and a live plan used to key on nothing - so the
    first route drawn between two points answered for every later graph as well.
    """
    store = PostGISLayerStore(connection, region=region)
    pins = snapshot.model_copy(deep=True)
    pins.region = pins.region or region
    for layer in DEFAULT_LAYER_TABLES:
        if layer in pins.layer_vintages or not store.has_layer(layer):
            continue
        vintage = store.vintage(layer)
        if vintage is not None:
            pins.layer_vintages[layer] = vintage
    if pins.osm_extract_date is None:
        pins.osm_extract_date = pins.layer_vintages.get("ways")
    if pins.graph is None:
        pins.graph = PostGISLayerStore(
            connection, tables={"way_lts": "osm_lts.way_lts"}, region=region
        ).vintage("way_lts")
        elevation = store.schema_vintage(GRAPH_SCHEMA)
        if pins.graph is not None and elevation is not None:
            pins.graph = f"{pins.graph}+{elevation}"
    if not pins.gtfs_feed_versions:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT source, vintage FROM meta.layer_vintage "
                "WHERE layer_schema = 'gtfs' AND region = %s ORDER BY source",
                (region,),
            )
            for source, vintage in cursor.fetchall():
                pins.gtfs_feed_versions[str(source).removeprefix("gtfs_")] = str(vintage).partition(
                    "@"
                )[2]
    return pins


__all__ = ["RegionLayerStore", "RegionTimetable", "pin_region"]
