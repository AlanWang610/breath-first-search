"""Scope 9's explicit warnings: missing sidewalk data, and jurisdictions nobody checked.

`Plan.warnings` was declared in M1, rendered on both sheets and in the UI, and written by
nothing until M34. Both facts were in the plan all along - an untagged way as a `None` in
`surface_profile`, an unread jurisdiction as a line among forty in the coverage manifest -
and neither is one a runner finds by reading either.

The pacing extrapolation warning is the third the scope names; the pacing model writes that
one itself, in `Plan.pacing_caveats`.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta

from longrun.core.models.coverage import CoverageManifest
from longrun.core.models.geometry import Route, Segment
from longrun.core.models.measurement import ScorerResult

#: What each jurisdiction-scoped source would have told the runner, in a reader's words.
_ASKED: dict[str, str] = {
    "closures": "road and path closures",
    "trail_status": "trail conditions",
    "access_hours": "opening hours",
}

#: Jurisdictions named before the rest are counted. The coverage section lists them all.
_NAMED = 4


def explicit_warnings(
    results: Sequence[ScorerResult], segments: Sequence[Segment], coverage: CoverageManifest
) -> list[str]:
    """Everything a runner must be told that no flag can say, because no scorer measured it."""
    return [
        *heat_unread(results, segments),
        *_sidewalks(results, segments),
        *_jurisdictions(coverage),
    ]


def heat_unread(results: Sequence[ScorerResult], segments: Sequence[Segment]) -> list[str]:
    """What to say, first and in capitals, where nobody read the heat of a run.

    A loop in Phoenix in July had 708 hard heat flags, and none when it began a quarter of an
    hour later: its last hour had no forecast, and that took the rest with it (ADR 0090). A
    sheet with no heat flag on it reads as a cool day.
    """
    heat = next((r for r in results if r.name == "heat_stress"), None)
    if heat is None:
        return []
    read = {m.segment_id for m in heat.measurements if m.values.get("wbgt_c") is not None}
    total_m = sum(s.length_m for s in segments)
    unread_m = sum(s.length_m for s in segments if s.id not in read)
    if unread_m <= 0:
        return []
    why = "; ".join(dict.fromkeys(e.reason for e in heat.coverage if not e.checked and e.reason))
    tail = "No heat flag there means unknown, not cool." + (f" Why: {why}." if why else "")
    if read.isdisjoint(s.id for s in segments):
        return [f"HEAT WAS NOT CHECKED: no weather was read for any of this run. {tail}"]
    return [
        f"HEAT WAS NOT CHECKED on {unread_m / 1000:.1f} of {total_m / 1000:.1f} km: no weather "
        f"was read there. {tail}"
    ]


def _sidewalks(results: Sequence[ScorerResult], segments: Sequence[Segment]) -> list[str]:
    surface = next((r for r in results if r.name == "surface_profile"), None)
    if surface is None or not surface.measurements:
        return ["Sidewalks were not checked: no way tags were read for this route."]
    lengths = {s.id: s.length_m for s in segments}
    # `on_shoulder` is `None` only on a road whose tags do not settle it; a separated path is
    # `False` and needs no sidewalk. So this counts roads, not every untagged footway.
    unknown_m = sum(
        lengths.get(m.segment_id, 0.0)
        for m in surface.measurements
        if m.segment_id in lengths
        and m.values.get("on_shoulder") is None
        and m.values.get("sidewalk") is None
    )
    total_m = sum(lengths.values())
    if unknown_m <= 0 or total_m <= 0:
        return []
    return [
        f"Sidewalk data is missing on {unknown_m / 1000:.1f} of {total_m / 1000:.1f} km "
        f"({unknown_m / total_m:.0%}): OpenStreetMap does not say whether those roads have a "
        f"sidewalk. No flag there means unknown, not safe."
    ]


def _jurisdictions(coverage: CoverageManifest) -> list[str]:
    out = []
    for source, asked in _ASKED.items():
        entries = [e for e in coverage.entries if e.source == source]
        answered = {e.jurisdiction for e in entries if e.checked}
        missing = [e for e in entries if not e.checked and e.jurisdiction not in answered]
        if not missing:
            continue
        # The id in brackets is for the coverage section; a warning names the place.
        places = sorted({e.jurisdiction.partition(" (")[0] for e in missing if e.jurisdiction})
        if places:
            named = ", ".join(places[:_NAMED])
            rest = f" and {len(places) - _NAMED} more" if len(places) > _NAMED else ""
            out.append(f"Nobody checked {asked} in {named}{rest}. Coverage says why.")
        elif not answered:
            out.append(f"Nobody checked {asked} anywhere on this route: {missing[0].reason}.")
    return out


def clock_change(route: Route, etas: Sequence[datetime]) -> list[str]:
    """What to know when the clocks change while the run is out.

    Times on a plan are the start plus the time taken, on the clock the run starts by, so the
    sun and the weather are read at the right moment and only the hour printed is out.
    """
    from longrun.core.geo.solar import utc_offset_for

    if len(etas) < 2:
        return []
    # One place, the start: a long line can cross into another zone, and that is not a clock
    # being changed.
    start, finish = route.points[0], etas[-1]
    before, how = utc_offset_for(start.lat, start.lon, etas[0])
    after, _ = utc_offset_for(start.lat, start.lon, finish)
    if after == before:
        # 02:50 on the night the clocks go forward is an hour nobody has, and reads as before
        # the change. An hour on, it is plain which side of it the run is.
        later, _ = utc_offset_for(start.lat, start.lon, finish + timedelta(hours=1))
        after = max(before, later)
    if not how.startswith("zone") or after == before:
        return []
    moved = timedelta(hours=after - before)
    way = "forward" if after > before else "back"
    return [
        f"The clocks go {way} during this run. Times here are by the clock it starts on: it "
        f"finishes at {etas[-1] + moved:%H:%M} by the new one, not {etas[-1]:%H:%M}, and a time "
        f"limit after the change was checked against the old one."
    ]


__all__ = ["clock_change", "explicit_warnings", "heat_unread"]
