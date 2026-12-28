"""Which city a name means, when the same name is in several (ADR 0123).

`stop:Harvard` is a station in Boston and part of the name of a street corner in San Francisco.
The regions were looked through in the order of their names and the first with any match won, so
the corner did, whatever the rest of the request said.

A run is drawn on one region's graph, so the question is asked once for the whole request and not
name by name, and no answer depends on the order the points were given in:

1. The region that holds the most of the request: its coordinates first, then its stops, then its
   places. A stop that a region's feeds do not have is not there. A place the geocoder did not
   list there may be, since it lists five for the whole world, so that counts for least.
2. Of those, the one where the most names are whole names and not a part of one.
3. Of those, the one whose match comes first: the most stops of that name, or the place the
   geocoder puts first. Then the first by name. This settles it and proves nothing, so the
   plan says which was taken and where the others are.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from longrun.core.plan.warnings import SEVERAL_SAID

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.geometry import LatLon

#: How well a name fits what was asked for: all of it, the start of it, or some part.
WHOLE, START, PART = 0, 1, 2


def fit(wanted: str, full: str) -> int | None:
    """How well `full` fits, or `None` where it does not. A word is matched from where it begins:
    "SFO" is no part of "Salesforce"."""
    want, have = " ".join(wanted.lower().split()), " ".join(full.lower().split())
    if not want or want not in have:
        return None
    if have == want:
        return WHOLE
    if have.startswith(want):
        return START
    return PART if re.search(rf"(?<!\w){re.escape(want)}", have) else None


@dataclass(frozen=True)
class Match:
    """The best thing of a name in one region."""

    label: str
    point: LatLon
    fit: int
    #: Where it comes among the regions' own, when they fit equally well: the lowest is first.
    order: int = 0


@dataclass(frozen=True)
class Named:
    """One name somebody asked for, and what it could be in each region that has it."""

    name: str
    by_region: Mapping[str, Match]


@dataclass(frozen=True)
class Choice:
    """The region the names are taken from, and the others that would have done as well."""

    region: str | None = None
    rivals: list[str] = field(default_factory=list)

    def doubt(self, named: Named, taken: Match | None) -> str | None:
        """What the plan says of a name that is as good in another region, or `None`. `taken` is
        the very thing the run uses, which need not be the region's own best: a stop is the
        nearest of its name to the other points."""
        others = [r for r in self.rivals if r in named.by_region]
        if taken is None or not others:
            return None

        def said(region: str, match: Match) -> str:
            return f"{match.label} in {region} ({match.point.lat:.5f},{match.point.lon:.5f})"

        there = "; ".join(said(region, named.by_region[region]) for region in others)
        return (
            f"{named.name!r}{SEVERAL_SAID}. "
            f"This run is at {said(self.region or '', taken)}. There is also "
            f"{there}. To run there, give its lat,lon"
        )


def choose(
    fixed: Sequence[Collection[str]], stops: Sequence[Named], places: Sequence[Named]
) -> Choice:
    """The region to take every name from. `fixed` is the regions each known point is in."""
    names = [*stops, *places]

    def held(region: str, regions: Sequence[Collection[str]]) -> int:
        return -sum(region in each for each in regions)

    def before(each: Named, region: str) -> int:
        """How many regions have it as well and come first."""
        mine = each.by_region[region]
        return sum(m.fit == mine.fit and m.order < mine.order for m in each.by_region.values())

    def deserves(region: str) -> tuple[int, ...]:
        fits = [each.by_region[region].fit for each in names if region in each.by_region]
        return (
            held(region, fixed),
            held(region, [each.by_region for each in stops]),
            held(region, [each.by_region for each in places]),
            sum(each != WHOLE for each in fits),
            sum(fits),
        )

    def settled(region: str) -> tuple[int, str]:
        return sum(before(each, region) for each in names if region in each.by_region), region

    regions = {r for each in fixed for r in each} | {r for each in names for r in each.by_region}
    if not regions:
        return Choice()
    best = min(deserves(region) for region in regions)
    first, *rivals = sorted((r for r in regions if deserves(r) == best), key=settled)
    return Choice(first, rivals)


__all__ = ["PART", "START", "WHOLE", "Choice", "Match", "Named", "choose", "fit"]
