"""NWS watches, warnings and advisories along a route (scope 7.6).

`hazards` needs two things the OSM and NHD layers cannot answer: whether a river a route
fords is in flood on the day, and whether the day carries a red-flag fire warning. Both are
NWS alert products, and both are properties of a *date and a place* rather than of the
terrain — which is why they belong here, behind the cache, and not in a layer.

Structurally this is `forecast.py`'s smaller sibling and deliberately so: same
`ForecastSite` sampling, same `fetch(cache, tool, args, day, producer)` door, same
`LONGRUN_NWS_USER_AGENT` requirement, same refusal to invent a contact string. A scorer
therefore replays alerts from the same cassette that carries its forecast.

**Alerts are near-term by nature, and the module says so rather than pretending.** NWS
publishes active and recently expired alerts, not an archive: a plan for a date three weeks
out will correctly get nothing, and that is *not* the same claim as "no flood warning is in
force". `RouteAlerts.horizon_days` carries how far ahead the query could see, and
`hazards` turns a query beyond it into an `unknown`, never into an all-clear.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING, Any

from longrun.core.data.cache import COORD_PRECISION, Ahead, answer, fetch_ahead, past_its_age
from longrun.core.data.forecast import (
    HTTP_TIMEOUT_S,
    NWS_ROOT,
    USER_AGENT_ENV_VAR,
    Failed,
    ForecastSite,
    ask,
    describe_failure,
    sites_for,
    user_agent,
)
from longrun.core.data.outage import within
from longrun.core.models.context import BudgetExceeded

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.context import ScorerContext
    from longrun.core.models.geometry import Route

#: Alert sites are much sparser than forecast sites. An NWS alert is issued over a county
#: or a fire-weather zone, so sampling every 5 km asks the same zone the same question ten
#: times and spends ten API calls doing it.
DEFAULT_ALERT_SPACING_M = 30_000.0

#: At most this many sites, however long the route. A 100 km route is four.
MAX_ALERT_SITES = 6

#: How far ahead NWS alerts are meaningful. Warnings run hours to a few days; a plan for a
#: date beyond this gets `unknown`, which is the honest answer and not an all-clear.
ALERT_HORIZON_DAYS = 7

#: The `event` values scope 7.6 names, matched case-insensitively as substrings because NWS
#: publishes "Flood Warning", "Flash Flood Watch" and "Red Flag Warning" as distinct events
#: and the family is what matters.
WANTED_EVENTS: tuple[str, ...] = ("flood", "red flag", "fire weather")

#: Severity ordering as NWS publishes it, worst first.
SEVERITY_ORDER: tuple[str, ...] = ("Extreme", "Severe", "Moderate", "Minor", "Unknown")


@dataclass(frozen=True)
class Alert:
    """One NWS alert, reduced to what a hazard flag needs."""

    event: str
    severity: str
    headline: str
    onset: str | None
    #: When the flood or the fire weather is over, `None` for until further notice. NWS's own
    #: `ends`, and not its `expires`, which is when this *issue* of the warning is replaced: a
    #: river that floods until Saturday is on a warning that expires tonight.
    expires: str | None
    #: The id NWS gives this issue of it, where the answer carried one.
    ref: str | None = None

    @property
    def identity(self) -> str:
        """Which warning this is: NWS's own id, or what it says. Two zones can be under two
        warnings of one kind."""
        return self.ref or f"{self.event}: {self.headline}"

    @property
    def is_warning(self) -> bool:
        """Whether it is happening or about to, in NWS's own ladder: a watch says it could, and
        an advisory or a statement that it is a nuisance."""
        return self.event.strip().lower().endswith("warning")

    @property
    def family(self) -> str:
        """Which of scope 7.6's two families this is, for the reason code."""
        lowered = self.event.lower()
        return "flood" if "flood" in lowered else "fire_weather"


@dataclass
class SiteAlerts:
    """What one sampled point got back."""

    site: ForecastSite
    alerts: list[Alert] = field(default_factory=list)
    reason: str | None = None
    #: When it said so (UTC), where that is too long ago and NWS would not say it again. What it
    #: warned of then still stands. That there was nothing is no longer an answer.
    as_of: str | None = None

    @property
    def answered(self) -> bool:
        return self.reason is None and self.as_of is None


@dataclass
class RouteAlerts:
    """Every site's answer, plus how far ahead the question could be asked."""

    sites: list[SiteAlerts] = field(default_factory=list)
    horizon_days: int = ALERT_HORIZON_DAYS
    beyond_horizon: bool = False

    @property
    def answered(self) -> bool:
        return any(site.answered for site in self.sites)

    @property
    def all_alerts(self) -> list[Alert]:
        """Each warning once: adjacent sites share a warning zone."""
        seen: dict[str, Alert] = {}
        for site in self.sites:
            for alert in site.alerts:
                seen.setdefault(alert.identity, alert)
        return sorted(seen.values(), key=lambda a: _severity_rank(a.severity))

    @property
    def reasons(self) -> list[str]:
        """Why some points have no answer from now."""
        old = [s.as_of for s in self.sites if s.as_of is not None]
        given = (
            [f"NWS did not answer again; its last word is from {min(old)[:16]} UTC"] if old else []
        )
        return [*given, *sorted({s.reason for s in self.sites if s.reason is not None})]


def _severity_rank(severity: str) -> int:
    try:
        return SEVERITY_ORDER.index(severity)
    except ValueError:
        return len(SEVERITY_ORDER)


def alert_args(lat: float, lon: float, day: date) -> dict[str, Any]:
    """What is asked and for which day, rounded so two nearby sites share a key.

    A named function with a stability test, for the reason `forecast.py` gives: the
    cassette is produced through this same path, so a rounding change that nobody noticed
    would invalidate every recorded key at once.
    """
    return {
        "point": f"{round(lat, COORD_PRECISION)},{round(lon, COORD_PRECISION)}",
        "start": f"{day.isoformat()}T00:00:00Z",
        "end": f"{day.isoformat()}T23:59:59Z",
    }


def _superseded(properties: dict[str, Any], replaced: set[str]) -> bool:
    """Whether NWS has taken a message back, replaced it, or never meant it."""
    return (
        str(properties.get("messageType") or "").lower() == "cancel"
        or str(properties.get("status") or "Actual").lower() != "actual"
        or bool(properties.get("replacedBy"))
        or str(properties.get("id") or "") in replaced
    )


def parse_alerts(payload: Any) -> list[Alert]:
    """The alerts we care about, out of a GeoJSON FeatureCollection.

    A warning is issued again every few hours, and called off by one more message. Only the
    last word on each is one: an earlier issue names hours that have since been changed.
    """
    out: list[Alert] = []
    found = [f.get("properties") or {} for f in (payload or {}).get("features") or []]
    replaced = {
        str(earlier.get("identifier"))
        for properties in found
        for earlier in properties.get("references") or []
    }
    for properties in found:
        event = str(properties.get("event") or "").strip()
        if not any(word in event.lower() for word in WANTED_EVENTS):
            continue
        if _superseded(properties, replaced):
            continue
        out.append(
            Alert(
                event=event,
                severity=str(properties.get("severity") or "Unknown"),
                headline=str(properties.get("headline") or event),
                onset=properties.get("onset") or properties.get("effective"),
                expires=properties.get("ends" if "ends" in properties else "expires"),
                ref=properties.get("id") or None,
            )
        )
    return out


def _get_json(url: str, params: dict[str, Any], headers: dict[str, str]) -> Any:
    import httpx

    response = httpx.get(
        url, params=params, headers=headers, timeout=within(HTTP_TIMEOUT_S), follow_redirects=True
    )
    response.raise_for_status()
    return response.json()


def _describe(exc: Exception) -> str:
    """A failure reason with nothing machine-specific in it.

    `CacheMiss` names its args hash, which makes two identical failures read as two
    different ones in a coverage manifest and puts a hash into a golden expectation.
    """
    if isinstance(exc, BudgetExceeded):
        return "API call budget exhausted"
    return describe_failure(exc)


def _site_day(site: ForecastSite, ctx: ScorerContext, day: date, agent: str) -> Ahead:
    headers = {"User-Agent": agent, "Accept": "application/geo+json"}
    args = alert_args(site.lat, site.lon, day)
    # Its own service, not `NWS_ROOT`: a gridpoint that answers 500 says nothing about whether
    # a flood warning is in force. A host that hangs costs one more timeout, no more.
    service = f"{NWS_ROOT}/alerts"
    # The place and not the day: NWS reads `start` and `end` as when a warning was *sent*,
    # so asking for tomorrow gave nothing while tonight's flood warning ran to Sunday.
    # `covers_day` and the hours of the run decide which of them are this run's.
    get = partial(_get_json, service, {"point": args["point"]}, headers)
    return Ahead("nws.alerts", args, day, partial(ask, ctx, service, get))


def _site_alerts(site: ForecastSite, ctx: ScorerContext, day: date, failed: Failed) -> SiteAlerts:
    agent = user_agent()
    if agent is None:
        return SiteAlerts(
            site=site,
            reason=f"{USER_AGENT_ENV_VAR} is not set; NWS requires a contact string",
        )

    one = _site_day(site, ctx, day, agent)
    try:
        payload = answer(ctx.cache, failed, one.tool, one.args, day, one.call)
    except Exception as exc:  # noqa: BLE001 - one site's failure is not the route's
        return SiteAlerts(site=site, reason=_describe(exc))
    old = past_its_age(ctx.cache, one.tool, one.args, day)
    return SiteAlerts(site=site, alerts=parse_alerts(payload), as_of=old)


def route_alerts(
    route: Route,
    ctx: ScorerContext,
    day: date,
    *,
    spacing_m: float = DEFAULT_ALERT_SPACING_M,
    max_points: int = MAX_ALERT_SITES,
) -> RouteAlerts:
    """Flood and fire-weather alerts along a route, for one day (scope 7.6).

    Returns `beyond_horizon` rather than an empty list when the plan date is further out
    than NWS publishes for. The distinction is the whole point: "nothing is in force" and
    "nobody can know yet" are different claims, and only the first is an all-clear.

    An answer is held under the day of the run, and asked for again when it is half an hour
    old (`cache.FRESH_MINUTES`).
    """
    reference = ctx.made_on or ctx.clock.now().date()
    result = RouteAlerts(beyond_horizon=(day - reference) > timedelta(days=ALERT_HORIZON_DAYS))
    if result.beyond_horizon:
        return result

    sites = sites_for(route, ctx, "alerts", spacing_m=spacing_m, max_points=max_points)
    agent = user_agent()
    failed: Failed = {}
    if agent is not None:
        failed = fetch_ahead(ctx.cache, [_site_day(site, ctx, day, agent) for site in sites])
    for site in sites:
        result.sites.append(_site_alerts(site, ctx, day, failed))
    return result


def covers_day(alert: Alert, day: date) -> bool | None:
    """Whether an alert is in force on a day, or None when its window cannot be read.

    None rather than True: an alert with an unparseable window is an alert we cannot place,
    and placing it anyway would put a flood warning on a route it may not touch.
    """
    onset, expires = window(alert)
    if onset is None and expires is None:
        return None
    if onset is not None and onset.date() > day:
        return False
    return not (expires is not None and expires.date() < day)


def window(
    alert: Alert, utc_offset_hours: float | None = None
) -> tuple[datetime | None, datetime | None]:
    """When an alert starts and ends, on the runner's own clock when that is known.

    `None` for either is one it does not give, or one that cannot be read.
    """
    out: list[datetime | None] = []
    for said in (alert.onset, alert.expires):
        when = _parse_time(said)
        if when is not None and utc_offset_hours is not None and when.tzinfo is not None:
            local = when.astimezone(UTC) + timedelta(hours=utc_offset_hours)
            when = local.replace(tzinfo=None)
        out.append(when)
    return out[0], out[1]


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


__all__ = [
    "ALERT_HORIZON_DAYS",
    "DEFAULT_ALERT_SPACING_M",
    "MAX_ALERT_SITES",
    "SEVERITY_ORDER",
    "WANTED_EVENTS",
    "Alert",
    "RouteAlerts",
    "SiteAlerts",
    "alert_args",
    "covers_day",
    "parse_alerts",
    "route_alerts",
    "window",
]
