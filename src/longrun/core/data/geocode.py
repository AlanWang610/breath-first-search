"""A place name becomes a coordinate (scope 8.1 step 1).

`cli/plan.py` has said since M3 that it "does not geocode" and that "the agent is where a
place name becomes a coordinate". This is that, and it is the last thing standing between
a sentence and a `PlanRequest`.

Nominatim, because the scope names no geocoder at all and this one is keyless, serves the
OSM data the rest of the project already runs on, and needs no account (ADR 0018). Its
usage policy asks for a contact string, and that string is **never invented or borrowed** -
`LONGRUN_NOMINATIM_USER_AGENT` is set by the user, exactly as `LONGRUN_NWS_USER_AGENT` is,
and without it this makes no call at all and says which variable is missing.

Built to `air.py`'s shape: a named args builder that rounds, a bare transport function, a
producer that spends the budget as its first statement so a replay is free, and a
dedicated `BudgetExceeded` before the general handler.
"""

from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass, field
from itertools import product
from typing import TYPE_CHECKING, Any

from longrun.core.data.cache import STATIC_DAY, CacheMiss, args_hash, fetch, peek, said_of_miss
from longrun.core.data.outage import MAX_SILENCES, ask, within
from longrun.core.models.context import BudgetExceeded
from longrun.core.models.coverage import HOW_TO_SET, CoverageEntry, CoverageManifest

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Iterable
    from typing import Protocol

    from longrun.core.data.base import Cache
    from longrun.core.models.context import Budget
    from longrun.core.models.geometry import LatLon

    class Lookups(Protocol):
        """What a lookup needs: a cache to go through and a budget to charge (M28).

        A `ScorerContext` is one. So is the pair a sentence is read with before any route
        exists, which is why this is not typed as the context - the MCP `geocode` tool had to
        build a one-point stand-in route to get one.
        """

        @property
        def cache(self) -> Cache: ...

        @property
        def budget(self) -> Budget: ...


NOMINATIM_ROOT = "https://nominatim.openstreetmap.org/search"
USER_AGENT_ENV_VAR = "LONGRUN_NOMINATIM_USER_AGENT"
HTTP_TIMEOUT_S = 20.0

#: The source name every coverage entry uses, answered *and* unanswered. It has to resolve
#: through `licence_for`, because `test_every_recorded_source_has_a_licence` fails a golden
#: on `LICENCE NOT RECORDED` - and an unanswered entry with a different name is exactly how
#: `forecast.py` acquired that bug.
SOURCE = "nominatim"

#: Nominatim's policy caps automated use at one request a second.
SPACING_S = 1.0

#: The most places one plan looks up by name. It does so once, and replays them from the cache.
MAX_LOOKUPS_PER_PLAN = 8


@dataclass(frozen=True)
class Place:
    """One candidate for a name."""

    name: str
    lat: float
    lon: float
    kind: str | None = None
    #: What sort of thing `kind` is one of, as Nominatim has it: "highway", "leisure".
    category: str | None = None
    #: Nominatim's `boundingbox`, as `(min_lat, max_lat, min_lon, max_lon)`. Kept because a
    #: named *road* is a line and its point is one arbitrary spot on it - scope 6.4's
    #: "must-avoid ways/areas by name" needs the extent, and a disc around the point would
    #: avoid a couple of hundred metres of a road somebody asked to stay off entirely.
    #: `None` when the endpoint did not give one, which is the point-buffer case.
    bbox: tuple[float, float, float, float] | None = None


@dataclass(frozen=True)
class Geocoded:
    """What a lookup produced, and why it produced nothing."""

    query: str
    places: list[Place] = field(default_factory=list)
    reason: str | None = None
    #: Nobody answered, as opposed to answering that there is nothing of that name.
    failed: bool = False

    @property
    def answered(self) -> bool:
        return bool(self.places)

    @property
    def best(self) -> Place | None:
        return self.places[0] if self.places else None

    def coverage(self, used: str | None = None) -> CoverageEntry:
        """What a plan says of this lookup. `used` is the name of the place it was read as, which
        whoever asked knows: the first of the list is not always the one."""
        name, count = repr(self.query), len(self.places)
        if self.failed:
            said = f"{name} could not be looked up: {self.reason}"
        elif not count:
            said = f"no match for {name}"
        elif used is None:
            said = f"{count} match(es) for {name}"
        else:
            said = f"{name} is {used}" + (f", chosen from {count} matches" if count > 1 else "")
        return CoverageEntry(
            source=SOURCE,
            kind="geocode",
            checked=self.answered,
            reason=said,
            confidence=None if not count else 1.0 if count == 1 else 0.6,
            looked_up={self.query: said},
        )


def lookups_in(coverage: CoverageManifest) -> list[CoverageEntry]:
    """What a plan says of the places it looked up, by the geocoder or among the feeds' stops."""
    return [entry for entry in coverage.entries if _is_lookup(entry)]


def _is_lookup(entry: CoverageEntry) -> bool:
    return entry.source == SOURCE or bool(entry.looked_up)


def with_lookups(coverage: CoverageManifest, asked: Iterable[CoverageEntry]) -> CoverageManifest:
    """`coverage` with these lookups in it, beside any it had: of each source one entry for the
    names that were found and one for those that were not, however many there are. The last word on
    a name holds.
    """
    last: dict[tuple[str, str], dict[str, tuple[CoverageEntry, str]]] = {(SOURCE, "geocode"): {}}
    for entry in [*lookups_in(coverage), *asked]:
        for name, said in entry.looked_up.items():
            last.setdefault((entry.source, entry.kind), {})[name] = (entry, said)
    entries = [entry for entry in coverage.entries if not _is_lookup(entry)]
    for ((source, kind), names), checked in product(last.items(), (True, False)):
        of = {name: held for name, held in names.items() if held[0].checked is checked}
        if of:
            sure = [entry.confidence for entry, _ in of.values() if entry.confidence is not None]
            entries.append(
                CoverageEntry(
                    source=source,
                    kind=kind,
                    checked=checked,
                    reason="; ".join(said for _, said in of.values()),
                    confidence=min(sure, default=None),
                    looked_up={name: said for name, (_, said) in of.items()},
                )
            )
    return CoverageManifest(entries=entries)


def user_agent(env: dict[str, str] | None = None) -> str | None:
    """The contact string, or None when nobody set one. Read at call time."""
    import os

    source = os.environ if env is None else env
    return source.get(USER_AGENT_ENV_VAR, "").strip() or None


def geocode_args(query: str, *, limit: int = 5, viewbox: tuple[float, ...] | None = None) -> Any:
    """Cache-key inputs. Named so a stability test can pin the hash."""
    args: dict[str, Any] = {"q": query.strip().lower(), "limit": limit, "format": "jsonv2"}
    if viewbox is not None:
        # Rounded for the reason every other key builder rounds: `args_hash` does not, and
        # a box recomputed from a route's bbox would otherwise miss its own recording.
        args["viewbox"] = [round(v, 4) for v in viewbox]
        args["bounded"] = 1
    return args


def _bbox(value: Any) -> tuple[float, float, float, float] | None:
    """Nominatim's `boundingbox`: four strings, south, north, west, east.

    Dropped rather than guessed when it is any other shape - an avoid-area built from a
    misread box is a closed piece of city nobody asked to close.
    """
    try:
        south, north, west, east = (float(v) for v in value)
    except (TypeError, ValueError):
        return None
    return (south, north, west, east)


def parse_places(payload: Any) -> list[Place]:
    """Nominatim's `jsonv2` array, with anything unreadable dropped rather than guessed."""
    out: list[Place] = []
    for row in payload if isinstance(payload, list) else []:
        if not isinstance(row, dict):
            # A row that is not a mapping at all - the handler below catches a *bad field*
            # and `row.get` on an int raises past it. An endpoint that returns something
            # unexpected must not take a plan down three layers away.
            continue
        try:
            out.append(
                Place(
                    name=str(row.get("display_name") or row.get("name") or "?"),
                    lat=float(row["lat"]),
                    lon=float(row["lon"]),
                    kind=row.get("type"),
                    category=row.get("category"),
                    bbox=_bbox(row.get("boundingbox")),
                )
            )
        except (KeyError, TypeError, ValueError):
            continue
    return out


def geocode(
    query: str, ctx: Lookups, *, limit: int = 5, viewbox: tuple[float, ...] | None = None
) -> Geocoded:
    """Look a place name up, through the cache like every other external source.

    With `viewbox`, (west, south, east, north), only what is in it is a match.

    The contact string is asked for only when a request would be made. A recorded answer
    replays without one, as a keyless adapter's does (`cache.peek`): kc-say's cassette
    holds its two places, and CI has no contact string by design (M28).

    What came of it is kept on the budget, for the plan to say. A caller that goes on to use one
    of the places adds `coverage(its name)`.
    """
    found = _looked_up(query, ctx, limit, viewbox)
    ctx.budget.looked_up.append(found.coverage())
    return found


def _looked_up(query: str, ctx: Lookups, limit: int, viewbox: tuple[float, ...] | None) -> Geocoded:
    args = geocode_args(query, limit=limit, viewbox=viewbox)
    contact = user_agent()
    if contact is None and peek(ctx.cache, "nominatim.search", args, STATIC_DAY) is None:
        return Geocoded(
            query=query,
            failed=True,
            reason=(
                f"{USER_AGENT_ENV_VAR} is not set; Nominatim's usage policy requires a "
                "contact string (https://operations.osmfoundation.org/policies/nominatim/); "
                f"{HOW_TO_SET}"
            ),
        )

    def producer(args: Any = args) -> Any:
        if contact is None:  # peeked a recording a moment ago; never send an empty contact
            raise CacheMiss("nominatim.search", args_hash(args), STATIC_DAY)
        return ask(ctx, NOMINATIM_ROOT, lambda: _get(args, contact), patience=MAX_SILENCES)

    try:
        payload = fetch(ctx.cache, "nominatim.search", args, STATIC_DAY, producer)
    except BudgetExceeded:
        reason = "external API budget exhausted for this plan"
        return Geocoded(query=query, reason=reason, failed=True)
    except Exception as exc:  # noqa: BLE001 - a lookup that failed is a reason, not a crash
        reason = said_of_miss(exc) if isinstance(exc, CacheMiss) else f"{type(exc).__name__}"
        return Geocoded(query=query, reason=reason, failed=True)

    places = parse_places(payload)
    return Geocoded(
        query=query,
        places=places,
        reason=None if places else f"no match for {query!r}",
    )


def to_latlon(place: Place) -> LatLon:
    from longrun.core.models.geometry import LatLon

    return LatLon(lat=place.lat, lon=place.lon)


_TURN = threading.Lock()
_last_asked = -math.inf


def _wait_a_turn() -> None:
    """Hold a request until `SPACING_S` after this process's last one."""
    global _last_asked
    with _TURN:
        time.sleep(max(0.0, _last_asked + SPACING_S - time.monotonic()))
        _last_asked = time.monotonic()


def _get(args: Any, contact: str) -> Any:
    """The transport, and nothing else. `httpx` imported here, not at module scope."""
    import httpx

    if "viewbox" in args:
        args = {**args, "viewbox": ",".join(str(edge) for edge in args["viewbox"])}
    _wait_a_turn()
    response = httpx.get(
        NOMINATIM_ROOT,
        params=args,
        headers={"User-Agent": contact, "Accept": "application/json"},
        timeout=within(HTTP_TIMEOUT_S),
        follow_redirects=True,
    )
    response.raise_for_status()
    # Never `None`: `fetch` raises on it, because a `None` round-trips as a miss forever.
    return response.json() or []


__all__ = [
    "HTTP_TIMEOUT_S",
    "MAX_LOOKUPS_PER_PLAN",
    "NOMINATIM_ROOT",
    "SOURCE",
    "USER_AGENT_ENV_VAR",
    "Geocoded",
    "Place",
    "geocode",
    "geocode_args",
    "lookups_in",
    "parse_places",
    "to_latlon",
    "user_agent",
    "with_lookups",
]
