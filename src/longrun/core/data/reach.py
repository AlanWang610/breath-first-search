"""Which days a weather service can speak for, so that no plan pays to be refused (ADR 0114).

A forecast ends about two weeks out, and a run is often planned further ahead than that. A
service then answers every site with the same refusal. A refusal is not cached and was charged
like any answer, so a loop dated in March spent 156 of its 200 calls on being told so, and had
none left for the turns.

Two things stop it. A day the service is known not to reach is not asked for. And a refusal is
remembered for the rest of the plan, with the range the service gives in it when it gives one.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import date, timedelta
from typing import TYPE_CHECKING

from longrun.core.data.outage import OutOfReach, ask

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.context import ScorerContext


@dataclass(frozen=True)
class Reach:
    """A service, and how many days either side of today it holds."""

    url: str
    name: str
    ahead_days: int
    #: `None` where it goes back further than anybody plans.
    back_days: int | None
    #: Whether the day is in the question. NWS is asked about a place, and a refusal is of that.
    by_day: bool = True

    def without(self, ctx: ScorerContext, day: date) -> OutOfReach | None:
        """Why this day is not to be asked for, or `None` when it may be."""
        gone = OutOfReach(f"{self.name} no longer has {day:%Y-%m-%d}")
        if (held := ctx.budget.days_held.get(self.url)) is not None:
            if day > held[1]:
                return self._later(day, f"it ends {held[1]:%Y-%m-%d}")
            return gone if day < held[0] else None
        if (refused := ctx.budget.days_refused.get((self.url, day))) is not None:
            return OutOfReach(refused)
        if ctx.made_on is None:
            return None
        # A day over at each end: the services count in UTC, and `made_on` is this machine's day.
        ahead = (day - ctx.made_on).days
        if ahead > self.ahead_days + 1:
            return self._later(day, f"it goes {self.ahead_days} days ahead")
        if self.back_days is not None and -ahead > self.back_days + 1:
            return gone
        return None

    def _later(self, day: date, ends: str) -> OutOfReach:
        if not self.ahead_days:
            return OutOfReach(f"{self.name} holds only days that are over", later=True)
        said = f"{self.name} does not reach {day:%Y-%m-%d} yet ({ends})"
        if self is FORECAST:
            said += f", so refresh this plan on or after {day - timedelta(days=15):%Y-%m-%d}"
        return OutOfReach(said, later=True)


#: How far each goes, by its documentation and by what it answered on 2026-12-25: the forecast
#: from 93 days back to 15 ahead, the archive to today, the air model to 6 ahead. NWS publishes
#: seven days and part of an eighth.
NWS = Reach("https://api.weather.gov", "the National Weather Service", 7, 0, by_day=False)
FORECAST = Reach("https://api.open-meteo.com/v1/forecast", "Open-Meteo", 15, 93)
ARCHIVE = Reach("https://archive-api.open-meteo.com/v1/archive", "Open-Meteo's archive", 0, None)
AIR = Reach(
    "https://air-quality-api.open-meteo.com/v1/air-quality", "Open-Meteo's air model", 6, None
)

#: What Open-Meteo says of a day it does not have. The days it does are in it.
_RANGE = re.compile(r"allowed range from (\d{4}-\d\d-\d\d) to (\d{4}-\d\d-\d\d)")


def ask_for_day[T](
    ctx: ScorerContext, reach: Reach, day: date, call: Callable[[], T], *, patience: int = 1
) -> T:
    """`outage.ask`, for a question about a day. `OutOfReach` where the service has none of it,
    and without a call when that is known already."""
    if (known := reach.without(ctx, day)) is not None:
        raise known
    try:
        return ask(ctx, reach.url, call, patience=patience)
    except Exception as exc:
        response = getattr(exc, "response", None)
        if not reach.by_day or getattr(response, "status_code", None) != 400:
            raise
        said = ""
        with suppress(Exception):
            said = str(response.json()["reason"])  # type: ignore[union-attr]
        if found := _RANGE.search(said):
            first, last = (date.fromisoformat(each) for each in found.groups())
            ctx.budget.days_held[reach.url] = (first, last)
        else:
            why = f"{reach.name} refused {day:%Y-%m-%d} (HTTP 400)"
            ctx.budget.days_refused[reach.url, day] = why
        if (refusal := reach.without(ctx, day)) is None:  # refused for something else
            raise
        raise refusal from exc


__all__ = ["AIR", "ARCHIVE", "FORECAST", "NWS", "Reach", "ask_for_day"]
