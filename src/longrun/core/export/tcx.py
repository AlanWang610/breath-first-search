"""A TCX course (scope 9, 10.1's `longrun export --tcx`).

Stdlib XML and no dependency: TCX is Garmin's XML training format and the schema is small.

**Three traps, all of which fail silently on a device rather than loudly here**, and they
are why TCX is written before FIT: both degradation rules live in this format, so they get
designed against the format that forces them rather than against FIT's richer enum.

1. `CoursePoint/Name` is `Token_t` with `maxLength` **10**. A longer value is an XSD
   violation and Garmin Connect rejects the upload; it does not truncate. `short_name`
   builds `H2O3`, `WC2`, `BAIL12` - short by construction and unique, because a course with
   three points named WATER is legal and unreadable. The human label goes in `<Notes>`,
   which is not capped.
2. `PointType` is a **closed** 16-member enumeration. A kind with no member in it is written
   as `Generic` and keeps its identity in the *name* - which is why `NAME_PREFIX` is keyed on
   kind rather than on the target type. A waypoint is never dropped for want of a type; only
   for the device cap, and then it is reported.
3. `CoursePoint_t` is an XSD **sequence**, so element order is part of validity:
   `Name, Time, Position, AltitudeMeters?, PointType, Notes?`. `Time` and `Position` are
   both required, which is why `plan.etas` is load-bearing for TCX as well as for FIT.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from longrun.core.export.course import (
    DEVICE_COURSE_POINT_MAX,
    CourseKind,
    at_distance,
    course_points,
    in_utc,
    require_etas,
    select_for_device,
)
from longrun.core.geo.gpx import xml_text
from longrun.core.models.geometry import Route
from longrun.core.models.routing import Cue
from longrun.core.models.waypoint import PlanWaypoint, WaypointKind

_NS = "http://www.garmin.com/xmlschemas/TrainingCenterDatabase/v2"
_XSI = "http://www.w3.org/2001/XMLSchema-instance"

#: `CoursePointType_t`, the whole closed set. Anything not in here is invalid XML, so the
#: mapping below may only produce these values.
TCX_POINT_TYPES = frozenset(
    {
        "Generic",
        "Summit",
        "Valley",
        "Water",
        "Food",
        "Danger",
        "Left",
        "Right",
        "Straight",
        "First Aid",
        "4th Category",
        "3rd Category",
        "2nd Category",
        "1st Category",
        "Hors Category",
        "Sprint",
    }
)

#: Our kinds to that set. Five of the ten have no member and degrade to `Generic`, keeping
#: their identity in the point's name - a reader loses an icon and keeps the fact.
TCX_POINT_TYPE: dict[WaypointKind, str] = {
    "water": "Water",
    "food": "Food",
    "hazard": "Danger",
    "medical": "First Aid",
    "toilet": "Generic",
    "bailout": "Generic",
    "gate": "Generic",
    "crossing": "Danger",
    "crew": "Generic",
    "marker": "Generic",
}

#: The enumeration has three directions and no others, so a slight left is a `Left` and a
#: U-turn is `Generic`; the notes carry the router's own words either way.
TCX_TURN_TYPE: dict[str, str] = {
    "left": "Left",
    "slight left": "Left",
    "sharp left": "Left",
    "keep left": "Left",
    "right": "Right",
    "slight right": "Right",
    "sharp right": "Right",
    "keep right": "Right",
    "straight": "Straight",
}

#: `Token_t` maxLength on `CoursePoint/Name`.
TCX_NAME_MAX = 10

#: `Course/Name` is also a `Token_t`, capped at 15.
TCX_COURSE_NAME_MAX = 15


def _stamp(when: datetime) -> str:
    """`when` in UTC already: `in_utc` is what makes the `Z` true."""
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def tcx_course(
    route: Route,
    waypoints: Sequence[PlanWaypoint],
    *,
    etas: Sequence[datetime],
    cues: Sequence[Cue] = (),
    utc_offset_hours: float | None = None,
    name: str | None = None,
    max_course_points: int = DEVICE_COURSE_POINT_MAX,
    credit: str | None = None,
) -> tuple[str, list[str]]:
    """The TCX document, and the notes saying what degraded or was dropped.

    The notes are scope 3.6 applied to a writer: a format that cannot carry something says
    so, rather than the caller discovering it on a watch.
    """
    require_etas(route, etas)
    etas = in_utc(route, etas, utc_offset_hours)
    kept, notes = select_for_device(course_points(waypoints, cues), max_course_points)

    ET.register_namespace("", _NS)
    root = ET.Element(f"{{{_NS}}}TrainingCenterDatabase")
    root.set(f"{{{_XSI}}}schemaLocation", f"{_NS} {_NS}/TrainingCenterDatabasev2.xsd")
    courses = ET.SubElement(root, f"{{{_NS}}}Courses")
    course = ET.SubElement(courses, f"{{{_NS}}}Course")
    ET.SubElement(course, f"{{{_NS}}}Name").text = (route.name or name or route.id)[
        :TCX_COURSE_NAME_MAX
    ]

    lap = ET.SubElement(course, f"{{{_NS}}}Lap")
    ET.SubElement(lap, f"{{{_NS}}}TotalTimeSeconds").text = str(
        round((etas[-1] - etas[0]).total_seconds(), 1)
    )
    ET.SubElement(lap, f"{{{_NS}}}DistanceMeters").text = str(round(route.length_m, 1))
    ET.SubElement(lap, f"{{{_NS}}}Intensity").text = "Active"

    track = ET.SubElement(course, f"{{{_NS}}}Track")
    for point, when in zip(route.points, etas, strict=True):
        trackpoint = ET.SubElement(track, f"{{{_NS}}}Trackpoint")
        ET.SubElement(trackpoint, f"{{{_NS}}}Time").text = _stamp(when)
        where = ET.SubElement(trackpoint, f"{{{_NS}}}Position")
        ET.SubElement(where, f"{{{_NS}}}LatitudeDegrees").text = f"{point.lat:.7f}"
        ET.SubElement(where, f"{{{_NS}}}LongitudeDegrees").text = f"{point.lon:.7f}"
        if point.ele_m is not None:
            ET.SubElement(trackpoint, f"{{{_NS}}}AltitudeMeters").text = f"{point.ele_m:.1f}"
        ET.SubElement(trackpoint, f"{{{_NS}}}DistanceMeters").text = f"{point.cum_dist_m:.1f}"

    if credit:
        # After the track and before the points, by the schema's sequence.
        ET.SubElement(course, f"{{{_NS}}}Notes").text = credit

    degraded: dict[str, int] = {}
    seen: dict[CourseKind, int] = {}
    for waypoint in kept:
        position, arrival, _ = at_distance(route, etas, waypoint.cum_dist_m)
        seen[waypoint.kind] = seen.get(waypoint.kind, 0) + 1
        if waypoint.kind == "turn":
            point_type = TCX_TURN_TYPE.get(waypoint.manoeuvre or "", "Generic")
        else:
            point_type = TCX_POINT_TYPE[waypoint.kind]
        if point_type == "Generic" and waypoint.kind != "marker":
            degraded[waypoint.kind] = degraded.get(waypoint.kind, 0) + 1

        # Element order is the XSD sequence, not a dict's insertion order. A builder that
        # got this wrong would produce a file every validator rejects and most readers
        # accept, which is the worst of both.
        element = ET.SubElement(course, f"{{{_NS}}}CoursePoint")
        ET.SubElement(element, f"{{{_NS}}}Name").text = waypoint.name(
            seen[waypoint.kind], TCX_NAME_MAX
        )
        ET.SubElement(element, f"{{{_NS}}}Time").text = _stamp(arrival or etas[0])
        at = ET.SubElement(element, f"{{{_NS}}}Position")
        ET.SubElement(at, f"{{{_NS}}}LatitudeDegrees").text = f"{position.lat:.7f}"
        ET.SubElement(at, f"{{{_NS}}}LongitudeDegrees").text = f"{position.lon:.7f}"
        ET.SubElement(element, f"{{{_NS}}}PointType").text = point_type
        note = waypoint.label
        if waypoint.detail and waypoint.detail not in waypoint.label:
            note = f"{note} - {waypoint.detail}"
        ET.SubElement(element, f"{{{_NS}}}Notes").text = note

    if degraded:
        detail = ", ".join(f"{count} {kind}" for kind, count in sorted(degraded.items()))
        notes.append(
            f"TCX has no course-point type for {detail}; written as Generic with the kind "
            f"kept in the point's name."
        )

    for element in root.iter():
        if element.text:
            element.text = xml_text(element.text)
    ET.indent(root, space="  ")
    body = ET.tostring(root, encoding="unicode", xml_declaration=True)
    return body, notes


def tcx_write(
    route: Route,
    waypoints: Sequence[PlanWaypoint],
    destination: str | Path,
    *,
    etas: Sequence[datetime],
    cues: Sequence[Cue] = (),
    utc_offset_hours: float | None = None,
    name: str | None = None,
    max_course_points: int = DEVICE_COURSE_POINT_MAX,
) -> tuple[Path, list[str]]:
    body, notes = tcx_course(
        route,
        waypoints,
        etas=etas,
        cues=cues,
        utc_offset_hours=utc_offset_hours,
        name=name,
        max_course_points=max_course_points,
    )
    path = Path(destination)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path, notes


__all__ = [
    "TCX_COURSE_NAME_MAX",
    "TCX_NAME_MAX",
    "TCX_POINT_TYPE",
    "TCX_POINT_TYPES",
    "tcx_course",
    "tcx_write",
]
