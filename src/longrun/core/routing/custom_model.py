"""The query-time costing model: six fitted parameters and one profile term.

Scope 7.1 states the shape:

> `priority` is a function of ~6 parameters: LTS 2/3/4 multipliers, unpaved multiplier,
> path/footway bonus, missing-sidewalk-on-collector multiplier. Surface and hills terms
> are set from the preference profile at query time.
> Hard exclude `access=private`, `foot=no`, `highway=motorway`, railway ROW.

Until this module existed all of that was one dict literal in `cli/plan.py` carrying a
single term (`lts >= 3` times 0.2), so five of the six parameters had never been written
down anywhere a fitter could reach them. The point of naming them is not tidiness: **a
parameter that does not reach the router is a knob attached to nothing**, and an optimiser
handed one will assign it a value and report an improvement.
`test_every_parameter_reaches_the_router` reads the emitted body.

Two of the scope's clauses come out differently once the deployed graph is read rather
than assumed, and both are recorded here because they are the kind of thing that otherwise
becomes a silent routing failure:

**The hard excludes are already enforced, in the server profile, and are not repeated
here.** `deploy/graphhopper/config-*-lts.yml`'s `foot` profile blocks `!foot_access` (which
is what `foot=no` becomes), `road_access == PRIVATE`, `road_class == MOTORWAY` and
`hike_rating >= 2`. A query-time custom model is *merged* with the profile's, so those
terms apply to every request whether or not this module mentions them. Emitting them again
would change the request body — and `CachedRouter` keys on the body, so a duplicate would
miss every route this project has recorded, for no change in where the route goes.
`test_the_server_profile_still_carries_the_hard_excludes` reads the config file, so the two
cannot drift apart quietly.

**`scenery_vs_directness` is the profile's third term** (scope 6.3, ADR 0072). Scenery
raises the path bonus and directness raises `distance_influence`; at 0 neither is emitted.

**The hills term is the fourth, and only on a graph that has slopes.** `average_slope`
exists where the graph was imported with elevation, and a model naming one the graph lacks
is refused as a routing error - as "no route exists", the wrong answer to "wrong graph".
So `with_hills` asks the router what it holds, and only when the runner has said something
about hills. On a graph without slopes the preference is scored (`scorers/grade.py`), not
routed, and the plan's "drawn with" line says so. **Hills never buy traffic**: no slope term
outweighs a stress term, and `hills.CheckedHills` compares the line drawn with the one hills
would not have touched.

The `lts` encoded value is ADR 0001's, present only on a graph built by the LTS importer.
`to_custom_model` takes `has_lts` and drops those three terms when it is false, for the
same reason.

**The sixth parameter reads sidewalks where the graph knows of them** (ADR 0133), and is on
every collector where it does not. `on_graph` asks, only when a fit has moved the parameter.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.profile import FittedRouting, PreferenceEntry, PreferenceProfile
    from longrun.core.routing.base import CostingModel

#: Multipliers below this are an exclusion rather than a preference. A fitter that drove a
#: term to 0.001 would be blocking a road class while reporting a taste, and the difference
#: matters to anybody reading why a route went the way it did.
MIN_MULTIPLIER = 0.01

#: Above this a single term swamps every other in the router's search and the fit stops
#: being about trade-offs at all.
MAX_MULTIPLIER = 5.0

#: The six fields, in the order `as_vector` and the grid use. Named once so a fitter, the
#: sheet and the round-trip test cannot disagree about what "the six parameters" are.
PARAMETER_NAMES: tuple[str, ...] = (
    "lts2",
    "lts3",
    "lts4",
    "unpaved",
    "path_bonus",
    "missing_sidewalk",
)

#: GraphHopper `surface` values that mean "not a made surface". Wider than the three the
#: first draft of this module used: `UNPAVED` and `GROUND` are both common in OSM and
#: omitting them would have left the unpaved multiplier silently not applying to most of
#: the ways it is about.
#:
#: M23 added the last three, and the reason is the same failure one layer down: the fitter
#: (`preferences.UNPAVED_SURFACES`) counted `compacted`, `fine_gravel` and `grass` as
#: unpaved and this list did not, so a vector fitted to prefer Marin's compacted fire roads
#: would have been costed on ways its own `unpaved` term never touched. All three are
#: `Surface` enum names in GraphHopper 11 (read from the jar, not assumed), and the order
#: appends rather than sorts so the emitted condition changes only by what was added.
UNPAVED_SURFACES: tuple[str, ...] = (
    "UNPAVED",
    "GRAVEL",
    "DIRT",
    "GROUND",
    "SAND",
    "COMPACTED",
    "FINE_GRAVEL",
    "GRASS",
)

#: OSM spellings GraphHopper folds into one of its own `Surface` values on import -
#: `Surface.SURFACE_MAP` in the 11.0 jar, disassembled rather than remembered. A way tagged
#: `surface=earth` is `DIRT` to the router, so it has to be unpaved to the fitter too.
SURFACE_ALIASES: dict[str, str] = {
    "metal": "PAVED",
    "sett": "COBBLESTONE",
    "unhewn_cobblestone": "COBBLESTONE",
    "earth": "DIRT",
    "pebblestone": "GRAVEL",
    "grass_paver": "GRASS",
}

#: The `road_class` values the path bonus matches, and the ones the missing-sidewalk
#: multiplier is about. Named so the emitted conditions and anything that *counts* ways by
#: class - a fitter, a route summary - read one list rather than two that agree today.
PATH_ROAD_CLASSES: tuple[str, ...] = ("PATH", "FOOTWAY")
COLLECTOR_ROAD_CLASSES: tuple[str, ...] = ("SECONDARY", "TERTIARY")


def osm_unpaved_surfaces() -> frozenset[str]:
    """`UNPAVED_SURFACES` as OSM spells them, aliases included."""
    return frozenset(value.lower() for value in UNPAVED_SURFACES) | frozenset(
        alias for alias, target in SURFACE_ALIASES.items() if target in UNPAVED_SURFACES
    )


#: `distance_influence` in every deployed `foot` profile: seconds a kilometre of detour must
#: save. A request may raise it and not lower it - GraphHopper 11 answers a lower one with a
#: 400 - so directness has a term here and scenery works through the path bonus instead.
SERVER_DISTANCE_INFLUENCE = 70.0

#: The same at full directness: at the graph's 5 km/h, a detour must save about half the time
#: it costs to walk.
DIRECT_DISTANCE_INFLUENCE = 350.0


#: Percent from one end of a block to the other, up or down, at each of which it counts as
#: more of a hill. The first is where `scorers/grade.py` calls a segment one.
HILL_STEPS_PCT = (3, 6)

#: What each step is worth against flatter ground at a weight of -1, and the flatter ground
#: against it at +1. Measured on 80 Ozarks routes: two steps of 0.6 cut the length at 6% and
#: over by about a quarter for 2% more distance. One step of 0.3 bought detours so long that
#: they climbed more in total than the hills they went round.
HILL_MULTIPLIER = 0.6

#: A block past the climb or descent limit the runner stated. Dearer, never closed: the only
#: way there may be over it.
PAST_LIMIT_MULTIPLIER = 0.3

#: The encoded value the terms below name. `max_slope` is not used: one steep stretch marks the
#: whole of a long rural edge, which is nine tenths of the Ozarks.
SLOPE_VALUE = "average_slope"

#: True on a road OpenStreetMap says has no sidewalk of its own (`lts.has_sidewalk` is False).
#: One nobody tagged is false here: unknown is not missing (scope 12). `regions/tags.py` writes
#: it as a tag of the same name, and a graph built before ADR 0133 has none.
SIDEWALK_VALUE = "no_sidewalk"


def _any_of(field: str, values: tuple[str, ...]) -> str:
    return " || ".join(f"{field} == {value}" for value in values)


class CustomModelParams(BaseModel):
    """The six parameters scope 7.1 fits, and nothing else.

    Every field is a `priority` multiplier: 1.0 is indifference, below 1.0 avoids, above
    1.0 seeks. Defaults are all 1.0 - see `NEUTRAL`.
    """

    model_config = ConfigDict(frozen=True)

    lts2: float = Field(default=1.0, ge=MIN_MULTIPLIER, le=MAX_MULTIPLIER)
    lts3: float = Field(default=1.0, ge=MIN_MULTIPLIER, le=MAX_MULTIPLIER)
    lts4: float = Field(default=1.0, ge=MIN_MULTIPLIER, le=MAX_MULTIPLIER)
    unpaved: float = Field(default=1.0, ge=MIN_MULTIPLIER, le=MAX_MULTIPLIER)
    path_bonus: float = Field(default=1.0, ge=MIN_MULTIPLIER, le=MAX_MULTIPLIER)
    missing_sidewalk: float = Field(default=1.0, ge=MIN_MULTIPLIER, le=MAX_MULTIPLIER)

    @property
    def is_neutral(self) -> bool:
        """Whether this expresses no preference at all.

        Read by the plan sheet: a route drawn with a neutral model was drawn by stock
        `foot_priority`, and saying so is the difference between "we tuned this" and "we
        did not", which risk R1 makes a live question.
        """
        return all(getattr(self, name) == 1.0 for name in PARAMETER_NAMES)

    def as_vector(self) -> tuple[float, ...]:
        """The six values in `PARAMETER_NAMES` order, for a fitter with no field names."""
        return tuple(float(getattr(self, name)) for name in PARAMETER_NAMES)

    @classmethod
    def from_vector(cls, values: tuple[float, ...] | list[float]) -> CustomModelParams:
        if len(values) != len(PARAMETER_NAMES):
            raise ValueError(f"expected {len(PARAMETER_NAMES)} parameters, got {len(values)}")
        return cls(**dict(zip(PARAMETER_NAMES, (float(value) for value in values), strict=True)))


#: What ships. Every multiplier 1.0, so the router's own `foot_priority` decides.
#:
#: ADR 0021, and risk R1 is the measurement behind it: M0 compared `avoid` against
#: `neutral` on four route pairs and found a detour of at most 0.8%, because stock
#: `foot_priority` already keeps pedestrians off arterials. Shipping a non-neutral default
#: would bake in an assumption nobody has measured, which is what R1 warns against.
NEUTRAL = CustomModelParams()

#: The one non-neutral vector this project has used, preserved because
#: `--avoid-high-stress` is a documented flag and M5.4 measured what it does. Opt-in.
AVOID_HIGH_STRESS = CustomModelParams(lts3=0.2, lts4=0.2)


def _lts_terms(params: CustomModelParams) -> list[dict[str, str]]:
    """The three LTS multipliers, emitted only when they say something.

    A term of 1.0 is omitted rather than written as `multiply_by: "1"`. Two reasons, and
    the second is the one that bites: a shorter body is easier to read in a cassette, and
    `CachedRouter` keys on the body, so emitting no-op terms would make a neutral request
    hash differently from a request with no model and miss its own recording.
    """
    terms: list[dict[str, str]] = []
    for level, value in ((2, params.lts2), (3, params.lts3), (4, params.lts4)):
        terms.extend(_term(f"lts == {level}", value))
    return terms


def _term(condition: str, value: float) -> list[dict[str, str]]:
    """One rule saying "ways matching `condition` are worth `value` times the rest".

    **GraphHopper refuses a priority above 1** - "maximum of value '4' cannot be larger than
    1" - and it refuses the whole request, which reaches a caller as "no pedestrian route".
    Until M23 a seek (`value > 1`) was emitted as `multiply_by: "4"`, so every vector that
    sought anything, and every profile saying `surface: dirt`, was a request the router
    turned down; found the first time one was sent to a live graph. It had never been sent
    because nothing but the fitter's grid produces one and nothing consumes a fitted vector.

    So a seek is written as an avoid on the complement: "paths are worth 4x the rest" is
    `!(paths) * 0.25`. Every ratio between two ways is the same, which is all a priority
    means and all `tuning.cost` reasons about, and no way's priority exceeds the server's
    own. What is not identical is the ratio to `distance_influence`, which scales the other
    way - the cost of a route is a priority-weighted time plus a distance term, and making
    the rest dearer is not the same as making paths cheaper. That is the only form the
    server accepts, and the direction it errs in is towards the runner's preference.
    """
    if value == 1.0:
        return []
    if value < 1.0:
        return [{"if": condition, "multiply_by": _number(value)}]
    return [{"if": f"!({condition})", "multiply_by": _number(1.0 / value)}]


def _number(value: float) -> str:
    """A multiplier as GraphHopper wants it: a string, and never in exponent form.

    `str(1e-05)` is `"1e-05"`, which the expression parser rejects. `MIN_MULTIPLIER` keeps
    values above that today, but the formatting is pinned here rather than relying on the
    bound to stay where it is.
    """
    return f"{round(value, 4):g}"


def effective_params(
    params: CustomModelParams, profile: PreferenceProfile | None
) -> CustomModelParams:
    """The multipliers the router actually applies: the fitted ones, with the profile's
    stated surface term multiplied on (scope 7.1 splits them; see `_surface_terms`).

    One function because two readers need the same answer. `_surface_terms` emits these,
    and `tuning.fit` has to cost pairs with them too: a runner who stated "dirt" already has
    unpaved ways rewarded at query time, and a fit that ignored that would learn the same
    preference again and have it applied twice. Clamped to the multiplier bounds, which the
    emitted terms were not below `MIN_MULTIPLIER` until M23 - a stated "paved" on a fitted
    0.01 wrote 0.0001, an exclusion wearing a preference's clothes.
    """
    unpaved, path_bonus = params.unpaved, params.path_bonus
    if profile is not None:
        surface, weight = profile.surface.value, profile.surface.weight
        if surface == "dirt":
            unpaved *= 1.0 + weight
            path_bonus *= 1.0 + weight
        elif surface == "paved":
            unpaved *= max(MIN_MULTIPLIER, 1.0 - weight)
        path_bonus *= 1.0 + max(0.0, float(profile.scenery_vs_directness.value))

    def bounded(value: float) -> float:
        return min(max(value, MIN_MULTIPLIER), MAX_MULTIPLIER)

    return params.model_copy(
        update={"unpaved": bounded(unpaved), "path_bonus": bounded(path_bonus)}
    )


def _surface_terms(
    params: CustomModelParams, profile: PreferenceProfile | None
) -> list[dict[str, str]]:
    """The unpaved multiplier and the path bonus, with the profile's surface term on top.

    Scope 7.1 splits these deliberately: `unpaved` and `path_bonus` are *fitted*, and the
    surface preference is *stated*. A runner who says "dirt" is not making a claim the
    fitter should overrule, so the profile term multiplies the fitted one rather than
    replacing it - and a profile that says nothing leaves the fitted value exactly as it
    was, which is what keeps a neutral vector emitting no term at all.
    """
    applied = effective_params(params, profile)
    unpaved, path_bonus = applied.unpaved, applied.path_bonus

    return [
        *_term(_any_of("surface", UNPAVED_SURFACES), unpaved),
        *_term(_any_of("road_class", PATH_ROAD_CLASSES), path_bonus),
    ]


def _sidewalk_terms(params: CustomModelParams, *, has_sidewalks: bool) -> list[dict[str, str]]:
    """Scope 7.1's sixth parameter: the missing-sidewalk-on-collector multiplier.

    On a graph that does not say which roads lack one, it is on every collector. That is what
    it always was, and what the pairs a fit is made from still count (`WayClass.is_collector`),
    so leaving it out would draw a line the fit was never checked on. The plan says which.
    """
    collector = _any_of("road_class", COLLECTOR_ROAD_CLASSES)
    where = f"{SIDEWALK_VALUE} && ({collector})" if has_sidewalks else collector
    return _term(where, params.missing_sidewalk)


def _slope_terms(
    params: CustomModelParams, profile: PreferenceProfile | None, *, strict: bool = False
) -> list[dict[str, Any]]:
    """Scope 7.1's hills term: seek or avoid, then the stated limits by direction of travel.

    No slope outweighs a stress term. A road busier than the runner tolerates, and LTS 4 always,
    is as dear as the slope terms can make a calmer one, whatever its own slope, wherever the
    vector has a term against it. What that term takes off already counts: charged twice, one
    kilometre of highway was worth a detour of four times the route.

    The shipped vector has no such term. `strict` holds every busy road dear all the same, and
    `hills.CheckedHills` asks for it only when a line has come back busier: asked for always, it
    drew "avoid hills" up the quiet hills of the Ozarks to stay off roads the runner was on.
    """
    if profile is None:
        return []
    grade = profile.grade.value
    terms: list[dict[str, str]] = []
    for pct in HILL_STEPS_PCT:
        hilly = f"{SLOPE_VALUE} >= {pct} || {SLOPE_VALUE} <= -{pct}"
        terms += _term(hilly, HILL_MULTIPLIER ** -float(grade.hills))
    dearest = HILL_MULTIPLIER ** (len(HILL_STEPS_PCT) * abs(float(grade.hills)))
    limits = _stated_limits(profile)
    if "max_climb_pct" in limits:
        terms += _term(f"{SLOPE_VALUE} > {grade.max_climb_pct:g}", PAST_LIMIT_MULTIPLIER)
    if "max_descent_pct" in limits:
        terms += _term(f"{SLOPE_VALUE} < -{grade.max_descent_pct:g}", PAST_LIMIT_MULTIPLIER)
    if not terms:
        return []
    if limits:
        dearest *= PAST_LIMIT_MULTIPLIER
    busy: list[dict[str, Any]] = []
    for level in range(min(int(profile.traffic_tolerance.value), 3) + 1, 5):
        already = min(1.0, {2: params.lts2, 3: params.lts3, 4: params.lts4}[level])
        if already == 1.0 and not strict:
            continue
        condition = "else_if" if busy else "if"
        by = _number(min(1.0, dearest / already))
        busy.append({condition: f"lts == {level}", "multiply_by": by})
    return [*busy, {"else": "", "do": terms}] if busy else terms


def _stated_limits(profile: PreferenceProfile) -> set[str]:
    """The grade limits somebody said. The shipped 10% is nobody's statement, and routing on it
    would make a plan something other than neutral (ADR 0021); so would an inferred one.

    A profile written before parts were recorded, or by hand, does not say which it means. There
    a limit that is not the shipped one was somebody's.
    """
    from longrun.core.models.profile import GradePreference, Provenance

    entry, shipped = profile.grade, GradePreference()
    limits = {"max_climb_pct", "max_descent_pct"}
    if entry.stated_parts:
        return limits & set(entry.stated_parts)
    if entry.provenance == Provenance.INFERRED:
        return set()
    return {name for name in limits if getattr(entry.value, name) != getattr(shipped, name)}


def to_custom_model(
    params: CustomModelParams = NEUTRAL,
    profile: PreferenceProfile | None = None,
    *,
    has_lts: bool = True,
    has_slopes: bool = False,
    has_sidewalks: bool = False,
    strict_hills: bool = False,
) -> CostingModel:
    """Build the GraphHopper custom model this parameter vector and profile imply.

    Returns `{}` when there is nothing to say, because an empty model and an absent one
    must reach the router as the same request: `route_body` omits `custom_model` for a
    falsy model, and `CachedRouter` keys on the body. That is what keeps a neutral plan
    replaying against a cassette recorded before this module existed.

    The hard excludes are not here. They are in the server profile, which a query-time
    model is merged with rather than replacing - see this module's docstring.
    """
    priority: list[dict[str, Any]] = []
    if has_lts:
        priority.extend(_lts_terms(params))
    priority.extend(_surface_terms(params, profile))
    priority.extend(_sidewalk_terms(params, has_sidewalks=has_sidewalks))
    if has_slopes and has_lts:
        priority.extend(_slope_terms(params, profile, strict=strict_hills))
    model: dict[str, object] = {"priority": priority} if priority else {}
    if (influence := _distance_influence(profile)) is not None:
        model["distance_influence"] = influence
    return model


def _distance_influence(profile: PreferenceProfile | None) -> int | None:
    """What a runner who prefers the direct way has sent, or `None` for the server's own."""
    directness = 0.0 if profile is None else -float(profile.scenery_vs_directness.value)
    if directness <= 0:
        return None
    return round(
        SERVER_DISTANCE_INFLUENCE
        + min(directness, 1.0) * (DIRECT_DISTANCE_INFLUENCE - SERVER_DISTANCE_INFLUENCE)
    )


def describe(params: CustomModelParams) -> str:
    """One line for the plan sheet, naming the vector the route was drawn with.

    Risk R1 is why this is rendered rather than stored silently: whether these parameters
    help is an open question, so a plan says which of them were applied to it.
    """
    if params.is_neutral:
        return _NEUTRAL
    return ", ".join(
        f"{name}={value:g}"
        for name, value in zip(PARAMETER_NAMES, params.as_vector(), strict=True)
        if value != 1.0
    )


#: Why a plan's lines were drawn with the vector they were. Four answers, and the sheet says
#: which: a runner who asked for neutral over their own fit should not read "unfitted".
DrawnBy = Literal["neutral", "fitted", "asked-neutral", "avoid-high-stress"]

#: Whether a hills preference drew the line, and if not, what stopped it.
HillsAre = Literal["routed", "graph-has-no-slopes", "graph-has-no-lts", "busier-roads"]

#: Where the sixth parameter's term was put, once a graph has been asked.
SidewalksAre = Literal["missing", "every-collector"]

_ROUTED = "; routed on your hills preference"
_NOT_ROUTED = "; your hills preference is scored but not routed: "
_NOT_USED = "; your hills preference was not used"
_EVERY_COLLECTOR = (
    "; missing_sidewalk is on every secondary and tertiary road, because this graph does not "
    "say which have no sidewalk"
)

#: What the profile adds to the vector. No `;` in it, so that a redraw can replace it.
_FROM_PROFILE = "; from your profile: "

#: That the words before it are not about all of the line, and what they had become by then. True
#: of whatever was put in: another way, one passed over when the plan was made, a line by hand.
_CHOSEN = "; a stretch was replaced later, when your profile added: "

#: The head of the line where there is no vector, when nothing is sent and when something is.
_NEUTRAL = "neutral (stock foot_priority; the six scope 7.1 parameters are unfitted)"
_NO_FIT = "stock foot_priority, with none of the six scope 7.1 parameters fitted"
_ASKED_NEUTRAL = "neutral, as asked (stock foot_priority)"
_ASKED_NO_FIT = "stock foot_priority with no fitted vector, as asked"
_HEADS = ((_NEUTRAL, _NO_FIT), (_ASKED_NEUTRAL, _ASKED_NO_FIT))


class DrawnWith(BaseModel):
    """The vector a plan's lines were drawn with, and why that one (ADR 0021, ADR 0051).

    Kept on the manifest rather than read back from the plan's profile, because the profile
    says what the runner *has* and `--neutral` or `--avoid-high-stress` can draw a plan with
    something else. ADR 0021 promised the sheet would say which vector drew the route; until
    M24 nothing did, because nothing but `--avoid-high-stress` ever drew with one.
    """

    model_config = ConfigDict(frozen=True)

    params: CustomModelParams = NEUTRAL
    source: DrawnBy = "neutral"
    #: What became of the runner's `grade` preference, where they have one. `None`: nothing said.
    hills: HillsAre | None = None
    #: Where the missing-sidewalk term was put. `None`: it says nothing, or no graph was asked.
    sidewalks: SidewalksAre | None = None
    #: The sheet's line, composed once here so the CLI, the API and MCP cannot word it apart.
    text: str = ""


class KnowsItsGraph(Protocol):
    """The one question `on_graph` has for a router."""

    def encoded_values(self) -> frozenset[str]: ...


def on_graph(
    drawn: DrawnWith, profile: PreferenceProfile | None, router: KnowsItsGraph
) -> DrawnWith:
    """`drawn` as this router's graph can carry it: which terms it has the values for."""
    return with_hills(with_sidewalks(drawn, router), profile, router)


def with_sidewalks(drawn: DrawnWith, router: KnowsItsGraph) -> DrawnWith:
    """`drawn`, saying whether its missing-sidewalk term can be about missing sidewalks here.

    Asked only when the vector has moved that term, as `with_hills` asks only about hills.
    """
    if drawn.params.missing_sidewalk == 1.0:
        return drawn
    if SIDEWALK_VALUE in router.encoded_values():
        return drawn.model_copy(update={"sidewalks": "missing"})
    return drawn.model_copy(
        update={"sidewalks": "every-collector", "text": f"{drawn.text}{_EVERY_COLLECTOR}"}
    )


def with_hills(
    drawn: DrawnWith, profile: PreferenceProfile | None, router: KnowsItsGraph
) -> DrawnWith:
    """`drawn`, saying whether the runner's hills reach the router on this graph.

    The router is asked only when there is something to route, so a plan with no view on
    hills makes the requests it always made.
    """
    if not _slope_terms(drawn.params, profile):
        return drawn
    if drawn.source == "asked-neutral":
        return drawn.model_copy(update={"text": f"{drawn.text}{_NOT_USED}"})
    held = router.encoded_values()
    if SLOPE_VALUE not in held:
        return hills_unused(drawn, "graph-has-no-slopes", "this graph has no slopes")
    if "lts" not in held:
        why = "this graph does not rate traffic, which hills may not make worse"
        return hills_unused(drawn, "graph-has-no-lts", why)
    return _hills_routed(drawn, drawn.text)


def _hills_routed(drawn: DrawnWith, before: str) -> DrawnWith:
    text = f"{_headed(before, sent=True)}{_ROUTED}"
    return drawn.model_copy(update={"hills": "routed", "text": text})


def _headed(text: str, *, sent: bool) -> str:
    """`text`, called neutral only when nothing of the runner's is sent (ADR 0133)."""
    for neutral, otherwise in _HEADS:
        old, new = (neutral, otherwise) if sent else (otherwise, neutral)
        if text.startswith(old):
            return new + text.removeprefix(old)
    return text


def hills_unused(drawn: DrawnWith, hills: HillsAre, why: str) -> DrawnWith:
    """`drawn`, without hills and saying why."""
    before = drawn.text.removesuffix(_ROUTED)
    before = _headed(before, sent=_FROM_PROFILE in before)
    return drawn.model_copy(update={"hills": hills, "text": f"{before}{_NOT_ROUTED}{why}"})


def hills_again(drawn: DrawnWith) -> DrawnWith:
    """`drawn`, for a new line: hills that put the last one on busier roads are tried again.

    That was measured on a line about to be replaced, and says nothing about the next. What
    the graph lacks it lacks still, so the other two reasons stand.
    """
    if drawn.hills != "busier-roads":
        return drawn
    return _hills_routed(drawn, drawn.text.partition(_NOT_ROUTED)[0])


def drawn_again(drawn: DrawnWith | None, profile: PreferenceProfile | None) -> DrawnWith:
    """What a stored plan's next line is drawn with: its own vector, and what `profile` adds.

    The profile on a plan may have been renewed since its line was drawn, and `costing` reads
    the one that is there, so what it adds is said again here. A plan with no record has no
    vector, and today's fit is not its own.
    """
    drawn = drawn or DrawnWith(text=describe(NEUTRAL))
    drawn = drawn.model_copy(update={"text": drawn.text.partition(_CHOSEN)[0]})
    drawn = hills_again(drawn)
    if drawn.hills is not None and not _slope_terms(drawn.params, profile):
        text = drawn.text.removesuffix(_ROUTED).partition(_NOT_ROUTED)[0]
        drawn = drawn.model_copy(update={"hills": None, "text": text})
    # What the profile adds goes where `drawn_with` put it: before what was found of the graph.
    ends = [_EVERY_COLLECTOR, _ROUTED, _NOT_ROUTED, _NOT_USED]
    text = re.sub(rf"{_FROM_PROFILE}[^;]*", "", drawn.text)
    at = min((found for end in ends if (found := text.find(end)) >= 0), default=len(text))
    text = f"{text[:at]}{_from_profile(drawn.params, profile)}{text[at:]}"
    text = _headed(text, sent=costing(drawn, profile) is not None)
    return drawn.model_copy(update={"text": text})


def with_choice(drawn: DrawnWith, profile: PreferenceProfile | None) -> DrawnWith:
    """`drawn`, for a line with a stretch of it replaced. The rest is as it was drawn, so those
    words stay, and what the profile adds by now is said after them where it has been renewed.
    Of the profile alone: the vector is the plan's own, and hills are weighed on whole lines."""
    then = re.search(rf"{_FROM_PROFILE}[^;]*", drawn.text.partition(_CHOSEN)[0])
    now = _from_profile(drawn.params, profile)
    clause = f"{_CHOSEN}{now.removeprefix(_FROM_PROFILE) or 'nothing'}"
    if now == (then.group() if then else "") or clause in drawn.text:
        return drawn
    return drawn.model_copy(update={"text": f"{drawn.text}{clause}"})


def costing(
    drawn: DrawnWith, profile: PreferenceProfile | None, *, strict_hills: bool = False
) -> CostingModel | None:
    """The model a line is drawn with, or `None` for none. A redraw of a stored plan rebuilds
    it from the plan's own record, so it needs no second answer from the router."""
    model = to_custom_model(
        drawn.params,
        profile,
        has_slopes=drawn.hills == "routed",
        has_sidewalks=drawn.sidewalks == "missing",
        strict_hills=strict_hills,
    )
    return model or None


def drawn_with(
    profile: PreferenceProfile | None,
    *,
    neutral: bool = False,
    avoid_high_stress: bool = False,
) -> DrawnWith:
    """The vector a new plan is drawn with: the flag asked for, else the runner's own fit.

    The one place that choice is made. `cli/plan.py`, `api/app.py` and the MCP `route` tool
    each picked between NEUTRAL and AVOID_HIGH_STRESS with their own line, and a third
    option added to two of them would be a capability one surface had (scope 3.9).

    A fitted vector is used only because the runner saved it (`longrun tune --save`, ADR
    0051): ADR 0021's "the default for the runner it was fitted for", read from the one file
    that is theirs. `neutral` is the way back to stock `foot_priority` for one plan without
    editing it: of a fit, and of hills. What the runner states of surface and scenery is sent
    with whichever vector is chosen, and the line says so.
    """
    if neutral and avoid_high_stress:
        raise ValueError("--neutral and --avoid-high-stress ask for two different vectors")
    entry = None if profile is None else profile.routing
    fitted = NEUTRAL if entry is None else entry.value.params
    unused = "" if fitted.is_neutral else f"; your fitted vector ({describe(fitted)}) was not used"
    if avoid_high_stress:
        drawn = DrawnWith(
            params=AVOID_HIGH_STRESS,
            source="avoid-high-stress",
            text=f"avoid-high-stress, as asked: {describe(AVOID_HIGH_STRESS)}{unused}",
        )
    elif neutral:
        drawn = DrawnWith(source="asked-neutral", text=f"{_ASKED_NEUTRAL}{unused}")
    elif entry is None or fitted.is_neutral:
        drawn = DrawnWith(text=describe(NEUTRAL))
    else:
        drawn = DrawnWith(params=fitted, source="fitted", text=_fitted_text(entry))
    # Neutral is said of the model itself, so a term with no words of its own cannot hide in it.
    text = _headed(drawn.text, sent=costing(drawn, profile) is not None)
    return drawn.model_copy(update={"text": f"{text}{_from_profile(drawn.params, profile)}"})


def _from_profile(params: CustomModelParams, profile: PreferenceProfile | None) -> str:
    """What the stated surface and scenery add to `params`, in words, or "" for nothing.

    Read off `effective_params`, which is what is sent. Where the vector has a view of the same
    ways the figure is what the two come to, since that is what they are weighed by.
    """
    if profile is None:
        return ""
    applied, surface = effective_params(params, profile), profile.surface
    said: list[str] = []
    if applied.unpaved != params.unpaved:
        said.append(_weighed("unpaved ways", applied.unpaved, params.unpaved, [surface.value]))
    if applied.path_bonus != params.path_bonus:
        why = ["dirt"] if surface.value == "dirt" and surface.weight else []
        why += ["scenery"] if profile.scenery_vs_directness.value > 0 else []
        said.append(_weighed("paths and footways", applied.path_bonus, params.path_bonus, why))
    if (influence := _distance_influence(profile)) is not None:
        said.append(
            f"a detour must save {influence} s for each km it adds (usually "
            f"{SERVER_DISTANCE_INFLUENCE:g}) for directness"
        )
    return _FROM_PROFILE + ", ".join(said) if said else ""


def _weighed(ways: str, value: float, fitted: float, why: list[str]) -> str:
    """One multiplier as a runner would say it: "paths and footways preferred 1.8 to 1"."""
    by = "preferred" if value > 1.0 else "avoided"
    if value == 1.0:
        return f"{ways} left alone, as {' and '.join(why)} and the vector cancel out"
    much = f"{by} {max(value, 1.0 / value):.3g} to 1"
    whose = why if fitted == 1.0 else [*why, "the vector together"]
    return f"{ways} {much} for {' and '.join(whose)}"


def _fitted_text(entry: PreferenceEntry[FittedRouting]) -> str:
    """The sheet's line for a saved fit: whose, when, from how much, and what it beat."""
    record = entry.value
    who = (
        f"fitted for {record.labeler}"
        if record.labeler
        else f"from your profile ({entry.provenance.name.lower()})"
    )
    when = f" on {entry.updated:%Y-%m-%d}" if entry.updated else ""
    pairs = f" from {record.pairs} pairs" if record.pairs else ""
    held = (
        f"; held out {record.held_out:.0%} against neutral's {record.neutral_held_out:.0%}"
        if record.held_out is not None and record.neutral_held_out is not None
        else ""
    )
    return f"{who}{when}{pairs}: {describe(record.params)}{held}"


__all__: list[str] = [
    "AVOID_HIGH_STRESS",
    "DrawnBy",
    "DrawnWith",
    "HillsAre",
    "SidewalksAre",
    "SIDEWALK_VALUE",
    "hills_unused",
    "costing",
    "drawn_again",
    "with_choice",
    "drawn_with",
    "on_graph",
    "with_hills",
    "with_sidewalks",
    "MAX_MULTIPLIER",
    "MIN_MULTIPLIER",
    "NEUTRAL",
    "PARAMETER_NAMES",
    "UNPAVED_SURFACES",
    "SURFACE_ALIASES",
    "PATH_ROAD_CLASSES",
    "COLLECTOR_ROAD_CLASSES",
    "osm_unpaved_surfaces",
    "effective_params",
    "CustomModelParams",
    "describe",
    "to_custom_model",
]
