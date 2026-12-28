"""Following one line along another, in order and in the direction it runs.

"Where on that line is this point" has no answer from the point alone: an out-and-back passes
every place twice, a loop crosses itself, and the nearest point is as likely to be on the way
home as on the way out. What tells the passes apart is what came before - so a stretch is
followed point by point, each looked for at the distance the last one puts it at.

Two callers. A lock is moved onto a redrawn line (`core.plan.edits`), and way ids are laid
from a matched line back onto the one that was matched (`core.plan.ways`).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from longrun.core.models.geometry import Route, RoutePoint

#: What a metre along the line costs against a metre away from it, when choosing between two
#: places a point could be. Small enough that a line a few percent longer than the one being
#: followed is still tracked by where it is; large enough that the other pass of the same
#: street, equally near and a kilometre along, never wins.
_ALONG_COST = 0.1

#: How far back a point may land without being called out of order: a corner cut by a metre.
_BACKSTEP_M = 1.0


@dataclass(frozen=True)
class Mark:
    """Where one point falls: metres along the line, or `None` when it is not on it."""

    at_m: float | None
    #: Metres from the point to where it was put, or to the line at all when it was not.
    gap_m: float


class Track:
    """A line that other points are looked for along."""

    def __init__(self, line: Route) -> None:
        import numpy as np
        from pyproj import CRS

        from longrun.core.geo.projections import transformer_to, utm_epsg

        origin = line.points[0]
        self._project = transformer_to(CRS.from_epsg(utm_epsg(origin.lat, origin.lon)))
        xy = self._local(line.points)
        cum = np.array([p.cum_dist_m for p in line.points])
        self._from, self._step = xy[:-1], np.diff(xy, axis=0)
        self._squared = np.maximum((self._step**2).sum(axis=1), 1e-9)
        self._cum, self._run = cum[:-1], np.diff(cum)

    def _local(self, points: Sequence[RoutePoint]) -> Any:
        import numpy as np

        xs, ys = self._project.transform([p.lon for p in points], [p.lat for p in points])
        return np.column_stack([xs, ys])

    def _feet(self, xy: Any, some: slice = slice(None)) -> tuple[Any, Any]:
        """The nearest place on every edge, or on `some`: metres away, and metres along the line."""
        import numpy as np

        first, step = self._from[some], self._step[some]
        part = np.clip(((xy - first) * step).sum(axis=1) / self._squared[some], 0.0, 1.0)
        away = np.linalg.norm(first + step * part[:, None] - xy, axis=1)
        return away, self._cum[some] + self._run[some] * part

    def _between(self, low_m: float, high_m: float) -> slice:
        """The edges with any of that stretch of the line on them."""
        import numpy as np

        first = int(np.searchsorted(self._cum, low_m, side="left")) - 1
        return slice(max(0, first), int(np.searchsorted(self._cum, high_m, side="right")))

    def passes(self, point: RoutePoint, tolerance_m: float) -> list[float]:
        """Every place the line comes by `point`, in order, as metres along it."""
        import numpy as np

        away, at = self._feet(self._local([point])[0])
        padded = np.concatenate([[np.inf], away, [np.inf]])
        near = (away <= tolerance_m) & (away <= padded[:-2]) & (away <= padded[2:])
        out: list[float] = []
        for each in at[near]:
            # Two edges that share a corner both put it there.
            if not out or each - out[-1] > _BACKSTEP_M:
                out.append(float(each))
        return out

    def follow(
        self, points: Sequence[RoutePoint], begin_m: float, tolerance_m: float, reach_m: float
    ) -> list[Mark]:
        """`points`, in order, along the line from `begin_m` on.

        `reach_m` is how far from its expected place a point may be found. It grows by the
        distance followed since the last point that was found, so a line that leaves this one
        for a kilometre is picked up again where it comes back.
        """
        import numpy as np

        out: list[Mark] = []
        last, since = begin_m, points[0].cum_dist_m
        for point, xy in zip(points, self._local(points), strict=True):
            gone = point.cum_dist_m - since
            # Only what `fits` could be true of: a long line has thousands of edges besides.
            near = self._between(last - _BACKSTEP_M, last + 2 * gone + reach_m)
            away, at = self._feet(xy, near)
            off = np.abs(at - (last + gone))
            fits = (away <= tolerance_m) & (at >= last - _BACKSTEP_M) & (off <= reach_m + gone)
            if not fits.any():
                out.append(Mark(None, float(self._feet(xy)[0].min())))
                continue
            best = int(np.argmin(np.where(fits, away + _ALONG_COST * off, np.inf)))
            last, since = max(last, float(at[best])), point.cum_dist_m
            out.append(Mark(last, float(away[best])))
        return out


__all__ = ["Mark", "Track"]
