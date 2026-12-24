"""`export(plan, format)` - a stored plan as bytes in any of the five formats (scope 7.8, 9).

One function behind three doors. `longrun export`, the MCP `export` tool and the API's
download each need the same choice of writer, the same waypoints and the same notes, and a
second copy of that choice is how one door comes to leave the turns out of the course.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, get_args

from longrun.core.export.markers import DEFAULT_INTERVAL, Interval, distance_markers

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.geo.gpx import GpxWaypoint
    from longrun.core.models.plan import Plan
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


@dataclass(frozen=True)
class Exported:
    """One file, and what a reader has to be told that the file cannot say itself."""

    filename: str
    media_type: str
    body: bytes
    notes: tuple[str, ...] = ()


def export_plan(
    plan: Plan, fmt: ExportFormat, *, markers: Interval | None = DEFAULT_INTERVAL
) -> Exported:
    """`plan` in one format. Raises `ExportError` when a course cannot honestly be written.

    `markers` only matters to the three course formats; a sheet has its own distances.
    """
    text, notes = "", []
    if fmt == "md":
        from longrun.core.export.sheet_md import render_markdown

        text = render_markdown(plan)
    elif fmt == "html":
        from longrun.core.export.sheet_html import render_html

        text = render_html(plan)
    elif fmt == "gpx":
        from longrun.core.export.attribution import credits
        from longrun.core.geo.gpx import gpx_string

        # The GPX keeps each waypoint's TRUE position; the course formats put a point on the
        # line. `core/export/course.py` says why.
        text = gpx_string(plan.route, gpx_waypoints(plan, markers=markers), copyright=credits(plan))
        if not plan.cues.checked or plan.cues.cues:
            notes.append("note: a GPX carries no turns; the FIT, the TCX and the sheet do")
    elif fmt == "fit":
        from longrun.core.export.fit import fit_course

        body, notes = fit_course(
            plan.route,
            _with_markers(plan, markers),
            etas=plan.etas,
            cues=plan.cues.cues,
            utc_offset_hours=plan.request.utc_offset_hours,
        )
        # A FIT course point has a short name and a type, and nowhere to put a timetable.
        if any(result.departures for result in plan.results):
            notes.append(
                "note: departures are not carried on a FIT course point; "
                "the GPX and the plan sheet have them"
            )
        return _exported(plan, fmt, body, [*notes, *_no_turns(plan)])
    else:
        from longrun.core.export.tcx import tcx_course

        text, notes = tcx_course(
            plan.route,
            _with_markers(plan, markers),
            etas=plan.etas,
            cues=plan.cues.cues,
            utc_offset_hours=plan.request.utc_offset_hours,
        )
        notes = [*notes, *_no_turns(plan)]
    return _exported(plan, fmt, text.encode("utf-8"), notes)


def gpx_waypoints(plan: Plan, *, markers: Interval | None = DEFAULT_INTERVAL) -> list[GpxWaypoint]:
    """The plan's waypoints and distance markers in the shape `gpx_write` takes."""
    return [(w.position, w.label, w.kind, w.detail) for w in _with_markers(plan, markers)]


def _with_markers(plan: Plan, markers: Interval | None) -> list[PlanWaypoint]:
    added = distance_markers(plan.route, plan.etas, markers) if markers else []
    return sorted([*plan.waypoints, *added], key=lambda w: w.cum_dist_m)


def _no_turns(plan: Plan) -> list[str]:
    """A course with no turn alerts says so, with the reason the plan recorded."""
    if plan.cues.checked:
        return []
    return [f"note: this course has no turns: {plan.cues.reason or 'none were recorded'}"]


def _exported(plan: Plan, fmt: ExportFormat, body: bytes, notes: list[str]) -> Exported:
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", plan.route.name or plan.id).strip("-.") or plan.id
    return Exported(
        filename=f"{stem}.{fmt}", media_type=MEDIA_TYPES[fmt], body=body, notes=tuple(notes)
    )


__all__ = [
    "FORMATS",
    "MEDIA_TYPES",
    "ExportFormat",
    "Exported",
    "export_plan",
    "gpx_waypoints",
]
