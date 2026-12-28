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

**A database that goes away takes no plan with it.** What was read stays in memory and is still
read; what was not is a layer nobody can give, as a missing one is, and the sheet says once that
the database stopped answering. It is not asked again in that plan.
"""

from __future__ import annotations

import math
import socket
from collections import OrderedDict
from contextlib import suppress
from datetime import datetime, time, timedelta
from threading import Event, Timer
from typing import TYPE_CHECKING, Any

from longrun.core.data.file_store import LayerNotFound
from longrun.core.data.loads import Load, Loads
from longrun.core.data.postgis import DEFAULT_LAYER_TABLES, GRAPH_SCHEMA, PostGISLayerStore
from longrun.core.data.timetable import (
    NIGHT_ENDS,
    StopTimes,
    TimetableSlice,
    _Index,
    _why_partial,
    board_of_all,
    board_of_one,
    off_clock,
    service_runs,
    stop_unread_days,
)
from longrun.core.geo.segments import corridor_polygon

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Callable, Iterable, Sequence

    from geopandas import GeoDataFrame

    from longrun.core.data.realtime import LiveTransit
    from longrun.core.models.context import Budget
    from longrun.core.models.geometry import BBox, Corridor, Route
    from longrun.core.models.plan import SnapshotPins
    from longrun.core.models.transit import DepartureBoard

#: How far past a query the first fetch reaches, in degrees (~550 m of latitude). Most detours
#: stay inside it, so most rounds of the loop cost no second trip to the database.
FETCH_MARGIN_DEG = 0.005

#: The same for the ways, which are first asked for 400 m either side of the line and then, by
#: the scorer that looks for where a crew can park, for 1,200: one reading and not two.
WAYS_MARGIN_DEG = 0.012

#: Simplification of the fetched area, in degrees (~55 m). The area is a cache boundary, not a
#: question: an exact predicate runs against the *query's* polygon in memory, so a coarse area
#: costs a few extra rows and saves an intersection against thousands of vertices.
AREA_TOLERANCE_DEG = 0.0005


#: How long the server may work on one statement, and how long a plan waits for the answer to
#: one question. The slowest statement of three plans of 50 to 100 km took 2.8 s and the slowest
#: question 5.6, on a busy machine. The second is for a connection nothing comes back on, which
#: the server's own limit cannot say.
STATEMENT_LIMIT_S = 20.0
ANSWER_LIMIT_S = 30.0


class RegionSource:
    """Whether a region's database still answers, for everything in a plan that reads it.

    `say` is told once, in a sentence for the sheet, when it does not. With its `connection`, a
    question nobody answers in `ANSWER_LIMIT_S` is given up.
    """

    def __init__(
        self,
        region: str,
        say: Callable[[str], None] | None = None,
        connection: Any = None,
    ) -> None:
        self.region = region
        self.lost: str | None = None
        self._say = say
        self._connection = connection

    def ask[T](self, question: Callable[[], T], *, ahead: bool = False) -> T:
        """`question`'s answer. `LayerNotFound` when the database has none to give, now or since.

        `ahead` is for one that others will ask in parts: too much at once is not a database that
        is gone. Whether it is, the first of those finds out and says.
        """
        from psycopg import errors

        if self.lost is not None:
            raise LayerNotFound(self.lost)
        given_up = Event()
        clock = Timer(ANSWER_LIMIT_S, self._hang_up, (given_up,))
        clock.daemon = True
        clock.start()
        try:
            return question()
        except (errors.UndefinedTable, errors.InvalidSchemaName, errors.InsufficientPrivilege):
            why = f"the database has no tables to read for {self.region}"
        except (errors.OperationalError, errors.InterfaceError, ConnectionError, TimeoutError):
            why = f"the region database for {self.region} " + (
                f"did not answer in {ANSWER_LIMIT_S:.0f} s"
                if given_up.is_set()
                else "stopped answering"
            )
        finally:
            clock.cancel()
        if ahead:
            raise LayerNotFound(why)
        self.lost = why
        if self._say is not None:
            self._say(
                f"{why}, so whatever had not been read by then of OSM, parks, transit or water "
                "was not scored"
            )
        raise LayerNotFound(why)

    def _hang_up(self, given_up: Event) -> None:
        """End a read that is still waiting, by ending the connection under it.

        From another thread, because the one that asked is in the read. Asking the server to
        cancel would need it to answer.
        """
        if self._connection is None:
            return
        given_up.set()
        with suppress(Exception):
            line = socket.socket(fileno=self._connection.fileno())
            try:
                line.shutdown(socket.SHUT_RDWR)
            finally:
                line.detach()


class RegionLayerStore:
    """Vector layers for one plan, read from PostGIS. Satisfies `core.data.base.LayerStore`."""

    def __init__(
        self,
        connection: Any,
        region: str,
        source: RegionSource | None = None,
        budget: Budget | None = None,
    ) -> None:
        self.region = region
        self._budget = budget
        self.source = source or RegionSource(region)
        self._db = PostGISLayerStore(connection, region=region)
        #: Which load of each layer this plan read, for its record.
        self.loads = Loads(self._load_of)
        self._pieces: dict[str, list[_Piece]] = {}
        self._areas: dict[str, Any] = {}
        self._present: dict[str, bool] = {}
        #: The last answers, by layer and by the shape asked about, which is kept so that no other
        #: can take its number.
        self._clipped: OrderedDict[tuple[str, int], tuple[Any, GeoDataFrame]] = OrderedDict()

    # --- what this region has -------------------------------------------------

    def has_layer(self, layer: str) -> bool:
        try:
            return self._loaded(layer)
        except LayerNotFound:
            return False

    def _loaded(self, layer: str) -> bool:
        if layer not in self._present:
            self._present[layer] = self.source.ask(
                lambda: self._db.has_layer(layer) and self._db.vintage(layer) is not None
            )
            if not self._present[layer]:
                self.loads.reading(layer)
        return self._present[layer]

    def _load_of(self, layer: str) -> Load:
        try:
            return self.source.ask(lambda: self._db.load_of(layer))
        except LayerNotFound:  # which `RegionSource.lost` says, for the plan and its record
            return {}

    def vintage(self, layer: str) -> str | None:
        try:
            return self.source.ask(lambda: self._db.vintage(layer))
        except LayerNotFound:
            return None

    def set_vintage(self, layer: str, vintage: str) -> None:
        self._db.set_vintage(layer, vintage)

    # --- queries ---------------------------------------------------------------

    def ways_in_corridor(self, corridor: Corridor) -> GeoDataFrame:
        return self._clip("ways", corridor_polygon(corridor))

    def ways_named(
        self, corridor: Corridor, words: Sequence[Sequence[str]], *, others: bool = False
    ) -> GeoDataFrame:
        """Asked of the database each time and not held: a few hundred rows of a box that may
        be most of a metro area."""
        return self._ways().ways_named(corridor, words, others=others)

    def street_names(self, corridor: Corridor) -> list[str]:
        return self._ways().street_names(corridor)

    def ways_beside(self, lines: Any, reach_deg: float) -> GeoDataFrame:
        return self._ways().ways_beside(lines, reach_deg)

    def _ways(self) -> PostGISLayerStore:
        if not self.has_layer("ways"):
            raise LayerNotFound(f"region {self.region!r} loaded no 'ways' layer")
        self.loads.reading("ways")
        return self._db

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
        """The layer's rows that touch a shape. Twenty scorers ask about one strip, so an answer
        is kept for the next of them, who reads it and never writes to it (ADR 0129)."""
        key = (layer, id(geometry))
        if (held := self._clipped.get(key)) is not None:
            return held[1]
        rows = self._cut(layer, geometry)
        self._clipped[key] = (geometry, rows)
        while len(self._clipped) > _CLIPS_KEPT:
            self._clipped.popitem(last=False)
        return rows

    def _cut(self, layer: str, geometry: Any) -> GeoDataFrame:
        import numpy as np
        import pandas as pd

        pieces = self._holding(layer, geometry)
        min_x, min_y, max_x, max_y = geometry.bounds
        found: list[GeoDataFrame] = []
        for frame, (left, bottom, right, top) in pieces:
            if left > max_x or right < min_x or bottom > max_y or top < min_y:
                continue
            # Sorted, so a scorer that walks the rows sees them in one order whichever fetch
            # brought them: the tree answers in its own order, and a tie broken by row order
            # would otherwise move between two runs of one plan.
            rows = np.sort(frame.sindex.query(geometry, predicate="intersects"))
            if len(rows):
                found.append(frame.iloc[rows])
        if not found:
            return pieces[0][0].iloc[:0]
        return found[0] if len(found) == 1 else pd.concat(found)

    def hold(self, layer: str, boxes: Sequence[BBox]) -> None:
        """Read a layer over all of these boxes at once, for a caller about to ask for each.

        The fifty tiles of a hundred kilometres were fifty questions, and each threw away what
        it shared with the ones before it (ADR 0125). `LayerNotFound` where that cannot be had,
        and the boxes can still be asked for one by one.
        """
        import shapely

        ground = [shapely.box(b.min_lon, b.min_lat, b.max_lon, b.max_lat) for b in boxes]
        self._holding(layer, shapely.union_all(ground), scattered=True)

    def _holding(self, layer: str, geometry: Any, *, scattered: bool = False) -> list[_Piece]:
        """The layer in memory, holding at least everything `geometry` can touch.

        One piece to a fetch, each with its own index and none ever rebuilt. Joined into one
        frame, every fetch re-indexed all that came before it: the surface tiles of an 86 km
        route through San Francisco bring 200,000 footprints in forty fetches, and nine tenths
        of reading them was that (ADR 0090).
        """
        if not self._loaded(layer):
            raise LayerNotFound(f"region {self.region!r} loaded no {layer!r} layer")
        self.loads.reading(layer)
        area = self._areas.get(layer)
        pieces = self._pieces.setdefault(layer, [])
        if area is not None and area.covers(geometry):
            return pieces

        from pandas import RangeIndex

        began = 0.0 if self._budget is None else self._budget.elapsed_s
        margin = WAYS_MARGIN_DEG if layer == "ways" else FETCH_MARGIN_DEG
        wanted = _ground(geometry, margin)
        fresh = self.source.ask(
            lambda: self._db.fetch(layer, wanted, held=area, scattered=scattered),
            ahead=scattered,
        )
        if len(fresh) or not pieces:
            # Row labels stay unique across the pieces, as they were in one frame.
            first = sum(len(frame) for frame, _ in pieces)
            fresh.index = RangeIndex(first, first + len(fresh))
            pieces.append((fresh, _bounds(fresh)))
        self._areas[layer] = wanted if area is None else area.union(wanted)
        if self._budget is not None:
            self._budget.held_s += self._budget.elapsed_s - began
        return pieces


def _ground(geometry: Any, margin_deg: float) -> Any:
    """What to fetch for a question: what it asks about, with a margin, drawn coarsely.

    Held to have all of the question in it, because it is then kept as ground that was read: what
    a buffer left out of a line that doubles back would never have been asked for (ADR 0126).
    """
    import shapely

    from longrun.core.geo.around import around

    wanted = around(geometry, margin_deg, quad_segs=2).simplify(AREA_TOLERANCE_DEG)
    if wanted.covers(geometry):
        return wanted
    return shapely.box(*geometry.bounds).buffer(margin_deg)


#: The rows of one fetch, and the box they lie in.
_Piece = tuple["GeoDataFrame", tuple[float, float, float, float]]


def _bounds(frame: GeoDataFrame) -> tuple[float, float, float, float]:
    """The box of a frame's rows. An empty one is a box nothing touches."""
    if not len(frame):
        return (math.inf, math.inf, -math.inf, -math.inf)
    min_x, min_y, max_x, max_y = (float(v) for v in frame.total_bounds)
    return (min_x, min_y, max_x, max_y)


#: How many answers a layer store keeps: about what one pass over a line asks.
_CLIPS_KEPT = 24

#: By when the last departure of the day before has gone, in every feed read so far: Muni's owls run
#: to 06:52 of the next morning.
NIGHT_IS_OVER = time(8)

#: How much more than it was asked `RegionTimetable.leaving` reads, before and after.
HOURS_SPARE = timedelta(hours=1)

#: From, until, and the route's clock.
_Hours = tuple[datetime, datetime, float | None]


class RegionTimetable:
    """The `Timetable` a live plan reads: each asked stop's departures, sliced on demand.

    Satisfies `core.data.base.Timetable`. A freeze slices a whole corridor because a fixture
    has to hold everything a later plan might ask; a live plan knows which stop it is asking
    about, and a hundred kilometres of a city's stops is most of its timetable.
    """

    def __init__(
        self,
        connection: Any,
        present: bool,
        live: LiveTransit | None = None,
        source: RegionSource | None = None,
    ) -> None:
        self._connection = connection
        self._source = source or RegionSource("this route")
        self._present = present
        self._live = live
        self._held: dict[str, _Index] = {}
        self._neighbours: dict[str, list[str]] = {}
        #: Which services run on a date, for each feed a stop has been asked about.
        self._calendars: dict[str, _Index] = {}
        #: The hours `leaving` has read, and what it read of each stop in them. More than one
        #: at a time: the hours before a start and those of the run are asked for in every
        #: round, and holding the last alone read a city's stops again each time (ADR 0125).
        self._times: dict[_Hours, dict[str, StopTimes | None]] = {}

    def has_timetable(self) -> bool:
        return self._present

    def vintage(self) -> str | None:
        feeds = {k: feed for held in self._held.values() for k, feed in held.slice.feeds.items()}
        return "+".join(feeds[name].vintage for name in sorted(feeds)) or None

    def hold(self, stop_keys: Iterable[str]) -> None:
        """Read these stops in one go. A stop at a time was most of 20 s of a 50 km plan's
        first pass in a city with a bus stop on every corner (ADR 0090)."""
        if self._present:
            # What could not be read is said by the board of whichever stop is asked for.
            with suppress(LayerNotFound):
                self._read(stop_keys)

    def _read(self, stop_keys: Iterable[str]) -> None:
        new = sorted({key for key in stop_keys if key not in self._held})
        if new:
            from longrun.core.data.gtfs import timetable_slice

            found = self._source.ask(
                lambda: timetable_slice(self._connection, new, every_trip=True)
            )
            index = _Index(found if found.stops else TimetableSlice())
            self._held.update(dict.fromkeys(new, index))

    def _index(self, stop_key: str) -> _Index:
        self._read([stop_key])
        return self._held[stop_key]

    def board(
        self, stop_key: str, arrive_at: datetime, *, utc_offset_hours: float | None
    ) -> DepartureBoard:
        def read(key: str) -> DepartureBoard:
            try:
                held = self._index(key) if self._present else None
            except LayerNotFound as exc:
                unread = board_of_one(None, key, arrive_at, utc_offset_hours=utc_offset_hours)
                return unread.model_copy(update={"reason": str(exc)})
            return board_of_one(
                held, key, arrive_at, utc_offset_hours=utc_offset_hours, live=self._live
            )

        try:
            return board_of_all(stop_key, read, lambda: self._beside(stop_key))
        except LayerNotFound as exc:  # Nobody can say who else calls there, nor that none does.
            unread = board_of_one(None, stop_key, arrive_at, utc_offset_hours=utc_offset_hours)
            return unread.model_copy(update={"reason": str(exc)})

    def _beside(self, stop_key: str) -> list[str]:
        """The stops of other agencies that board with this one, asked of the map once."""
        if not self._present:
            return []
        if stop_key not in self._neighbours:
            from longrun.core.data.gtfs import stops_beside

            self._neighbours[stop_key] = self._source.ask(
                lambda: stops_beside(self._connection, stop_key)
            )
        return self._neighbours[stop_key]

    def leaving(
        self,
        stop_keys: Iterable[str],
        start: datetime,
        end: datetime,
        *,
        utc_offset_hours: float | None,
    ) -> dict[str, StopTimes]:
        """`timetable.leaving` for a region's stops, without holding their timetables.

        A plan asks this of every stop near it and a board of a dozen, so it reads times and
        no lines. The hours are read a little wide, because a scorer is asked again each round
        with arrivals a few minutes on.
        """
        asked = sorted(set(stop_keys))
        if not self._present:
            return {}
        hours = next(
            (h for h in self._times if h[0] <= start and end <= h[1] and h[2] == utc_offset_hours),
            (start - HOURS_SPARE, end + HOURS_SPARE, utc_offset_hours),
        )
        held = self._times.setdefault(hours, {})
        new = [key for key in asked if key not in held]
        if new:
            try:
                held.update(self._source.ask(lambda: self._read_times(new, *hours)))
            except LayerNotFound as exc:
                # Not the same as no timetable: there is one, and nobody could read it.
                days = range((end.date() - start.date()).days + 1)
                lost = StopTimes((), {start.date() + timedelta(days=n): str(exc) for n in days})
                return {key: held.get(key) or lost for key in asked}
        return {key: times for key in asked if (times := held[key]) is not None}

    def stations(self, stop_keys: Iterable[str]) -> dict[str, tuple[str, str]]:
        if not self._present:
            return {}
        from longrun.core.data.gtfs import stations_of

        keys = sorted(set(stop_keys))
        with suppress(LayerNotFound):
            return self._source.ask(lambda: stations_of(self._connection, keys))
        return {}

    def _read_times(
        self, keys: list[str], start: datetime, end: datetime, utc_offset_hours: float | None
    ) -> dict[str, StopTimes | None]:
        from longrun.core.data.gtfs import departure_times, feed_calendars, stop_services

        feeds = {key.partition(":")[0] for key in keys}
        if unknown := feeds - set(self._calendars):
            index = _Index(feed_calendars(self._connection, unknown))
            self._calendars.update(dict.fromkeys(unknown, index))
        terms = {name: self._calendars[name].slice.feeds.get(name) for name in feeds}
        runs = [
            run
            for name in sorted(feeds)
            if terms[name] is not None
            for run in service_runs(self._calendars[name], name, start, end)
        ]
        times = departure_times(self._connection, keys, runs)
        clocks = {
            name: off_clock(feed, start, end, utc_offset_hours)
            for name, feed in terms.items()
            if feed is not None
        }
        # A stop with a time by day on each of the dates has a service that reaches them, which is
        # most stops of a plan by day: what calls at the others is asked. A time before then may be
        # the last of a service that ended the day before, and an arrival in the small hours asks
        # after that day too.
        dates = {start.date() + timedelta(n) for n in range((end.date() - start.date()).days + 1)}
        if start.time() < NIGHT_ENDS:
            dates.add(start.date() - timedelta(days=1))
        quiet = [
            key
            for key, leaves in times.items()
            if dates - {at.date() for at in leaves if at.time() >= NIGHT_IS_OVER}
        ]
        calling = stop_services(self._connection, quiet)
        found: dict[str, StopTimes | None] = {}
        for key in keys:
            name = key.partition(":")[0]
            feed = terms[name]
            if feed is None or key not in times:
                found[key] = None
                continue
            partial = _why_partial(feed)
            services = calling.get(key, ())
            found[key] = StopTimes(
                times[key],
                stop_unread_days(self._calendars[name], feed, services, start, end),
                None if partial is None else partial[1],
                clocks[name],
            )
        return found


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
    if pins.hpms_vintage is None:
        # The traffic counts and posted speeds a way's level and a crossing's speed come from.
        pins.hpms_vintage = store.schema_vintage("hpms")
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


__all__ = ["RegionLayerStore", "RegionSource", "RegionTimetable", "pin_region"]
