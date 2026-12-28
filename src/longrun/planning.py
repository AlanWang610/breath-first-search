"""One plan, start to finish, for every surface that can ask for one (scope 3.9, 6.1).

`longrun plan`, `longrun repair`, the MCP `plan` and `repair` tools and `POST /api/plans`
each opened a cache, chose a router, built a costing model and ran the loop in a sequence of
their own. "Deliberately the same sequence" is what the API's copy said, and by M34 it had
neither the region's router nor a start window. So the sequence lives here once, and a
surface only turns its own input into `fields` and its own output into files or JSON.

Beside `runtime.py` and above `core/` for the same reason: this reads the environment, the
region registry and the clock on the wall, none of which `core/` may.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from datetime import date as date_type
from datetime import time as time_type
from pathlib import Path
from typing import TYPE_CHECKING, Any

from longrun.core.data.cache import (
    COORD_PRECISION,
    KEPT_DAYS,
    NEVER_KEPT,
    STATIC_DAY,
    CacheMiss,
    args_hash,
    peek,
)
from longrun.core.data.loads import not_the_same, stands_on
from longrun.core.data.replay import VERSION, Tape, again, described
from longrun.core.data.where import data_dir, no_regions
from longrun.core.models.context import (
    PLAN_MINUTES_MAX,
    PLAN_MINUTES_MIN,
    Budget,
    BudgetExceeded,
)
from longrun.core.models.geometry import LatLon, Route
from longrun.core.models.plan import SnapshotPins
from longrun.core.models.request import LockedRange, PlanRequest, TimeConstraints, TimeWindow
from longrun.core.pacing.curves import POPULATION_CURVES, PacingCurves, start_or_usual
from longrun.core.plan.edits import insert_via
from longrun.core.plan.jumps import moved, now_at
from longrun.core.plan.warnings import closed_first, next_day, of_names
from longrun.core.routing.base import NoRouteError, RouterUnavailable, RoutingError
from longrun.core.routing.cached import ROUTE_TOOL, stood_in
from longrun.core.routing.spurs import joiner, without_doubling, without_spurs
from longrun.core.scorers.evidence import unanswered
from longrun.regions.placing import Match, Named
from longrun.regions.stops import NamedStop, also_named, places_named, stop_taken, with_walks
from longrun.regions.stops import doubt as stop_doubt

if TYPE_CHECKING:  # pragma: no cover
    from longrun.agent.loop import CallSites, LoopOutcome
    from longrun.core.data.base import Cache
    from longrun.core.models.context import ScorerContext
    from longrun.core.models.plan import LooseStretch, Plan
    from longrun.core.models.profile import PreferenceProfile
    from longrun.core.plan.scratchpad import Scratchpad
    from longrun.core.preferences.standing import Standing
    from longrun.core.routing.custom_model import DrawnWith

#: The hour a plan is paced and scored at when nothing names one.
DEFAULT_START = "07:00"

#: The earliest start considered when only an arrive-by time was given.
EARLIEST_SWEPT = time_type(4, 0)

KM_PER_MILE = 1.609344

Report = Callable[[str], None]

#: Every key `build_request` reads. A surface that offers one offers it under this name, and
#: anything else is refused by name rather than ignored.
FIELDS = frozenset(
    {
        "from",
        "to",
        "via",
        "loop",
        "date",
        "start",
        "start_window",
        "arrive_by",
        "earliest_start",
        "total_budget",
        "target_km",
        "tolerance_pct",
        "avoid_names",
        "avoid_polygons",
        "overrides",
        "locked",
        "utc_offset_hours",
    }
)


#: The ones that hold several things. One on its own is a list of one.
LISTS = frozenset({"via", "locked", "avoid_names", "avoid_polygons"})


#: What a stored plan's request can be told to drop when the plan is improved again.
FORGETTABLE = frozenset(
    {
        "arrive_by",
        "avoid_names",
        "avoid_polygons",
        "earliest_start",
        "locked",
        "overrides",
        "target_km",
        "total_budget",
    }
)


class BadRequest(ValueError):
    """Something asked for cannot be read or cannot be true. Exit 2, or a 422."""


def one_vector(neutral: bool, avoid_high_stress: bool) -> None:
    """Refuse the two at once. The command, the API and the MCP tool each ask here."""
    if neutral and avoid_high_stress:
        raise BadRequest("neutral and avoid-high-stress ask for two vectors; give one")


def budget_for(minutes: Any = None) -> Budget:
    """What one plan may spend: scope 6.4's three minutes, or as long as a runner will wait.

    The one place `--minutes`, the page's field, the API's and the MCP tools' are read. The outside
    calls grow with the time, because a plan of 100 km from an empty cache used all 200 of them
    before it was through, and so do this machine's router's; both stay a hard cap, and the plan's
    manifest says each. A shorter plan keeps what three minutes have: what it draws and scores
    first costs the same however long it may go on.
    """
    from longrun.runtime import PLAN_LATENCY_BUDGET_S

    if minutes is None:
        return Budget(latency_budget_s=PLAN_LATENCY_BUDGET_S)
    try:
        asked = float("nan") if isinstance(minutes, bool) else float(minutes)
    except (TypeError, ValueError):
        asked = float("nan")
    given = f"{minutes:g}" if isinstance(minutes, float) else minutes
    if not PLAN_MINUTES_MIN <= asked <= PLAN_MINUTES_MAX:
        raise BadRequest(
            f"a plan may search for {PLAN_MINUTES_MIN:g} to {PLAN_MINUTES_MAX:g} minutes, "
            f"not {given}"
        )
    budget = Budget(latency_budget_s=asked * 60.0)
    share = max(1.0, asked * 60.0 / PLAN_LATENCY_BUDGET_S)
    budget.api_calls_max = round(budget.api_calls_max * share)
    budget.router_calls_max = round(budget.router_calls_max * share)
    return budget


@dataclass(frozen=True)
class Asked:
    """A request ready to run, the hour to pace it at, and what to tell the runner."""

    request: PlanRequest
    start_at: datetime
    notes: list[str] = field(default_factory=list)
    #: The notes that say a thing was read otherwise than it was written. These go on the
    #: sheet too: a terminal line is gone by the time somebody wonders at the finish time.
    read_as: list[str] = field(default_factory=list)
    #: Whether `start_at` stands although the request has a window to choose an hour from.
    hold_start: bool = False
    #: Where each stop is that was asked for by name (`Places.stops`).
    stops: dict[str, LatLon] = field(default_factory=dict)


@dataclass
class Where:
    """Where a plan reads its data and sends its routing: a property of the machine."""

    root: Path = field(default_factory=data_dir)
    offline: bool = False
    remote_rasters: bool = False
    router_url: str | None = None
    region: str | None = None
    snapshot: SnapshotPins = field(default_factory=SnapshotPins)


# --- reading what was asked -----------------------------------------------------


def build_request(
    fields: Mapping[str, Any],
    *,
    place: Callable[[str], LatLon] | None = None,
    route: Route | None = None,
    stored: PlanRequest | None = None,
    forget: Sequence[str] = (),
    curves: PacingCurves | None = None,
    settled: Sequence[str] = (),
) -> Asked:
    """`PlanRequest` from a surface's fields. `route` makes it repair mode.

    `stored` is the request behind a plan being improved again: what it locked, pinned,
    avoided and limited still holds, and a field given now replaces or adds to it. `forget`
    names the fields of it that no longer hold.

    `curves` are the runner's, for the hour they usually start: the default when nobody
    names one (scope 6.2). `settled` is what the sheet should say of how the fields were read,
    from whoever read them.

    Empty values are absent ones: a form posts `""` and a request file writes `null`, and
    neither is an answer.
    """
    unknown = sorted(str(key) for key in set(fields) - FIELDS)
    if unknown:
        raise BadRequest(f"unknown field(s): {', '.join(unknown)}")
    given = {k: v for k, v in fields.items() if v not in (None, "", [], {})}
    given |= {key: _listed(given[key], key) for key in LISTS & set(given)}
    if "overrides" in given:
        given["overrides"] = _overrides(given["overrides"])
    if stored is not None:
        given = _standing(stored, given, forget)
    elif forget:
        raise BadRequest("there is no stored plan here whose fields could be forgotten")
    where = place or read_point
    notes: list[str] = []
    read_as: list[str] = []

    day = _day(given.get("date"))
    window = read_window(given.get("start_window"))
    start_text = given.get("start")
    if window is not None and start_text is not None:
        notes.append(f"a start window was given, so the start time {start_text} is not used")
        start_text = None

    earliest = _moment(given.get("earliest_start"), day, "earliest_start")
    arrive_by = _moment(given.get("arrive_by"), day, "arrive_by")
    start_at = None if start_text is None else datetime.combine(day, _clock(start_text, "start"))
    if arrive_by is not None and _is_clock_only(given["arrive_by"]):
        reference = start_at or (datetime.combine(day, window.earliest) if window else None)
        if reference is not None and arrive_by <= reference:
            # "Start at 20:00, arrive by 02:00" is a night run, not a contradiction.
            arrive_by += timedelta(days=1)
            read_as.append(next_day(arrive_by))

    if start_at is None and window is None and arrive_by is not None:
        window = _window_before(arrive_by, earliest, day)
        notes.append(
            f"no start given: sweeping {window.earliest:%H:%M}-{window.latest:%H:%M} for one "
            f"that arrives by {arrive_by:%H:%M}"
        )
    elif window is not None and earliest is not None:
        if _is_clock_only(given["earliest_start"]):
            earliest = window.at(day, earliest.time())
        first, last = window.on(day)
        morning = earliest + timedelta(days=1)
        if (
            window.past_midnight
            and _is_clock_only(given["earliest_start"])
            and morning - last < first - earliest
        ):
            # 03:00 beside 22:00-02:00 is an hour after the night, not nineteen before it.
            earliest = morning
        if last < earliest:
            raise BadRequest("the start window ends before the earliest start")
        # One that is itself past midnight is left to be ranked as a limit: a window cut to
        # begin there would open on the next day.
        if first < earliest and earliest.date() == day:
            window = TimeWindow(earliest=earliest.time(), latest=window.latest)
    if start_at is None and window is None:
        usual, said = start_or_usual(None, curves or POPULATION_CURVES, DEFAULT_START)
        if said:
            notes.append(said)
        start_at = datetime.combine(day, _clock(usual, "start"))
        if earliest is not None and earliest > start_at:
            start_at = earliest
            notes.append(f"starting at the earliest start, {earliest:%H:%M}")

    target_km, tolerance_pct = _distance(given.get("target_km"), given.get("tolerance_pct"))
    points = _points(given, where) if route is None else _Points()
    added: list[LatLon] = []
    if route is not None and "via" in given:
        # With where the line begins, so that a name is looked for near it.
        begins = route.points[0]
        _, *added = _found([f"{begins.lat},{begins.lon}", *given["via"]], where)
    read_as += [*settled, *(place.doubts if isinstance(place, Places) else [])]

    try:
        request = PlanRequest(
            mode="generate" if route is None else "repair",
            date=day,
            start=points.start,
            end=points.end,
            via=points.via,
            loop=points.loop,
            # One or the other, never both: a runner who gave a window has not fixed an hour.
            start_time=start_at.time() if start_at is not None else None,
            start_window=window,
            target_distance_km=target_km,
            distance_tolerance_pct=tolerance_pct,
            utc_offset_hours=given.get("utc_offset_hours"),
            time_constraints=TimeConstraints(
                arrive_by=arrive_by,
                earliest_start=earliest,
                total_budget=_duration(given.get("total_budget")),
            ),
            avoid_names=[str(name) for name in given.get("avoid_names", [])],
            avoid_polygons=list(given.get("avoid_polygons", [])),
            locked=[_lock(each) for each in given.get("locked", [])],
            overrides=dict(given.get("overrides", {})),
        )
    except ValueError as exc:
        raise BadRequest(_first_message(exc)) from exc
    if stored is not None:
        request = request.model_copy(
            update={
                key: getattr(stored, key) for key in ("start", "end", "via", "shape_via", "loop")
            }
        )
    for point in added:
        # Where it falls along the line, as `edit via` puts it: the line has an order already.
        via, _ = insert_via(request.via, point, route)
        request = request.model_copy(update={"via": via})
    if points.loop and not points.via and target_km is None:
        raise BadRequest("a loop from one point needs a target distance, or points to pass")

    if window is not None:
        start_at = datetime.combine(day, window.earliest)
    assert start_at is not None
    stops = place.stops if isinstance(place, Places) else {}
    return Asked(request, start_at, [*read_as, *notes], read_as, stops=stops)


def _standing(
    stored: PlanRequest, given: Mapping[str, Any], forget: Sequence[str] = ()
) -> dict[str, Any]:
    """`given` over what a stored request already asked for, under the same names."""
    unknown = sorted(set(forget) - FORGETTABLE)
    if unknown:
        raise BadRequest(
            f"cannot forget {', '.join(unknown)}; one of {', '.join(sorted(FORGETTABLE))}"
        )
    if forget:
        from longrun.core.routing.avoid import named_area

        limits = stored.time_constraints.model_copy(
            update={k: None for k in ("arrive_by", "earliest_start", "total_budget") if k in forget}
        )
        blank: dict[str, Any] = {key: [] for key in LISTS & set(forget)}
        if "overrides" in forget:
            blank["overrides"] = {}
        if "target_km" in forget:
            blank["target_distance_km"] = None
        if names := {"avoid_names", "avoid_polygons"} & set(forget):
            # A place given by name is kept as its ground (`with_places`), and goes with the names.
            blank["avoid_polygons"] = [
                area
                for area in stored.avoid_polygons
                if ("avoid_names" if named_area(area) else "avoid_polygons") not in names
            ]
        stored = stored.model_copy(update={"time_constraints": limits, **blank})
    limits = stored.time_constraints
    out: dict[str, Any] = {
        "date": stored.date,
        "utc_offset_hours": stored.utc_offset_hours,
        "target_km": stored.target_distance_km,
        "tolerance_pct": stored.distance_tolerance_pct,
        "total_budget": limits.total_budget,
        "overrides": stored.overrides,
    }
    if "date" not in given:
        # Absolute times belong to the day they were given for.
        out |= {"arrive_by": limits.arrive_by, "earliest_start": limits.earliest_start}
    if not {"start", "start_window"} & set(given):
        out |= {"start": stored.start_time, "start_window": stored.start_window}
    out = {k: v for k, v in out.items() if v not in (None, {})} | dict(given)
    out["overrides"] = {**stored.overrides, **given.get("overrides", {})}
    for key, held in (
        ("locked", stored.locked),
        ("avoid_names", stored.avoid_names),
        ("avoid_polygons", stored.avoid_polygons),
    ):
        out[key] = [*held, *given.get(key, [])]
    return {k: v for k, v in out.items() if v not in ([], {})}


def read_line(
    path: Path, budget: Budget | None = None
) -> tuple[Route, PlanRequest | None, list[LooseStretch], list[str]]:
    """A line to improve: a GPX, or a stored `plan.json` with the request behind it, where a
    chosen stretch jumps to its line, and what it warned of the names it was asked for by.

    A lock set on a stored plan (`edit lock`, `lock_segment`) had nothing to protect it from:
    no command ever ran the loop on that plan again. `repair plan.json` is that command.

    A line a router drew comes back with the ways it was drawn on, which the file leaves out.
    Without them it is one a runner supplied, whose hard flags are asked about (ADR 0096).

    What a stored plan looked up by name goes on `budget`, for the plan made of it to say too.
    """
    from longrun.core.data.geocode import lookups_in
    from longrun.core.geo.gpx import GpxError, gpx_read
    from longrun.core.models.plan import Plan
    from longrun.core.plan.ways import with_way_ids

    if path.suffix.lower() != ".json":
        try:
            return gpx_read(path, route_id=path.stem), None, [], []
        except GpxError as exc:
            raise BadRequest(str(exc)) from exc
    try:
        plan = Plan.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BadRequest(f"{path} is not a stored plan: {exc}") from exc
    if budget is not None:
        budget.looked_up += lookups_in(plan.coverage)
    return with_way_ids(plan).route, plan.request, plan.loose, of_names(plan.warnings)


def read_point(text: str) -> LatLon:
    """`lat,lon`, and nothing else: what a surface with no geocoder can read."""
    lat, comma, lon = str(text).partition(",")
    try:
        if not comma:
            raise ValueError
        return LatLon(lat=float(lat), lon=float(lon))
    except ValueError as exc:
        raise BadRequest(f"could not read {text!r}; expected lat,lon") from exc


@dataclass
class _Points:
    start: LatLon | None = None
    end: LatLon | None = None
    via: list[LatLon] = field(default_factory=list)
    loop: bool = False


def _points(given: Mapping[str, Any], place: Callable[[str], LatLon]) -> _Points:
    if "from" not in given:
        raise BadRequest("give a start: --from, or a `from` key")
    texts = [str(each) for each in (given["from"], *given.get("via", []))]
    texts += [str(given["to"])] if "to" in given else []
    found = _found(texts, place)
    end = found.pop() if "to" in given else None
    start, *via = found
    loop = bool(given.get("loop"))
    if loop and end is not None and end != start:
        raise BadRequest("a loop ends where it starts; give a loop or an end, not both")
    if end is None:
        if not loop and not via:
            raise BadRequest("give an end (--to), points to loop through (--via), or --loop")
        # Points to pass and no destination is a loop back to the start, which is the
        # commonest long-run shape and the one a `--to` would be an odd way to express.
        end = start
    return _Points(start, end, via, loop=end == start)


def _found(texts: Sequence[Any], place: Callable[[str], LatLon]) -> list[LatLon]:
    asked = [str(text) for text in texts]
    return place.together(asked) if isinstance(place, Places) else [place(text) for text in asked]


def _day(value: Any) -> date_type:
    if value is None:
        raise BadRequest("give a date: --date, or a `date` key")
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date_type):
        return value
    try:
        return date_type.fromisoformat(str(value).strip())
    except ValueError as exc:
        raise BadRequest(f"could not read the date {value!r}; expected YYYY-MM-DD") from exc


def _clock(value: Any, label: str) -> time_type:
    if isinstance(value, time_type):
        return value
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 24 * 60:
        # YAML 1.1 reads an unquoted `17:30` as the base-60 integer 1050.
        return time_type(value // 60, value % 60)
    match = re.fullmatch(r"\s*(\d{1,2})(?::(\d{2}))?(?::\d{2})?\s*", str(value))
    try:
        if match is None:
            raise ValueError
        return time_type(int(match[1]), int(match[2] or 0))
    except ValueError as exc:
        raise BadRequest(f"could not read {label} {value!r}; expected HH:MM") from exc


def _is_clock_only(value: Any) -> bool:
    return not isinstance(value, datetime) and len(str(value).strip()) < 10


def _moment(value: Any, day: date_type, label: str) -> datetime | None:
    """`HH:MM` on the run's day, or a full local date and time."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=None)
    if _is_clock_only(value):
        return datetime.combine(day, _clock(value, label))
    try:
        moment = datetime.fromisoformat(str(value).strip())
    except ValueError as exc:
        raise BadRequest(
            f"could not read {label} {value!r}; expected HH:MM or YYYY-MM-DDTHH:MM"
        ) from exc
    if moment.tzinfo is not None:
        raise BadRequest(f"{label} is local time where the run is; leave off the UTC offset")
    return moment


def read_window(value: Any) -> TimeWindow | None:
    """`HH:MM-HH:MM`, or a mapping of `earliest` and `latest`.

    None when nobody gave one, rather than a whole day: "I have not fixed an hour" and "any
    hour" are different requests.
    """
    if value is None or isinstance(value, TimeWindow):
        return value
    if value == "":
        return None
    if isinstance(value, Mapping):
        earliest, latest = value.get("earliest"), value.get("latest")
    else:
        earliest, _, latest = str(value).partition("-")
    if not earliest or not latest:
        raise BadRequest(f"could not read start_window {value!r}; expected HH:MM-HH:MM")
    try:
        return TimeWindow(
            earliest=_clock(earliest, "start_window"), latest=_clock(latest, "start_window")
        )
    except BadRequest:
        raise
    except ValueError as exc:
        raise BadRequest(_first_message(exc)) from exc


def _window_before(arrive_by: datetime, earliest: datetime | None, day: date_type) -> TimeWindow:
    """The hours worth sweeping when a runner said only when they must be back."""
    latest = arrive_by.time() if arrive_by.date() == day else time_type(23, 30)
    if earliest is not None and earliest.date() == day:
        first = earliest.time()
    else:
        first = EARLIEST_SWEPT if latest > EARLIEST_SWEPT else time_type(0, 0)
    if arrive_by.date() < day or latest <= first:
        raise BadRequest("there is no start on that day that arrives by then")
    return TimeWindow(earliest=first, latest=latest)


def _duration(value: Any) -> timedelta | None:
    """`5:30`, `5h30m`, `330m`, or a number of minutes."""
    if value is None or isinstance(value, timedelta):
        return value
    text = str(value).strip().lower()
    match = re.fullmatch(r"(\d+):(\d{2})", text)
    if match:
        found = timedelta(hours=int(match[1]), minutes=int(match[2]))
    elif re.fullmatch(r"\d+(\.\d+)?", text):
        found = timedelta(minutes=float(text))
    else:
        match = re.fullmatch(r"(?:(\d+(?:\.\d+)?)\s*h)?\s*(?:(\d+)\s*m(?:in)?)?", text)
        if match is None or not (match[1] or match[2]):
            raise BadRequest(f"could not read total_budget {value!r}; expected H:MM")
        found = timedelta(hours=float(match[1] or 0), minutes=int(match[2] or 0))
    if found <= timedelta(0):
        raise BadRequest("total_budget must be more than nothing")
    return found


def _distance(value: Any, tolerance: Any) -> tuple[float | None, float]:
    """`(km, tolerance %)` from a number, `30km`, `20mi`, or a range like `28-32`.

    A range is its middle and half its width, which is what a target with a tolerance is.
    """
    default = PlanRequest.model_fields["distance_tolerance_pct"].default
    try:
        pct = default if tolerance is None else float(tolerance)
    except ValueError as exc:
        raise BadRequest(f"could not read tolerance_pct {tolerance!r}") from exc
    if value is None:
        return None, pct
    number = r"(\d+(?:\.\d+)?)"
    match = re.fullmatch(
        rf"\s*{number}\s*(?:-\s*{number}\s*)?(km|k|mi|miles?)?\s*", str(value).lower()
    )
    if match is None:
        raise BadRequest(f"could not read target_km {value!r}; expected 30, 28-32 or 20mi")
    scale = KM_PER_MILE if (match[3] or "").startswith("mi") else 1.0
    low = float(match[1]) * scale
    if match[2] is None:
        return low, pct
    high = float(match[2]) * scale
    if high < low or low <= 0:
        raise BadRequest(f"the distance range {value!r} runs backwards or starts at nothing")
    middle = (low + high) / 2
    return round(middle, 3), round((high - low) / 2 / middle * 100.0, 3)


def _lock(value: Any) -> LockedRange:
    """`3000-4500` in metres along the line, or a mapping."""
    if isinstance(value, LockedRange):
        return value
    if isinstance(value, Mapping):
        return LockedRange.model_validate(dict(value))
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)\s*", str(value))
    if match is None:
        raise BadRequest(f"could not read the lock {value!r}; expected START-END in metres")
    return LockedRange(start_m=float(match[1]), end_m=float(match[2]), reason="asked for")


def _listed(value: Any, key: str) -> list[Any]:
    """A list, or the one thing given where a list was wanted.

    `avoid_names: Ward Parkway` in a request file was read letter by letter: eight lookups for
    'W', 'a', 'r' and 'd', and Ward Parkway not avoided.
    """
    items = list(value) if isinstance(value, list | tuple) else [value]
    if key in ("via", "avoid_names"):
        for item in items:
            if not isinstance(item, str | int | float) or not str(item).strip():
                raise BadRequest(f"could not read {item!r} in {key}; expected a name or a place")
    return items


def _overrides(given: Any) -> dict[str, Any]:
    """`{"traffic_tolerance": 1, "sun.hot": -1}`: preferences for this run only (scope 6.3).

    A dotted key is one part of an entry whose value has parts, and the loop fills in the
    rest from the profile. An unknown name is refused here, where a typo can still be
    corrected; a value below a safety floor is refused by the loop and noted on the sheet.
    """
    from longrun.core.models.profile import PreferenceProfile

    if not isinstance(given, Mapping):
        raise BadRequest(f"could not read overrides {given!r}; expected `preference: value` pairs")
    # The other three are not preferences a runner states for a day: the file's version, and
    # two things fitted from data.
    known = set(PreferenceProfile.model_fields) - {"version", "pacing", "routing"}
    out = {str(k).strip(): _scalar(v) for k, v in given.items()}
    unknown = sorted(k for k in out if k.partition(".")[0] not in known)
    if unknown:
        raise BadRequest(
            f"no preference named {', '.join(unknown)}; known: {', '.join(sorted(known))}"
        )
    return out


def _scalar(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    import yaml

    try:
        return yaml.safe_load(value)
    except yaml.YAMLError as exc:
        raise BadRequest(f"could not read the override value {value!r}") from exc


def parse_overrides(pairs: Sequence[str]) -> dict[str, Any]:
    """`--set key=value`, repeated."""
    out: dict[str, Any] = {}
    for pair in pairs:
        key, equals, value = pair.partition("=")
        if not equals or not key.strip():
            raise BadRequest(f"could not read --set {pair!r}; expected key=value")
        out[key.strip()] = _scalar(value.strip())
    return out


def _first_message(exc: Exception) -> str:
    """Pydantic's first complaint in its own words, without the report around it."""
    errors = getattr(exc, "errors", None)
    if errors is None:
        return str(exc)
    first = errors()[0]
    where = ".".join(str(part) for part in first.get("loc", ()))
    text = str(first.get("msg", exc)).removeprefix("Value error, ")
    return f"{where}: {text}" if where else text


# --- places ------------------------------------------------------------------------


class Places:
    """Turns what a runner typed into points: `lat,lon`, `stop:NAME`, or a place's name.

    Scope 6.1 lets a run start or end at a transit stop. A stop is looked for in the loaded
    feeds and not geocoded, because "Diridon" to a geocoder is an avenue.

    All of a request at once, since one run is in one region and the other points say which
    (`regions.placing`, ADR 0123). `doubts` is what was settled and could have been otherwise,
    for the sheet.
    """

    def __init__(self, where: Where, cache: Cache, budget: Budget, report: Report) -> None:
        self.where, self.cache, self.budget, self.report = where, cache, budget, report
        self.doubts: list[str] = []
        #: The stops a name was taken for, as they are on `budget.looked_up`, and where each is.
        self.stops: dict[str, LatLon] = {}
        self._stops: dict[str, list[NamedStop]] = {}

    def __call__(self, text: str) -> LatLon:
        return self.together([text])[0]

    def together(self, texts: Sequence[str]) -> list[LatLon]:
        """A point for each of `texts`, whatever order they are given in."""
        from longrun.agent.sentence import resolve_names
        from longrun.regions.routers import region_for, region_specs

        specs = region_specs()
        placed: dict[str, LatLon] = {}
        stops: dict[str, str] = {}
        names: list[str] = []
        for text in dict.fromkeys(texts):
            if re.fullmatch(r"\s*-?\d+(\.\d+)?\s*,\s*-?\d+(\.\d+)?\s*", text):
                placed[text] = read_point(text)
            elif text.lower().startswith("stop:"):
                stops[text] = text.partition(":")[2].strip()
            else:
                names.append(text)
        held = [region_for([point], specs).candidates for point in placed.values()]
        fixed = [regions for regions in held if regions]
        if self.where.region in specs:
            fixed = [[self.where.region]]

        # A coordinate is where it is, so a stop is not looked for in any other region.
        near = [r for r in sorted({r for each in fixed for r in each} or specs) if r in specs]
        named = {text: self._named_stop(name, near, specs) for text, name in stops.items()}
        for text, each in named.items():
            if not each.by_region:
                raise BadRequest(self._no_stop(stops[text], near, specs))
        found, choice = resolve_names(names, self, specs, fixed=fixed, stops=list(named.values()))
        for resolved in found:
            if resolved.point is None:
                raise BadRequest(
                    f"could not place {resolved.name!r}: {resolved.note}. Give lat,lon, "
                    "stop:NAME, or another name"
                )
            placed[resolved.name] = resolved.point
            at = f"{resolved.point.lat:.5f},{resolved.point.lon:.5f}"
            caveat = f" - {resolved.note}" if resolved.note else ""
            self.report(f"{resolved.name!r} -> {at} ({resolved.place}){caveat}")
            if resolved.doubt:
                self.doubts.append(resolved.doubt)

        # Those with one place to be go first, and each of the rest is the nearest to what is
        # placed. Not in the order asked for, which would change what is nearest.
        def ways(text: str) -> tuple[int, str]:
            return named[text].by_region[choice.region].order, text  # type: ignore[index]

        for text, each in named.items():
            if choice.region not in each.by_region:
                raise BadRequest(self._no_stop(stops[text], [str(choice.region)], specs))
        for text in sorted(named, key=ways, reverse=True):
            name, there = stops[text], self._stops[str(choice.region)]
            ranked = places_named(name, there, list(placed.values()))
            best, also = ranked[0], also_named(ranked)
            placed[text] = self.stops[name] = best.at
            more = f"; {also}" if also else ""
            self.report(f"stop {name!r} -> {best}{more}")
            self.budget.looked_up.append(stop_taken(name, f"{best}{more}"))
            used = replace(
                named[text].by_region[str(choice.region)], label=best.label, point=best.at
            )
            if doubt := choice.doubt(named[text], used):
                self.doubts.append(doubt)
            if guessed := stop_doubt(name, ranked):
                self.doubts.append(guessed)
        return [placed[text] for text in texts]

    def _named_stop(self, name: str, regions: Sequence[str], specs: Mapping[str, Any]) -> Named:
        """The best of a name in each region that has it. Of regions alike, the one with the most
        stops of that name comes first."""
        found = {}
        for region in regions:
            if region not in self._stops:
                self._stops[region] = self._stops_near(_area(specs[region]))
            ranked = places_named(name, self._stops[region])
            if ranked:
                best = ranked[0]
                alike = sum(p.held for p in ranked if p.standing == best.standing)
                found[region] = Match(best.label, best.at, best.standing, -alike)
        return Named(name, found)

    def _no_stop(self, name: str, looked: Sequence[str], specs: Mapping[str, Any]) -> str:
        """That there is none where the run is, and where there is one."""
        if not specs:
            return f"stop {name!r} was looked for nowhere: no region file was read ({no_regions()})"
        # A feed runs on past the region it was loaded for, and its stops out there are not read.
        within = f"inside {', '.join(looked)}" if looked else "in the loaded feeds"
        rest = [region for region in sorted(specs) if region not in looked]
        elsewhere = self._named_stop(name, rest, specs).by_region
        there = "; ".join(f"{match.label} in {region}" for region, match in elsewhere.items())
        return f"no transit stop named {name!r} {within}" + (f". There is {there}" if there else "")

    def _stops_near(self, area: tuple[Any, Route]) -> list[NamedStop]:
        from longrun.core.data.file_store import LayerNotFound
        from longrun.core.models.geometry import BBox, Corridor
        from longrun.core.preferences.store import load_defaults
        from longrun.core.scorers.transit import STOPS_LAYER
        from longrun.runtime import open_context

        shape, route = area
        west, south, east, north = shape.bounds
        window = Corridor(
            route_id=route.id,
            buffer_m=0.0,
            bbox=BBox(min_lat=south, min_lon=west, max_lat=north, max_lon=east),
        )
        with open_context(
            route=route,
            root=self.where.root,
            snapshot=self.where.snapshot,
            start_at=datetime(2000, 1, 1),
            profile=load_defaults(),
            offline=self.where.offline,
            cache=self.cache,  # type: ignore[arg-type]
            budget=self.budget,
        ) as ctx:
            try:
                frame = ctx.layers.points_in_corridor(window, [], layer=STOPS_LAYER)
            except (LayerNotFound, FileNotFoundError):
                return []
            if "name" not in frame.columns:
                return []
            rows = [row for row in frame.to_dict("records") if row["name"]]
            keys = [str(row.get("stop_key") or "") for row in rows]
            stations = {} if ctx.timetable is None else ctx.timetable.stations(keys)
        return [
            NamedStop.of(row, key, *stations.get(key, (key, "")))
            for row, key in zip(rows, keys, strict=True)
        ]


def _area(spec: Any) -> tuple[Any, Route]:
    """A region as its outline, and a line inside it to open a context on."""
    shape = spec.shape()
    middle = shape.representative_point()
    return shape, sketch([LatLon(lat=middle.y, lon=middle.x)])


def best_stop(
    name: str, stops: Sequence[NamedStop | tuple[str, LatLon]], near: Sequence[LatLon] = ()
) -> tuple[str, LatLon] | None:
    """The stop a name most likely means, and where it is (`regions.stops`)."""
    ranked = places_named(name, stops, near)
    return (ranked[0].label, ranked[0].at) if ranked else None


def sketch(points: Sequence[LatLon]) -> Route:
    """A line through some points, to open a context around before the real one is drawn.

    Never scored. It says which part of the world the plan is in, and nothing else.
    """
    from longrun.core.geo.gpx import normalize

    raw: list[tuple[float, float, float | None]] = [(p.lat, p.lon, None) for p in points]
    line = normalize(raw)
    if len(line) < 2:
        line = normalize([raw[0], (raw[0][0] + 0.001, raw[0][1], None)])
    return Route(id="sketch", points=line)


# --- running it --------------------------------------------------------------------


@dataclass(frozen=True)
class Ran:
    """A finished run: the loop's outcome, and how to score another line the same way."""

    outcome: LoopOutcome
    drawn_with: DrawnWith | None = None
    alternatives: list[LoopOutcome] = field(default_factory=list)


def already_there(path: Path, route: Route | None) -> Plan | None:
    """The plan a repair is about to replace, when it is over some of the same ground.

    Scoring a line again into its own folder is a refresh by another name, and what could not
    be measured this time is kept from it (ADR 0092). Of the same ground and not only the same
    line: a repair stores the line its rounds left, so running it again on the runner's file
    starts from another one. A plan somewhere else has nothing to say of this one, and
    `store_plan` keeps it as an earlier version either way.
    """
    from longrun.core.geo.unmoved import unmoved_pieces
    from longrun.core.models.plan import Plan

    if route is None:
        return None
    try:
        stored = Plan.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return stored if unmoved_pieces(stored.route, route) else None


def run_repair(
    line: Path,
    fields: Mapping[str, Any],
    where: Where,
    *,
    cache_path: Path | None,
    budget: Budget,
    profile: PreferenceProfile,
    out: Path | None,
    forget: Sequence[str] = (),
    start_at: datetime | None = None,
    rounds: int | None = None,
    neutral: bool = False,
    must_improve: bool = False,
    standing: Standing | None = None,
    report: Report = lambda line: None,
) -> Ran:
    """Repair the GPX or stored plan at `line` (scope 6.1), for every surface that can ask for it.

    `fields` are read over the request of a stored plan, and `out` is the plan file this one will
    be written to, if any. `start_at` is an hour to keep, where there is a window to choose from.
    Writing what comes of it is the caller's.
    """
    from longrun.runtime import runners_cache

    route, stored, loose, told = read_line(line, budget)
    with runners_cache(cache_path, offline=where.offline, root=where.root) as cache:
        asked = build_request(
            fields,
            place=Places(where, cache, budget, report),
            route=route,
            stored=stored,
            forget=forget,
            curves=profile.pacing.value,
        )
        # Its ends come as places now, and nobody would say again what they were taken for.
        asked.read_as[:] = dict.fromkeys([*told, *asked.read_as])
        if start_at is not None:
            asked = replace(asked, start_at=start_at, hold_start=True)
        return run_plan(
            asked,
            where,
            cache=cache,
            budget=budget,
            profile=profile,
            route=route,
            over=None if out is None else already_there(out, route),
            loose=loose,
            rounds=rounds,
            neutral=neutral,
            must_improve=must_improve,
            standing=standing,
            report=report,
        )


def run_plan(
    asked: Asked,
    where: Where,
    *,
    cache: Any,
    budget: Budget,
    profile: PreferenceProfile,
    route: Route | None = None,
    over: Plan | None = None,
    rounds: int | None = None,
    neutral: bool = False,
    avoid_high_stress: bool = False,
    standing: Standing | None = None,
    alternatives: int = 0,
    must_improve: bool = False,
    sites: CallSites | None = None,
    report: Report = lambda line: None,
    loose: Sequence[LooseStretch] = (),
) -> Ran:
    """Draw (or take) a line, run scope 8.1 on it, and return what came of it.

    Raises what stopped a plan from existing: `RouterUnavailable`, `NoRouteError` naming the
    pair, `BudgetExceeded` before the first line was drawn, or `CacheMiss`. Anything short of that
    is a plan with a note on it.

    `over` is the stored plan `route` is scored again in place of (`already_there`). `loose` is
    where `route` jumps to a stretch the runner chose, said for as long as the line still does.
    `must_improve` makes a line no router can be asked about a `RouterUnavailable`, where it is
    otherwise scored as given.

    Offline, from a runner's own cache, this is the plan the same request made online: what its
    clock and its refusals decided is followed (`data.replay`). Where that cannot be done the plan
    fails with a `CacheMiss` that says why, and never comes out as another line (ADR 0116). One
    that failed online fails with what stopped it then.
    """
    from longrun.regions.routers import explain, resolve
    from longrun.runtime import PLAN_LATENCY_BUDGET_S, is_dated, is_replay

    if is_replay(where.root, True) and not is_dated(cache, where.root, True):
        # A recording, or the making of one. It is followed by its answers alone, and is loud.
        tape = None
    elif where.offline or cache.offline:
        cache.own = True
        tape = None  # until it is known which plan this is
    else:
        tape = Tape()
    if not loose and route is not None and over is not None and over.loose:
        # Its own GPX, handed back without what the plan knows of it.
        loose = moved(over.loose, now_at(over.route, route))
    given = _Given(
        rounds,
        neutral,
        avoid_high_stress,
        alternatives,
        _on_disk(profile, standing),
        None if budget.latency_budget_s == PLAN_LATENCY_BUDGET_S else budget.latency_budget_s,
    )
    try:
        return _run_plan(
            asked,
            where,
            cache=cache,
            budget=budget,
            profile=profile,
            route=route,
            over=over,
            given=given,
            standing=standing,
            sites=sites,
            report=report,
            tape=tape,
            loose=loose,
            must_improve=must_improve,
        )
    except (RoutingError, BudgetExceeded) as exc:
        if tape is not None:
            _keep_failure(cache, tape, exc, given)
        if isinstance(exc, RoutingError) and not where.router_url:
            # After it is kept: what a folder lacks today is not what stopped the plan.
            explain(exc, resolve(_placed(asked.request, route), region=where.region))
        raise
    finally:
        cache.tape = budget.tape = None
        if trouble := getattr(cache, "trouble", None):
            report(trouble)


@dataclass(frozen=True)
class _Given:
    """What a plan was asked for beside its request, and what it was scored by."""

    rounds: int | None
    neutral: bool
    avoid_high_stress: bool
    alternatives: int
    #: The profile and what stands beside it, as one hash.
    judged_by: str
    #: How long it was given, where that is not the usual time.
    seconds: float | None = None


def _on_disk(profile: PreferenceProfile, standing: Standing | None) -> str:
    from longrun.core.preferences.standing import load_standing

    stands = load_standing() if standing is None else standing
    return args_hash([profile.model_dump(mode="json"), repr(stands)])


def _run_plan(
    asked: Asked,
    where: Where,
    *,
    cache: Any,
    budget: Budget,
    profile: PreferenceProfile,
    route: Route | None,
    over: Plan | None,
    given: _Given,
    standing: Standing | None,
    sites: CallSites | None,
    report: Report,
    tape: Tape | None,
    loose: Sequence[LooseStretch],
    must_improve: bool,
) -> Ran:
    from longrun.agent.loop import (
        MAX_ROUNDS,
        apply_each_override,
        call_sites_from_env,
        plan_route,
    )
    from longrun.core.routing.custom_model import costing, drawn_with, on_graph
    from longrun.core.routing.hills import CheckedHills
    from longrun.runtime import is_dated, is_replay, open_context, pin_snapshot

    request = asked.request
    rounds = MAX_ROUNDS if given.rounds is None else given.rounds
    neutral, avoid_high_stress = given.neutral, given.avoid_high_stress
    alternatives = given.alternatives
    for note in asked.notes:
        report(note)
    asked_points = _placed(request, None)
    line = route if route is not None else sketch(asked_points)
    placed = _placed(request, route)

    where = replace(where, snapshot=where.snapshot.model_copy(deep=True))
    wants_router = route is None or rounds > 0
    replay = is_replay(where.root, where.offline)
    chosen, unrouted = (
        _router_for(where, placed, required=route is None) if wants_router else (None, None)
    )
    if chosen is not None and chosen.region and where.snapshot.region is None:
        where.snapshot.region = chosen.region
    where.snapshot = pin_snapshot(where.snapshot, placed, where.root)

    plan_args = _plan_args(request, route, given, where)
    if asked.hold_start:
        plan_args["start_at"] = asked.start_at.isoformat()
    offline = where.offline or cache.offline
    own = is_dated(cache, where.root, offline)
    if offline and own:
        tape, why = _plan_to_follow(cache, plan_args, placed, where, given)
        if tape is not None and (failed := tape["failed"]) is not None:
            report(f"offline: at {tape.made_at:%Y-%m-%d %H:%M} UTC this plan could not be made")
            raise again(failed)
        if tape is not None:
            unrouted = tape["unrouted"]
            chosen = None if unrouted is not None else chosen
        elif route is None or (chosen is not None and _was_drawn(cache, placed)):
            raise _cannot_follow(plan_args, why, cache)
        elif chosen is not None:
            # The runner's own line is here, and nobody ever saw a better one made of it.
            chosen, unrouted = None, f"offline, and {why}"
    elif tape is not None:
        tape.of = plan_args
    cache.tape = budget.tape = tape
    if unrouted is not None and must_improve:
        raise RouterUnavailable(f"{unrouted}, so there is no other way to be had")
    if unrouted is not None:
        # On the sheet and not only on the terminal: a line nobody tried to improve and one
        # that could not be improved are different plans.
        budget.note(f"scored as given, not improved: {unrouted}")
        report(budget.degradation[-1])

    # The model is a function of the profile, so it is built from the profile this run uses:
    # an override that changed the scores and not the costing would draw one runner's line
    # and judge it as another's.
    effective, _ = apply_each_override(profile, request.overrides)
    drawn = drawn_with(effective, neutral=neutral, avoid_high_stress=avoid_high_stress)

    router: Any = None
    if chosen is not None:
        from longrun.core.routing import cached, graphhopper

        router = cached.CachedRouter(
            graphhopper.GraphHopperRouter(chosen.url),
            cache,
            budget,
            # A route is a function of the graph it was drawn on, and scope 13 rebuilds
            # that. Two graphs must not share a cache key.
            graph=where.snapshot.graph_identity,
        )
        try:
            drawn = on_graph(drawn, effective, router)
        except (RouterUnavailable, BudgetExceeded):
            # A line to be drawn needs the answer. One that is here already does without.
            if route is None:
                raise
        except CacheMiss as miss:
            raise _not_kept(miss, cache, placed, where, replay) from miss
        if route is None:
            report(f"routing {len(asked_points)} point(s) through {chosen.note}")
            report(f"drawn with {drawn.text}")
        else:
            report(f"improving through {chosen.note}")
    model = costing(drawn, effective)
    # Every line below is drawn through this, so none buys a gentler hill with traffic.
    checked = None if router is None else CheckedHills(router, drawn, effective)

    with open_context(
        route=line,
        root=where.root,
        snapshot=where.snapshot,
        start_at=asked.start_at,
        profile=profile,
        offline=where.offline,
        remote_rasters=where.remote_rasters,
        utc_offset=request.utc_offset_hours,
        start_window=request.start_window,
        cache=cache,
        budget=budget,
        standing=standing,
    ) as ctx:
        if router is not None and not replay:
            ctx.matcher = router  # the one this run named, if it named one
        if tape is not None and tape.following:
            ctx.again_at, ctx.made_at = ctx.made_at, tape.made_at
            ctx.made_on = date_type.fromisoformat(tape["made_on"])
            # Before the first question: which layer changed says more than which answer that
            # it led to is not kept.
            _check_map(tape, ctx, plan_args)
        shared: dict[str, Any] = {
            "start_at": asked.start_at,
            "router": checked,
            "profile": profile,
            "custom_model": model,
            "drawn_with": drawn if route is None else None,
            "sites": sites if sites is not None else call_sites_from_env(budget),
            "report": report,
        }
        try:
            outcome = plan_route(
                request,
                ctx,
                route=route,
                snapshot=where.snapshot,
                max_rounds=rounds,
                keep_line=route is not None,
                hold_start=asked.hold_start,
                over=over,
                loose=loose,
                **shared,
            )
        except CacheMiss as miss:
            raise _not_kept(miss, cache, placed, where, replay) from miss
        if tape is not None and tape.following:
            _check_followed(tape, outcome.plan, plan_args, ctx)
        if not offline and router is not None:
            cache.put(MAP_TOOL, args_hash(_map_args(placed)), STATIC_DAY, _map_named(where))
        if outcome.error is not None:
            raise outcome.error
        if outcome.plan is None:  # pragma: no cover - a failed loop says why
            raise RuntimeError("no plan was produced")
        outcome.plan.warnings[:] = closed_first([*asked.read_as, *outcome.plan.warnings])
        report(f"routed {outcome.plan.route.length_m / 1000:.2f} km")
        if held := stood_in(budget):
            report(held)

        settled = outcome.plan.manifest.drawn_with
        if settled is not None and settled != drawn:
            drawn = settled
            report(f"drawn with {drawn.text}")

        others: list[LoopOutcome] = []
        if alternatives > 0 and checked is not None:
            lines: list[Route] = []
            if request.loop or request.via:
                # Asked for two ends, the router draws between them: a loop has one, and a
                # line it drew past a via point is not the run that was asked for.
                why = "the router's other lines run between two ends" + (
                    ", and a loop has one" if request.loop else " and would miss the via points"
                )
            else:
                # `max_paths` is a total, not an extra: GraphHopper returns the primary path
                # first, so asking for one more and skipping it is what makes them alternatives.
                why = "the router has no other line between these ends"
                try:
                    lines = checked.alternatives(
                        outcome.plan.route,
                        None,
                        k=alternatives + 1,
                        avoid_polygons=outcome.scratchpad.policy.areas,
                        custom_model=outcome.scratchpad.policy.costing(),
                    )[1:]
                except BudgetExceeded as exc:
                    why = str(exc)
            if not lines:
                outcome.plan.warnings.append(f"No alternatives were drawn: {why}.")
            else:
                # An empty answer is also what a refusal looks like: with via points, or over
                # 80 km of a busy graph, the search for alternatives does not finish.
                if len(lines) < alternatives:
                    note = f"the router offered {len(lines)} of {alternatives} alternatives"
                    outcome.plan.manifest.degradation.append(note)
                    report(note)
            if shared["drawn_with"] is not None:
                shared["drawn_with"] = checked.settled(drawn)
            wanted = _places_wanted(outcome.scratchpad)
            policy = outcome.scratchpad.policy
            join = joiner(checked, policy.areas, policy.costing())
            shared["report"] = lambda line: None
            for number, line in enumerate(lines[:alternatives], start=1):
                candidate = without_doubling(without_spurs(line, wanted), join, wanted)
                report(f"scoring alternative {number}: {candidate.length_m / 1000:.1f} km")
                other = plan_route(
                    request,
                    ctx,
                    route=candidate,
                    snapshot=where.snapshot,
                    max_rounds=0,
                    **shared,
                )
                if other.plan is not None and (silent := unanswered(outcome.plan, other.plan)):
                    # The plan is made, so a note would stay one (`told_apart`).
                    other.plan.warnings.append(
                        "Not to be compared with the main line on "
                        f"{', '.join(silent)}: no answer for this one, or less of one."
                    )
                others.append(other)
        for each in (outcome, *others):
            # Not before: what is kept of the plan is what its line came to.
            if each.plan is not None and asked.stops:
                each.plan.coverage.entries[:] = with_walks(
                    each.plan.coverage, asked.stops, each.plan.route
                ).entries
        if tape is not None and tape.following:
            _check_followed(tape, outcome.plan, plan_args, ctx)
        elif tape is not None and not offline:
            made_at = ctx.made_at or datetime.now(UTC)
            kept = tape.to_keep(
                made_at=made_at.isoformat(),
                made_on=(ctx.made_on or made_at.date()).isoformat(),
                unrouted=unrouted,
                judged_by=given.judged_by,
                came_out=_came_out(outcome.plan),
                stands_on=stands_on(ctx),
            )
            cache.put(PLAN_TOOL, args_hash(plan_args), STATIC_DAY, kept)
    return Ran(outcome, drawn, others)


@contextmanager
def map_for_names(
    plan: Plan,
    *,
    root: Path,
    cache: Any = None,
    budget: Budget | None = None,
    offline: bool = False,
) -> Iterator[ScorerContext | None]:
    """Where a stored plan's `avoid_names` are looked up when its line is drawn again.

    The map the plan was made on. `carrier` and `redraw` both take it: the first looks the names
    up, the second does again along a line that went further. None for a plan that names nothing,
    which is drawn without a map.
    """
    from longrun.core.plan.edits import scored_at
    from longrun.runtime import open_context

    if not plan.request.avoid_names:
        yield None
        return
    with open_context(
        route=plan.route,
        root=root,
        snapshot=plan.manifest.snapshot.model_copy(deep=True),
        start_at=scored_at(plan),
        profile=plan.profile,
        offline=offline,
        cache=cache,
        budget=budget,
    ) as ctx:
        yield ctx


def _places_wanted(pad: Scratchpad) -> list[LatLon]:
    """Where the runner asked to be: the points to pass, and the stretches they locked."""
    points = [] if pad.route is None else pad.route.points
    held = [lock for lock in pad.locked if lock.source != "loop"]
    return [
        *pad.request.via,
        *(
            LatLon(lat=p.lat, lon=p.lon)
            for p in points
            if any(lock.covers(p.cum_dist_m) for lock in held)
        ),
    ]


@dataclass(frozen=True)
class _Chosen:
    url: str
    region: str | None
    note: str
    hint: str | None = None


def _placed(request: PlanRequest, route: Route | None) -> list[LatLon]:
    """What a plan is placed in a region by: along the line there is, or the points asked for."""
    if route is not None:
        return [LatLon(lat=p.lat, lon=p.lon) for p in route.points[::50]]
    return [p for p in (request.start, *request.via, request.end) if p is not None]


def _router_for(
    where: Where, points: list[LatLon], *, required: bool
) -> tuple[_Chosen | None, str | None]:
    """The router to use, or why a repair has none that covers its line.

    Generate mode falls back to the default router with a note, as it has since M9. A repair
    does not: its line exists already, and a detour from another city's graph is worse than
    none. It says so and scores the line as given, which is what repair did before M34.
    """
    import os

    from longrun.regions.routers import resolve
    from longrun.runtime import is_replay

    chosen = resolve(points, region=where.region, explicit=where.router_url)
    found = _Chosen(chosen.url, chosen.region, chosen.note, chosen.hint)
    configured = where.router_url or os.environ.get("LONGRUN_GRAPHHOPPER_URL", "").strip()
    if required:
        if chosen.outside and not configured:
            # The router fallen back to is another city's, and its refusal names its own bounds.
            raise NoRouteError(
                points[0],
                points[-1],
                detail=f"{chosen.note.partition(';')[0]}: {chosen.hint}",
            )
        return found, None
    if chosen.region is None and not configured:
        why = chosen.note.partition(";")[0]
        return None, why if chosen.outside or not chosen.hint else f"{why} ({chosen.hint})"
    if where.offline:
        # Offline a router is only its recordings. A frozen one's are named with it, and the rest
        # are under the name of the region's map (`pin_snapshot`).
        if where.router_url or not is_replay(where.root, True):
            return found, None
        return None, "offline, and no router was named"
    if not _answers(chosen.url):
        return None, f"no router answers at {chosen.url}"
    return found, None


#: Which map a plan between these points was last drawn on, kept beside its answers.
MAP_TOOL = "longrun.drawn_on"


def _map_args(points: Sequence[LatLon]) -> list[list[float]]:
    return [[round(p.lat, COORD_PRECISION), round(p.lon, COORD_PRECISION)] for p in points]


def _map_named(where: Where) -> dict[str, Any]:
    named = where.snapshot.graph_identity or "one with no name (no region database)"
    # `follow` tells a cache that keeps `PLAN_TOOL` from one filled before there was any.
    return {"map": named, "follow": VERSION}


#: What a plan decided and was refused, and what came out, for the same request offline.
PLAN_TOOL = "longrun.plan"


def _plan_args(
    request: PlanRequest, route: Route | None, given: _Given, where: Where
) -> dict[str, Any]:
    """Everything that makes one plan another, less what a runner's files hold: those are kept in
    the record, so that a change in them can be said to be what is in the way."""
    return {
        "request": request.model_dump(mode="json"),
        "line": None if route is None else _line_hash(route),
        "rounds": given.rounds,
        "neutral": given.neutral,
        "avoid_high_stress": given.avoid_high_stress,
        "alternatives": given.alternatives,
        "graph": where.snapshot.graph_identity,
        # Left out at the usual time, so that every plan kept before there was another is found.
        **({"seconds": given.seconds} if given.seconds else {}),
    }


def _line_hash(route: Route) -> str:
    return args_hash([[round(p.lat, 6), round(p.lon, 6)] for p in route.points])


def _plan_to_follow(
    cache: Any, plan_args: dict[str, Any], points: Sequence[LatLon], where: Where, given: _Given
) -> tuple[Tape | None, str]:
    """The record of the plan this request made online, or why there is none to go by."""
    kept = peek(cache, PLAN_TOOL, plan_args, STATIC_DAY)
    if kept is None:
        return None, _why_not_kept(cache, points, where)
    if kept.get("version") != VERSION:
        return None, "the plan kept here was made by another version of longrun"
    if kept["judged_by"] != given.judged_by:
        return None, (
            "your profile, or the floors, notes and known roads beside it, are not what they were "
            "when the plan kept here was made"
        )
    return Tape(kept), ""


def _came_out(plan: Plan) -> dict[str, Any]:
    """What a runner would see is another plan: the line, its start, its turns and its dangers."""
    from longrun.core.models.measurement import FlagKind

    return {
        "line": _line_hash(plan.route),
        "start": plan.etas[0].isoformat() if plan.etas else None,
        "turns": len(plan.cues.cues),
        "stretches tried": len(plan.attempts),
        "hard flags": sum(f.kind is FlagKind.HARD for f in plan.residual_flags),
    }


def _check_map(tape: Tape, ctx: ScorerContext, plan_args: dict[str, Any]) -> None:
    """Whether each layer the plan was made from is the one here now, or an error that names it.

    What came out is no proof of it: with half the shops of another load the line, its start and
    its turns were the same, and six places to drink were gone from the sheet.
    """
    if other := not_the_same(tape["stands_on"], ctx):
        raise _cannot_follow(
            plan_args,
            f"the plan of {tape.made_at:%Y-%m-%d %H:%M} UTC was made from map layers that are not "
            f"the ones on this machine now ({'; '.join(other)})",
            ctx.cache,
        )


def _check_followed(
    tape: Tape, plan: Plan | None, plan_args: dict[str, Any], ctx: ScorerContext
) -> None:
    """Whether the plan that was followed is the plan that came out, or an error that says why not.

    A line that is nearly the one the runner was given, with nothing to tell them apart, is worse
    than none: they may have the first one on their watch.
    """
    if (miss := tape.missing) is not None:
        raise _gone(miss, ctx.cache) from miss
    if tape.renewed:
        # Whatever came of it: the heat, the closures and the air on the sheet are of the new one.
        days: dict[str, set[str]] = {}
        for tool, _, day in tape.renewed:
            days.setdefault(tool, set()).update({day} - {STATIC_DAY})
        named = [t + (f" for {' and '.join(sorted(d))}" if d else "") for t, d in days.items()]
        raise _cannot_follow(
            plan_args,
            f"the plan of {tape.made_at:%Y-%m-%d %H:%M} UTC was made with answers that a later "
            f"plan has renewed since ({', '.join(sorted(named))})",
            ctx.cache,
        )
    _check_map(tape, ctx, plan_args)
    if plan is None:
        return
    now, then = _came_out(plan), tape["came_out"]
    other = [name for name, value in now.items() if value != then.get(name)]
    if tape.strayed is None and not other:
        return
    raise _cannot_follow(
        plan_args,
        f"what it holds no longer makes the plan of {tape.made_at:%Y-%m-%d %H:%M} UTC again "
        f"(not the same: {', '.join(other) or 'how far it looked'}). Most likely longrun "
        "itself has changed on this machine since",
        ctx.cache,
    )


def _was_drawn(cache: Any, points: Sequence[LatLon]) -> bool:
    """Whether a router drew anything for a line through these points with this cache, or may have.

    A plan leaves a note of it (`MAP_TOOL`). A cache with a router's lines in it and no note at all
    is of a longrun that kept none, or of a plan that was cut off, and cannot say.
    """
    if peek(cache, MAP_TOOL, _map_args(points), STATIC_DAY) is not None:
        return True
    tools = {tool for tool, _, _ in cache.keys()}
    return MAP_TOOL not in tools and ROUTE_TOOL in tools


def _keep_failure(cache: Any, tape: Tape, exc: Exception, given: _Given) -> None:
    """What stopped a plan, for the same request offline. A plan it once came to is worth more to
    a runner than the router being down the next time, and stays."""
    if tape.following or tape.of is None:
        return
    before = peek(cache, PLAN_TOOL, tape.of, STATIC_DAY)
    if before is not None and before.get("version") == VERSION and "came_out" in before:
        return
    now = datetime.now(UTC)
    kept = tape.to_keep(
        made_at=now.isoformat(), failed=described(exc), judged_by=given.judged_by, unrouted=None
    )
    cache.put(PLAN_TOOL, args_hash(tape.of), STATIC_DAY, kept)


def _gone(miss: CacheMiss, cache: Any) -> CacheMiss:
    of = "" if miss.day == STATIC_DAY else f" for {miss.day}"
    if miss.never_kept:
        why = (
            f"offline, and this plan was made with the answer from {miss.tool}{of}, which is not "
            f"here: {NEVER_KEPT}. It can only be planned online"
        )
        return CacheMiss(miss.tool, miss.args_hash, miss.day, why=why, never_kept=True)
    why = f"the answer from {miss.tool}{of} that this plan was made with is not in it"
    return CacheMiss(miss.tool, miss.args_hash, miss.day, why=_cannot(why, cache))


def _cannot(why: str, cache: Any) -> str:
    return f"offline, and this cache cannot make this plan: {why}. {how_to_fill(cache)}"


def how_to_fill(cache: Any) -> str:
    """What to do about a plan that is not kept, by which cache it was looked for in."""
    from longrun.runtime import is_own_cache

    if getattr(cache, "path", None) is None:
        return (
            "Nothing is kept between runs here (the cache is `none`): leave out --cache and "
            "LONGRUN_CACHE_DIR, or name a place, and plan it once without --offline"
        )
    if is_own_cache(cache):
        return "Plan it once without --offline"
    return "Plan it once without --offline, with the same --cache"


def _cannot_follow(plan_args: dict[str, Any], why: str, cache: Any) -> CacheMiss:
    return CacheMiss(PLAN_TOOL, args_hash(plan_args), STATIC_DAY, why=_cannot(why, cache))


def _not_kept(
    miss: CacheMiss, cache: Any, points: Sequence[LatLon], where: Where, replay: bool
) -> CacheMiss:
    """What an offline plan could not find, and why it is not there.

    The hash it was looked for under says neither. A replay keeps it: whoever records a cassette
    goes by it.
    """
    if replay:
        return miss
    if cache.tape is not None and cache.tape.following:
        # The request is one that was planned here: that is not what is wrong.
        return _gone(miss, cache)
    return CacheMiss(
        miss.tool,
        miss.args_hash,
        miss.day,
        why=f"offline, and the cache has no answer from {miss.tool} for this: "
        f"{_why_not_kept(cache, points, where)}. {how_to_fill(cache)}",
    )


def _why_not_kept(cache: Any, points: Sequence[LatLon], where: Where) -> str:
    from longrun.runtime import is_own_cache

    drawn = peek(cache, MAP_TOOL, _map_args(points), STATIC_DAY)
    here = _map_named(where)["map"]
    if drawn is None and getattr(cache, "trouble", None):
        return str(cache.trouble).partition(",")[0]
    if drawn is None:
        lately = f" in the last {KEPT_DAYS} days" if is_own_cache(cache) else ""
        return f"no plan between these points was made with this cache{lately}"
    if drawn["map"] != here:
        return (
            f"the plan kept here was drawn on another build of the map ({drawn['map']}; this "
            f"machine now has {here}), and a line is only good for the map it was drawn on"
        )
    if "follow" not in drawn:
        return (
            "the plan between these points was made by an earlier version of longrun, which did "
            "not keep how far it had looked, so the same plan cannot be made again"
        )
    return (
        "a plan between these points was kept, and this request is not the same one: the date, "
        "the hours, the distance, the points, what to avoid, the preferences and how long it may "
        "search all have to match"
    )


def _answers(url: str) -> bool:
    import httpx

    try:
        return httpx.get(f"{url}/health", timeout=3.0).status_code < 500
    except httpx.HTTPError:
        return False


# --- a sentence --------------------------------------------------------------------


def read_say(
    text: str,
    *,
    today: date_type,
    cache: Cache,
    budget: Budget,
    report: Report,
    settled: list[str] | None = None,
    region: str | None = None,
) -> dict[str, Any]:
    """Scope 8.1 step 1: a sentence becomes `build_request`'s fields.

    Everything understood is reported before anything is routed, because a misread sentence
    produces a confident plan for the wrong run, and the runner is the only one who can see
    that it was misread. Anything the sentence said that no field holds is reported as not
    acted on, never dropped silently. `settled` takes what the sheet should say of the places,
    which are looked for in `region` where one was asked for.
    """
    from longrun.agent.sentence import read_sentence

    reading = read_sentence(text, today=today, cache=cache, budget=budget, region=region)
    if reading.intent is None:
        raise BadRequest(f"could not read the sentence: {reading.reason}")
    intent = reading.intent
    report(f"read ({'recorded reading' if reading.recorded else 'model'}): {text!r}")

    out: dict[str, Any] = {}
    for label, resolved in (("from", reading.start), ("to", reading.end)):
        if resolved is None:
            continue
        report(f"  {label}: {resolved.name!r} -> " + _describe(resolved))
        if resolved.point is not None:
            out[label] = f"{resolved.point.lat:.6f},{resolved.point.lon:.6f}"
    for resolved in reading.via:
        report(f"  via: {resolved.name!r} -> " + _describe(resolved))
        if resolved.point is not None:
            out.setdefault("via", []).append(f"{resolved.point.lat:.6f},{resolved.point.lon:.6f}")
    if reading.unresolved:
        names = ", ".join(repr(r.name) for r in reading.unresolved)
        raise BadRequest(f"could not place {names}; say it differently or give --from/--to")
    if settled is not None:
        settled += [r.doubt for r in (reading.start, reading.end, *reading.via) if r and r.doubt]
    if intent.loop and "to" not in out and "from" in out:
        out["loop"] = True
        report("  a loop: it ends where it starts")

    for key, value, label in _stated(intent, report):
        out[key] = value
        report(f"  {label}: {_said(value)}")
    if intent.notes:
        report(f"  not acted on: {intent.notes}")
    return out


def _stated(intent: Any, report: Report) -> list[tuple[str, Any, str]]:
    """What the sentence said beyond its places, less anything that cannot be read.

    A time that cannot be read is no time at all: better a default start the sheet states
    than a plan refused over a model's typo.
    """
    out = []
    for key, value, label in (
        ("date", intent.date, "date"),
        ("start", intent.start_time, "start"),
        ("start_window", intent.start_window, "start window"),
        ("earliest_start", intent.earliest_start, "earliest start"),
        ("arrive_by", intent.arrive_by, "arrive by"),
        ("total_budget", intent.total_budget_min, "time budget (min)"),
        ("target_km", intent.distance, "target (km)"),
        ("avoid_names", list(intent.avoid), "avoid"),
        ("overrides", intent.override_values, "for this run only"),
    ):
        if value in (None, [], {}):
            continue
        try:
            if key == "start":
                _clock(value, key)
            elif key == "start_window":
                read_window(value)
            elif key in ("earliest_start", "arrive_by"):
                _moment(value, date_type(2000, 1, 1), key)
            elif key == "overrides" and isinstance(value, dict):
                _overrides(value)
        except BadRequest as exc:
            report(f"  not acted on: {exc}")
            continue
        out.append((key, value, label))
    return out


def _said(value: Any) -> str:
    if isinstance(value, list):
        return ", ".join(str(v) for v in value)
    if isinstance(value, dict):
        return ", ".join(f"{k} = {v}" for k, v in value.items())
    return str(value)


def _describe(resolved: Any) -> str:
    if resolved.point is None:
        return f"not placed ({resolved.note})"
    where = f"{resolved.point.lat:.5f},{resolved.point.lon:.5f}"
    named = f" ({resolved.place})" if resolved.place else ""
    caveat = f" - {resolved.note}" if resolved.note else ""
    return where + named + caveat


__all__ = [
    "DEFAULT_START",
    "Asked",
    "BadRequest",
    "Places",
    "Ran",
    "Where",
    "already_there",
    "best_stop",
    "build_request",
    "parse_overrides",
    "read_line",
    "read_point",
    "read_say",
    "read_window",
    "run_plan",
    "sketch",
]
