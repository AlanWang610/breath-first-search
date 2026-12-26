"""Park alerts and seasonal closures on the ground the route crosses (scope 7.6, 7.10).

Jurisdictions here are **agencies, not boundaries**. §7.6 says so directly - *"Managing
agency resolved from PAD-US -> NPS Alerts API, USFS/BLM alert pages, state park systems"* -
and it is why `padus.units.agency` was loaded in M3, months before anything read it.

**Soft flags only, and the reason is that a park alert is prose.** "Muddy in places",
"bridge out at mile 4", "mountain lion activity" - sorting the disqualifying from the merely
wet is exactly the act scope 3.2 forbids a scorer: attaching a sign to a measurement.
[ADR 0013](../../../../docs/decisions/0013-closures-may-hard-fail.md) settles it, and gives the
escape hatch a structural shape rather than a textual one: an agency adapter that sees a
*structured* closure emits `Feature(kind="closures")` instead, so there is one hard-flag
owner, one check, and no classifier trying to read English.

Weighted at `MAX_WEIGHT` rather than never-weighted, which is the other half of ADR 0013's
split. A closed road is categorical - equally closed at kilometre 2 and kilometre 80. Mud is
a condition you endure, and it compounds with fatigue exactly as `surface_profile` does.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple

from longrun.core.data.jurisdictions import (
    JurisdictionScan,
    jurisdictions_for,
    route_jurisdictions,
    unqualified_reason,
)
from longrun.core.geo.unmoved import Span, joined
from longrun.core.models.coverage import CoverageEntry
from longrun.core.models.measurement import Flag, FlagKind, ScorerResult, SegmentMeasurement, Tier
from longrun.core.pacing.model import eta_at_distance
from longrun.core.scorers._common import (
    ROUTE_SUMMARY_ID,
    RouteFrame,
    route_frame,
    segment_at,
    vertices,
)

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Sequence
    from datetime import datetime

    from longrun.core.models.context import ScorerContext
    from longrun.core.models.features import Feature, FeatureKind
    from longrun.core.models.geometry import Route, Segment

name: FeatureKind = "trail_status"

#: How far off the route an alert still counts. Wider than `closures`' 20 m because a park
#: alert is about an *area* - the agency is telling you about the park, not about a line.
ALERT_REACH_M = 500.0

#: The same for an alert drawn as a line (ADR 0077). A forest or a parks department that
#: draws the closed trail itself has said which ground it means, and a trail 400 m away is
#: another trail. Three times `closures`' buffer, the reach that scorer flags within.
TRAIL_REACH_M = 60.0

#: Base severity before confidence scaling. Deliberately modest: this is information, and
#: the runner decides what it is worth.
ALERT_SEVERITY = 0.4

#: Categories an agency uses for something more than an advisory. Still soft - see the
#: module docstring - but worth more severity than a general notice.
SERIOUS_CATEGORIES = frozenset({"closure", "danger", "hazard", "caution"})
SERIOUS_SEVERITY = 0.6


def severity_for(feature: Feature) -> float:
    """Severity for one alert, scaled by the confidence the adapter reported.

    Confidence is the only channel that bites - `arbitrate` reads no confidence field, so a
    tier-4 extraction and a tier-1 feed would otherwise rank identically.
    """
    base = (
        SERIOUS_SEVERITY
        if (feature.category or "").strip().lower() in SERIOUS_CATEGORIES
        else ALERT_SEVERITY
    )
    return round(base * feature.confidence, 3)


def trail_status(
    route: Route,
    segments: list[Segment],
    ctx: ScorerContext,
    etas: list[datetime] | None = None,
) -> ScorerResult:
    """Park alerts and seasonal closures for the agencies managing this route's ground."""
    from longrun.core.data.features import route_features

    result = ScorerResult(name=name)
    scan = route_jurisdictions(route, ctx)

    # A park agency with no resolvable state is a jurisdiction this plan cannot safely match
    # an adapter to. Reported on every run rather than only when nothing resolved: the route
    # around it is fully covered, which is exactly what would make the gap invisible.
    unqualified = unqualified_reason(scan)
    if unqualified:
        result.coverage.append(
            CoverageEntry(source=name, kind=name, checked=False, reason=unqualified)
        )
    agencies = jurisdictions_for(name, scan)

    if not scan.parks_checked:
        for reason in scan.reasons or ["no parks layer: managing agencies not established"]:
            if "parks" in reason or not scan.reasons:
                result.coverage.append(
                    CoverageEntry(source=name, kind=name, checked=False, reason=reason)
                )
        return _summarise(result, segments, {}, agencies=0)

    if not agencies:
        # A real answer, and a common one: a street route crosses no managed land at all.
        result.coverage.append(
            CoverageEntry(
                source=name,
                kind=name,
                checked=True,
                reason=_no_agency_reason(scan),
            )
        )
        return _summarise(result, segments, {}, agencies=0)

    if ctx.features is None:
        for agency in agencies:
            result.coverage.append(
                CoverageEntry(
                    source=name,
                    kind=name,
                    checked=False,
                    jurisdiction=f"{agency.name} ({agency.id})",
                    parks=agency.parks,
                    beside=agency.beside,
                    reason="no adapter registry configured for this plan",
                )
            )
        return _summarise(result, segments, {}, agencies=len(agencies))

    clock = route_features(name, agencies, route, ctx)
    found = clock.found
    result.coverage += found.coverage(name)

    frame = route_frame(route, ctx)
    counts: dict[str, dict[str, int]] = {}

    for notice in _notices(found.features, frame, scan):
        feature, cum_m, offset_m = notice.feature, notice.cum_m, notice.offset_m
        park_wide = not vertices(feature.geometry)
        segment = segment_at(segments, cum_m)
        segment_id = segment.id if segment is not None else ROUTE_SUMMARY_ID
        # At the alert's own distance; this indexed the per-point ETAs by segment number.
        when = eta_at_distance(route, etas, cum_m) if etas else None
        # `False` only: an alert whose timing cannot be read against the arrival is still
        # an alert about ground the runner is on.
        if when is not None and clock.active_at(feature, when) is False:
            continue
        code = (feature.category or "alert").strip().lower().replace(" ", "_")
        counts.setdefault(segment_id, {})
        counts[segment_id][code] = counts[segment_id].get(code, 0) + 1
        result.flags.append(
            Flag(
                scorer=name,
                segment_id=segment_id,
                kind=FlagKind.SOFT,
                tier=Tier.COMFORT,
                severity=severity_for(feature),
                reason_code="trail_alert",
                detail=(
                    f"{feature.detail or feature.category or 'alert'} "
                    + (
                        f"(park-wide, entered at {cum_m / 1000:.1f} km, tier {feature.tier})"
                        if park_wide
                        else f"({offset_m:.0f} m from the route, tier {feature.tier})"
                    )
                ),
                ground_m=notice.ground,
                sources=notice.sources,
                about=notice.about,
            )
        )

    return _summarise(result, segments, counts, agencies=len(agencies))


class _Notice(NamedTuple):
    """One alert that meets the route: where it does first, and everything it is about."""

    feature: Feature
    cum_m: float
    offset_m: float
    ground: tuple[Span, ...]
    sources: tuple[str, ...]
    about: str


def _notices(
    features: Sequence[Feature], frame: RouteFrame, scan: JurisdictionScan
) -> list[_Notice]:
    """The alerts that meet the route, each once.

    An agency that draws its closed trail often draws it in pieces - Raleigh's Neuse River
    closure is many segments carrying one paragraph (ADR 0077) - and a runner
    crossing three of them has met one notice, not three. Pieces with the same words are
    placed where the route first meets any of them, and are about the ground of them all: an
    edit that leaves the first has not left the others. Only for records that are drawn: two
    park-wide alerts are two alerts even if they read alike.
    """
    out: list[_Notice] = []
    index: dict[tuple[str | None, str], int] = {}
    for feature in features:
        placed = _place(feature, frame, scan)
        if placed is None:
            continue
        ground = _ground(feature, frame, scan, placed[0])
        notice = _Notice(feature, *placed, ground, feature.sources, feature.identity)
        if feature.detail and vertices(feature.geometry):
            # By its words, which every piece has: how many of them are met changes with the line.
            notice = notice._replace(about=f"{feature.category}: {feature.detail}")
            key = (feature.category, feature.detail)
            if key in index:
                had = out[index[key]]
                first = min(had, notice, key=lambda each: each.cum_m)
                out[index[key]] = first._replace(
                    ground=tuple(joined([*had.ground, *notice.ground])),
                    sources=tuple(dict.fromkeys((*had.sources, *notice.sources))),
                )
                continue
            index[key] = len(out)
        out.append(notice)
    return out


def _place(
    feature: Feature, frame: RouteFrame, scan: JurisdictionScan
) -> tuple[float, float] | None:
    """Where an alert meets the route, or `None` if it does not come near it.

    An alert with no geometry is about the whole park, and it is placed where the route
    **enters** that agency's ground (`JurisdictionScan.spans`) - the rule `access_hours`
    has followed since M18. It used to be placed at 0 m, the route's start, wherever the
    park was, and timed against the start's ETA. Every tier-4 reading is such an alert
    (M22.3), so the start would have collected all of them. With no span on record it falls
    back to 0 m, as it always did.
    """
    if not vertices(feature.geometry):
        entries = sorted({start for start, _ in scan.spans.get(feature.jurisdiction or "", ())})
        return (entries[0] if entries else 0.0), 0.0
    cum_m, offset_m = frame.locate_geometry(feature.geometry)
    return (cum_m, offset_m) if offset_m <= _reach(feature) else None


def _reach(feature: Feature) -> float:
    drawn_as_a_trail = str(feature.geometry.get("type") or "").endswith("LineString")
    return TRAIL_REACH_M if drawn_as_a_trail else ALERT_REACH_M


def _ground(
    feature: Feature, frame: RouteFrame, scan: JurisdictionScan, cum_m: float
) -> tuple[Span, ...]:
    """What an alert is about: all of the line beside what it names, or on the agency's ground.
    An agency whose ground is not on record could be under any of it."""
    if vertices(feature.geometry):
        return frame.ground(feature.geometry, _reach(feature), cum_m)
    # One page can speak for two agencies, and is then one record from both readings of it.
    agencies = {feature.jurisdiction or "", *(name.partition(":")[2] for name in feature.sources)}
    runs = [run for agency in agencies for run in scan.spans.get(agency, ())]
    return tuple(joined(runs)) or ((0.0, frame.length_m),)


def _summarise(
    result: ScorerResult,
    segments: list[Segment],
    counts: dict[str, dict[str, int]],
    agencies: int,
) -> ScorerResult:
    total = 0
    for segment in segments:
        found = counts.get(segment.id, {})
        total += sum(found.values())
        result.measurements.append(
            SegmentMeasurement(
                segment_id=segment.id,
                values={"trail_alerts": sum(found.values()), **found},
                confidence=1.0,
            )
        )
    result.measurements.append(
        SegmentMeasurement(
            segment_id=ROUTE_SUMMARY_ID,
            values={
                "trail_alerts": total,
                "agencies_crossed": agencies,
                # Only entries naming an agency count as one answering. The "no managing
                # agency on this route" entry is `checked=True` - the parks layer *was* read -
                # but counting it here produced "1 answered of 0 crossed", which is nonsense a
                # reader would have to decode.
                "agencies_answered": sum(
                    1 for c in result.coverage if c.checked and c.jurisdiction
                ),
            },
            confidence=1.0,
        )
    )
    return result


def _no_agency_reason(scan: JurisdictionScan) -> str:
    """Why no agency was asked, distinguishing two different facts.

    A route over no managed land at all is an all-clear. A route over parks whose manager
    this data cannot name is not - it is a gap, and scope 12's "unknown, not absent" applies
    to the owner of a park exactly as it does to a missing OSM tag.
    """
    if scan.unattributed_parks:
        return (
            f"{scan.unattributed_parks} park polygon(s) on this route name no managing "
            f"agency, so there was nobody to ask"
        )
    return "no managed land on this route"


score = trail_status

__all__ = [
    "ALERT_REACH_M",
    "ALERT_SEVERITY",
    "SERIOUS_CATEGORIES",
    "TRAIL_REACH_M",
    "name",
    "score",
    "severity_for",
    "trail_status",
]
