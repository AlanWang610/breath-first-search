"""Hourly weather along a route (scope 7.4, 4.4).

Scope §7.4 is explicit that a single station is not enough — a 50 km route crosses
microclimates, and the marine layer that makes the first 10 km cool is not what the runner
meets at kilometre 40. So this samples several points and keeps them separate.

**This is the first module in the project that touches an external API**, and it sets the
pattern the M4 adapters will copy. Three rules it exists to demonstrate:

*Everything goes through the cache.* `core.data.cache.fetch` is the only door, keyed
`(tool, args_hash, day)`. With `LONGRUN_OFFLINE=1` a miss raises instead of fetching, which
is what makes a golden route hermetic and doubles as the cassette mechanism — there is no
second recording system.

*Cache keys are provider-scoped.* `nws.gridpoints` and `open_meteo.forecast` are separate
keys, never one `microclimate` key. Keying on the tool would bake whichever provider
happened to answer first into a key that claims to be provider-neutral, and a cassette
could then never gain the other one without invalidating what it already had.

*Coordinates are rounded before they reach the key.* An unrounded float makes the args hash
depend on the last bit of a haversine sum, so a cassette recorded on one machine misses on
another. Four decimal places is about 11 m — far finer than a 2.5 km NWS grid cell.

What is cached is the **normalized** series, with the provider recorded as a field. An NWS
cassette and an Open-Meteo cassette are then interchangeable downstream, and a plan does
not re-score differently because a fallback fired — while `RouteForecast.providers` still
records which answered, so a cassette that quietly lost its NWS recording shows up as a
reviewable diff rather than a silent change of source.

## The one time convention (ADR 0045)

Two clocks meet in this module and until ADR 0045 they met without being converted:

* **An hour in the series is a naive UTC instant.** `HourlyPoint.time` is always naive and
  always UTC — for both providers, enforced at parse time, never a local wall clock and
  never tz-aware.
* **An ETA is a naive *local* wall clock.** ADR 0008 opens with it: a plan carries a naive
  local start time, `FrozenClock` takes one, `request.yaml` pins one, and the pacing model
  propagates it down the line.

Those two are not comparable, and every reader here was comparing them. `open_meteo_args`
asks for `timezone=UTC`, so a 17:30 local ETA in San Francisco was matched against the
17:30 **UTC** row — 10:30 local, seven hours of the wrong weather, on every plan this
project has ever produced. NWS made the same mistake differently: its `validTime` is an ISO
interval carrying an offset, so its stamps parsed tz-*aware* and comparing one against a
naive ETA raised `TypeError`, which `run_scorers` caught and reported as `scorer failed`.
Scope §7.4 makes NWS the primary provider, so the primary path had never once run end to
end — no cassette records it, and nothing fed NWS-parsed points into `at()`.

**The conversion happens here, once, and not in the scorers.** `RouteForecast` carries the
resolved offset and `at_distance`/`for_segments` do the subtraction, exactly as
`core.geo.solar._index` does it for pvlib — the caller passes local times and an offset and
the module converts. Five scorers read this data (`microclimate`, `heat_stress`,
`sun_exposure`, `start_time_optimizer`, and `air_quality` through `core.data.air`); asking
each of them to remember is how three of the five came to read the wrong hour while
`sun_exposure` and `start_time_optimizer` were resolving an offset correctly for the solar
half of the very same function.

## The hours a plan needs (ADR 0045, ADR 0075)

`open_meteo_args` asks for one calendar day of **UTC** hours, so west of Greenwich the day a
plan is dated runs out in its own afternoon: at UTC-7, local 17:00. `utc_days` names every UTC
day the plan's hours touch and each is fetched under its own key, which leaves every key an
older cassette holds as it was. A provider answers for a plan only if its hours reach from the
first arrival to the last (`SiteForecast.covers`); NWS stops seven days out, and a plan for the
weekend after next goes to Open-Meteo rather than reading as no weather at all.
"""

from __future__ import annotations

import os
import re
from bisect import bisect_right
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal
from weakref import WeakKeyDictionary

import numpy as np
from pydantic import BaseModel, Field, PrivateAttr

from longrun.core.data.cache import (
    COORD_PRECISION,
    STATIC_DAY,
    Ahead,
    CacheMiss,
    answer,
    args_hash,
    fetch_ahead,
)
from longrun.core.data.patience import allowed
from longrun.core.models.context import BudgetExceeded
from longrun.core.models.coverage import CoverageEntry

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Callable, Sequence

    from longrun.core.models.context import ScorerContext
    from longrun.core.models.geometry import Route, Segment

#: NWS forecast grid cells are ~2.5 km. Sampling finer than two of them spends two HTTP
#: calls to ask the same cell the same question; 5 km guarantees a genuinely different
#: answer rather than an aliasing artifact.
DEFAULT_SPACING_M = 5000.0

#: Worst case 48 NWS calls (a `/points` and a gridpoint read each) against a 200-call
#: budget, leaving room for everything else a plan does.
MAX_SAMPLE_POINTS = 24


NWS_ROOT = "https://api.weather.gov"
OPEN_METEO_ROOT = "https://api.open-meteo.com/v1/forecast"

#: The same fields, for a day the forecast endpoint no longer covers.
#:
#: The forecast API reaches about a fortnight either side of today; a golden route pins an
#: **absolute** date forever (scope 11), so the day a golden was recorded on slides out of
#: that window and its cassette becomes unrecordable. `freeze-cassette`'s docstring said as
#: much - "a forecast for a past date can never be re-fetched" - and that is a property of
#: the endpoint, not of the weather. The archive holds the reanalysis for the same hours.
OPEN_METEO_ARCHIVE_ROOT = "https://archive-api.open-meteo.com/v1/archive"

#: How far back before the archive is used instead. The archive lags real time by a few
#: days, and inside that window the forecast endpoint is the one with data.
ARCHIVE_AFTER_DAYS = 10

#: Open-Meteo hourly fields, in the order they go into the cache key. Kept as a tuple
#: so the key cannot change because a set iterated differently.
OPEN_METEO_FIELDS = (
    "temperature_2m",
    "relative_humidity_2m",
    "dew_point_2m",
    "wind_speed_10m",
    "cloud_cover",
    "precipitation_probability",
)

#: NWS asks every client to identify its application and suggests a website or an email to
#: reach it by. Unset, this project's own address is that contact, so NWS is the primary
#: source scope 7.4 names on an install nobody configured; until ADR 0075 it was asked only
#: where someone had set the variable. Set to blank, NWS is not asked.
USER_AGENT_ENV_VAR = "LONGRUN_NWS_USER_AGENT"
DEFAULT_USER_AGENT = "breath-first-search/0.1 (+https://github.com/AlanWang610/breath-first-search)"

HTTP_TIMEOUT_S = 10.0

#: Two hours further apart than this have hours missing between them, and nothing is read there.
#: A day that did not come is a day nobody forecast, not the straight line across it.
MAX_HOUR_STEP = timedelta(hours=3)

Provider = Literal["nws", "open-meteo", "none"]

#: NWS reports each field with a `uom`; everything here is converted to SI on the way in.
_UOM_SCALE: dict[str, float] = {
    "wmoUnit:degC": 1.0,
    "wmoUnit:percent": 1.0,
    "wmoUnit:m_s-1": 1.0,
    "wmoUnit:km_h-1": 1.0 / 3.6,
}

#: Open-Meteo states its units per response, and unasked its wind is in km/h. Read rather than
#: asked for, because a unit in the request would change every recorded key.
_OPEN_METEO_WIND_SCALE: dict[str, float] = {"km/h": 1.0 / 3.6, "m/s": 1.0}

_DURATION = re.compile(r"^P(?:(?P<days>\d+)D)?(?:T(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?)?$")


def as_naive_utc(when: datetime) -> datetime:
    """Any instant to the one stamp shape this module stores: naive UTC.

    A tz-aware stamp is converted and stripped; a naive one is already UTC by this
    module's convention and is returned unchanged. Applied at every parse so the two
    providers cannot disagree about what kind of datetime they produce — which is the
    asymmetry ADR 0045 exists to remove, and which showed up as a `TypeError` from `at()`
    rather than as a wrong number, so nobody saw it for thirteen milestones.
    """
    return when.astimezone(UTC).replace(tzinfo=None) if when.tzinfo is not None else when


def to_utc(local_when: datetime, utc_offset_hours: float) -> datetime:
    """A naive **local** wall clock to the naive UTC instant it names.

    `utc_offset_hours` is hours *from* UTC in `datetime.utcoffset`'s sense — −7 for Pacific
    Daylight Time — so it is subtracted, not added. The same arithmetic and the same sign
    as `core.geo.solar._index`, and deliberately spelled the same way so the two cannot
    drift apart.
    """
    return local_when - timedelta(hours=utc_offset_hours)


class HourlyPoint(BaseModel):
    """One hour of forecast at one place. Every field optional: a provider may not say."""

    model_config = {"frozen": True}

    #: **Naive UTC, always** — never a local wall clock and never tz-aware, whichever
    #: provider answered. An ETA is naive *local*, so the two are not comparable without
    #: the conversion `RouteForecast` makes; see the module docstring and ADR 0045.
    time: datetime
    temp_c: float | None = None
    dewpoint_c: float | None = None
    relative_humidity_pct: float | None = None
    wind_speed_ms: float | None = None
    cloud_cover_pct: float | None = None
    precip_probability_pct: float | None = None


class ForecastSite(BaseModel):
    """A place on the route where the forecast was asked for."""

    model_config = {"frozen": True}

    index: int
    route_index: int
    lat: float
    lon: float
    cum_dist_m: float


class SiteForecast(BaseModel):
    """One site's normalized series, and which provider produced it."""

    site: ForecastSite
    provider: Provider = "none"
    provider_detail: str | None = None
    hours: list[HourlyPoint] = Field(default_factory=list)
    reason: str | None = None
    #: `hours` in order and their stamps, kept because a sweep asks thousands of times.
    _ordered: list[HourlyPoint] | None = PrivateAttr(default=None)
    _stamps: list[datetime] = PrivateAttr(default_factory=list)

    def at(self, when: datetime) -> HourlyPoint | None:
        """The forecast at a **UTC instant**, interpolated between bracketing hours.

        `when` is naive UTC, the same convention `HourlyPoint.time` stores. It is *not* a
        plan ETA: those are naive local, and converting them is `RouteForecast`'s job, not
        this one's. A tz-aware `when` is normalized rather than refused — comparing one
        against a naive hour used to raise `TypeError`, which `run_scorers` swallowed into
        `scorer failed` three layers away (ADR 0045).

        Returns None outside the horizon rather than clamping to the last hour. A run
        planned three weeks out is beyond any hourly forecast, and saying so is the
        difference between a measurement and a guess (scope 3.6).
        """
        when = as_naive_utc(when)
        found = self._either_side(when)
        if found is None:
            return None
        earlier, later = found
        if later is earlier:
            return earlier
        span = (later.time - earlier.time).total_seconds()
        return _blend(earlier, later, (when - earlier.time).total_seconds() / span, when)

    def _either_side(self, when: datetime) -> tuple[HourlyPoint, HourlyPoint] | None:
        """The hours a moment is between: one of them twice where it is that one, or `None`."""
        if not self.hours:
            return None
        if self._ordered is None:
            self._ordered = sorted(self.hours, key=lambda h: h.time)
            self._stamps = [h.time for h in self._ordered]
        if when < self._stamps[0] or when > self._stamps[-1]:
            return None
        after = bisect_right(self._stamps, when)
        earlier = self._ordered[after - 1]
        if after == len(self._ordered):
            return earlier, earlier
        later = self._ordered[after]
        if later.time - earlier.time > MAX_HOUR_STEP:
            return (earlier, earlier) if when == earlier.time else None
        return earlier, later

    def reach(self, window: tuple[datetime, datetime] | None) -> float:
        """How much of a UTC window there is a temperature for, looked at every hour of it."""
        if window is None:
            return 1.0 if self.hours else 0.0
        first, last = window
        whole = int((last - first) / timedelta(hours=1))
        asked = [*(first + timedelta(hours=n) for n in range(whole + 1)), last]
        sides = [self._either_side(when) for when in asked]
        read = [side is not None and any(h.temp_c is not None for h in side) for side in sides]
        return sum(read) / len(read)

    def covers(self, window: tuple[datetime, datetime] | None) -> bool:
        """Whether there is a temperature all through a UTC window."""
        return self.reach(window) == 1.0


class RouteForecast(BaseModel):
    """Every site along one route, for one day — and the offset its ETAs are read with.

    **This is the seam where local becomes UTC** (ADR 0045). `at_distance` and
    `for_segments` take a naive *local* ETA, because that is what a plan carries and what
    every scorer is handed; `SiteForecast.at` below takes a naive UTC instant, because
    that is what the series stores. One conversion, in one place, on the way between them.
    """

    sites: list[SiteForecast] = Field(default_factory=list)
    spacing_m: float = DEFAULT_SPACING_M
    #: Hours from UTC for this route's ETAs, in `datetime.utcoffset`'s sense: −7 for
    #: Pacific Daylight Time. Required and not defaulted, so a forecast cannot be built
    #: without someone deciding how to read its clock.
    #:
    #: `None` is a real answer and means the offset could not be resolved. Every reader
    #: then reports **absence** — no reading, confidence 0 — rather than defaulting to
    #: zero, which would silently reinstate exactly the bug this field exists to fix: an
    #: assumed UTC ETA read against UTC hours looks entirely well-formed and is seven
    #: hours wrong. Absence is not zero (scope §12).
    #:
    #: In practice `route_forecast` always fills it, because `solar.utc_offset_for` always
    #: answers — stated, looked up, or derived from longitude — and says which (ADR 0008).
    utc_offset_hours: float | None
    #: How that offset was arrived at, in `utc_offset_for`'s words. Reported rather than
    #: hidden, for the reason ADR 0008 gives: a guessed offset is an hour of error, and an
    #: hour of error here is a different hour's weather.
    utc_offset_source: str | None = None

    @property
    def providers(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for site in self.sites:
            counts[site.provider] = counts.get(site.provider, 0) + 1
        return counts

    @property
    def answered(self) -> bool:
        return any(site.hours for site in self.sites)

    def nearest(self, cum_dist_m: float) -> SiteForecast | None:
        """The site nearest **along the route**, not as the crow flies.

        On an out-and-back, a site 300 m away across the turnaround is 8 km away along the
        line, and the weather question is about where the runner will be — not about what
        is geometrically close.
        """
        with_hours = [s for s in self.sites if s.hours]
        if not with_hours:
            return None
        return min(with_hours, key=lambda s: abs(s.site.cum_dist_m - cum_dist_m))

    def at_distance(self, cum_dist_m: float, when: datetime) -> HourlyPoint | None:
        """The forecast at a place, at a **naive local** ETA (ADR 0045).

        The local-to-UTC step is here rather than in the five scorers that ask, so a sixth
        cannot forget it. With no resolved offset there is no instant to look up, and this
        says so by returning nothing.
        """
        site = self.nearest(cum_dist_m)
        if site is None or self.utc_offset_hours is None:
            return None
        return site.at(to_utc(when, self.utc_offset_hours))

    def along(
        self, field: str, cum_dist_m: Sequence[float], etas: Sequence[datetime]
    ) -> np.ndarray:
        """`at_distance(...).field` at every place and its ETA at once, NaN where it is None.

        The start-time sweep asks this of every route point at every candidate hour, and one
        reading at a time that was a sixth of what scoring a detour costs (ADR 0090). The
        arithmetic is `_blend`'s, for a field that is mixed and not taken from the nearer
        hour.
        """
        out = np.full(len(cum_dist_m), np.nan)
        sites = [s for s in self.sites if s.hours]
        if not sites or self.utc_offset_hours is None or not len(cum_dist_m):
            return out
        when = np.array(
            [to_utc(eta, self.utc_offset_hours) for eta in etas], dtype="datetime64[us]"
        )
        away = np.abs(
            np.asarray(cum_dist_m, dtype=float)[:, None] - [s.site.cum_dist_m for s in sites]
        )
        nearest = np.argmin(away, axis=1)
        for index in np.unique(nearest):
            hours = sorted(sites[index].hours, key=lambda h: h.time)
            stamps = np.array([h.time for h in hours], dtype="datetime64[us]")
            values = np.array(
                [np.nan if (v := getattr(h, field)) is None else v for h in hours], dtype=float
            )
            mine = nearest == index
            asked = when[mine]
            after = np.searchsorted(stamps, asked, side="right")
            inside = (after > 0) & (asked <= stamps[-1])
            inside &= (
                (after == len(hours))
                | (stamps[np.minimum(after, len(hours) - 1)] - stamps[after - 1] <= MAX_HOUR_STEP)
                | (asked == stamps[after - 1])
            )
            later = np.minimum(after, len(hours) - 1)
            earlier = np.maximum(after - 1, 0)
            a, b = values[earlier], values[later]
            span = (stamps[later] - stamps[earlier]).astype(float) / 1e6
            weight = np.divide(
                (asked - stamps[earlier]).astype(float) / 1e6,
                span,
                out=np.zeros(len(asked)),
                where=span > 0,
            )
            mixed = np.where(np.isnan(a), b, np.where(np.isnan(b), a, a + (b - a) * weight))
            out[mine] = np.where(inside, mixed, np.nan)
        return out

    def gap_to_nearest_m(self, cum_dist_m: float) -> float | None:
        site = self.nearest(cum_dist_m)
        return None if site is None else abs(site.site.cum_dist_m - cum_dist_m)

    def for_segments(
        self, segments: Sequence[Segment], etas: Sequence[datetime]
    ) -> list[HourlyPoint | None]:
        """One forecast per segment, at that segment's own arrival time.

        `etas` are naive local, as every ETA vector in this project is; `at_distance`
        converts. A segment whose ETA falls outside the fetched hours gets `None`.
        """
        out: list[HourlyPoint | None] = []
        for segment in segments:
            when = etas[segment.start_idx] if segment.start_idx < len(etas) else None
            centre = segment.cum_start_m + segment.length_m / 2.0
            out.append(None if when is None else self.at_distance(centre, when))
        return out

    def coverage(self) -> list[CoverageEntry]:
        """One entry per provider that answered, plus one for the sites that did not."""
        entries: list[CoverageEntry] = []
        for provider, sources in (("nws", "nws"), ("open-meteo", "open_meteo")):
            count = self.providers.get(provider, 0)
            if count:
                entries.append(
                    CoverageEntry(
                        source=sources,
                        kind="forecast",
                        checked=True,
                        reason=f"{count} of {len(self.sites)} sites along the route",
                    )
                )
        unanswered = [s for s in self.sites if not s.hours]
        if unanswered:
            entries.append(
                CoverageEntry(
                    source="forecast",
                    kind="forecast",
                    checked=False,
                    reason=(
                        f"{len(unanswered)} of {len(self.sites)} sites had no forecast: "
                        + "; ".join(sorted({s.reason or "unknown" for s in unanswered}))
                    ),
                )
            )
        return entries


def _blend(a: HourlyPoint, b: HourlyPoint, weight: float, when: datetime) -> HourlyPoint:
    """Linear between two hours for continuous fields, nearest for a probability.

    A precipitation probability *for* the 14:00 hour is a statement about that hour, not a
    value at an instant, so interpolating it would invent a number nobody published.
    """

    def mix(x: float | None, y: float | None) -> float | None:
        if x is None:
            return y
        if y is None:
            return x
        return x + (y - x) * weight

    nearer = a if weight < 0.5 else b
    return HourlyPoint(
        time=when,
        temp_c=mix(a.temp_c, b.temp_c),
        dewpoint_c=mix(a.dewpoint_c, b.dewpoint_c),
        relative_humidity_pct=mix(a.relative_humidity_pct, b.relative_humidity_pct),
        wind_speed_ms=mix(a.wind_speed_ms, b.wind_speed_ms),
        cloud_cover_pct=mix(a.cloud_cover_pct, b.cloud_cover_pct),
        precip_probability_pct=nearer.precip_probability_pct,
    )


def sample_points(
    route: Route,
    spacing_m: float = DEFAULT_SPACING_M,
    max_points: int = MAX_SAMPLE_POINTS,
) -> list[ForecastSite]:
    """Where along the route to ask.

    The first and last points are always included whatever the spacing: a start and a
    finish are where a runner decides whether to go at all.
    """
    if not route.points:
        return []

    wanted: list[int] = [0]
    last_at = route.points[0].cum_dist_m
    for index, point in enumerate(route.points):
        if point.cum_dist_m - last_at >= spacing_m:
            wanted.append(index)
            last_at = point.cum_dist_m
    final = len(route.points) - 1
    if final not in wanted:
        wanted.append(final)

    if len(wanted) > max_points:
        step = len(wanted) / max_points
        thinned = sorted({wanted[min(int(i * step), len(wanted) - 1)] for i in range(max_points)})
        if final not in thinned:
            thinned.append(final)
        wanted = thinned

    return [
        ForecastSite(
            index=i,
            route_index=index,
            lat=round(route.points[index].lat, COORD_PRECISION),
            lon=round(route.points[index].lon, COORD_PRECISION),
            cum_dist_m=route.points[index].cum_dist_m,
        )
        for i, index in enumerate(wanted)
    ]


#: A place this near one already asked about is asked about there. NWS cells are 2.5 km and
#: the models behind Open-Meteo coarser, so it is the same answer, and a detour that moves
#: every later site by a street cost two calls a site to be told so (ADR 0090).
SAME_PLACE_M = 1000.0

#: Failures to answer at all, in one plan, after which a provider is not asked again. Five
#: scorers ask for the forecast in every pass, and each would wait out the same timeout.
MAX_SILENCES = 2


def sites_for(
    route: Route, ctx: ScorerContext, provider: str, *, spacing_m: float, max_points: int
) -> list[ForecastSite]:
    """`sample_points`, each moved to a place this plan has asked `provider` about if one is
    within `SAME_PLACE_M`. A site keeps its own distance along the line."""
    from longrun.core.geo.gpx import haversine_m

    asked = ctx.budget.asked_at.setdefault(provider, [])
    # What earlier lines asked, so a line's own sites are where `sample_points` put them.
    known = list(asked)
    out: list[ForecastSite] = []
    for site in sample_points(route, spacing_m=spacing_m, max_points=max_points):
        away = [(haversine_m(site.lat, site.lon, *place), place) for place in known]
        near = min(away, default=None)
        if near is not None and near[0] <= SAME_PLACE_M:
            lat, lon = near[1]
            out.append(site.model_copy(update={"lat": lat, "lon": lon}))
        else:
            asked.append((site.lat, site.lon))
            out.append(site)
    return out


def silent(ctx: ScorerContext, provider: str) -> bool:
    """Whether this plan has stopped asking a provider."""
    return ctx.budget.silences.get(provider, (0, ""))[0] >= min(MAX_SILENCES, allowed(ctx.budget))


def went_silent(exc: Exception) -> bool:
    """Whether a provider failed to answer, as opposed to answering that it has nothing."""
    import httpx

    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code == 429 or exc.response.status_code >= 500
    return isinstance(exc, httpx.TransportError)


def _hung(exc: Exception) -> bool:
    import httpx

    return isinstance(exc, httpx.TimeoutException)


def ask[T](ctx: ScorerContext, provider: str, call: Callable[[], T]) -> T:
    """`call()`, unless `provider` has already gone silent `MAX_SILENCES` times this plan.

    For what `fetch` is about to ask and never around it. Around it, a provider that failed two
    new places took back what it had said of all the others, and the next line scored had no
    weather at all (ADR 0090).
    """
    failures, why = ctx.budget.silences.get(provider, (0, ""))
    if silent(ctx, provider):
        raise ProviderSilent(f"{provider} stopped answering during this plan ({why})")
    try:
        return call()
    except Exception as exc:
        if went_silent(exc):
            # A batch asked together hangs together, so each provider's wait is counted once.
            if failures == 0 and _hung(exc):
                ctx.budget.hung_s += HTTP_TIMEOUT_S
            ctx.budget.silences[provider] = (failures + 1, describe_failure(exc))
        raise


class ProviderSilent(RuntimeError):
    """A provider not asked, because it had stopped answering. Its message is the reason."""


# --- parsing ----------------------------------------------------------------


def _duration_hours(text: str) -> int:
    match = _DURATION.match(text)
    if not match:
        return 1
    days = int(match.group("days") or 0)
    hours = int(match.group("hours") or 0)
    minutes = int(match.group("minutes") or 0)
    return max(1, days * 24 + hours + (1 if minutes else 0))


def expand_intervals(field: dict[str, Any] | None) -> dict[datetime, float]:
    """One NWS gridpoint field into `{hour: value}`.

    NWS publishes values over ISO-8601 *intervals* (`2026-09-12T14:00:00+00:00/PT3H`), not
    at instants, so a three-hour block has to become three hours. The `uom` is honoured
    here rather than assumed: wind arrives in km/h from some offices and m/s from others.

    **The stamp is normalized to naive UTC before it is keyed** (ADR 0045). A `validTime`
    carries its own offset — a Pacific office writes `2026-09-26T07:00:00-07:00` — so
    `fromisoformat` returns a tz-*aware* datetime, while Open-Meteo's `2026-09-26T14:00`
    returns a naive one. Two providers producing two kinds of datetime is the whole
    asymmetry: an aware hour compared against a naive ETA raises `TypeError`, and
    `run_scorers` turns that into `scorer failed` three layers away from the cause. The
    offset is honoured here rather than discarded, so 07:00−07:00 and 14:00Z agree.
    """
    if not field or not isinstance(field.get("values"), list):
        return {}
    scale = _UOM_SCALE.get(str(field.get("uom", "")), 1.0)
    out: dict[datetime, float] = {}
    for entry in field["values"]:
        raw = entry.get("value")
        if raw is None:
            continue
        stamp, _, duration = str(entry.get("validTime", "")).partition("/")
        try:
            start = as_naive_utc(datetime.fromisoformat(stamp))
        except ValueError:
            continue
        for hour in range(_duration_hours(duration)):
            out[start + timedelta(hours=hour)] = float(raw) * scale
    return out


def parse_nws_gridpoint(payload: dict[str, Any]) -> list[HourlyPoint]:
    """An NWS raw gridpoint payload into normalized hours.

    The *raw* endpoint, not `/forecast/hourly`, because only the raw one carries
    `skyCover` — and cloud cover is what `sun_exposure` needs to scale clear-sky
    irradiance. Same call count, more fields, at the cost of expanding intervals.
    """
    properties = payload.get("properties", {})
    fields = {
        "temp_c": expand_intervals(properties.get("temperature")),
        "dewpoint_c": expand_intervals(properties.get("dewpoint")),
        "relative_humidity_pct": expand_intervals(properties.get("relativeHumidity")),
        "wind_speed_ms": expand_intervals(properties.get("windSpeed")),
        "cloud_cover_pct": expand_intervals(properties.get("skyCover")),
        "precip_probability_pct": expand_intervals(properties.get("probabilityOfPrecipitation")),
    }
    hours = sorted({stamp for series in fields.values() for stamp in series})
    return [
        HourlyPoint(time=stamp, **{name: series.get(stamp) for name, series in fields.items()})
        for stamp in hours
    ]


def parse_open_meteo(payload: dict[str, Any]) -> list[HourlyPoint]:
    """An Open-Meteo hourly payload into the same normalized hours.

    Naive already, and naive *UTC* rather than naive local only because `open_meteo_args`
    asks for `timezone=UTC` — the response echoes `timezone: GMT, utc_offset_seconds: 0`.
    Normalized anyway, so this reads as the deliberate convention it is rather than as a
    coincidence of one request parameter.
    """
    hourly = payload.get("hourly") or {}
    stamps = hourly.get("time") or []
    columns = {
        "temp_c": hourly.get("temperature_2m") or [],
        "dewpoint_c": hourly.get("dew_point_2m") or [],
        "relative_humidity_pct": hourly.get("relative_humidity_2m") or [],
        "wind_speed_ms": hourly.get("wind_speed_10m") or [],
        "cloud_cover_pct": hourly.get("cloud_cover") or [],
        "precip_probability_pct": hourly.get("precipitation_probability") or [],
    }
    unit = (payload.get("hourly_units") or {}).get("wind_speed_10m", "km/h")
    # A unit nobody here can read is no wind rather than a wrong one.
    scale = _OPEN_METEO_WIND_SCALE.get(unit)
    columns["wind_speed_ms"] = [
        None if value is None or scale is None else float(value) * scale
        for value in columns["wind_speed_ms"]
    ]
    out: list[HourlyPoint] = []
    for i, stamp in enumerate(stamps):
        try:
            when = datetime.fromisoformat(str(stamp))
        except ValueError:
            continue
        values = {
            name: (float(col[i]) if i < len(col) and col[i] is not None else None)
            for name, col in columns.items()
        }
        out.append(HourlyPoint(time=as_naive_utc(when), **values))
    return out


# --- fetching ---------------------------------------------------------------


def user_agent(env: dict[str, str] | None = None) -> str | None:
    """The NWS contact string: the caller's, else the project's, or None if set to blank."""
    source = os.environ if env is None else env
    return source.get(USER_AGENT_ENV_VAR, DEFAULT_USER_AGENT).strip() or None


def nws_points_args(lat: float, lon: float) -> dict[str, float]:
    """Cache-key inputs for `/points`. Named so a stability test can pin the hash."""
    return {"lat": round(lat, COORD_PRECISION), "lon": round(lon, COORD_PRECISION)}


def nws_grid_args(office: str, grid_x: int, grid_y: int) -> dict[str, Any]:
    return {"office": office, "x": int(grid_x), "y": int(grid_y)}


def open_meteo_args(lat: float, lon: float, day: date) -> dict[str, Any]:
    """Cache-key inputs for one site's hours on one **UTC** calendar day.

    One day per key, however long the plan: a run into the evening asks again for the next
    UTC day (`utc_days`) rather than for a wider range, so a cassette recorded for one day
    still answers for it (ADR 0045, ADR 0075).
    """
    return {
        "latitude": round(lat, COORD_PRECISION),
        "longitude": round(lon, COORD_PRECISION),
        "hourly": OPEN_METEO_FIELDS,
        "start_date": day.isoformat(),
        "end_date": day.isoformat(),
        "timezone": "UTC",
    }


def _get_json(url: str, params: dict[str, Any] | None, headers: dict[str, str]) -> Any:
    import httpx

    response = httpx.get(
        url, params=params, headers=headers, timeout=HTTP_TIMEOUT_S, follow_redirects=True
    )
    response.raise_for_status()
    return response.json()


def _producer(ctx: ScorerContext, call: Callable[[], Any]) -> Callable[[], Any]:
    """Wrap a real HTTP call so the budget is spent on it — and only on it.

    Spent inside the producer rather than around `fetch`, so a cache hit costs nothing.
    Scope 6.4 caps external calls per plan, and a cassette replay is not an external call.
    """

    def run() -> Any:
        ctx.budget.spend_api_call()
        return call()

    return run


#: Gridpoints already parsed, per cache - so per plan.
_PARSED: WeakKeyDictionary[Any, dict[tuple[Any, ...], list[HourlyPoint]]] = WeakKeyDictionary()


#: What `fetch_ahead` could not get, by cache key.
Failed = dict[tuple[str, str, str], Exception]


def _nws_ahead(sites: Sequence[ForecastSite], ctx: ScorerContext, day: date, agent: str) -> Failed:
    """Every site's grid cell, then every cell's hours, several requests at a time."""
    headers = {"User-Agent": agent, "Accept": "application/geo+json"}

    def points(site: ForecastSite) -> Ahead:
        url = f"{NWS_ROOT}/points/{site.lat},{site.lon}"
        args = nws_points_args(site.lat, site.lon)
        return Ahead("nws.points", args, STATIC_DAY, lambda: _get_json(url, None, headers))

    asked = [points(site) for site in sites]
    failed = fetch_ahead(ctx.cache, asked, ctx.budget.spend_api_call)
    cells: list[Ahead] = []
    for each in asked:
        grid = None
        if not ctx.cache.offline:
            grid = ctx.cache.get(each.tool, args_hash(each.args), STATIC_DAY)
        properties = (grid or {}).get("properties") or {}
        office, x, y = (properties.get(name) for name in ("gridId", "gridX", "gridY"))
        if office is None or x is None or y is None:
            continue
        url = f"{NWS_ROOT}/gridpoints/{office}/{x},{y}"

        def hours(url: str = url) -> Any:
            return _get_json(url, None, headers)

        cells.append(Ahead("nws.gridpoints", nws_grid_args(office, x, y), day, hours))
    return failed | fetch_ahead(ctx.cache, cells, ctx.budget.spend_api_call)


def _nws_site(
    site: ForecastSite, ctx: ScorerContext, day: date, failed: Failed | None = None
) -> SiteForecast:
    """Ask NWS for one site: `/points` for the grid cell, then the raw gridpoint."""
    agent = user_agent()
    if agent is None:
        return SiteForecast(
            site=site,
            reason=f"{USER_AGENT_ENV_VAR} is not set; NWS requires a contact string",
        )

    headers = {"User-Agent": agent, "Accept": "application/geo+json"}
    grid = answer(
        ctx.cache,
        failed or {},
        "nws.points",
        nws_points_args(site.lat, site.lon),
        STATIC_DAY,
        _producer(
            ctx, lambda: _get_json(f"{NWS_ROOT}/points/{site.lat},{site.lon}", None, headers)
        ),
        lambda call: ask(ctx, "nws", call),
    )
    properties = (grid or {}).get("properties") or {}
    office = properties.get("gridId")
    grid_x, grid_y = properties.get("gridX"), properties.get("gridY")
    if office is None or grid_x is None or grid_y is None:
        return SiteForecast(site=site, reason="NWS returned no forecast grid for this point")

    payload = answer(
        ctx.cache,
        failed or {},
        "nws.gridpoints",
        nws_grid_args(office, grid_x, grid_y),
        day,
        _producer(
            ctx,
            lambda: _get_json(f"{NWS_ROOT}/gridpoints/{office}/{grid_x},{grid_y}", None, headers),
        ),
        lambda call: ask(ctx, "nws", call),
    )
    # Five scorers ask for the forecast in every pass, and a gridpoint is a week of hours in
    # a dozen fields.
    parsed = _PARSED.setdefault(ctx.cache, {})
    key = (office, grid_x, grid_y, day)
    hours = parsed.get(key) or parse_nws_gridpoint(payload or {})
    if hours:
        parsed[key] = hours
    else:
        return SiteForecast(site=site, reason="NWS gridpoint carried no usable hours")
    return SiteForecast(
        site=site, provider="nws", provider_detail=f"{office}/{grid_x},{grid_y}", hours=hours
    )


def _held_by_nws(
    site: ForecastSite, ctx: ScorerContext, day: date, window: tuple[datetime, datetime] | None
) -> bool:
    """Whether the cache already holds NWS hours for a site that reach the whole plan."""
    if ctx.cache.offline:
        return False
    grid = ctx.cache.get("nws.points", args_hash(nws_points_args(site.lat, site.lon)), STATIC_DAY)
    properties = (grid or {}).get("properties") or {}
    office, x, y = (properties.get(name) for name in ("gridId", "gridX", "gridY"))
    if office is None or x is None or y is None:
        return False
    cell = args_hash(nws_grid_args(office, x, y))
    if ctx.cache.get("nws.gridpoints", cell, day.isoformat()) is None:
        return False
    return _nws_site(site, ctx, day).covers(window)


def open_meteo_root(day: date, today: date | None = None) -> str:
    """Which Open-Meteo endpoint can answer for a day.

    A named function so the choice is testable without the network, and because it is the
    kind of thing that looks like an implementation detail and is not: the two endpoints
    return the same fields for the same hours but one of them returns *nothing* outside
    its window, which reads downstream as "Open-Meteo returned no hours".
    """
    from datetime import date as _date

    reference = today or _date.today()
    return (
        OPEN_METEO_ARCHIVE_ROOT if (reference - day).days > ARCHIVE_AFTER_DAYS else OPEN_METEO_ROOT
    )


def _open_meteo_fetch(root: str, args: dict[str, Any]) -> Any:
    """One site's hours, falling back to the archive when the forecast endpoint refuses.

    The endpoint choice is deliberately **not** in the cache key: a cassette recorded from the
    archive has to replay for a scorer that would have asked the forecast endpoint, and it is
    the same weather either way.

    **Chosen by asking rather than by arithmetic, because the arithmetic could not work.**
    `open_meteo_root` compares the day against "today", and the only clock `core/` may read is
    `ctx.clock` — which is `FrozenClock(start_at)`, pinned to *the plan's own date* so plans are
    reproducible. So the reference and the day were always the same date, the difference was
    always zero, and the archive branch could never be taken. Found in M9 recording a January
    cassette in September: the forecast endpoint answered `400 Bad Request` for a day 244 days
    past, and `ARCHIVE_AFTER_DAYS` had never once fired. `phoenix-heat` had not caught it
    because its July date was 57 days back, inside the forecast endpoint's own ~92-day window.

    Asking is better than a wall clock here regardless: it needs no clock at all, so the
    no-implicit-clock rule stands, and it cannot drift as the provider changes its window.
    """
    try:
        return _get_json(root, args, {"Accept": "application/json"})
    except Exception:
        if root == OPEN_METEO_ARCHIVE_ROOT:
            raise
        return _get_json(OPEN_METEO_ARCHIVE_ROOT, args, {"Accept": "application/json"})


def _open_meteo_day(site: ForecastSite, ctx: ScorerContext, day: date) -> Ahead:
    args = open_meteo_args(site.lat, site.lon, day)
    root = open_meteo_root(day, ctx.clock.now().date())
    query = {**args, "hourly": ",".join(OPEN_METEO_FIELDS)}
    return Ahead("open_meteo.forecast", args, day, lambda: _open_meteo_fetch(root, query))


def _open_meteo_site(
    site: ForecastSite, ctx: ScorerContext, days: Sequence[date], missed: Failed | None = None
) -> SiteForecast:
    hours: list[HourlyPoint] = []
    failed: Exception | None = None
    for day in days:
        one = _open_meteo_day(site, ctx, day)
        try:
            payload = answer(
                ctx.cache,
                missed or {},
                one.tool,
                one.args,
                day,
                _producer(ctx, one.call),
                lambda call: ask(ctx, "open_meteo", call),
            )
        except BudgetExceeded:
            raise
        except Exception as exc:  # one day missing does not take the others with it
            failed = exc
            continue
        hours.extend(parse_open_meteo(payload or {}))
    if not hours:
        if failed is not None:
            raise failed
        return SiteForecast(site=site, reason="Open-Meteo returned no hours")
    return SiteForecast(site=site, provider="open-meteo", provider_detail="open-meteo", hours=hours)


def describe_failure(exc: Exception) -> str:
    """A short cause, fit for a coverage line in a plan sheet.

    Deliberately without the cache key or the request URL: two sites missing from the same
    cassette, or refused by the same service, are one fact for a reader, and a string with
    each one's coordinates in it is two that cannot be deduplicated.
    """
    if isinstance(exc, CacheMiss):
        return "not in the cassette"
    if isinstance(exc, BudgetExceeded):
        return "external API budget exhausted"
    if isinstance(exc, ProviderSilent):
        return str(exc)
    status = getattr(getattr(exc, "response", None), "status_code", None)
    if status is not None:
        return f"HTTP {status} from {exc.response.url.host}"  # type: ignore[attr-defined]
    return f"{type(exc).__name__}: {exc}"


def route_offset(route: Route, ctx: ScorerContext) -> tuple[float | None, str | None]:
    """`(hours from UTC, how)` for this route's ETAs, or `(None, None)` with no geometry.

    Shared by `route_forecast` and `core.data.air.route_air_quality` so weather and air
    quality can never be read on two different clocks. ADR 0008 decides *how* the offset is
    found and that the answer says which of the three ways it was found; this only decides
    *where* it is asked, which is once per fetch rather than once per scorer.

    A route with no points has no coordinate to resolve against, so there is no offset to
    report. `None` reaches `RouteForecast.utc_offset_hours` and every reading there becomes
    absent — the alternative, zero, is an assumption dressed as a measurement.
    """
    from longrun.core.geo.solar import utc_offset_for

    if not route.points:
        return None, None
    first = route.points[0]
    hours, how = utc_offset_for(first.lat, first.lon, ctx.clock.now(), ctx.utc_offset_hours)
    return hours, how


def utc_days(
    day: date, offset: float | None, *local: datetime, between_hours: bool = False
) -> list[date]:
    """The plan's own date, and every UTC date the given local times span.

    `between_hours` is for a value read between two hours: a day's last is 23:00, so ten past
    eleven at night needs the first of the next. Without it a run that ended in the last hour of
    a UTC day - four to five in the afternoon in Phoenix - had no weather at all.
    """
    days = {day}
    if local and offset is not None:
        start, end = to_utc(min(local), offset), to_utc(max(local), offset)
        if between_hours and end != end.replace(minute=0, second=0, microsecond=0):
            end += timedelta(hours=1)
        first, last = start.date(), end.date()
        days.update(first + timedelta(days=n) for n in range((last - first).days + 1))
    return sorted(days)


def window_gap_entry(
    forecast: RouteForecast, readings: Sequence[HourlyPoint | None]
) -> CoverageEntry | None:
    """The coverage line for "we fetched hours, and not for when you will be there".

    Only when sites *answered* and a reading is still absent, because that is the case a
    reader would otherwise take for a failed fetch. A run planned beyond every provider's
    horizon is the usual way to get here, and one that outlasts it is the partial case.
    """
    missing = sum(1 for reading in readings if reading is None)
    if not forecast.answered or not missing or forecast.utc_offset_hours is None:
        return None
    hours = [h.time for site in forecast.sites for h in site.hours]
    offset = timedelta(hours=forecast.utc_offset_hours)
    failed = "; ".join(sorted({site.reason for site in forecast.sites if site.reason}))
    return CoverageEntry(
        source="open_meteo" if forecast.providers.get("open-meteo") else "nws",
        kind="forecast",
        checked=False,
        reason=(
            f"hours were fetched but do not cover {missing} of {len(readings)} segments' "
            f"arrival times: they run local {min(hours) + offset:%Y-%m-%d %H:%M} to "
            f"{max(hours) + offset:%Y-%m-%d %H:%M}" + (f" ({failed})" if failed else "")
        ),
    )


def _without_other_days(
    sites: list[SiteForecast], window: tuple[datetime, datetime] | None
) -> list[SiteForecast]:
    """`sites`, less any hours that miss the plan entirely where another site's do not.

    Each place on the line is read from the nearest site that has hours, and this week's at
    that site hid the plan's own at the next one along.
    """
    if window is None or not any(site.reach(window) for site in sites):
        return sites
    return [
        site
        if not site.hours or site.reach(window)
        else SiteForecast(
            site=site.site,
            reason=site.reason or f"{site.provider} has no hours for the day of the plan",
        )
        for site in sites
    ]


def route_forecast(
    route: Route,
    ctx: ScorerContext,
    day: date,
    *,
    etas: Sequence[datetime] = (),
    also: Sequence[datetime] = (),
    spacing_m: float = DEFAULT_SPACING_M,
    max_points: int = MAX_SAMPLE_POINTS,
) -> RouteForecast:
    """Hourly forecast at several points along the route (scope 7.4).

    `etas` are the plan's local arrival times: they decide which UTC days are asked for and
    whether a provider's hours reach far enough to be the answer. `also` widens the days and
    not the test, so a start-time sweep reads the same provider as the plan it is about.

    NWS first, Open-Meteo second, and a site that gets neither says so rather than
    vanishing. A partial forecast — eighteen sites of twenty-one — is genuinely useful, so
    one missing cassette key must not take the whole scorer down; what it must not do is
    pass silently, which is why every failure lands in `SiteForecast.reason` and from there
    in the coverage manifest.

    **The UTC offset is resolved once, here** (ADR 0045), from the route's first point and
    `ctx.clock.now()` — which is `FrozenClock(start_at)`, the plan's own naive local start,
    so no wall clock is read and the answer is reproducible. `utc_offset_for` is the same
    function `sun_exposure`, `lighting` and `start_time_optimizer` already call with the
    same two arguments, so the forecast is read on the clock the shade is computed on.
    """
    sites = sites_for(route, ctx, "forecast", spacing_m=spacing_m, max_points=max_points)
    offset, how = route_offset(route, ctx)
    days = utc_days(day, offset, *etas, *also, between_hours=True)
    window = None
    if etas and offset is not None:
        window = (to_utc(min(etas), offset), to_utc(max(etas), offset))
    agent = user_agent()
    refused = {} if agent is None or silent(ctx, "nws") else _nws_ahead(sites, ctx, day, agent)
    missed: Failed | None = None

    def from_nws(site: ForecastSite) -> SiteForecast:
        return _nws_site(site, ctx, day, refused)

    def from_open_meteo(site: ForecastSite) -> SiteForecast:
        nonlocal missed
        # The first site NWS cannot answer for is seldom the last: they fail for one reason,
        # a run past its week or a service that is down. The rest are fetched with it.
        if missed is None and not silent(ctx, "open_meteo"):
            ahead = [
                _open_meteo_day(each, ctx, each_day)
                for each in sites[site.index :]
                for each_day in days
                if not _held_by_nws(each, ctx, day, window)
            ]
            missed = fetch_ahead(ctx.cache, ahead, ctx.budget.spend_api_call)
        return _open_meteo_site(site, ctx, days, missed)

    providers = (from_nws, from_open_meteo)
    results: list[SiteForecast] = []
    exhausted = False

    for site in sites:
        if exhausted:
            results.append(
                SiteForecast(site=site, reason="external API budget exhausted for this plan")
            )
            continue

        reasons: list[str] = []
        answered: SiteForecast | None = None
        for attempt in providers:
            try:
                candidate = attempt(site)
            except BudgetExceeded:
                # Not an error in the data: a resource decision. Every remaining site is
                # marked, and the plan reports it rather than the scorer dying.
                exhausted = True
                reasons.append("external API budget exhausted for this plan")
                break
            except Exception as exc:  # network, HTTP status, cassette miss, bad payload
                reasons.append(describe_failure(exc))
                continue
            if candidate.covers(window):
                answered = candidate
                break
            if candidate.hours:
                # Hours, but not all of the plan's. Kept in case the next provider has fewer.
                if answered is None or candidate.reach(window) > answered.reach(window):
                    answered = candidate
                continue
            reasons.append(candidate.reason or "no hours returned")

        why = "; ".join(dict.fromkeys(reasons))
        results.append(
            answered.model_copy(update={"reason": why or answered.reason})
            if answered is not None
            else SiteForecast(site=site, reason=why or "no provider answered")
        )

    return RouteForecast(
        sites=_without_other_days(results, window),
        spacing_m=spacing_m,
        utc_offset_hours=offset,
        utc_offset_source=how,
    )


__all__ = [
    "COORD_PRECISION",
    "DEFAULT_SPACING_M",
    "MAX_SAMPLE_POINTS",
    "ARCHIVE_AFTER_DAYS",
    "OPEN_METEO_ARCHIVE_ROOT",
    "OPEN_METEO_ROOT",
    "NWS_ROOT",
    "STATIC_DAY",
    "DEFAULT_USER_AGENT",
    "USER_AGENT_ENV_VAR",
    "ForecastSite",
    "HourlyPoint",
    "RouteForecast",
    "SiteForecast",
    "OPEN_METEO_FIELDS",
    "as_naive_utc",
    "describe_failure",
    "expand_intervals",
    "nws_grid_args",
    "nws_points_args",
    "open_meteo_args",
    "open_meteo_root",
    "parse_nws_gridpoint",
    "parse_open_meteo",
    "route_forecast",
    "route_offset",
    "ProviderSilent",
    "SAME_PLACE_M",
    "ask",
    "silent",
    "sample_points",
    "sites_for",
    "to_utc",
    "utc_days",
    "user_agent",
    "window_gap_entry",
]
