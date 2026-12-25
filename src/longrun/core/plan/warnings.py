"""Scope 9's explicit warnings: missing sidewalk data, and jurisdictions nobody checked.

`Plan.warnings` was declared in M1, rendered on both sheets and in the UI, and written by
nothing until M34. Both facts were in the plan all along - an untagged way as a `None` in
`surface_profile`, an unread jurisdiction as a line among forty in the coverage manifest -
and neither is one a runner finds by reading either.

The pacing extrapolation warning is the third the scope names; the pacing model writes that
one itself, in `Plan.pacing_caveats`.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence

from longrun.core.models.coverage import CoverageManifest
from longrun.core.models.geometry import Segment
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
    return [*_old(results), *_sidewalks(results, segments), *_jurisdictions(coverage, results)]


def kept_line(result: ScorerResult) -> str | None:
    """What of a result is an earlier pass's, from when, and why it was not measured again."""
    if result.not_renewed is None:
        return None
    if result.kept:
        flags = f" with {len(result.flags)} flag(s)" if result.flags else ""
        return (
            f"measured for {result.carried_from:%Y-%m-%d %H:%M}{flags}, {_NOT} {result.not_renewed}"
        )
    codes = Counter(
        f"{f.reason_code} from {f.measured_for:%Y-%m-%d %H:%M}" for f in result.old_flags
    )
    kept = ", ".join(f"{count} {code}" for code, count in codes.items())
    return f"{result.not_renewed}" + (f"; still flagged, {_NOT} {kept}" if kept else "")


_NOT = "not checked again:"


def _old(results: Sequence[ScorerResult]) -> list[str]:
    """Said first: everything else on the sheet reads as if it were about today."""
    old = [r for r in results if r.kept or r.old_flags]
    if not old:
        return []
    names = ", ".join(r.name.replace("_", " ") for r in old)
    flags = sum(len(r.old_flags) for r in old)
    return [
        f"Not everything here was checked for this start. From an earlier one: {names}"
        + (f", with {flags} flag(s) that may or may not still hold" if flags else "")
        + "."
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


def _jurisdictions(coverage: CoverageManifest, results: Sequence[ScorerResult]) -> list[str]:
    out = []
    # "Nobody checked" is about this pass; what an earlier one found is still on the sheet.
    kept = {r.name for r in results if r.kept}
    for source, asked in _ASKED.items():
        entries = [e for e in coverage.entries if e.source == source]
        answered = {e.jurisdiction for e in entries if e.checked}
        missing = [e for e in entries if not e.checked and e.jurisdiction not in answered]
        if not missing:
            continue
        again = " for this start" if source in kept else ""
        # The id in brackets is for the coverage section; a warning names the place.
        places = sorted({e.jurisdiction.partition(" (")[0] for e in missing if e.jurisdiction})
        if places:
            named = ", ".join(places[:_NAMED])
            rest = f" and {len(places) - _NAMED} more" if len(places) > _NAMED else ""
            out.append(f"Nobody checked {asked} in {named}{rest}{again}. Coverage says why.")
        elif not answered:
            out.append(
                f"Nobody checked {asked} anywhere on this route{again}: {missing[0].reason}."
            )
    return out


__all__ = ["explicit_warnings"]
