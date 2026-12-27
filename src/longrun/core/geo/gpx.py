"""GPX read and write (scope 7.9).

Both entry modes pass through here: repair mode reads the user's line as initial state
(scope 6.1), and every plan is emitted as GPX 1.1 with waypoints for water, toilets,
bailouts, hazards, gates and distance markers (scope 9).

Reading computes `cum_dist_m` once, in the route's local metric frame, because
everything downstream — pacing, position weighting, distance markers, locked ranges —
is expressed in distance along the route.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any, cast

import gpxpy
import gpxpy.gpx

from longrun.core.models.geometry import Route, RoutePoint, RouteSource
from longrun.core.models.waypoint import WaypointKind

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.geometry import LatLon

    #: A waypoint as `gpx_write` takes it: position, name and kind, and an optional
    #: description (M26.11). Here because `LatLon` is a type-checking import.
    GpxWaypoint = tuple[LatLon, str, WaypointKind] | tuple[LatLon, str, WaypointKind, str | None]

#: Points closer together than this add no shape and inflate every per-point loop.
DEFAULT_DEDUPE_M = 1.0

_EARTH_RADIUS_M = 6_371_008.8


class GpxError(ValueError):
    """A GPX file could not be parsed, or contained no usable track."""


def haversine_m(a_lat: float, a_lon: float, b_lat: float, b_lon: float) -> float:
    """Great-circle distance in metres.

    Used only to build `cum_dist_m` at read time, where its sub-metre disagreement with
    the projected frame is irrelevant and its lack of a CRS dependency is convenient.
    Anything that needs true planar geometry projects first (see `projections`).
    """
    p1, p2 = math.radians(a_lat), math.radians(b_lat)
    dp = p2 - p1
    dl = math.radians(b_lon - a_lon)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * _EARTH_RADIUS_M * math.asin(math.sqrt(h))


def _points_from_gpx(gpx: gpxpy.gpx.GPX) -> list[tuple[float, float, float | None]]:
    """Track points if there are any, else route points.

    A file exported as a *route* rather than a *track* is common from planning tools,
    and rejecting it would turn a normal import into a support question.

    Every segment of the first track that has points, joined in order. GPX 1.1 starts a new
    segment wherever reception was lost or a recording was paused, so one run is routinely
    several, and reading the first alone turned a paused 40 km into however far the pause
    was. A second *track* is another run, or another option, and is not joined on.
    """
    for track in gpx.tracks:
        points = [p for segment in track.segments for p in segment.points]
        if points:
            return [(p.latitude, p.longitude, _height(p.elevation)) for p in points]
    for route in gpx.routes:
        if route.points:
            return [(p.latitude, p.longitude, _height(p.elevation)) for p in route.points]
    return []


def _height(ele: float | None) -> float | None:
    """A height as the file gives it, or `None` for one that is not a number of metres."""
    return ele if ele is not None and math.isfinite(ele) else None


def normalize(
    raw: list[tuple[float, float, float | None]], dedupe_m: float = DEFAULT_DEDUPE_M
) -> list[RoutePoint]:
    """Drop near-duplicate points and attach cumulative distance."""
    if not raw:
        return []

    lat, lon, ele = raw[0]
    out = [RoutePoint(lat=lat, lon=lon, ele_m=ele, cum_dist_m=0.0)]
    total = 0.0
    for lat, lon, ele in raw[1:]:
        step = haversine_m(out[-1].lat, out[-1].lon, lat, lon)
        if step < dedupe_m:
            continue
        total += step
        out.append(RoutePoint(lat=lat, lon=lon, ele_m=ele, cum_dist_m=total))
    return out


def off_line_m(points: Sequence[RoutePoint], lat: float, lon: float) -> float:
    """How far a place is from a line, measured to the line and not to its nearest vertex."""
    return nearest_on(points, lat, lon)[0]


def nearest_on(points: Sequence[RoutePoint], lat: float, lon: float) -> tuple[float, float]:
    """How far a place is from a line, and where along the line that is."""
    east = 111_195.0 * math.cos(math.radians(lat))
    xy = [((p.lon - lon) * east, (p.lat - lat) * 111_195.0) for p in points]
    best, at_m = math.hypot(*xy[0]), points[0].cum_dist_m
    for i, ((ax, ay), (bx, by)) in enumerate(zip(xy[:-1], xy[1:], strict=True)):
        dx, dy = bx - ax, by - ay
        length = dx * dx + dy * dy
        f = min(max(-(ax * dx + ay * dy) / length, 0.0), 1.0) if length > 0 else 0.0
        off_m = math.hypot(ax + f * dx, ay + f * dy)
        if off_m < best:
            start_m, end_m = points[i].cum_dist_m, points[i + 1].cum_dist_m
            best, at_m = off_m, start_m + f * (end_m - start_m)
    return best, at_m


def joined(points: Iterable[RoutePoint], dedupe_m: float = DEFAULT_DEDUPE_M) -> list[RoutePoint]:
    """Points taken from two lines, measured again as one.

    `normalize` for points that already know something: the way a router drew them along goes
    with them, so a line with a detour cut into it need not be matched to the map again (ADR
    0090). Where the lines meet, two points stand on one spot, and the one kept is on the way
    being *entered*, which is the second line's.
    """
    out: list[RoutePoint] = []
    total = 0.0
    for point in points:
        if out:
            step = haversine_m(out[-1].lat, out[-1].lon, point.lat, point.lon)
            if step < dedupe_m:
                if point.way_id is not None:
                    out[-1] = out[-1].model_copy(update={"way_id": point.way_id})
                continue
            total += step
        out.append(point.model_copy(update={"cum_dist_m": total}))
    return out


#: Longest gap between consecutive route points before `densify` fills it in.
#:
#: Scope 7.4 integrates irradiance at arrival times and a plan samples roughly every 100 m,
#: so 50 m is comfortably under what the scorers assume. A router emits points at junctions
#: only - GraphHopper put 133 m between two of them on a straight San Francisco street -
#: and every per-point measurement in the system is that much coarser without this.
DEFAULT_MAX_SPACING_M = 50.0


def densify(
    points: list[RoutePoint], max_spacing_m: float = DEFAULT_MAX_SPACING_M
) -> list[RoutePoint]:
    """Insert points so no two consecutive ones are more than `max_spacing_m` apart.

    `normalize`'s opposite number, and its complement: that one drops points too close
    together to mean anything, this one fills gaps too large to sample through. Both exist
    because the two sources of a route have opposite defects - a GPS track is dense and
    noisy, and a routed path is sparse and exact.

    Interpolated linearly in degrees. Over 50 m that is indistinguishable from a great
    circle at any latitude this project runs at, and the inserted points are *sampling*
    positions rather than claims about where the path went - the router already said that
    with the two points either side.

    Elevation is not interpolated. It comes from the terrain model (scope 7.1), never from
    the route, and `sample_elevation` reads the new points like any other.
    """
    if len(points) < 2 or max_spacing_m <= 0:
        return list(points)

    out: list[RoutePoint] = [points[0]]
    for previous, current in zip(points[:-1], points[1:], strict=True):
        gap = haversine_m(previous.lat, previous.lon, current.lat, current.lon)
        steps = int(gap // max_spacing_m)
        for step in range(1, steps + 1):
            fraction = step / (steps + 1)
            out.append(
                RoutePoint(
                    lat=previous.lat + (current.lat - previous.lat) * fraction,
                    lon=previous.lon + (current.lon - previous.lon) * fraction,
                )
            )
        out.append(current)

    # Distances are recomputed rather than adjusted: the inserted points change every
    # cumulative distance after them, and `cum_dist_m` is what every scorer keys off.
    return normalize([(p.lat, p.lon, p.ele_m) for p in out], dedupe_m=0.0)


def cumulative_after_normalize(
    raw: list[tuple[float, float, float | None]], dedupe_m: float = DEFAULT_DEDUPE_M
) -> list[float]:
    """Distance along the *normalized* line, for every index of the **raw** list.

    `normalize`'s inverse index, and the thing a cue sheet cannot be built without. A router
    numbers its turn instructions against the points it sent; `path_to_route` renormalizes
    those and then densifies them, so the number an instruction carries addresses neither the
    route nor anything else.

    Measured on a real GraphHopper answer (259 raw points over 18.2 km, Ozarks MO 19): the
    final "Arrive at destination" instruction indexes raw point 258, which is 18,153.9 m
    along. Read as an index into the densified route it is 10,058.8 m - **8.1 km early**, and
    a perfectly plausible number for a route that length. That is the failure this exists to
    prevent.

    One entry per raw index, non-decreasing, and equal to `normalize(raw)[k].cum_dist_m` at
    every index `normalize` kept. A point it dropped collapses onto the distance of the last
    one it did not, which is where that point was to within `dedupe_m`.

    Replays `normalize`'s own rule rather than summing haversines, and the difference is
    small, systematic and free to avoid: `normalize` *drops* a sub-`dedupe_m` step instead of
    accumulating it, so a plain cumulative sum runs long.
    """
    if not raw:
        return []
    total = 0.0
    anchor_lat, anchor_lon, _ = raw[0]
    out: list[float] = []
    for lat, lon, _elevation in raw:
        step = haversine_m(anchor_lat, anchor_lon, lat, lon)
        if step >= dedupe_m:
            total += step
            anchor_lat, anchor_lon = lat, lon
        out.append(total)
    return out


def _parse(source: str | Path | IO[str]) -> gpxpy.gpx.GPX:
    try:
        if isinstance(source, str | Path):
            with Path(source).open(encoding="utf-8") as fh:
                return gpxpy.parse(fh)
        return gpxpy.parse(source)
    except Exception as exc:  # gpxpy raises several unrelated types
        raise GpxError(f"could not parse GPX: {exc}") from exc


def gpx_places(source: str | Path | IO[str]) -> list[dict[str, Any]]:
    """The waypoints a GPX file carries, as they are written in it (scope 7.9).

    Not `PlanWaypoint`s: a file from anywhere calls its fountain whatever it likes, and
    `type` is free text in GPX 1.1. What it says is reported and not translated.
    """
    waypoints = _parse(source).waypoints
    for w in waypoints:
        _on_globe(w.latitude, w.longitude)
    return [
        {
            "lat": w.latitude,
            "lon": w.longitude,
            "label": w.name,
            "kind": w.type or w.symbol,
            "detail": w.description or w.comment,
        }
        for w in waypoints
    ]


def gpx_read(
    source: str | Path | IO[str],
    route_id: str = "route",
    dedupe_m: float = DEFAULT_DEDUPE_M,
) -> Route:
    """Parse a GPX file into a `Route`.

    Raises `GpxError` rather than letting an XML exception escape, because a malformed
    upload is an ordinary user event and the CLI has to report it as one.
    """
    gpx = _parse(source)
    raw = _points_from_gpx(gpx)
    # `lat="95"`, `lat="nan"` and `lat="inf"` are numbers to a parser and not places. Asked of
    # every point before any distance is taken: there is no cosine of infinity.
    for lat, lon, _ele in raw:
        _on_globe(lat, lon)
    points = normalize(raw, dedupe_m=dedupe_m)
    if len(points) < 2:
        raise GpxError("GPX contains no track or route with at least two points")

    name = next((t.name for t in gpx.tracks if t.name), None)
    return Route(id=route_id, points=points, name=name, source=_source_of(gpx))


def _on_globe(lat: float, lon: float) -> None:
    for name, value, most in (("lat", lat, 90.0), ("lon", lon, 180.0)):
        if not abs(value) <= most:  # also false of nan
            raise GpxError(f"GPX has a point that is not on the globe: {name} is {value}")


#: The three `RouteSource` literals, as the strings a GPX track's `<type>` carries them in.
#:
#: GPX 1.1 gives a track a free-text `<type>`, and this project writes its own provenance
#: there because scope 9 makes GPX an output format: a plan whose line was edited, exported
#: and read back in would otherwise come back claiming the runner drew it. Any other value -
#: and most files in the world have one, or none - reads as `"imported"`, which is the true
#: answer for a file somebody handed us.
SOURCE_TYPES: tuple[str, ...] = ("imported", "generated", "edited")


def _source_of(gpx: gpxpy.gpx.GPX) -> RouteSource:
    for track in gpx.tracks:
        if track.type in SOURCE_TYPES:
            return cast("RouteSource", track.type)
    return "imported"


def gpx_string(
    route: Route,
    waypoints: Sequence[GpxWaypoint] | None = None,
    *,
    copyright: str | None = None,
    description: str | None = None,
) -> str:
    """The same GPX 1.1 `gpx_write` writes, as a string.

    Split out because GraphHopper's `/match` takes a GPX **body** rather than JSON, and
    routing a route through a temporary file to post it would be a second serialiser with
    a filesystem in the middle of it.

    `copyright` is who the map data belongs to (scope 14). A file handed to somebody else
    carries it; a `/match` body does not, and a recorded one must keep its bytes.
    `description` is the file's own: whose departures its waypoints carry.
    """
    gpx = _build(route, waypoints)
    if description:
        gpx.description = xml_text(description)
    if copyright:
        gpx.copyright_author = copyright
        gpx.copyright_license = "https://opendatacommons.org/licenses/odbl/1-0/"
    return gpx.to_xml(version="1.1")


def gpx_write(
    route: Route,
    destination: str | Path,
    waypoints: Sequence[GpxWaypoint] | None = None,
    *,
    copyright: str | None = None,
) -> Path:
    """Emit GPX 1.1 with the route as a track, plus typed waypoints (scope 9)."""
    path = Path(destination)
    path.write_text(gpx_string(route, waypoints, copyright=copyright), encoding="utf-8")
    return path


def xml_text(text: str) -> str:
    """`text` without the characters XML 1.0 cannot hold at all, escaped or not.

    A route is named by whoever made the file it came from, and one control character in a
    name is a course no watch will open.
    """
    return "".join(
        c
        for c in text
        if c in "\t\n\r" or " " <= c <= "\ud7ff" or "\ue000" <= c <= "\ufffd" or c > "\uffff"
    )


def _build(route: Route, waypoints: Sequence[GpxWaypoint] | None = None) -> gpxpy.gpx.GPX:
    gpx = gpxpy.gpx.GPX()
    gpx.creator = "longrun"

    track = gpxpy.gpx.GPXTrack(name=xml_text(route.name or route.id))
    # Provenance survives the round trip. Without this an edited line exported to GPX and
    # read back is indistinguishable from the runner's own, and `Route.source` would be a
    # field that only holds while the process that set it is alive.
    track.type = route.source  # type: ignore[assignment]  # gpxpy types this None
    segment = gpxpy.gpx.GPXTrackSegment()
    segment.points = [
        gpxpy.gpx.GPXTrackPoint(latitude=p.lat, longitude=p.lon, elevation=p.ele_m)
        for p in route.points
    ]
    track.segments.append(segment)
    gpx.tracks.append(track)

    for position, label, kind, *rest in waypoints or []:
        # An optional fourth element is the waypoint's description (M26.11): a bailout's next
        # departures, which a GPS unit shows when the runner opens the point.
        gpx.waypoints.append(
            gpxpy.gpx.GPXWaypoint(
                latitude=position.lat,
                longitude=position.lon,
                name=xml_text(label),
                type=kind,
                description=xml_text(rest[0]) if rest and rest[0] else None,
            )
        )

    return gpx
