"""`longrun export` — a stored plan into a shareable format (scope 9, 10.1).

Scope §10.1 names `longrun export plan.json --fit`. The formats and what goes in each are
`core/export/formats.py`'s, which the MCP `export` tool and the API call too.

It reads a **stored plan** rather than rescoring. That is what makes it useful — the DEM,
the fixtures and the forecast cassette a plan was scored against may all be gone, and
`plan.json` still has to render — and it is the same property `refresh_plan` and
`route_diff` will need. It is also a real test of whether the plan model is complete: if a
sheet cannot be drawn from the file alone, something the sheet needs was never stored.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

import typer

from longrun.cli.repair import can_write
from longrun.core.export.course import DEVICE_COURSE_POINT_MAX, ExportError
from longrun.core.export.formats import ExportFormat, export_parts, export_plan, part_path
from longrun.core.export.markers import DEFAULT_INTERVAL, Interval, parse_interval
from longrun.core.models.plan import Plan
from longrun.core.plan.unverified import sentences, unverified_in


def export(
    plan_path: Path = typer.Argument(..., help="A plan.json written by `longrun repair`."),
    out: Path | None = typer.Option(None, "--out", help="File to write; stdout if omitted."),
    html: bool = typer.Option(False, "--html", help="Self-contained HTML sheet."),
    markdown: bool = typer.Option(False, "--md", help="Markdown sheet."),
    gpx: bool = typer.Option(False, "--gpx", help="GPX 1.1 track with waypoints."),
    fit: bool = typer.Option(False, "--fit", help="Garmin FIT course file."),
    tcx: bool = typer.Option(False, "--tcx", help="TCX course file."),
    markers: str = typer.Option(
        "5km",
        "--markers",
        help="Distance markers in a GPX, FIT or TCX: 5km, 1mi, ... or none.",
    ),
    parts: str = typer.Option(
        "1",
        "--parts",
        help="Split a FIT or TCX into this many courses, or `auto`: the fewest that keep every "
        "turn, marker, danger and place with water, and a bailout every 3 km.",
    ),
    course_points: int = typer.Option(
        DEVICE_COURSE_POINT_MAX,
        "--course-points",
        min=1,
        help="Course points your watch shows. Most show 200, some older ones 50.",
    ),
) -> None:
    """Render a stored plan as a plan sheet, or write it as a course."""
    chosen = [
        flag
        for flag, on in (
            ("--html", html),
            ("--md", markdown),
            ("--gpx", gpx),
            ("--fit", fit),
            ("--tcx", tcx),
        )
        if on
    ]
    if len(chosen) > 1:
        typer.echo(f"error: choose one of {', '.join(chosen)}", err=True)
        raise typer.Exit(code=2)

    can_write(out)
    try:
        interval = parse_interval(markers)
    except ValueError as exc:
        typer.echo(f"error: --markers {exc}", err=True)
        raise typer.Exit(code=2) from exc

    try:
        plan = Plan.model_validate_json(plan_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        typer.echo(f"error: could not read {plan_path}: {exc}", err=True)
        raise typer.Exit(code=2) from exc

    course: ExportFormat | None = "gpx" if gpx else "fit" if fit else "tcx" if tcx else None
    if course:
        _write_course(plan, out, course, interval, parts, course_points)
        return

    # Markdown is the default because it is the format the golden tests read and the one that
    # survives being pasted into a message.
    text = export_plan(plan, "html" if html else "md").body.decode("utf-8")
    if out is None:
        typer.echo(text)
        return
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    typer.echo(f"wrote {out} ({len(text.encode('utf-8')) / 1024:.0f} kB)")


def _write_course(
    plan: Plan,
    out: Path | None,
    fmt: ExportFormat,
    markers: Interval | None = DEFAULT_INTERVAL,
    parts: str = "1",
    course_points: int = DEVICE_COURSE_POINT_MAX,
) -> None:
    """Write a course file. Notes go to stderr, so the text formats stay pipeable.

    `--out` is required for all three. FIT is binary and cannot use the stdout path at all;
    GPX and TCX could, but a course is a file you load onto a watch rather than something
    you read in a terminal, and one rule is easier to remember than two.
    """
    if out is None:
        typer.echo("error: a course needs --out; it is a file, not terminal output", err=True)
        raise typer.Exit(code=2)
    if parts != "auto" and not parts.isdecimal():
        typer.echo(f"error: --parts takes a number or `auto`, not {parts!r}", err=True)
        raise typer.Exit(code=2)
    try:
        if parts == "1":
            written = [export_plan(plan, fmt, markers=markers, course_points=course_points)]
        else:
            wanted: int | Literal["auto"] = "auto" if parts == "auto" else int(parts)
            written = export_parts(plan, fmt, wanted, markers=markers, course_points=course_points)
    except ExportError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=2) from exc

    out.parent.mkdir(parents=True, exist_ok=True)
    what = "waypoint(s)" if fmt == "gpx" else "course point(s)"
    for number, each in enumerate(written, start=1):
        target = part_path(out, number, len(written))
        target.write_bytes(each.body)
        for note in each.notes:
            typer.echo(note, err=True)
        typer.echo(f"wrote {target} ({len(each.body) / 1024:.0f} kB, {each.points} {what})")


def summary(
    plan_path: Path = typer.Argument(..., help="A plan.json written by `longrun repair`."),
) -> None:
    """One line per scorer: what it measured, what it flagged, and how sure it is.

    The quickest way to see whether a run did what it should have, without reading a sheet.
    """
    plan = Plan.model_validate_json(plan_path.read_text(encoding="utf-8"))
    unchecked = {e.source for e in plan.coverage.unchecked()}

    for result in sorted(plan.results, key=lambda r: r.name):
        hard = sum(1 for f in result.flags if f.kind.name == "HARD")
        confidences = [m.confidence for m in result.measurements]
        mean = sum(confidences) / len(confidences) if confidences else 0.0
        state = "unavailable" if result.name in unchecked and not result.measurements else "ran"
        typer.echo(
            f"{result.name:<20} {state:<12} {len(result.measurements):>3} measurement(s)  "
            f"{len(result.flags):>2} flag(s) ({hard} hard)  confidence {mean:.2f}"
        )
    for doubt in sentences(unverified_in(plan)):
        typer.echo(f"\n{doubt}")
    if plan.verify:
        typer.echo(f"\nverification: {plan.verify.summary()}")
    typer.echo(json.dumps({"unchecked_sources": sorted(unchecked)}))


def register(app: typer.Typer) -> None:
    app.command("export")(export)
    app.command("summary")(summary)
