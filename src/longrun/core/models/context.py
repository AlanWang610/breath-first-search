"""What every scorer is handed (scope 3.3, 6.4).

One context type, not per-scorer keyword arguments. That is what lets scorers be written
in any order by anyone and tested against nothing but synthetic geometry.

`Clock` is a protocol rather than a call to `datetime.now()` because scope 3.3 makes
everything time-aware: ETAs, store hours, daylight and forecasts are all evaluated at
projected arrival time. A scorer that reads the wall clock is untestable and makes its
golden route non-reproducible, so `core/` contains no concrete system clock at all —
`FrozenClock` lives here, and real time is injected from outside `core/` by the caller.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field, fields
from datetime import date, datetime
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from longrun.core.preferences.standing import NOTHING_STANDING, Standing

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Callable

    from longrun.core.data.base import Cache, FeatureSource, LayerStore, RasterStore, Timetable
    from longrun.core.data.replay import Tape
    from longrun.core.geo.skylines import SkylineStore
    from longrun.core.models.coverage import CoverageEntry, CoverageManifest
    from longrun.core.models.profile import PreferenceProfile
    from longrun.core.models.request import TimeWindow


@runtime_checkable
class Clock(Protocol):
    """The only way core/ learns the time."""

    def now(self) -> datetime: ...


@dataclass(frozen=True)
class FrozenClock:
    """A fixed instant. The default in tests and in any reproducible plan."""

    instant: datetime

    def now(self) -> datetime:
        return self.instant


class BudgetExceeded(RuntimeError):
    """A plan hit its call or time ceiling (scope 6.4).

    Raised rather than silently degrading, because the caller decides which rung of the
    degradation ladder to drop to; the choice is recorded in the manifest.
    """


#: How a deadline's message begins, so a reason built from one can be recognised as the
#: plan's clock rather than a source's failure (`adapters.registry._outcome`, M18).
DEADLINE_REASON = "plan latency budget exhausted"


#: How long a runner may let one plan search, in minutes, where they ask for other than the usual
#: three (scope 6.4, ADR 0131). Under one there is hardly a line to score, and the longest plan
#: measured, 100 km from an empty cache on a busy machine, was through in under seven.
PLAN_MINUTES_MIN = 1.0
PLAN_MINUTES_MAX = 10.0


class DeadlineExceeded(BudgetExceeded):
    """The plan's time ran out, as opposed to its calls (M18).

    A subclass so that everything catching `BudgetExceeded` still does, and so a feed cut
    off mid-stream by the clock can be told from one that refused to answer.
    """


#: What a budget holds, beside its counts, that is about the line being scored.
_OF_ONE_LINE = frozenset(
    {
        "held_s",
        "reserve_s",
        "reserve_calls",
        "reserve_router_calls",
        "hung_until_s",
        "started_at",
    }
)


@dataclass
class Budget:
    """Hard caps per plan (scope 6.4).

    Real from the first milestone, so that the ~3-minute end-to-end target is measured
    early rather than discovered late.
    """

    #: Wall-clock seconds one plan may take - scope 6.4's "~3 min" - measured with a
    #: monotonic counter rather than against the injected `Clock`. Those are different
    #: questions and only one of them advances: the production clock is
    #: `FrozenClock(start_at)`, pinned at the route's start time so a plan is
    #: reproducible, so a deadline compared against it could never pass. This field
    #: replaced a `deadline: datetime` in M5.2 that nothing called and nothing could.
    latency_budget_s: float | None = None
    api_calls_max: int = 200
    #: Requests to a router on this machine, which is no outside service (ADR 0154). Its own pool,
    #: so that shaping a long loop does not take the weather's calls nor a feed the detours'. A
    #: hard cap all the same, set where the plan's clock is what ends a search of 100 km.
    router_calls_max: int = 1000
    imagery_tiles_max: int = 10
    #: Windowed COG reads over `/vsicurl/`. Metered separately from API calls because
    #: they are a different kind of cost - content-addressed, immutable, and cached by
    #: GDAL rather than by us - but metered, because a DSM over a 100 km corridor is
    #: tens of range requests per tile and nothing else would notice.
    raster_windows_max: int = 500
    #: Scope 4.1 fixes the LLM to five call sites and scope 6.4 budgets everything else,
    #: so this is the ceiling the scope implies and does not state. Twelve: one intent
    #: parse, up to five close-call comparisons across five rounds, a preference proposal,
    #: and slack - which once held three elicitation questions, a call site removed when the
    #: runner decided the planner never asks (ADR 0067). Tier-4 extraction is *not* in it: it has
    #: its own pool below (M22.2). This comment said it was "capped separately, by the
    #: adapter fetch limits it already lives behind" from M13 to M22, and it was not -
    #: `ModelExtractor` charged this pool, so a route through four uncovered parks could
    #: spend a third of it and silently starve the trade-off sentences later in the plan.
    model_calls_max: int = 12
    #: Tier-4 page readings one plan may make (M22.2). Its own pool so it cannot take a
    #: trade-off sentence's call, and small because one reading is ten to thirty seconds
    #: against a 180-second plan: the first plan in an area pays, later ones replay.
    extraction_calls_max: int = 6
    extraction_calls_used: int = 0
    #: Jurisdictions one plan may search the web for a page about (ADR 0080). Its own pool,
    #: and three because that is one per tier-4 kind: a search is ten to forty seconds.
    search_calls_max: int = 3
    search_calls_used: int = 0
    #: Pages found by those searches that a plan may read, apart from the pool above so that
    #: pages nobody reviewed cannot use up the readings of the ones a person adopted.
    searched_readings_max: int = 3
    searched_readings_used: int = 0
    #: Aerial photos a model may be shown for one plan (scope 7.9's "~10", ADR 0083). Its own
    #: pool for `extraction_calls_max`'s reason, and the same ten as the tiles it looks at.
    spot_checks_max: int = 10
    spot_checks_used: int = 0
    #: Feeds and pages asked about this line, by kind. The registry's own ceiling (scope 6.4),
    #: counted here because it is of one line and the registry may answer for several.
    fetches_used: dict[str, int] = field(default_factory=dict)
    api_calls_used: int = 0
    router_calls_used: int = 0
    imagery_tiles_used: int = 0
    raster_windows_used: int = 0
    model_calls_used: int = 0
    model_tokens_used: int = 0
    #: What a ceiling cut short, in words a reader can act on, for `Manifest.degradation`.
    #: Written by whatever hit the ceiling - the adapter registry, since M17 - because the
    #: budget is the one object every such caller already holds.
    degradation: list[str] = field(default_factory=list)
    #: Seconds spent on work this plan holds and will not do again - reading the map of the
    #: ground it crosses, and casting its skylines. What is left is what scoring another line
    #: would cost.
    held_s: float = 0.0
    #: Seconds kept back for writing the plan up while a detour is being scored: running out
    #: then loses a detour, and running out later loses the deadline (ADR 0090).
    reserve_s: float = 0.0
    #: Calls kept back for the turns, which are asked for last and are what the runner steers by.
    #: Nothing else may spend them (ADR 0114). Of the pool the router that draws them is charged to.
    reserve_calls: int = 0
    reserve_router_calls: int = 0
    #: Where this plan has already asked each provider, so a line that moves 200 m does not
    #: ask again for the weather 200 m away. `forecast.sites_for` owns it.
    asked_at: dict[str, list[tuple[float, float]]] = field(default_factory=dict)
    #: How often each service has hung or broken during this plan, and how it last did. A
    #: failure is not cached, so every scorer that wanted the service would otherwise wait out
    #: its timeout again, and the plan's clock with it. `data.outage` owns it.
    silences: dict[str, tuple[int, str]] = field(default_factory=dict)
    #: The days each service has said it holds, and the days it refused without saying. A refusal
    #: is not cached either, and it is the same for every site. `data.reach` owns both.
    days_held: dict[str, tuple[date, date]] = field(default_factory=dict)
    days_refused: dict[tuple[str, date], str] = field(default_factory=dict)
    #: Seconds this plan has lost to requests that hung, and when the last one was given up
    #: (as `elapsed_s`), so that several waiting at once are counted once. `data.outage`'s too.
    hung_s: float = 0.0
    hung_until_s: float = 0.0
    #: What this plan's clock decides, kept for the same plan offline, or what the plan being
    #: followed there decided (`data.replay`). `None` where nobody will ask for it again.
    tape: Tape | None = field(default=None, repr=False)
    #: What the geocoder was asked for this plan and what it said, an entry a lookup, in order. A
    #: name is looked up before there is a line, a context or a manifest to say it in, and this is
    #: what they all have. `data.geocode` owns it, and `with_lookups` puts it on the plan.
    looked_up: list[CoverageEntry] = field(default_factory=list)
    #: Set when the budget is constructed, which is when the plan starts.
    started_at: float = field(default_factory=time.perf_counter, repr=False)

    @property
    def elapsed_s(self) -> float:
        """How long this plan has been running. A duration, never a date."""
        return time.perf_counter() - self.started_at

    @property
    def time_left_s(self) -> float:
        """Seconds before the deadline, never negative; infinite when there is none."""
        if self.latency_budget_s is None:
            return math.inf
        return max(0.0, self.latency_budget_s - self.reserve_s - self.elapsed_s)

    def decided[T](self, what: str, now: T) -> T:
        """`now`, which the plan's clock or its counts gave; or, where a plan is being made again
        offline, what they gave the first time. Every branch taken for time or calls asks here:
        one that did not made another plan of the same answers (ADR 0116)."""
        return now if self.tape is None else self.tape.decided(what, now)

    def restart(self) -> None:
        """Begin the clock and the counts again, for the next line scored in one context.

        What was learned of the services is kept: one that hung for the last line is not waited
        for again, and the weather is asked for where it was.
        """
        fresh = Budget()
        for each in fields(self):
            if each.name.endswith("_used") or each.name in _OF_ONE_LINE:
                setattr(self, each.name, getattr(fresh, each.name))
        # Emptied where it is: the region's database writes to this very list.
        self.degradation.clear()

    def note(self, line: str) -> None:
        """Record a ceiling's effect once, however many passes run into it."""
        if line not in self.degradation:
            self.degradation.append(line)

    def unnote(self, line: str | None) -> None:
        """Take back what is no longer so."""
        if line in self.degradation:
            self.degradation.remove(line)

    @property
    def api_calls_left(self) -> int:
        """Calls that may still be made, less those kept back for the turns."""
        return max(0, self.api_calls_max - self.reserve_calls - self.api_calls_used)

    def spend_api_call(self, n: int = 1) -> None:
        if n > self.api_calls_left:
            raise BudgetExceeded(self._api_spent)
        self.api_calls_used += n

    @property
    def router_calls_left(self) -> int:
        """`api_calls_left`, of the router on this machine."""
        return max(0, self.router_calls_max - self.reserve_router_calls - self.router_calls_used)

    def spend_router_call(self, n: int = 1) -> None:
        """Charge a request to the router on this machine (ADR 0154)."""
        if n > self.router_calls_left:
            raise BudgetExceeded(self._router_spent)
        self.router_calls_used += n

    @property
    def calls_spent(self) -> str | None:
        """Which calls there are none left of, as a refusal says it."""
        if not self.api_calls_left:
            return self._api_spent
        return None if self.router_calls_left else self._router_spent

    @property
    def _api_spent(self) -> str:
        return f"external API budget exhausted ({self.api_calls_max} calls)"

    @property
    def _router_spent(self) -> str:
        return f"budget for this machine's router exhausted ({self.router_calls_max} calls)"

    def spend_raster_window(self, n: int = 1) -> None:
        """Charge a remote windowed raster read (scope 6.4)."""
        if self.raster_windows_used + n > self.raster_windows_max:
            raise BudgetExceeded(
                f"remote raster budget exhausted ({self.raster_windows_max} windows)"
            )
        self.raster_windows_used += n

    def spend_imagery_tile(self, n: int = 1) -> None:
        if self.imagery_tiles_used + n > self.imagery_tiles_max:
            raise BudgetExceeded(f"imagery budget exhausted ({self.imagery_tiles_max} tiles)")
        self.imagery_tiles_used += n

    def spend_model_call(self, tokens: int = 0) -> None:
        """Charge one call at a fixed LLM call site (scope 4.1).

        Tokens are recorded and not capped: what a plan must be able to say is *how much*
        it asked a model for, and a cap on tokens would refuse a long answer halfway
        through, which is a worse failure than an expensive one.
        """
        if self.model_calls_used + 1 > self.model_calls_max:
            raise BudgetExceeded(f"model call budget exhausted ({self.model_calls_max} calls)")
        self.model_calls_used += 1
        self.model_tokens_used += max(0, tokens)

    @property
    def extraction_exhausted(self) -> bool:
        """Whether tier 4 may read another page in this plan. Asked before a reading starts,
        so the ceiling is a named reason rather than a call `ask` swallows as `None`."""
        return self.extraction_calls_used >= self.extraction_calls_max

    def spend_extraction_call(self, tokens: int = 0) -> None:
        """Charge one tier-4 page reading, from its own pool (M22.2)."""
        if self.extraction_exhausted:
            raise BudgetExceeded(
                f"tier-4 extraction budget exhausted ({self.extraction_calls_max} readings)"
            )
        self.extraction_calls_used += 1
        self.model_tokens_used += max(0, tokens)

    def spend_search_call(self, tokens: int = 0) -> None:
        """Charge one plan-time search for a jurisdiction's page (ADR 0080)."""
        if self.search_calls_used >= self.search_calls_max:
            raise BudgetExceeded(f"tier-4 search budget exhausted ({self.search_calls_max})")
        self.search_calls_used += 1
        self.model_tokens_used += max(0, tokens)

    @property
    def remaining_s(self) -> float | None:
        """What is left of the plan's clock, or `None` when it has none."""
        if self.latency_budget_s is None:
            return None
        return self.latency_budget_s - self.reserve_s - self.elapsed_s

    def spend_spot_check(self, tokens: int = 0) -> None:
        """Charge one look at an aerial photo, from its own pool (ADR 0083)."""
        if self.spot_checks_used >= self.spot_checks_max:
            raise BudgetExceeded(f"spot-check budget exhausted ({self.spot_checks_max} photos)")
        self.spot_checks_used += 1
        self.model_tokens_used += max(0, tokens)

    def check_deadline(self, what: str | None = None) -> None:
        """Raise once the plan has outrun scope 6.4's latency target.

        `what` names the work this stops, where a plan made again has to stop at the same place.
        A producer inside `cache.fetch` names none: what it raises is kept there.

        Raised rather than degraded in place, for the reason `BudgetExceeded` gives: the
        caller picks the rung of the ladder to drop to, and records the choice.
        """
        said = None
        if (left := self.remaining_s) is not None and left < 0:
            said = (
                f"{DEADLINE_REASON} ({self.latency_budget_s:.0f} s); {self.elapsed_s:.0f} s elapsed"
            )
        if what is not None:
            said = self.decided(what, said)
        if said is not None:
            raise DeadlineExceeded(said)


@dataclass
class WorkedOut:
    """Answers about one line, by what was asked."""

    route: Any
    answers: dict[Any, Any] = field(default_factory=dict)


def once_a_pass[T](ctx: Any, route: Any, what: Any, work: Callable[[], T]) -> T:
    """`work()`, or what it gave earlier in this scoring of `route` (ADR 0129).

    For a question several scorers put about one line, whose answer none of them changes.
    Outside a pass, and of any other line, it is asked each time. What raises is not kept.
    """
    held: WorkedOut | None = getattr(ctx, "worked_out", None)
    if held is None or held.route is not route:
        return work()
    if what not in held.answers:
        held.answers[what] = work()
    found: T = held.answers[what]
    return found


@dataclass
class ScorerContext:
    """Everything a scorer may reach for, and nothing else."""

    layers: LayerStore
    rasters: RasterStore
    cache: Cache
    clock: Clock
    coverage: CoverageManifest
    profile: PreferenceProfile
    budget: Budget = field(default_factory=Budget)
    snapshot: dict[str, str] = field(default_factory=dict)
    #: Jurisdiction adapters (scope 7.10). `None` rather than a `NullFeatureSource`
    #: default, because "no registry was configured" and "a registry, but nobody covers
    #: this county" are different claims and the sheet has to be able to make both.
    features: FeatureSource | None = None
    #: The day the plan is being made, which `clock` is not: that one stands at the run's own
    #: start. For a source that only knows about now. `None` in a replay of a recording, which has
    #: no today; a plan made offline from the runner's own cache does.
    made_on: date | None = None
    #: The moment of it, with its zone: how old an answer nobody can renew has become, and what
    #: day it is at the route, which `made_on` need not be (that is the machine's).
    made_at: datetime | None = None
    #: The moment a plan is made again offline, when `made_at` is the moment it was first made. An
    #: answer that can clear a run is as old as it is now, and not as it was then (ADR 0110).
    again_at: datetime | None = None
    #: Hours **from** UTC, in `datetime.utcoffset`'s sense: -7 for Pacific Daylight Time.
    #: Subtracted from a naive plan time to reach UTC, never added - this said "hours to
    #: add ... to get UTC" until ADR 0045, which is the opposite sign from every reader of it
    #: (`solar._index`, `forecast.to_utc`), and a sign error here is a fourteen-hour one.
    #:
    #: `None` means nobody *stated* one, which is the common case and not a failure: a
    #: scorer that needs it calls `solar.utc_offset_for`, which looks the zone up from the
    #: coordinate and falls back to longitude, and reports which of the three it used
    #: (ADR 0008). An hour of error is fifteen degrees of solar azimuth, which moves a
    #: shadow across the street, so this is not a detail that may be assumed silently.
    utc_offset_hours: float | None = None
    #: Scope 6.1's start-time window, for the one scorer whose question it is (ADR 0033).
    #:
    #: Here for exactly the reason `utc_offset_hours` is here: it is a fact about the
    #: *request*, a scorer is handed `(route, segments, ctx, etas)` and never a
    #: `PlanRequest`, and the alternative - widening the scorer contract - would hand
    #: every scorer the request so that one of them could read one field.
    #:
    #: `None` means the runner named a start time rather than a window, which is a different
    #: answer from an empty window and from a window that happens to be an hour wide.
    #: `start_time_optimizer` then sweeps its own fixed span either side of the requested
    #: start, which is the question "would earlier be better" rather than "when, within
    #: these hours" - and those are different questions with different answers.
    start_window: TimeWindow | None = None
    #: Departures by stop and time, from the schedule frozen beside the fixtures (M26.6,
    #: ADR 0065). `None` rather than an empty timetable, for the reason `features` gives:
    #: "nothing was configured" and "a timetable that runs nothing here" are different claims.
    timetable: Timetable | None = None
    #: What the whole map said of a name to avoid that nothing near the run has, by the name and the
    #: run's points. It takes seconds, and a plan looks its names up each time it is drawn.
    names_asked: dict[Any, Any] = field(default_factory=dict)
    #: The router that drew a plan or improves one, for `crew_points`' drive times (scope 7.7).
    #: `None` for a line that is only scored, unless `LONGRUN_GRAPHHOPPER_URL` names one. A
    #: stored plan that had one has it back on every refresh and edit.
    router: Any = None
    #: Skylines kept between plans (`core.geo.skylines`). `None` in a replay, which may not
    #: depend on what this machine has worked out before, and where nothing is kept on disk.
    skylines: SkylineStore | None = None
    #: A router to ask which ways a supplied line is on, before `legality` or `segment_hostility`
    #: puts a hard flag on one. Apart from `router`, which means that one drew the plan.
    matcher: Any = None
    #: A router drew the plan this line is a version of. An edit hands its points on without the
    #: ways they were drawn on, and a drawn line is never asked about.
    drawn: bool = False
    #: Raised safety floors, notes on places and the accepted roads: what the runner keeps
    #: beside the profile (ADR 0071). Read from disk by `runtime.open_context`; empty here,
    #: so a scorer never has to ask whether it was given one.
    standing: Standing = NOTHING_STANDING
    #: What has been worked out of the line being scored, while it is (`once_a_pass`).
    worked_out: WorkedOut | None = None

    @property
    def from_own_cache(self) -> bool:
        """Offline on what earlier plans of the runner's were told, and not on a recording.

        A recording that lacks an answer has to be made again, loudly. This one lacks what no plan
        asked, or what the service did not answer then either.
        """
        return self.cache.offline and self.made_on is not None
