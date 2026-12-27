"""`export(plan, format)` - a stored plan as bytes in any of the five formats (scope 7.8, 9).

One function behind three doors. `longrun export`, the MCP `export` tool and the API's
download each need the same choice of writer, the same waypoints and the same notes, and a
second copy of that choice is how one door comes to leave the turns out of the course.
"""

from __future__ import annotations

import io
import re
import zipfile
from bisect import bisect_left
from collections.abc import Sequence
from dataclasses import dataclass, replace
from functools import partial
from itertools import pairwise
from math import inf
from typing import TYPE_CHECKING, Literal, get_args

from longrun.core.export.course import (
    DEVICE_COURSE_POINT_MAX,
    SPARED,
    CoursePoint,
    ExportError,
    choose,
    needed,
    require_etas,
)
from longrun.core.export.course import course_points as course_points_of
from longrun.core.export.markers import DEFAULT_INTERVAL, Interval, dangers, distance_markers

if TYPE_CHECKING:  # pragma: no cover
    from datetime import datetime
    from pathlib import Path

    from longrun.core.geo.gpx import GpxWaypoint
    from longrun.core.models.geometry import Route
    from longrun.core.models.plan import Plan
    from longrun.core.models.routing import Cue
    from longrun.core.models.waypoint import PlanWaypoint

ExportFormat = Literal["md", "html", "gpx", "fit", "tcx"]

FORMATS: tuple[str, ...] = get_args(ExportFormat)

MEDIA_TYPES: dict[ExportFormat, str] = {
    "md": "text/markdown; charset=utf-8",
    "html": "text/html; charset=utf-8",
    "gpx": "application/gpx+xml",
    "fit": "application/vnd.ant.fit",
    "tcx": "application/vnd.garmin.tcx+xml",
}


#: More files than this is not an answer to "it does not fit".
MAX_PARTS = 50


@dataclass(frozen=True)
class Exported:
    """One file, and what a reader has to be told that the file cannot say itself."""

    filename: str
    media_type: str
    body: bytes
    notes: tuple[str, ...] = ()
    #: Waypoints in a GPX, course points in a FIT or a TCX.
    points: int = 0


@dataclass(frozen=True)
class _Stretch:
    """What a course is written from: a plan's line and what is along it, or a part of them."""

    route: Route
    etas: list[datetime]
    waypoints: list[PlanWaypoint]
    cues: list[Cue]
    #: `-2of3` in a file name; nothing for a whole course.
    suffix: str = ""


def export_plan(
    plan: Plan,
    fmt: ExportFormat,
    *,
    markers: Interval | None = DEFAULT_INTERVAL,
    course_points: int = DEVICE_COURSE_POINT_MAX,
) -> Exported:
    """`plan` in one format. Raises `ExportError` when a course cannot honestly be written.

    `markers` only matters to the three course formats; a sheet has its own distances.
    `course_points` is how many a watch shows, and only a FIT and a TCX are cut to it.
    """
    if fmt == "md":
        from longrun.core.export.sheet_md import render_markdown

        return _exported(plan, fmt, render_markdown(plan).encode("utf-8"))
    if fmt == "html":
        from longrun.core.export.sheet_html import render_html

        return _exported(plan, fmt, render_html(plan).encode("utf-8"))
    if fmt == "gpx":
        from longrun.core.export.attribution import credits
        from longrun.core.export.departures import feed_credits
        from longrun.core.geo.gpx import gpx_string

        # The GPX keeps each waypoint's TRUE position; the course formats put a point on the
        # line. `core/export/course.py` says why.
        places = gpx_waypoints(plan, markers=markers)
        # A bailout's departures go in its description, and what their feeds' terms ask for with
        # them. Not in `<copyright>`, which names one licence, and theirs is not the map's.
        text = gpx_string(
            plan.route, places, copyright=credits(plan), description="\n".join(feed_credits(plan))
        )
        notes = []
        if not plan.cues.checked or plan.cues.cues:
            notes.append("note: a GPX carries no turns; the FIT, the TCX and the sheet do")
        return _exported(plan, fmt, text.encode("utf-8"), notes, points=len(places))

    whole = _whole(plan, markers)
    written = _course(plan, fmt, whole, course_points)
    if len(_course_points(whole)) > course_points:
        try:
            parts = len(_parts(whole, "auto", course_points))
        except ExportError:
            return written
        if parts > 1:
            advice = (
                f"note: this is one file. `--parts auto` would write {parts}, and those could "
                f"leave out only {SPARED}"
            )
            return replace(written, notes=(*written.notes, advice))
    return written


def export_parts(
    plan: Plan,
    fmt: ExportFormat,
    parts: int | Literal["auto"],
    *,
    markers: Interval | None = DEFAULT_INTERVAL,
    course_points: int = DEVICE_COURSE_POINT_MAX,
) -> list[Exported]:
    """A FIT or TCX course as several of equal length, each within what a watch shows.

    `auto` is the fewest that keep every turn, marker, danger, gate and signal, water, a toilet
    and urgent care wherever there is any, and a bailout every few kilometres (ADR 0142).
    A part starts at 0 km, as a course on a watch must, and its distance markers keep the
    whole run's numbers.
    """
    if fmt not in ("fit", "tcx"):
        raise ExportError(f"only a FIT or a TCX is split: a {fmt} has no limit on its points")
    return [
        _course(plan, fmt, part, course_points)
        for part in _parts(_whole(plan, markers), parts, course_points)
    ]


def export_zip(plan: Plan, fmt: ExportFormat) -> Exported:
    """Every part of a course that one file cannot hold, in one download for the web page.

    One file where one is enough, as it is: a watch does not open a ZIP.
    """
    made = export_parts(plan, fmt, "auto")
    if len(made) == 1:
        return made[0]
    held = io.BytesIO()
    with zipfile.ZipFile(held, "w", zipfile.ZIP_DEFLATED) as archive:
        for each in made:
            archive.writestr(each.filename, each.body)
    notes = [f"{len(made)} courses in one ZIP: unpack it and copy each to the watch"]
    notes += dict.fromkeys(note for each in made for note in each.notes)
    return Exported(
        filename=_exported(plan, fmt, b"").filename + ".zip",
        media_type="application/zip",
        body=held.getvalue(),
        notes=tuple(notes),
        points=sum(each.points for each in made),
    )


def part_path(path: Path, number: int, count: int) -> Path:
    """Where one part of a split course goes: `run.fit` is `run-2of3.fit`."""
    return path if count == 1 else path.with_name(f"{path.stem}-{number}of{count}{path.suffix}")


def watch_lines(plan: Plan) -> list[str]:
    """What a whole-route FIT or TCX leaves out, for the plan sheet. Empty when nothing."""
    whole = _whole(plan, DEFAULT_INTERVAL)
    points = _course_points(whole)
    chosen = choose(points)
    missing = chosen.lines()
    if not missing and chosen.unseen is None:
        return []
    out = [f"This plan has {len(points)} course points and a watch shows {chosen.limit}."]
    if missing:
        out[0] = out[0][:-1] + ", so one FIT or TCX of the whole route leaves out:"
        out += ["", *(f"- {line}" for line in missing)]
    out.append("")
    if chosen.unseen is not None:
        out += [f"**{chosen.unseen}**", ""]
    if len(plan.etas) == len(plan.route.points):
        try:
            parts = len(_parts(whole, "auto", DEVICE_COURSE_POINT_MAX))
        except ExportError:
            return out
        out += [
            f"`longrun export plan.json --fit --parts auto` writes {parts} "
            f"{'course that leaves' if parts == 1 else 'courses that leave'} out nothing but "
            f"{SPARED}. Some older watches show 50: add `--course-points 50`.",
            "",
        ]
    return out


def _whole(plan: Plan, markers: Interval | None) -> _Stretch:
    return _Stretch(plan.route, list(plan.etas), _with_markers(plan, markers), list(plan.cues.cues))


def _course_points(stretch: _Stretch) -> list[CoursePoint]:
    return course_points_of(stretch.waypoints, stretch.cues)


def _parts(whole: _Stretch, parts: int | Literal["auto"], limit: int) -> list[_Stretch]:
    require_etas(whole.route, whole.etas)
    if parts != "auto":
        if not 1 <= parts <= MAX_PARTS:
            raise ExportError(f"a course is split into 1 to {MAX_PARTS} parts, not {parts}")
        return _cut(whole, parts)
    for count in range(1, MAX_PARTS + 1):
        cut = _cut(whole, count)
        if all(needed(_course_points(part)) <= limit for part in cut):
            return cut
    raise ExportError(f"no split into {MAX_PARTS} parts or fewer fits {limit} course points")


def _cut(whole: _Stretch, count: int) -> list[_Stretch]:
    """`count` stretches of about equal length, each starting on the last one's final point."""
    if count == 1:
        return [whole]
    points = whole.route.points
    along = [p.cum_dist_m for p in points]
    ends = [bisect_left(along, along[-1] * i / count) for i in range(1, count)]
    edges = [0, *ends, len(points) - 1]
    if any(b <= a for a, b in pairwise(edges)):
        raise ExportError(f"this route has too few points to split into {count} parts")

    out = []
    for number, (first, last) in enumerate(pairwise(edges), start=1):
        start = along[first]
        # What is on the cut belongs to the part that arrives there.
        after = -inf if first == 0 else start
        until = inf if last == len(points) - 1 else along[last]
        out.append(
            _Stretch(
                route=whole.route.model_copy(
                    update={
                        # In front, because a watch lists a course by its first 15 letters.
                        "name": f"{number}/{count} {whole.route.name or whole.route.id}",
                        "points": [
                            p.model_copy(update={"cum_dist_m": p.cum_dist_m - start})
                            for p in points[first : last + 1]
                        ],
                    }
                ),
                etas=whole.etas[first : last + 1],
                waypoints=[
                    _moved(w, start) for w in whole.waypoints if after < w.cum_dist_m <= until
                ],
                cues=[_moved(c, start) for c in whole.cues if after < c.cum_dist_m <= until],
                suffix=f"-{number}of{count}",
            )
        )
    return out


def _moved[Along: (PlanWaypoint, Cue)](item: Along, start_m: float) -> Along:
    return item.model_copy(update={"cum_dist_m": max(item.cum_dist_m - start_m, 0.0)})


def _course(plan: Plan, fmt: ExportFormat, stretch: _Stretch, limit: int) -> Exported:
    from longrun.core.export.departures import feed_credits
    from longrun.core.export.fit import fit_course
    from longrun.core.export.tcx import tcx_course

    # A TCX point's notes carry its departures, so the course's own carry the feeds' credits.
    write = (
        fit_course if fmt == "fit" else partial(tcx_course, credit="\n".join(feed_credits(plan)))
    )
    written, notes = write(
        stretch.route,
        stretch.waypoints,
        etas=stretch.etas,
        cues=stretch.cues,
        utc_offset_hours=plan.request.utc_offset_hours,
        max_course_points=limit,
    )
    # A FIT course point has a short name and a type, and nowhere to put a timetable.
    if fmt == "fit" and any(result.departures for result in plan.results):
        notes.append(
            "note: departures are not carried on a FIT course point; "
            "the GPX and the plan sheet have them"
        )
    return _exported(
        plan,
        fmt,
        written.encode("utf-8") if isinstance(written, str) else written,
        [*notes, *_no_turns(plan)],
        points=len(choose(_course_points(stretch), limit).kept),
        suffix=stretch.suffix,
    )


def gpx_waypoints(plan: Plan, *, markers: Interval | None = DEFAULT_INTERVAL) -> list[GpxWaypoint]:
    """What the GPX carries besides the line, in the shape `gpx_write` takes: the plan's
    waypoints, where its dangerous roads and crossings begin, and distance markers."""
    return [(w.position, w.label, w.kind, w.detail) for w in _with_markers(plan, markers)]


def _with_markers(plan: Plan, markers: Interval | None) -> list[PlanWaypoint]:
    added = distance_markers(plan.route, plan.etas, markers) if markers else []
    return sorted([*plan.waypoints, *dangers(plan), *added], key=lambda w: w.cum_dist_m)


def _no_turns(plan: Plan) -> list[str]:
    """A course with no turn alerts says so, with the reason the plan recorded."""
    if plan.cues.checked:
        return []
    return [f"note: this course has no turns: {plan.cues.reason or 'none were recorded'}"]


def _exported(
    plan: Plan,
    fmt: ExportFormat,
    body: bytes,
    notes: Sequence[str] = (),
    *,
    points: int = 0,
    suffix: str = "",
) -> Exported:
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", plan.route.name or plan.id).strip("-.") or plan.id
    return Exported(
        filename=f"{stem}{suffix}.{fmt}",
        media_type=MEDIA_TYPES[fmt],
        body=body,
        notes=tuple(notes),
        points=points,
    )


__all__ = [
    "FORMATS",
    "MAX_PARTS",
    "MEDIA_TYPES",
    "ExportFormat",
    "Exported",
    "export_parts",
    "export_plan",
    "gpx_waypoints",
    "part_path",
    "watch_lines",
]
