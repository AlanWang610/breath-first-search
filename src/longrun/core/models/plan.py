"""The stored plan (scope 6.4, 9).

The plan schema is also the API contract (scope 10.3), so everything here stays
serializable. A plan plus its manifest is what `refresh_plan` and `route_diff` operate on
later, which is why the data-snapshot pins matter: without them a difference between two
plans cannot be attributed to a routing change rather than a new OSM extract.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from longrun.core.geo.dem import ElevationProfile
from longrun.core.models.coverage import CoverageManifest
from longrun.core.models.geometry import LatLon, Route, Segment
from longrun.core.models.measurement import Flag, ScorerResult, Tier
from longrun.core.models.profile import PreferenceProfile
from longrun.core.models.request import PlanRequest
from longrun.core.models.routing import CueSheet
from longrun.core.models.verification import VerifyReport
from longrun.core.models.waypoint import PlanWaypoint
from longrun.core.routing.custom_model import DrawnWith

PlanStatus = Literal["complete", "failed"]


class SnapshotPins(BaseModel):
    """Which vintage of every source produced this plan (scope 6.4).

    Recorded so a plan is reproducible and so differences between two plans are
    attributable. Free-form by design: adapters register their own keys.
    """

    osm_extract_date: str | None = None
    hpms_vintage: str | None = None
    dem_resolution_m: float | None = None
    canopy_version: str | None = None
    gtfs_feed_versions: dict[str, str] = Field(default_factory=dict)
    adapter_versions: dict[str, str] = Field(default_factory=dict)
    #: Vintage per layer, as `meta.layer_vintage` records it at load time. This is the
    #: half of scope 6.4's pinning that a `LayerStore` can answer for itself:
    #: `set_vintage` puts it into the store, the scorers read it back out through
    #: `vintage()`, and every coverage entry then carries the vintage of what it checked.
    layer_vintages: dict[str, str] = Field(default_factory=dict)
    #: Which region's graph drew this route, when one was resolved (M9). Recorded because five
    #: graphs now exist and a plan that cannot say which one answered cannot be compared with
    #: another - and because a route drawn on the wrong region's graph is plausible.
    region: str | None = None
    #: The routing graph's identity, as `<extract>+lts<version>` (`regions.lts.composite_
    #: vintage`). Separate from `osm_extract_date` because that pins the *input* and says
    #: nothing about the LTS rules applied to it, and the graph is a function of both: 13
    #: rebuilds weekly, and a graph built from the same extract under changed scoring is a
    #: different graph that nothing else could distinguish.
    graph: str | None = None
    extra: dict[str, str] = Field(default_factory=dict)

    @property
    def graph_identity(self) -> str | None:
        """What the route cache keys on — the composite graph pin, or the extract date.

        The fallback is what keeps every cassette recorded before M9 replaying unchanged: a
        golden's `snapshot.json` carries no `graph`, so it still keys on `osm_extract_date`
        exactly as it did. A snapshot frozen *after* M9 carries the composite, and re-keys
        deliberately — which is the point, because that is when a stale graph becomes visible.
        """
        return self.graph or self.osm_extract_date


class ToolCall(BaseModel):
    """One tool invocation, timed. Feeds the budget report in the plan sheet."""

    model_config = ConfigDict(frozen=True)

    tool: str
    elapsed_s: float = Field(ge=0)
    args_hash: str | None = None
    cached: bool = False
    #: When a cached answer was given (UTC), where it is past the age it is believed for and was
    #: used because nobody would give another. `None` on every other call.
    as_of: str | None = None
    #: When an answer about a day was given (UTC), in a plan made offline. A place's grid cell or a
    #: line on a map has no such date worth telling.
    given: str | None = None


class Manifest(BaseModel):
    """Provenance and cost of a plan (scope 9)."""

    snapshot: SnapshotPins = SnapshotPins()
    tool_calls: list[ToolCall] = Field(default_factory=list)
    api_calls_used: int = 0
    #: Requests to a router on this machine, which no outside service answered (ADR 0154). A plan
    #: stored before that counted them above, and has no cap for them in `caps`.
    router_calls_used: int = 0
    imagery_tiles_used: int = 0
    #: Scope 6.4 names no model budget - the scope defines no token cost anywhere - but a
    #: plan that cannot say what it spent on a model is the scope 3.6 failure in a new
    #: currency. Zero on every plan that ran without one, which is most of them (ADR 0015).
    model_calls_used: int = 0
    model_tokens_used: int = 0
    raster_windows_used: int = 0
    #: What each of those was allowed (scope 6.4), so a sheet can say "3 of 200" - a spend
    #: with no cap beside it does not tell a reader whether the plan was cut short. Empty on
    #: a plan stored before M34.
    caps: dict[str, float] = Field(default_factory=dict)
    #: The plan's own clock, against `caps["seconds"]`. `None` on a plan stored before M34.
    elapsed_s: float | None = None
    degradation: list[str] = Field(default_factory=list)
    #: The vector the router drew this plan's lines with, and why (ADR 0021, 0051). `None`
    #: for a route nobody routed - repair mode scores the runner's own line - and for a plan
    #: stored before M24, which said nothing about it either.
    drawn_with: DrawnWith | None = None

    def record(self, call: ToolCall) -> None:
        self.tool_calls.append(call)

    @property
    def total_elapsed_s(self) -> float:
        """Measured against the ~3-minute target in scope 6.4."""
        return sum(c.elapsed_s for c in self.tool_calls)


class TradeOff(BaseModel):
    """A close call the loop settled, recorded so it is not settled silently (scope 8.4).

    Two candidates in the same tier, separated by less than the arbitration margin. Scope
    8.4 had the loop stop and let the runner choose; the runner decided it never asks (ADR
    0067), so the loop takes the better by the tier key and this says which it took, what
    it passed over, and the one-line comparison - for the sheet, not for an answer.
    """

    model_config = ConfigDict(frozen=True)

    segment_id: str
    option_a: str
    option_b: str
    comparison: str
    #: Which of the two the loop kept: the better by the tier key, and the original route
    #: when an alternative only matched it. `None` on a record from before ADR 0067, when
    #: the choice was the runner's to make.
    chosen: str | None = None

    @property
    def passed_over(self) -> str | None:
        """The option not taken, when the record says which was."""
        if self.chosen == self.option_a:
            return self.option_b
        if self.chosen == self.option_b:
            return self.option_a
        return None


class StartChoice(BaseModel):
    """The hour the planner picked inside a start window, and why (scope 8.1 step 7)."""

    model_config = ConfigDict(frozen=True)

    start: datetime
    reason: str
    #: How many start times the sweep compared.
    considered: int = 0


class ScoreDelta(BaseModel):
    """One scorer's flags on one line, less its flags on another (scope 7.8).

    Always *option minus kept*, or *second minus first*: a negative number is an improvement.
    The counts and the summed severity are both here because a reader needs the first and a
    ranking uses the second.
    """

    model_config = ConfigDict(frozen=True)

    scorer: str
    tier: Tier
    hard: int = 0
    soft: int = 0
    severity: float = 0.0
    #: Turns more or fewer, which no scorer flags: only of the delta named "turns" (ADR 0136).
    turns: int = Field(default=0, exclude_if=lambda turns: not turns)

    def line(self, *, tiers: bool = False) -> str:
        """`segment_hostility -1 hard, +2 soft`, or the severity when no count moved."""
        if self.turns:
            return f"about {self.turns:+d} turns"
        parts = []
        if self.hard:
            parts.append(f"{self.hard:+d} hard")
        if self.soft:
            parts.append(f"{self.soft:+d} soft")
        if not parts:
            parts.append(f"{self.severity:+.2f} severity")
        name = f"{self.scorer} ({self.tier.name.lower()})" if tiers else self.scorer
        return f"{name} {', '.join(parts)}"


#: Under this a change of severity prints as +0.00, which tells a runner nothing.
TOO_SMALL_TO_SAY = 0.005


def worth_saying(deltas: Iterable[ScoreDelta]) -> list[ScoreDelta]:
    """The changes a sheet has words for. Without any, "no scorer differs"."""
    return [d for d in deltas if d.hard or d.soft or abs(d.severity) >= TOO_SMALL_TO_SAY]


def delta_lines(deltas: Iterable[ScoreDelta]) -> list[str]:
    """Each change in words. A scorer that moved in two tiers says which each is."""
    said = worth_saying(deltas)
    names = [d.scorer for d in said]
    return [d.line(tiers=names.count(d.scorer) > 1) for d in said]


#: Ground under hard flags that is said where the count of them is the same.
HARD_GROUND_SAID_M = 50.0


def ground_line(metres: float) -> list[str]:
    """Those metres in words, or nothing where they are not worth any."""
    if abs(metres) <= HARD_GROUND_SAID_M:
        return []
    return [f"{metres:+.0f} m of hard-flagged ground"]


#: Why a line was left, where no scorer says it. The first two whatever the scorers say.
LEFT_FOR_SAID = {
    "check": "it fails the check this was for",
    "remarks": "what you said after earlier runs settled it",
    "distance": "further from the distance asked for",
    "longer": "longer",
}


#: Said of a passed-over way where the line it was scored against has changed since.
EARLIER_SAID = "against the line as it was then, which has changed here since"

#: Said of one that the line now runs.
TAKEN_SAID = "not taken then, and the line runs it now"


class Alternative(BaseModel):
    """A line the loop scored and did not keep, for the stretch where it differs.

    Scope 9 wants these drawn as dashed lines. `points` is that stretch and not the whole
    route: the rest is the line already on the map.
    """

    model_config = ConfigDict(frozen=True)

    #: How the sheet names it: `B`, `C`, ... with `A` always the line that was kept.
    option: str
    #: What the loop called it - `original` or `alternative 2`, as `TradeOff` names them.
    label: str
    #: `[lat, lon]` pairs.
    points: list[tuple[float, float]] = Field(default_factory=list)
    #: Metres longer (or shorter) than the line that was kept.
    length_delta_m: float = 0.0
    score_deltas: list[ScoreDelta] = Field(default_factory=list)
    #: Metres under a hard flag more (or less) than on the line kept, in the tier that tells them
    #: apart, and nought where its count of hard flags says it. A flag is one, be it about 200 m
    #: of a dangerous road or 30, so the counts can be equal and the lines not (ADR 0128).
    hard_ground_delta_m: float = 0.0
    #: Why it was left for a way that was taken, where the scorers have nothing to say for that
    #: way: the line still failed the `check`, the runner's own `remarks`, or its length alone.
    left_for: Literal["check", "remarks", "distance", "longer"] | None = None
    #: Scorers that did not measure both lines, so `score_deltas` says nothing about them.
    not_compared: list[str] = Field(default_factory=list)
    #: Its safety ruled it out, and nothing else was scored (ADR 0129).
    safety_only: bool = Field(default=False, exclude_if=lambda only: not only)
    #: Why it was left although it may be the safer line. `length`: it scored better, and adds
    #: more to a run already as long as it may be than what it takes off is worth. `target`: it
    #: takes the run off the distance asked for, and was never scored.
    aside: Literal["length", "target"] | None = None
    #: `[lat, lon]` of the hard-flagged ground this way leaves, on the line as it then stood. What
    #: of it the final line still has is what the runner is told of (`core.plan.lengths`).
    goes_round: list[tuple[float, float]] = Field(default_factory=list)
    #: What became of it after its try. `taken`: the line runs it now, so there is nothing left to
    #: choose. `earlier`: the line between its ends has changed, and what is said of it here is
    #: against the line as it was.
    since: Literal["taken", "earlier"] | None = Field(
        default=None, exclude_if=lambda since: since is None
    )
    #: What the runner has asked of the run since that this way goes against: it runs through an
    #: area to avoid, along such a street, or past a point to go by. It is not offered then.
    against: str | None = Field(default=None, exclude_if=lambda against: against is None)

    @property
    def difference(self) -> str:
        """What the scorers said of it against the line kept, on one line."""
        if self.aside == "target":
            return "not scored, because it takes the run off the distance asked for"
        lines = [*ground_line(self.hard_ground_delta_m), *delta_lines(self.score_deltas)]
        if self.left_for in ("check", "remarks"):
            lines.insert(0, LEFT_FOR_SAID[self.left_for])
        elif self.left_for is not None:
            why = LEFT_FOR_SAID[self.left_for]
            lines = [*lines, why] if lines else [f"the same flags, and {why}"]
        if self.safety_only:
            lines.append("ruled out by its safety or a failed check, so nothing else was scored")
        if self.not_compared:
            lines.append(f"not scored on both lines: {', '.join(self.not_compared)}")
        lines = lines or ["no scorer differs"]
        if self.since == "earlier":
            lines.append(EARLIER_SAID)
        if self.against:
            lines.append(self.against)
        return "; ".join(lines)


class Attempt(BaseModel):
    """What the loop tried on one flagged segment (scope 8.1 step 6, scope 9).

    The sheet owes "what was tried" beside every flagged segment, and until M34 the loop
    threw it away: a flag that survived five rounds and one nobody attempted read the same.
    """

    model_config = ConfigDict(frozen=True)

    round: int = Field(ge=1)
    #: The segment as it was named when the loop worked on it. A reroute renumbers, so a
    #: reader matches an attempt to the final line by `start_m` and `end_m`.
    segment_id: str
    #: The stretch on the final line, or `None` when that ground is no longer on it.
    start_m: float | None = None
    end_m: float | None = None
    scorer: str | None = None
    reason_code: str | None = None
    #: The tier of the flags it was for.
    tier: Tier | None = None
    #: `rerouted`: an alternative was adopted. `kept`: alternatives were scored and none was
    #: better. `too_long`: the first option was better, and adds more metres to a run already as
    #: long as it may be than what it takes off is worth. `off_target`: every way there was takes
    #: the run off the distance asked for. `no_alternative`: the router had none to offer.
    #: `not_scored`: it had, and the clock or the calls ran out before any was scored in full.
    #: `fails_check`: each it had fails a check the line passes. `less_known`: a service that
    #: answered for the line did not for them.
    #: `no_stop`: for a gap in water or toilets, nothing near the line would break it (ADR 0137).
    outcome: Literal[
        "rerouted",
        "kept",
        "too_long",
        "off_target",
        "no_alternative",
        "not_scored",
        "fails_check",
        "less_known",
        "no_stop",
    ]
    #: The water or toilet the ways were drawn by, where the try was for a gap in them. With
    #: `no_stop`, the one that would split it best, and what that leaves.
    past: str | None = Field(default=None, exclude_if=lambda past: past is None)
    #: Which line was kept, by its loop label.
    kept: str = "original"
    options: list[Alternative] = Field(default_factory=list)


class Observation(BaseModel):
    """What a model reported seeing in an aerial image of one flagged segment (ADR 0083).

    Scope 11 caps how far this may be believed: advisory, at most half confidence, and never
    grounds to drop a flag. The cap is a bound on the field so that no producer can exceed it.
    """

    model_config = ConfigDict(frozen=True)

    segment_id: str
    question: str
    answer: str
    confidence: float = Field(ge=0.0, le=0.5)
    #: Which imagery was looked at.
    provider: str
    #: Why this segment was worth looking at.
    reason: str

    @property
    def text(self) -> str:
        return f"{self.question} {self.answer} (confidence {self.confidence:.1f}, {self.provider})"


class Jump(BaseModel):
    """A straight run from the line to an end of a chosen stretch that does not reach it."""

    model_config = ConfigDict(frozen=True)

    line: LatLon
    stretch: LatLon
    gap_m: float
    #: How far along the line `line` was when last looked at. A line can come by it again.
    at_m: float | None = None


class LooseStretch(BaseModel):
    """A stretch the runner chose that does not start or end on the line (ADR 0124)."""

    model_config = ConfigDict(frozen=True)

    begins: LatLon
    ends: LatLon
    jumps: list[Jump]
    begins_m: float | None = None
    ends_m: float | None = None


class Plan(BaseModel):
    """Everything a plan sheet is rendered from, and everything a refresh needs."""

    id: str
    request: PlanRequest
    route: Route
    #: What a name in `request.avoid_names` was read as when this line was drawn, by the name the
    #: runner typed: only those that no street has (ADR 0117). The next line reads them afresh.
    avoid_read: dict[str, str] = Field(default_factory=dict)
    #: Whether a router drew every point of `route`, and so whether its crossings can be asked
    #: of the nodes it shares with other ways (ADR 0090). The points say so while a plan is
    #: made and lose it in the file; `None` is a plan stored before this was kept.
    drawn_on_ways: bool | None = None
    #: Where only parts of it were, the first and last point of each: a stretch put in by hand
    #: takes nothing from what is known of the rest.
    drawn_parts: list[tuple[int, int]] = Field(default_factory=list)
    #: The chosen stretches the line still jumps to and from, for as long as it does.
    loose: list[LooseStretch] = Field(default_factory=list)
    segments: list[Segment] = Field(default_factory=list)
    results: list[ScorerResult] = Field(default_factory=list)
    etas: list[datetime] = Field(default_factory=list)
    residual_flags: list[Flag] = Field(default_factory=list)
    trade_offs: list[TradeOff] = Field(default_factory=list)
    #: What the loop tried on each segment it worked on, with the lines it passed over.
    #: Empty in repair mode, and on a plan stored before M34.
    attempts: list[Attempt] = Field(default_factory=list)
    #: What the imagery spot-check reported, when one ran. Never a flag, never a measurement.
    observations: list[Observation] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    #: Set when a start window was given and the planner chose the hour inside it.
    start_choice: StartChoice | None = None
    #: Scope 6.2's obligations about the pacing model itself - the population curve
    #: disclosure, and "longest recorded effort is 42 km against a 100 km plan".
    #: Produced with the ETAs and stored here rather than handed straight to the
    #: renderer, which is what `repair` did until M5.2: `longrun export` re-rendered a
    #: stored plan without them, and `tools/` and `api/` return this schema, so every
    #: later consumer would have been blind to the extrapolation warning.
    pacing_caveats: list[str] = Field(default_factory=list)
    coverage: CoverageManifest = CoverageManifest()
    manifest: Manifest = Manifest()
    #: The scope 7.9 checklist as run against this plan. `None` means verification
    #: never ran, which is not the same as running clean - scope 8.1 step 9 needs the
    #: named offenders to reroute, and a sheet must not imply checks that never happened.
    verify: VerifyReport | None = None
    #: Gain, loss, grade histogram and the longest sustained runs. Stored for the same
    #: reason as `verify`: `longrun export` renders a sheet from a plan file alone, and
    #: recomputing this would mean re-reading a DEM the plan may no longer have.
    elevation: ElevationProfile | None = None
    profile: PreferenceProfile = PreferenceProfile()
    #: Scope 7.1's acceptance metrics: the LTS fraction, the LTS 4 count and the detour
    #: ratio. The first two are free - `segment_hostility` has written them into its route
    #: summary since M1 and nothing ever read them. The third needs a second routing call
    #: and so is measured only where scope 7.1 asks for it, "for a set of reference
    #: routes": `longrun metrics --router` fills it, and an ordinary plan leaves it `None`
    #: rather than spending an API call and 180 s of latency budget on a number nobody
    #: asked this plan for.
    metrics: dict[str, Any] = Field(default_factory=dict)
    #: Water, toilets, food, bailouts, crew points, hazards and gates - merged from every
    #: scorer's own list and sorted along the route. Scope 9's GPX and the FIT/TCX courses
    #: are written from this.
    #:
    #: Stored rather than derived from `results` on demand, for the reason `pacing_caveats`,
    #: `verify` and `elevation` give above: `longrun export` renders a stored plan and must
    #: not have to re-derive anything.
    waypoints: list[PlanWaypoint] = Field(default_factory=list)
    #: Turn-by-turn directions (scope 7.2, 9), or which of four reasons there are none.
    #:
    #: Stored for the same reason as `verify` and `elevation`: `longrun export` renders a
    #: stored plan and cannot re-ask a router it no longer has. The default is
    #: `checked=False` with no reason, which no producer leaves in place.
    cues: CueSheet = Field(default_factory=CueSheet)
    status: PlanStatus = "complete"

    @field_validator("status", mode="before")
    @classmethod
    def _no_longer_waiting(cls, value: Any) -> Any:
        """A plan stored before ADR 0067 may say `needs_input`, and it still has to open.

        Such a plan rendered a whole route and stopped on one close call; its route is the
        one it would have kept, and its trade-off has no `chosen`, which the sheet shows as
        "not recorded". So it reads as complete - refusing to load it would lose the plan
        for want of an answer the planner no longer asks for.
        """
        return "complete" if value == "needs_input" else value

    @property
    def had_router(self) -> bool:
        """Whether a router drew this plan or was asked for its crew's drives, so that a refresh
        may ask one again. A line that was only scored asks none, whichever happens to run."""
        crew = self.result("crew_points")
        return self.manifest.drawn_with is not None or (
            crew is not None and any("drive_min" in m.values for m in crew.measurements)
        )

    @property
    def signals_to_cross_at(self) -> list[PlanWaypoint]:
        """The signals this plan counts on for the roads its line follows (ADR 0002). Every
        format a runner is handed says where they are, or the crossing is not at a signal."""
        return [w for w in self.waypoints if w.kind == "crossing"]

    @property
    def finish_time(self) -> datetime | None:
        return self.etas[-1] if self.etas else None

    def result(self, scorer: str) -> ScorerResult | None:
        return next((r for r in self.results if r.name == scorer), None)
