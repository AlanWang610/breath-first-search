"""What a runner is told of one closure: on which road, how far off, and from when to when.

"Closed, Bridge Construction (0 m from the route, tier 1)" was all a sheet had of works in Kansas.
The dates are in the record, and where a feed names no road one is under the record's own geometry,
so both are said here, of every feed (ADR 0119).
"""

from __future__ import annotations

import re
from datetime import datetime, time, timedelta
from typing import TYPE_CHECKING, Any

from longrun.core.data.file_store import LayerNotFound
from longrun.core.data.street_names import bare, kindless, spelled
from longrun.core.geo.segments import corridor
from longrun.core.geo.solar import utc_offset_for

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.context import ScorerContext
    from longrun.core.models.features import Feature
    from longrun.core.models.geometry import Route
    from longrun.core.scorers._common import RouteFrame

#: A named way this near a closure is the one it is on: two carriageways and a feed's rounding.
_ON_THE_WAY_M = 25.0

#: A window shorter than this is told by the hour.
_BY_THE_HOUR = timedelta(hours=48)

#: Records from here down are prose somebody read, with its dates in the words.
_PROSE_TIER = 4

#: A day as Arizona's feed writes it: `9/28/2026 12:00 AM to 5/10/2027 12:00 PM`.
_DAY = re.compile(r"\b\d{1,2}/\d{1,2}/\d{4}\b")


class Teller:
    """Says closures along one route. Its named ways are read when the first closure asks."""

    def __init__(self, route: Route, frame: RouteFrame, ctx: ScorerContext) -> None:
        self._route, self._frame, self._ctx = route, frame, ctx
        self._named: tuple[Any, list[str]] | None = None
        #: By the record itself, which is kept with it.
        self._told: dict[int, tuple[Feature, str]] = {}

    def _ways(self) -> tuple[Any, list[str]]:
        if self._named is None:
            try:
                ways = self._ctx.layers.ways_in_corridor(corridor(self._route))
            except (LayerNotFound, FileNotFoundError):
                ways = None
            if ways is None or len(ways) == 0 or "name" not in ways.columns:
                self._named = ([], [])
            else:
                ways = ways[[isinstance(n, str) and bool(n.strip()) for n in ways["name"]]]
                self._named = (
                    self._frame.local(ways.geometry.values) if len(ways) else [],
                    [str(name) for name in ways["name"]],
                )
        return self._named

    def _road(self, feature: Feature) -> str | None:
        """The street a closure is on by the map, or `None` where its own words name one."""
        import shapely

        from longrun.core.geo.around import around

        lines, names = self._ways()
        if not names:
            return None
        try:
            works = self._frame.local(shapely.geometry.shape(feature.geometry))
        except (AttributeError, KeyError, TypeError, ValueError, shapely.errors.ShapelyError):
            return None
        near = [i for i, far in enumerate(shapely.distance(lines, works)) if far <= _ON_THE_WAY_M]
        told = f" {spelled(feature.detail or '')} "
        if any(_named_in(told, names[i]) for i in near):
            return None
        # Along the works and not only met by them: a cross-street touches them as well.
        beside = around(works, _ON_THE_WAY_M)
        along: dict[str, float] = {}
        for i in near:
            along[names[i]] = along.get(names[i], 0.0) + lines[i].intersection(beside).length
        return max(sorted(along), key=lambda name: along[name], default=None)

    def said(self, feature: Feature) -> str:
        """What is closed, on which road, and when."""
        if id(feature) not in self._told:
            self._told[id(feature)] = (feature, self._say(feature))
        return self._told[id(feature)][1]

    def _say(self, feature: Feature) -> str:
        parts = [(feature.detail or feature.category or "closure").strip().rstrip(".")]
        if feature.name and not _named_in(f" {spelled(parts[0])} ", feature.name):
            parts.append(f"on {feature.name}")
        elif not feature.name and (road := self._road(feature)):
            parts.append(f"on {road} by the map")
        if (when := self.dates(feature)) and not self._dated(parts[0], feature):
            parts.append(when)
        return ", ".join(parts)

    def _dated(self, told: str, feature: Feature) -> bool:
        """Whether a feed's own words end with the days it is shut from and to, as Arizona's do."""
        if feature.start is None or feature.end is None:
            return False
        days = {self._local(feature.start), self._local(feature.end)}
        return {f"{day.month}/{day.day}/{day.year}" for day in days} <= set(_DAY.findall(told))

    def whole_day(self, feature: Feature) -> Feature:
        """A record as it was meant: one from a midnight to the same midnight is for that day.

        Phoenix's feeds write a closure of one day so. Read as it stands it is over as it begins,
        and a run on the very day was told nothing.
        """
        if feature.start is None or feature.start != feature.end:
            return feature
        if self._local(feature.start).time() != time():
            return feature
        return feature.model_copy(update={"end": feature.start + timedelta(days=1)})

    def dates(self, feature: Feature) -> str:
        """From when to when, on the clock of the place."""
        if feature.start is None and feature.end is None:
            return "" if feature.tier >= _PROSE_TIER else "with no dates given"
        start = self._local(feature.start) if feature.start else None
        end = self._local(feature.end) if feature.end else None
        if start is not None and start.time() == time() and end == start + timedelta(days=1):
            return f"on {start:%Y-%m-%d}"
        if start is not None and end is not None and end - start < _BY_THE_HOUR:
            return f"{start:%Y-%m-%d %H:%M} to {end:%Y-%m-%d %H:%M}"
        if end is None:
            return f"from {start:%Y-%m-%d} with no end given"
        # Closed "until 1 June 00:00" is open on the first.
        last = (end - timedelta(minutes=1)).date()
        return f"until {last}" if start is None else f"{start:%Y-%m-%d} to {last}"

    def hours(self, feature: Feature) -> tuple[datetime | None, datetime | None] | None:
        """From when to when it is shut, on the clock of the place, for a flag to hold."""
        if feature.start is None and feature.end is None:
            return None
        return (
            self._local(feature.start) if feature.start else None,
            self._local(feature.end) if feature.end else None,
        )

    def _local(self, utc: datetime) -> datetime:
        """An instant on the clock of the place, in the season it falls in: works that began on
        1 July did not begin on 30 June for being read in December."""
        first = self._route.points[0]
        hours, _ = utc_offset_for(first.lat, first.lon, utc, self._ctx.utc_offset_hours)
        return utc + timedelta(hours=hours)


def _named_in(told: str, name: str) -> bool:
    whole = spelled(name)
    forms = {whole, bare(whole), kindless(bare(whole))}
    return any(f" {form} " in told for form in forms if form)


__all__ = ["Teller"]
