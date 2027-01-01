"""Where the phone stops working (scope 7.7).

The measurement is simple - which stretches of the route fall outside every carrier's mapped
coverage, and how long the worst one is - and its value is in the *reporting*, because the
data behind it is both patchy and optimistic.

**Coverage is carrier self-report.** A provider files the area it believes it serves; nobody
drives it. So a route inside a coverage polygon has not been shown to have signal, and every
measurement here carries a self-report confidence. A *gap* is the finding worth trusting: a
carrier has no incentive to under-report.

**Two sources, both the FCC's** (ADR 0076):

* A Broadband Data Collection file, where a region build loaded one. It is current, and it is
  a browser download: `broadbandmap.fcc.gov` answers 403 to everything else.
* Otherwise the FCC's own LTE map of 15 May 2021 (`core.data.fcc_lte`), which it serves to
  anyone. Older, so less confident and dated on every plan - and an answer, where this used to
  report that nobody had run the errand.

Where neither answers, the scorer is `unavailable`. A stretch some carrier's map could not be
read for is unknown rather than dark (scope 12).

Soft flags in COMFORT (ADR 0011). A dead zone is a logistics fact, and one hill without
signal must not outrank the heat findings for the whole route.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from longrun.core.data.fcc_lte import VINTAGE, route_lte
from longrun.core.data.file_store import LayerNotFound
from longrun.core.geo.segments import corridor
from longrun.core.models.coverage import CoverageEntry
from longrun.core.models.geometry import Route, Segment
from longrun.core.models.measurement import (
    Flag,
    FlagKind,
    ScorerResult,
    SegmentMeasurement,
    Tier,
)
from longrun.core.scorers._common import ROUTE_SUMMARY_ID
from longrun.core.scorers.base import record_coverage, unavailable

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.context import ScorerContext

name = "cell_coverage"

COVERAGE_LAYER = "cell_coverage"

#: How long a stretch with no mapped signal has to be before it is worth a flag.
#:
#: Three kilometres is roughly twenty minutes at a long-run pace — long enough that a
#: runner who falls at the start of it is out of contact for a meaningful time, short
#: enough not to fire on every railway cutting.
GAP_FLAG_M = 3000.0

#: Coverage is carrier self-report, not measurement. A route inside a filed polygon has
#: not been shown to have signal.
SELF_REPORT_CONFIDENCE = 0.6
#: The same, from a map of 2021.
OLD_MAP_CONFIDENCE = 0.5

#: The three carriers that sell a phone everywhere. UScellular has no network in most cities, so the
#: worst of all four is the whole of nearly every route.
NATIONAL_CARRIERS = ("at&t", "t-mobile", "verizon")

SEVERITY_BY_CODE: dict[str, float] = {"no_signal_gap": 0.5}


def _from_layer(route: Route, ctx: ScorerContext) -> dict[str, list[bool | None]] | None:
    """Carrier -> covered at each point, from a loaded BDC file. None when none was loaded."""
    try:
        frame = ctx.layers.polygons_intersecting(corridor(route), COVERAGE_LAYER)
    except (LayerNotFound, FileNotFoundError):
        return None
    if frame.empty and not ctx.layers.is_loaded(COVERAGE_LAYER):
        # The table is another region's. Nothing was ever loaded here to be dark in.
        return None

    from shapely.geometry import Point

    points = [Point(p.lon, p.lat) for p in route.points]
    by_carrier: dict[str, list[Any]] = {}
    for _, row in frame.iterrows():
        if row.geometry is not None:
            carrier = str(row.get("provider") or "unnamed carrier")
            by_carrier.setdefault(carrier, []).append(row.geometry)
    return {
        carrier: [any(shape.covers(point) for shape in shapes) for point in points]
        for carrier, shapes in sorted(by_carrier.items())
    }


def _dark(marks: list[bool | None]) -> bool | None:
    """Dark only when every carrier was read and none covers the point."""
    if any(marks):
        return False
    return None if None in marks else True


def cell_coverage(
    route: Route,
    segments: list[Segment],
    ctx: ScorerContext,
    etas: list[datetime] | None = None,
) -> ScorerResult:
    """Stretches of the route outside every carrier's filed coverage (scope 7.7)."""
    covered = _from_layer(route, ctx)
    source, vintage, confidence = "fcc_bdc", None, SELF_REPORT_CONFIDENCE
    unread: list[str] = []
    if covered is None:
        lte = route_lte(route, ctx)
        if not lte.answered:
            return unavailable(
                name,
                "no FCC coverage file is loaded for this region (a browser download), and the "
                f"FCC's LTE map did not answer: {'; '.join(lte.reasons)}",
            )
        covered, unread = lte.covered, lte.reasons
        source, vintage, confidence = "fcc_lte", VINTAGE, OLD_MAP_CONFIDENCE
    else:
        vintage = ctx.layers.vintage(COVERAGE_LAYER)

    result = ScorerResult(name=name)
    state = [
        _dark([marks[index] for marks in covered.values()]) for index in range(len(route.points))
    ]
    dark = [value is True for value in state]

    worst_gap = 0.0
    for segment in segments:
        span = dark[segment.start_idx : segment.end_idx + 1]
        # A segment counts as dark when *every* sampled point in it is: a segment with one
        # covered point still has somewhere to stand and make the call.
        all_dark = bool(span) and all(span)
        unknown = None in state[segment.start_idx : segment.end_idx + 1]
        result.measurements.append(
            SegmentMeasurement(
                segment_id=segment.id,
                values={
                    "no_signal": None if unknown and not any(span) else all_dark,
                    "dark_points": sum(1 for value in span if value),
                    "points": len(span),
                },
                confidence=0.0 if unknown else confidence,
            )
        )

    for start_m, end_m, first_segment in _runs(route, segments, dark):
        length = end_m - start_m
        # Every gap is measured. Only a long one is worth a flag.
        worst_gap = max(worst_gap, length)
        if length < GAP_FLAG_M:
            continue
        result.flags.append(
            Flag(
                scorer=name,
                segment_id=first_segment,
                kind=FlagKind.SOFT,
                tier=Tier.COMFORT,
                severity=SEVERITY_BY_CODE["no_signal_gap"],
                reason_code="no_signal_gap",
                detail=(
                    f"{length / 1000:.1f} km with no mapped signal from {start_m / 1000:.1f} km"
                ),
                ground_m=((start_m, end_m),),
            )
        )

    # A runner carries one phone. Whether *somebody* has signal is the gap above; whether
    # their own carrier does is this.
    longest = {
        carrier: max(
            (
                end_m - start_m
                for start_m, end_m, _ in _runs(route, segments, [m is False for m in marks])
            ),
            default=0.0,
        )
        for carrier, marks in covered.items()
        if None not in marks
    }
    lost = [carrier for carrier, marks in covered.items() if None in marks]
    result.measurements.append(
        SegmentMeasurement(
            segment_id=ROUTE_SUMMARY_ID,
            values={
                "dark_fraction": round(sum(dark) / len(dark), 3) if dark else None,
                # Where a carrier was not read a gap may go on, so how long it is is not known.
                "longest_gap_m": None if None in state else round(worst_gap, 1),
                "gap_threshold_m": GAP_FLAG_M,
                "carriers": ", ".join(c for c, marks in covered.items() if any(marks)) or None,
                "longest_gap_by_carrier": "; ".join(
                    f"{carrier} {gap / 1000:.1f} km" for carrier, gap in longest.items()
                )
                or None,
                "one_carrier_gap_m": _worst_national(longest),
                **({"carriers_not_read": ", ".join(lost)} if lost else {}),
            },
            confidence=confidence,
        )
    )

    record_coverage(
        result, source=source, kind="cell_coverage", vintage=vintage, confidence=confidence
    )
    claim = "coverage is filed by carriers, not measured; a gap is evidence and coverage is a claim"
    if source == "fcc_lte":
        claim += (
            ". This is the FCC's LTE voice map of 15 May 2021, so a gap may have closed since, and "
            "it stops at the shore, so a long bridge reads as one; the current data is a browser "
            "download (deploy/README.md)"
        )
    result.coverage.append(
        CoverageEntry(
            source=source, kind="self_report", checked=True, reason=claim, confidence=confidence
        )
    )
    if unread:
        result.coverage.append(
            CoverageEntry(
                source=source,
                kind="cell_coverage",
                checked=False,
                reason=f"part of the map could not be read: {'; '.join(unread)}",
            )
        )
    return result


def _worst_national(longest: dict[str, float]) -> float | None:
    """The longest gap a phone on one of the three national carriers has, whichever is worst.

    None unless all three were read: the one that was not may be the one with the gap.
    """
    gaps = []
    for carrier in NATIONAL_CARRIERS:
        its = [gap for filed, gap in longest.items() if carrier in filed.lower()]
        if not its:
            return None
        gaps.append(min(its))  # filed under more than one name, it is one network
    return round(max(gaps), 1)


def _runs(
    route: Route, segments: list[Segment], dark: list[bool]
) -> list[tuple[float, float, str]]:
    """Contiguous dark stretches as (start_m, end_m, id of the segment they begin in).

    Measured over route *points* rather than segments, because a gap does not respect
    segment boundaries: two adjacent 250 m segments each half-dark are one 250 m gap, and
    counting them separately would report two shorter ones and flag neither.
    """
    out: list[tuple[float, float, str]] = []
    start: int | None = None
    for index, value in enumerate(dark):
        if value and start is None:
            start = index
        elif not value and start is not None:
            out.append(_span(route, segments, start, index - 1))
            start = None
    if start is not None:
        out.append(_span(route, segments, start, len(dark) - 1))
    return out


def _span(route: Route, segments: list[Segment], first: int, last: int) -> tuple[float, float, str]:
    from longrun.core.scorers._common import segment_at

    start_m = route.points[first].cum_dist_m
    end_m = route.points[min(last, len(route.points) - 1)].cum_dist_m
    segment = segment_at(segments, start_m)
    return start_m, end_m, segment.id if segment else ROUTE_SUMMARY_ID


score = cell_coverage

__all__ = [
    "COVERAGE_LAYER",
    "GAP_FLAG_M",
    "OLD_MAP_CONFIDENCE",
    "SELF_REPORT_CONFIDENCE",
    "SEVERITY_BY_CODE",
    "cell_coverage",
    "name",
    "score",
]
