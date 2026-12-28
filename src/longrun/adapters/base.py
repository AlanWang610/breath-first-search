"""What an adapter is, and what it may reach for (scope 7.10).

An adapter declares a jurisdiction, a kind and a tier, and answers `fetch(polygon, day)`
with features in the common schema. That schema is `core/models/features.py` and is *not*
redefined here, despite this module's planned description saying "Feature schema": the
layering arrow runs `core/ -> adapters/`, so an adapter imports the vocabulary rather than
publishing a second copy of it.

**An adapter never raises.** A feed that is down, a schema that drifted, a key that is not
set and a jurisdiction with nothing to report are all `AdapterResult`s carrying a reason.
This is the same rule ADR 0006 and ADR 0012 arrived at for AirNow and HPMS, applied where
it matters most: tiers 3 and 4 are brittle by design, and a brittle source that could take
down a plan would make the whole tiered design worse than having no adapter at all.

**`AdapterContext` is deliberately not a `ScorerContext`.** An adapter gets a cache, a
budget and the offline flag. It does not get `layers`, because an adapter reading the
layer store would be reimplementing the store seam from the wrong side of it, and it does
not get `profile`, because an adapter that knew the user's preferences could attach a sign
to what it returns - which scope 3.2 reserves for the preference profile alone.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, field_validator

if TYPE_CHECKING:  # pragma: no cover
    from longrun.adapters.keys import ApiKey
    from longrun.core.data.base import Cache
    from longrun.core.models.context import Budget
    from longrun.core.models.coverage import Tier
    from longrun.core.models.features import Feature, FeatureKind
    from longrun.core.models.jurisdiction import Jurisdiction

#: The entry-point group adapters register under. Third-party packages use the same name,
#: which is the point: discovery is by entry point, never by import path.
ENTRY_POINT_GROUP = "longrun.adapters"

#: `tiger:{level}:{geoid}`, or `padus:{CODE}`, with the state and the manager's name after the
#: code of a body that is not federal: `padus:CITY:20:city-of-shawnee` (ADR 0121).
#:
#: Validated at discovery rather than trusted, because a typo in an id is the one adapter
#: bug with no symptom: the adapter loads, matches nothing, and every jurisdiction reports
#: "no adapter" exactly as it did before the adapter was written.
_ID_PATTERN = re.compile(
    r"^(tiger:(state|county|place):\d{2,7}"
    r"|padus:[A-Z0-9]{2,8}(:\d{2})?(:(?=[a-z0-9-]*[a-z])[a-z0-9]+(-[a-z0-9]+)*)?)$"
)


def valid_jurisdiction_id(value: str) -> bool:
    """Whether an id conforms to the grammar `Jurisdiction` mints."""
    return bool(_ID_PATTERN.match(value))


@dataclass(frozen=True)
class AdapterContext:
    """Everything an adapter may reach for, and nothing else."""

    cache: Cache
    budget: Budget
    offline: bool = False
    #: The jurisdiction being asked about, when one adapter serves several.
    jurisdiction: Jurisdiction | None = None
    #: Every jurisdiction this one fetch answers for (M17). `jurisdiction` is the first of
    #: them and was all an adapter used to see, so an agency adapter asked on behalf of
    #: three parks could only ever look up the first.
    jurisdictions: tuple[Jurisdiction, ...] = ()


#: The `note` of a source that gives a closure as one coordinate. "Checked" beside such a
#: source would otherwise claim more than was looked at.
POINTS_NOTE = (
    "it gives each closure as one point, so one that reaches the route from further off is not seen"
)


@dataclass(frozen=True)
class AdapterResult:
    """One adapter's answer. Never an exception.

    `features` empty with `reason` `None` is a real answer - the feed was read and had
    nothing in this polygon. `features` empty *with* a reason is the opposite claim. The
    registry turns the difference into `JurisdictionAnswer.checked`, and the whole coverage
    manifest rests on the two not being confused.
    """

    features: list[Feature] = field(default_factory=list)
    reason: str | None = None
    vintage: str | None = None
    source_url: str | None = None
    #: The adapter could not be asked because its key is not set *and* nothing was recorded
    #: to replay (M17). Distinct from a failure because nothing was tried: the registry
    #: records it as a skipped attempt, charges no fetch slot, and falls through.
    key_missing: bool = False
    #: What the sheet must say beside an answer that stands: that nobody reviewed the page
    #: it came from, or that its records are points. Not a `reason`, which would unanswer it.
    note: str | None = None
    #: Whose own roads this answer does not have after all, by jurisdiction id, and since when:
    #: a city that has stopped sending to a feed several publishers share (ADR 0120).
    lapsed: dict[str, str] = field(default_factory=dict)
    #: Since when the whole source has stood still, by its own date. What it has is still shown,
    #: and that it has nothing for a place is no news of anywhere.
    stopped: str | None = None

    @property
    def answered(self) -> bool:
        return self.reason is None


@runtime_checkable
class Adapter(Protocol):
    """A jurisdiction-specific source behind one interface.

    An adapter is any object with these members - it need not subclass anything, and in
    particular **it need not be hashable**. A plain mutable dataclass is the natural way to
    write one, so the registry groups adapters by `name` rather than by identity; requiring
    `__hash__` would be a constraint on third-party code that scope 7.10 never asks for.
    """

    #: Dotted, and also the cache tool scope: `wzdx.modot` caches under `adapter.wzdx.modot`.
    name: str
    kind: FeatureKind
    tier: Tier
    #: Jurisdiction ids this adapter answers for. A statewide feed declares the state and
    #: covers every county and place inside it through `Jurisdiction.within`.
    jurisdictions: tuple[str, ...]
    #: The coverage `source` string, and therefore the `attribution.LICENCES` key.
    source: str

    def fetch(self, polygon: Any, day: date, ctx: AdapterContext) -> AdapterResult: ...


class Covers(BaseModel):
    """Whose roads a closure source publishes, from its publisher's own words (ADR 0120).

    A state's feed answers for every town in the state and holds the state's own roads. Its
    silence about a city street is not news of that street, so an answer has to say which it is.
    Where a publisher says nothing, the declaration is `state`: the claim that clears least.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    roads: Literal["state", "local", "both"]
    #: The publisher's words, or what its payload names as the source of its records.
    said: str = Field(min_length=1)
    at: str
    read_on: date
    #: The places whose own streets are in it, where that is not what it is registered against:
    #: Nashville's list is Davidson County's too.
    places: tuple[str, ...] = ()
    #: Of a feed several publishers share: which of its sources are each place's own, by the name
    #: the feed gives them. A place counts while the feed says those were updated lately.
    sources: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    #: What the publisher says is not in it. Such a source is read, and clears nowhere.
    without: str | None = None

    @field_validator("at")
    @classmethod
    def _https(cls, value: str) -> str:
        if not value.startswith("https://"):
            raise ValueError("a publisher's words are read from an https URL")
        return value

    @field_validator("places")
    @classmethod
    def _ids(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if bad := [each for each in value if not valid_jurisdiction_id(each)]:
            raise ValueError(f"malformed jurisdiction id(s): {', '.join(bad)}")
        return value

    @field_validator("sources")
    @classmethod
    def _source_ids(cls, value: dict[str, tuple[str, ...]]) -> dict[str, tuple[str, ...]]:
        cls._ids(tuple(value))
        return value


def covers_of(adapter: Adapter) -> Covers | None:
    """What a closure source declares. `None` from one that does not say."""
    covers = getattr(adapter, "covers", None)
    return covers if isinstance(covers, Covers) else None


def own_roads_of(adapter: Adapter) -> frozenset[str]:
    """The jurisdictions whose own roads this source publishes, whole or in part."""
    covers = covers_of(adapter)
    if covers is None:
        return frozenset()
    ids = covers.places or tuple(covers.sources) or tuple(adapter.jurisdictions)
    if covers.roads == "state":
        ids = tuple(each for each in ids if each.startswith("tiger:state:"))
    return frozenset(ids)


def answers_for_own_roads(adapter: Adapter, jurisdiction: str) -> bool:
    """Whether this source's silence is news of a jurisdiction's own roads: it publishes them,
    and its publisher leaves none out."""
    covers = covers_of(adapter)
    whole = covers is not None and covers.without is None
    return whole and jurisdiction in own_roads_of(adapter)


#: How an adapter's answer may be reused within one plan (M17). The memo key is built from
#: it, so it has to be true: a bounding-box portal memoized as if it were a whole-state feed
#: would hand candidate route B the features it found for candidate route A.
Scope = Literal["feed", "polygon", "jurisdictions"]


def facet_of(adapter: Adapter) -> str:
    """Which ladder an adapter climbs. Defaults to its kind.

    Two sources of one kind are either substitutes - a worse tier asked only when a better
    one fails - or complements that describe different things, like a state's work-zone
    feed and a city's street-use permits. A facet is how an adapter says it is the second:
    adapters with different facets climb separate ladders and are all asked.
    """
    return str(getattr(adapter, "facet", None) or adapter.kind)


def is_complete(adapter: Adapter) -> bool:
    """Whether an answer from this adapter ends its ladder.

    `False` for a source covering part of the network it claims - the Pennsylvania Turnpike
    claims Pennsylvania and publishes only its own road - so an answer contributes its
    records and the next tier is still asked for the rest.
    """
    return bool(getattr(adapter, "complete", True))


def scope_of(adapter: Adapter) -> Scope:
    """What an adapter's answer depends on, for the registry's memo.

    `feed`: the day alone - a whole statewide file, whatever the corridor. `polygon`, the
    default because it is the safe one: the day and the corridor. `jurisdictions`: the day
    and exactly which jurisdictions were asked about.
    """
    scope = getattr(adapter, "scope", "polygon")
    if scope == "feed":
        return "feed"
    if scope == "jurisdictions":
        return "jurisdictions"
    return "polygon"


def key_of(adapter: Adapter) -> ApiKey | None:
    """The credential an adapter declares, for reporting whether it can be asked at all."""
    return getattr(adapter, "key", None)


@dataclass(frozen=True)
class LoadFailure:
    """An entry point that would not load, reported rather than raised.

    A third-party adapter missing a dependency, or `extraction` without the `agent` extra,
    must not turn `longrun repair` into an ImportError traceback. The plan still runs; the
    jurisdictions that adapter would have covered report why they did not.
    """

    name: str
    reason: str
    #: What it would have answered, where anything says: `None` is any kind.
    kind: str | None = None


def local_to_utc(local: datetime, zone: str) -> datetime:
    """A publisher's naive local wall clock as the naive UTC instant it names (ADR 0046).

    For feeds that publish local times with no offset. The zone is the *feed's* - an IANA
    name the adapter declares - rather than the route's, so each timestamp is converted at
    its own date and a window spanning a DST change is right at both ends. Ambiguous
    instants inside a fall-back hour resolve to the first occurrence, `zoneinfo`'s default.
    """
    from zoneinfo import ZoneInfo

    return local.replace(tzinfo=ZoneInfo(zone)).astimezone(UTC).replace(tzinfo=None)


def describe(exc: BaseException) -> str:
    """A failure named for a coverage manifest.

    Never carries the cache key: two jurisdictions missing from the same cassette are one
    fact to a reader, and including the args hash makes them two strings that cannot be
    deduplicated. `forecast.py` settled this and the wording is deliberately identical.
    """
    from longrun.core.data.cache import CacheMiss, said_of_miss
    from longrun.core.data.outage import ServiceDown
    from longrun.core.models.context import BudgetExceeded, DeadlineExceeded

    if isinstance(exc, CacheMiss):
        return said_of_miss(exc)
    if isinstance(exc, DeadlineExceeded):
        # Said as it is (M18): "API call budget exhausted" for a plan that ran out of time
        # sent the reader looking for a call count that was nowhere near its limit.
        return str(exc)
    if isinstance(exc, BudgetExceeded):
        return "API call budget exhausted"
    if isinstance(exc, ServiceDown):
        return f"not asked again, after {exc}"
    return f"{type(exc).__name__}: {exc}"


__all__ = [
    "ENTRY_POINT_GROUP",
    "Adapter",
    "AdapterContext",
    "AdapterResult",
    "Covers",
    "LoadFailure",
    "Scope",
    "answers_for_own_roads",
    "covers_of",
    "describe",
    "facet_of",
    "is_complete",
    "key_of",
    "own_roads_of",
    "scope_of",
    "local_to_utc",
    "valid_jurisdiction_id",
]
