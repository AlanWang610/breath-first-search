"""NWS watches, warnings and advisories along a route (scope 7.6, ADR 0110).

`hazards` needs two things the OSM and NHD layers cannot answer: whether a river a route
fords is in flood on the day, and whether the day carries a red-flag fire warning. Both are
NWS alert products, and both are properties of a *date and a place* rather than of the
terrain - which is why they belong here, behind the cache, and not in a layer.

**One question, for the whole country.** NWS is asked for every flood and fire-weather alert in
force, and which of them are on the line is worked out here. Asked about points instead, a
warning drawn round one creek was missed when it lay between two of them, however long or short
the route. It is one request of about 100 kB for any line, and every candidate line of a plan
reads the same answer.

**An alert is on the line by its polygon, or by the zones it names when it has none.** Flood
warnings are drawn; red-flag warnings, watches and coastal floods are for a zone or a county. So
the zones the line runs through are found as well (`_zones_along`): NWS is asked whose ground the
middle of a stretch is and for that zone's outline, until no stretch is left. A stretch nobody
could name is reported by its kilometres, because a zone's warning there would not be seen.

**Silence is worth something for three days.** NWS says what is in force and not what will be, and
it does not warn further ahead than that. So "nothing in force" about a run next week is not an
all-clear, and neither is one given half an hour ago. `RouteAlerts.unknown` says which it was, and
`hazards` turns it into a check that was not made, never into a clear one.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING, Any

from longrun.core.data.cache import (
    COORD_PRECISION,
    FRESH_MINUTES,
    Ahead,
    answer,
    args_hash,
    fetch,
    fetch_ahead,
    past_its_age,
)
from longrun.core.data.forecast import (
    HTTP_TIMEOUT_S,
    NWS_ROOT,
    USER_AGENT_ENV_VAR,
    ask,
    describe_failure,
    user_agent,
)
from longrun.core.data.outage import MAX_SILENCES, within
from longrun.core.geo.unmoved import Span, joined, shared, without
from longrun.core.models.context import BudgetExceeded

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.context import ScorerContext
    from longrun.core.models.geometry import Route

#: How far ahead NWS is asked about at all. A river's warning can name an end five or six days
#: off, so one in force now can still be in force for a run this far out.
ALERT_HORIZON_DAYS = 7

#: How far ahead NWS warns, so how far ahead "nothing in force" means anything. Of the 1,194
#: flood and red-flag warnings issued in the week to 2026-12-25 the earliest came 69 hours before
#: what it warned of.
WARNED_AHEAD_DAYS = 3

#: The words that make an `event` one of scope 7.6's, matched without regard to case.
WANTED_EVENTS: tuple[str, ...] = ("flood", "red flag", "fire weather")

#: Every event type with one of those words in it, from `/alerts/types`. Asked for by name: all
#: that is in force is four times as much, most of it winter weather. A name NWS does not know
#: is passed over, and `tests/contract/test_alerts_live.py` says when it has a new one.
EVENT_TYPES: tuple[str, ...] = (
    "Coastal Flood Advisory",
    "Coastal Flood Statement",
    "Coastal Flood Warning",
    "Coastal Flood Watch",
    "Fire Weather Watch",
    "Flash Flood Statement",
    "Flash Flood Warning",
    "Flash Flood Watch",
    "Flood Advisory",
    "Flood Statement",
    "Flood Warning",
    "Flood Watch",
    "Lakeshore Flood Advisory",
    "Lakeshore Flood Statement",
    "Lakeshore Flood Warning",
    "Lakeshore Flood Watch",
    "Red Flag Warning",
)

ALERTS_TOOL = "nws.alerts"
ZONES_AT_TOOL = "nws.zones_at"
ZONE_TOOL = "nws.zone"

#: The kind of zone every place on land is in one of. Looked up whatever the alerts name, since
#: a place NWS has no zone for is one it does not warn about: over the border, most likely.
LAND = "forecast"

#: How much of the line one question about zones is put to. A county is about this wide.
ASK_EVERY_M = 25_000.0

#: At most this many places are asked about for one line. 80 km takes three to eight.
MAX_PLACES = 40

#: A stretch shorter than this between two zones is where their outlines do not quite meet.
SLIVER_M = 100.0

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
    #: The ground it was drawn round, as GeoJSON, or `None` for one that is for whole zones.
    shape: dict[str, Any] | None = field(default=None, compare=False)
    #: The zones it is for, as `county/MOC095`. On a line, those of them the line is in.
    zones: tuple[str, ...] = ()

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


@dataclass(frozen=True)
class Unread:
    """A stretch of the line whose zones nobody could name, so whose zone warnings are unheard."""

    span: Span
    lat: float
    lon: float
    reason: str

    def __str__(self) -> str:
        return f"km {self.span[0] / 1000:.1f}-{self.span[1] / 1000:.1f}: {self.reason}"


@dataclass
class RouteAlerts:
    """What is in force on the line, and what about it could not be told."""

    alerts: list[Alert] = field(default_factory=list)
    #: The zones the line runs through, by name.
    zones: tuple[str, ...] = ()
    #: Ground whose zones are not known.
    unread: list[Unread] = field(default_factory=list)
    #: Why nothing listed is no all-clear: NWS did not answer, or not lately, or could not know.
    unknown: str | None = None

    @property
    def answered(self) -> bool:
        """Whether NWS said what is in force, in time for it to be about this run."""
        return self.unknown is None

    @property
    def reasons(self) -> list[str]:
        """Everything that was not answered, for a reader."""
        said = [] if self.unknown is None else [self.unknown]
        return [*said, *(str(each) for each in self.unread)]


def _severity_rank(severity: str) -> int:
    try:
        return SEVERITY_ORDER.index(severity)
    except ValueError:
        return len(SEVERITY_ORDER)


def alert_args() -> dict[str, Any]:
    """What is asked: the whole country's flood and fire weather, whatever the line is.

    A named function with a stability test, for the reason `forecast.py` gives: a recording is
    made through this same path, so a change nobody noticed would lose every one of them.
    """
    return {"status": "actual", "event": ",".join(EVENT_TYPES)}


def zones_at_args(lat: float, lon: float) -> dict[str, Any]:
    return {"point": f"{round(lat, COORD_PRECISION)},{round(lon, COORD_PRECISION)}"}


def _vtec(properties: dict[str, Any]) -> list[str]:
    """The lines NWS's own machines read: what a message does, to which event, from when to when."""
    return (properties.get("parameters") or {}).get("VTEC") or []


def _end(properties: dict[str, Any]) -> str | None:
    """When the event is over, `None` for until further notice.

    `expires` is when the message lapses, and stands in only where nothing says when the event
    does. A river's `ends` is null for as long as it is high, and its VTEC line then gives the
    end as zeros.
    """
    if properties.get("ends"):
        return str(properties["ends"])
    if any(str(line).rstrip("/").endswith("-000000T0000Z") for line in _vtec(properties)):
        return None
    return properties.get("expires")


def _superseded(properties: dict[str, Any], replaced: set[str]) -> bool:
    """Whether NWS has taken a message back, replaced it, or never meant it.

    One that takes a warning back can be sent as an `Alert` like any other, headed "The Flood
    Warning has been cancelled", and says so only in its VTEC line. `EXP` is not one of those: it
    is sent up to an hour before the end it gives, and until then the warning stands.
    """
    actions = {str(line).split(".")[1] for line in _vtec(properties) if line.count(".") > 1}
    return (
        str(properties.get("messageType") or "").lower() == "cancel"
        or (bool(actions) and actions <= {"CAN", "UPG"})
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
    features = (payload or {}).get("features") or []
    found = [f.get("properties") or {} for f in features]
    replaced = {
        str(earlier.get("identifier"))
        for properties in found
        for earlier in properties.get("references") or []
    }
    for feature, properties in zip(features, found, strict=True):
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
                expires=_end(properties),
                ref=properties.get("id") or None,
                shape=feature.get("geometry"),
                zones=tuple(_zone_name(url) for url in properties.get("affectedZones") or []),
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


def _zone_name(url: str) -> str:
    """`county/MOC095` for the address of a zone. A forecast zone and a fire-weather zone can
    share a code and not an outline, so the kind is part of the name."""
    return "/".join(str(url).rstrip("/").split("/")[-2:])


#: What is kept of a message: what `parse_alerts` reads, and not the thousand words of advice.
_KEPT = frozenset(
    "id event status messageType severity headline onset effective expires ends replacedBy "
    "references affectedZones".split()
)


def _get_alerts(headers: dict[str, str]) -> Any:
    payload = _get_json(f"{NWS_ROOT}/alerts/active", alert_args(), headers)
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "geometry": feature.get("geometry"),
                "properties": {key: value for key, value in said.items() if key in _KEPT}
                | {"parameters": {"VTEC": _vtec(said)}},
            }
            for feature in payload["features"]
            if (said := feature.get("properties"))
        ],
    }


def _get_zones_at(args: dict[str, Any], headers: dict[str, str]) -> Any:
    found = _get_json(f"{NWS_ROOT}/zones", args, headers)["features"]
    return {"zones": [_zone_name(zone["properties"]["@id"]) for zone in found]}


#: Said of ground in a zone whose outline NWS gives none of, or one that cannot be read.
NO_OUTLINE = "NWS gives no outline of the zone there"


def _get_zone(name: str, headers: dict[str, str]) -> Any:
    geometry = _get_json(f"{NWS_ROOT}/zones/{name}", {}, headers).get("geometry") or {}
    if not (geometry.get("coordinates") or geometry.get("geometries")):
        # Raised, so that it is not kept for the month as a zone that is nowhere.
        raise ValueError(NO_OUTLINE)
    return {"geometry": geometry}


# --- where on the line -----------------------------------------------------------------------


class _Line:
    """The route by the metre, for asking which of it is inside an outline."""

    def __init__(self, route: Route) -> None:
        import numpy as np
        import shapely

        self.at = np.array([(p.lon, p.lat) for p in route.points])
        self.cum = np.array([p.cum_dist_m for p in route.points])
        last = self.at[1:] if len(self.at) > 1 else self.at
        self.edges = shapely.linestrings(np.stack([self.at[: len(last)], last], axis=1))

    @property
    def whole(self) -> Span:
        return float(self.cum[0]), float(self.cum[-1])

    def place(self, cum_m: float) -> tuple[float, float]:
        """`(lat, lon)` that far along."""
        import numpy as np

        lon, lat = (float(np.interp(cum_m, self.cum, self.at[:, axis])) for axis in (0, 1))
        return lat, lon

    def inside(self, geometry: dict[str, Any] | None) -> list[Span] | None:
        """The stretches in an outline, a touch counting; `None` where there is none to read,
        which is not the same as an outline somewhere else."""
        import numpy as np
        import shapely

        try:
            shape = shapely.make_valid(shapely.geometry.shape(geometry))
        except Exception:  # noqa: BLE001 - one bad outline is not every alert's
            return None
        if shape.is_empty:
            return None
        shapely.prepare(shape)
        held = shapely.covers(shape, self.edges)
        spans = [(float(self.cum[i]), self._end(i)) for i in np.flatnonzero(held).tolist()]
        for i in np.flatnonzero(shapely.intersects(shape, self.edges) & ~held).tolist():
            start, end = float(self.cum[i]), self._end(i)
            for part in shapely.get_parts(shapely.intersection(shape, self.edges[i])):
                along = shapely.line_locate_point(
                    self.edges[i], shapely.points(shapely.get_coordinates(part)), normalized=True
                )
                spans.append(
                    tuple(start + float(f) * (end - start) for f in (min(along), max(along)))  # type: ignore[arg-type]
                )
        return joined(spans)

    def _end(self, edge: int) -> float:
        return float(self.cum[min(edge + 1, len(self.cum) - 1)])


def _zones_along(
    line: _Line, ctx: ScorerContext, day: date, kinds: Sequence[str], headers: dict[str, str]
) -> tuple[list[str], list[Unread]]:
    """The zones of these kinds that the line runs through, and where nobody could say.

    Whose ground is the middle of each stretch, what is that zone's outline, and what of the line
    is left: an 80 km line is in two or three zones of a kind and takes as many rounds. Outlines
    change a few times a year, so an answer is held for the month.
    """
    month = day.replace(day=1)
    service = f"{NWS_ROOT}/zones"

    def wanted(tool: str, args: dict[str, Any], get: partial[Any]) -> Ahead:
        return Ahead(tool, args, month, partial(ask, ctx, service, get, patience=MAX_SILENCES))

    def read(wants: Sequence[Ahead]) -> list[Any]:
        failed = fetch_ahead(ctx.cache, wants)
        out: list[Any] = []
        for one in wants:
            try:
                out.append(answer(ctx.cache, failed, one.tool, one.args, month, one.call))
            except Exception as exc:  # noqa: BLE001 - one place's failure is not the route's
                out.append(_describe(exc))
        return out

    def ask_at(places: Sequence[tuple[float, float]]) -> list[Any]:
        wants = []
        for lat, lon in places:
            args = zones_at_args(lat, lon)
            wants.append(wanted(ZONES_AT_TOOL, args, partial(_get_zones_at, args, headers)))
        said = read(wants)
        outlines(said)
        return said

    known: dict[str, list[Span] | str] = {}

    def outlines(said: Sequence[Any]) -> None:
        names = {name for each in said if isinstance(each, dict) for name in each["zones"]}
        new = sorted(n for n in names if n not in known and n.partition("/")[0] in kinds)
        wants = [
            wanted(ZONE_TOOL, {"zone": name}, partial(_get_zone, name, headers)) for name in new
        ]
        for name, found in zip(new, read(wants), strict=True):
            spans = line.inside(found["geometry"]) if isinstance(found, dict) else found
            known[name] = spans = NO_OUTLINE if spans is None else spans
            if not isinstance(spans, str):
                for kind in (each for each in kinds if _is_of(name, each)):
                    left[kind] = without(left[kind], spans)

    # What NWS named for a place on the line is a zone of the line, whatever its outline says:
    # the outlines are for the ground between.
    named: set[str] = set()
    left: dict[str, list[Span]] = {kind: [line.whole] for kind in kinds}
    unread: list[Unread] = []
    # Another line of this plan has asked already, and what it asked settles most of this one.
    asked = ctx.budget.asked_at.setdefault("nws.zones", [])
    ask_at(list(asked))
    places = 0
    while todo := sorted({s for spans in left.values() for s in spans if s[1] - s[0] >= SLIVER_M}):
        parts = [part for span in todo for part in _parts(span)][: MAX_PLACES - places]
        if not parts:
            unread += [Unread(s, *line.place(sum(s) / 2), "too many zones to ask of") for s in todo]
            break
        places += len(parts)
        at = [line.place(sum(part) / 2) for part in parts]
        said = ask_at(at)
        for part, place, zones in zip(parts, at, said, strict=True):
            why = zones if isinstance(zones, str) else None
            if why is None and place not in asked:
                asked.append(place)
            if why is None:
                named.update(name for name in zones["zones"] if name in known)
                why = next((v for n in zones["zones"] if isinstance(v := known.get(n), str)), None)
            if why is None and not zones["zones"]:
                why = "NWS has no zone there, so it warns of nothing"
            middle = sum(part) / 2
            # What this place has settled, whatever the outlines said: without it a place on the
            # wrong side of an outline would be asked about for ever.
            done = (middle - SLIVER_M, middle + SLIVER_M) if why is None else _half(part)
            if why is not None:
                unread.append(Unread(done, *place, why))
            left = {kind: without(spans, [done]) for kind, spans in left.items()}
    held = {name: spans for name, spans in known.items() if not isinstance(spans, str)}
    # A place with no answer spoke for the ground round it, some of which is in an outline since.
    for kind in kinds:
        inside = [s for name, spans in held.items() if _is_of(name, kind) for s in spans]
        left[kind] = without([line.whole], inside)
    nowhere = joined([span for spans in left.values() for span in spans])
    rest = [replace(each, span=s) for each in unread for s in shared([each.span], nowhere)]
    return sorted(named | {name for name, spans in held.items() if spans}), _together(rest)


def _is_of(name: str, kind: str) -> bool:
    """Whether a zone answers for a kind. Water is in a marine zone and in no other, and nothing
    on land is, so that one answers for them all."""
    return name.partition("/")[0] == kind or _is_marine(name)


def _is_marine(name: str) -> bool:
    """Whether a zone is of water. NWS lists those with the forecast zones, by a sea's letters
    (`PZZ530`, `LMZ779`) where a state's would be."""
    return name.partition("/")[2][:2] in _SEAS


_SEAS = frozenset("AM AN GM LC LE LH LM LO LS PH PK PM PS PZ SL".split())


def _parts(span: Span) -> list[Span]:
    """A long stretch as several to ask of at once, each about as long as a county is wide."""
    count = max(1, round((span[1] - span[0]) / ASK_EVERY_M))
    step = (span[1] - span[0]) / count
    return [(span[0] + i * step, span[0] + (i + 1) * step) for i in range(count)]


def _half(span: Span) -> Span:
    """What one place without an answer says of the stretch it is the middle of: the half round
    it, or all of a short one. The rest may be in a zone that has one."""
    start, end = span
    if end - start <= 2_000.0:
        return span
    return start + (end - start) / 4, end - (end - start) / 4


def _together(unread: Sequence[Unread]) -> list[Unread]:
    """Stretches that touch and have one reason, as one."""
    out: list[Unread] = []
    for each in sorted(unread, key=lambda one: one.span):
        if out and out[-1].reason == each.reason and each.span[0] <= out[-1].span[1] + SLIVER_M:
            out[-1] = replace(out[-1], span=(out[-1].span[0], max(out[-1].span[1], each.span[1])))
        else:
            out.append(each)
    return out


# --- the question ----------------------------------------------------------------------------


def _cannot_know(first: date, last: date, today: date) -> str | None:
    """Why what is in force now says nothing of a run on these days."""
    if last < today:
        return "the run is over, and NWS says only what is in force now"
    if (first - today).days > ALERT_HORIZON_DAYS:
        return (
            f"the run is more than {ALERT_HORIZON_DAYS} days out; NWS publishes "
            f"active alerts, not forecasts of them"
        )
    return None


def _too_soon(last: date, today: date) -> str | None:
    if (last - today).days <= WARNED_AHEAD_DAYS:
        return None
    ask_from = last - timedelta(days=WARNED_AHEAD_DAYS)
    return (
        f"NWS warns at most {WARNED_AHEAD_DAYS} days ahead, so what is not in force yet says "
        f"nothing of this run; look again from {ask_from.isoformat()}"
    )


def _given_at(ctx: ScorerContext, args: dict[str, Any], day: date) -> datetime | None:
    """When the answer in hand was given (UTC), where the cache can say."""
    look = getattr(ctx.cache, "stored_at", None)
    stored = None if look is None else look(ALERTS_TOOL, args_hash(args), day.isoformat())
    return None if stored is None else datetime.fromisoformat(stored).replace(tzinfo=UTC)


def _old(ctx: ScorerContext, args: dict[str, Any], day: date) -> str | None:
    """Why the answer in hand is no all-clear, where it was given too long ago to be one.

    Offline nobody is asked again, so nothing says it is old but the hour on it. A replay has no
    now to be old by: `made_on` is `None` there.
    """
    said = past_its_age(ctx.cache, ALERTS_TOOL, args, day)
    if said is not None:
        return f"NWS did not answer again; its last word is from {said[:16]} UTC"
    if ctx.made_on is None or not ctx.cache.offline:
        return None
    given = _given_at(ctx, args, day)
    fresh = timedelta(minutes=FRESH_MINUTES[ALERTS_TOOL])
    now = ctx.again_at or ctx.made_at
    if given is None or (now is not None and now - given <= fresh):
        return None
    return (
        "made offline, so nobody was asked again: the answer from "
        f"{given:%Y-%m-%d %H:%M} UTC is too old to be an all-clear"
    )


def _today(route: Route, ctx: ScorerContext, given: datetime | None = None) -> date | None:
    """The day it is where the run is: by the moment of asking, or in a replay by the moment
    its answer was `given`. Never the plan's own day, and never the machine's while the moment
    is known: a server on UTC is in tomorrow while a runner in California sets off this evening.
    """
    from longrun.core.geo.solar import local_day

    if ctx.made_on is not None and ctx.made_at is None:
        return ctx.made_on
    moment = given if ctx.made_on is None else ctx.made_at
    if moment is None:
        return None
    first = route.points[0]
    return local_day(moment, first.lat, first.lon)


def route_alerts(
    route: Route, ctx: ScorerContext, day: date, until: date | None = None
) -> RouteAlerts:
    """Flood and fire-weather alerts on a line, for a run from `day` to `until` (scope 7.6).

    `unknown` says why an empty list is no all-clear. "Nothing is in force" and "nobody can know
    yet" are different claims, and what *is* in force is listed under either.

    An answer is held under the day of the run, and asked for again when it is half an hour
    old (`cache.FRESH_MINUTES`).
    """
    until = until or day
    today = _today(route, ctx)
    if today is not None and (why := _cannot_know(day, until, today)):
        return RouteAlerts(unknown=why)
    agent = user_agent()
    if agent is None:
        return RouteAlerts(
            unknown=f"{USER_AGENT_ENV_VAR} is not set; NWS requires a contact string"
        )

    headers = {"User-Agent": agent, "Accept": "application/geo+json"}
    args = alert_args()
    # Its own service, not `NWS_ROOT`: a gridpoint that answers 500 says nothing about whether
    # a flood warning is in force. A host that hangs costs one more timeout, no more.
    get = partial(ask, ctx, f"{NWS_ROOT}/alerts", partial(_get_alerts, headers))
    try:
        payload = fetch(ctx.cache, ALERTS_TOOL, args, day, get)
    except Exception as exc:  # noqa: BLE001 - reported, as every silence here is
        return RouteAlerts(unknown=_describe(exc))
    today = today or _today(route, ctx, _given_at(ctx, args, day))
    if today is not None and (why := _cannot_know(day, until, today)):
        return RouteAlerts(unknown=why)

    alerts = parse_alerts(payload)
    line = _Line(route)
    # One whose drawing cannot be read is placed by the zones it names, which are wider.
    drawn = [None if alert.shape is None else line.inside(alert.shape) for alert in alerts]
    placed = list(zip(alerts, drawn, strict=True))
    named = {zone.partition("/")[0] for a, spans in placed if spans is None for zone in a.zones}
    zones, unread = _zones_along(line, ctx, day, sorted(named | {LAND}), headers)
    on_line = []
    for alert, spans in placed:
        if spans is not None:
            if spans:
                on_line.append(replace(alert, zones=()))
        elif here := tuple(zone for zone in zones if zone in alert.zones):
            on_line.append(replace(alert, zones=here))
    old = _old(ctx, args, day)
    lost = sorted({a.event for a, spans in placed if spans is None and not a.zones})
    return RouteAlerts(
        alerts=sorted(on_line, key=lambda a: _severity_rank(a.severity)),
        zones=tuple(zones),
        unread=unread,
        unknown=old
        if old is not None
        else f"NWS does not say where it is in force: {', '.join(lost)}"
        if lost
        else None
        if today is None
        else _too_soon(until, today),
    )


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
    "ALERTS_TOOL",
    "ALERT_HORIZON_DAYS",
    "EVENT_TYPES",
    "SEVERITY_ORDER",
    "WANTED_EVENTS",
    "WARNED_AHEAD_DAYS",
    "Alert",
    "RouteAlerts",
    "Unread",
    "alert_args",
    "covers_day",
    "parse_alerts",
    "route_alerts",
    "window",
]
