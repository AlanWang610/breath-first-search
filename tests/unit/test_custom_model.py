"""The six scope 7.1 parameters, and whether they reach the router.

Most of this file exists for one assertion. An optimiser handed a parameter that does not
reach the router will assign it a value and report an improvement, and nothing downstream
can tell the difference - so `test_every_parameter_reaches_the_router` reads the emitted
body rather than trusting the model to be wired.

The other load-bearing test is the one that reads a deployment file: the hard excludes live
in the server profile and this module deliberately does not repeat them, which is only safe
for as long as they are actually there.
"""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from longrun.core.models.geometry import LatLon
from longrun.core.models.profile import (
    FittedRouting,
    PreferenceEntry,
    PreferenceProfile,
    Provenance,
)
from longrun.core.preferences.store import (
    apply_overrides,
    load_defaults,
    load_profile,
    save_entry,
    state_entry,
)
from longrun.core.routing.cached import route_args
from longrun.core.routing.custom_model import (
    AVOID_HIGH_STRESS,
    MAX_MULTIPLIER,
    MIN_MULTIPLIER,
    NEUTRAL,
    PARAMETER_NAMES,
    CustomModelParams,
    costing,
    describe,
    drawn_again,
    drawn_with,
    hills_again,
    hills_unused,
    on_graph,
    to_custom_model,
    with_choice,
    with_hills,
)
from longrun.core.routing.graphhopper import NO_FERRY, route_body

CONFIGS = Path(__file__).resolve().parents[2] / "deploy" / "graphhopper"

#: Ferry Building to the de Young - ADR 0001's own measured pair.
_ENDS = [LatLon(lat=37.7955, lon=-122.3937), LatLon(lat=37.7715, lon=-122.4686)]


def _conditions(model: dict) -> str:  # type: ignore[type-arg]
    return " ".join(term.get("if", "") for term in model.get("priority", []))


# --- the assertion this file exists for --------------------------------------


@pytest.mark.parametrize("name", PARAMETER_NAMES)
def test_every_parameter_reaches_the_router(name: str) -> None:
    """A knob attached to nothing is worse than a missing knob: a fitter will move it and
    report an improvement, and the route will not change."""
    params = CustomModelParams(**{name: 0.3})

    model = to_custom_model(params)
    body = route_body(_ENDS, custom_model=model)

    assert body["custom_model"] == {"priority": [*model["priority"], NO_FERRY]}, (
        "the model did not survive route_body"
    )
    assert "0.3" in str(model), f"{name} was set to 0.3 and no term carries it"


def test_a_neutral_vector_emits_no_model_at_all() -> None:
    """Not `{"priority": []}`. `CachedRouter` keys on the request body, so a neutral plan
    must have the key of a plan from before this module existed - which is what lets four
    goldens keep replaying cassettes recorded without one."""
    assert to_custom_model(NEUTRAL) == {}
    body = route_body(_ENDS, custom_model=to_custom_model(NEUTRAL))
    assert body["custom_model"] == {"priority": [NO_FERRY]}, "the rule every run has (ADR 0130)"
    assert route_args(body, _ENDS, "graph")["custom_model"] is None


def test_the_default_that_ships_is_neutral() -> None:
    """ADR 0021, and risk R1 is the measurement: M0 found `avoid` within 0.8% of `neutral`
    on four route pairs, so a non-neutral default would be an unmeasured assumption."""
    assert NEUTRAL.is_neutral
    assert to_custom_model() == {}
    assert not AVOID_HIGH_STRESS.is_neutral


# --- what is deliberately absent ---------------------------------------------


def test_the_hard_excludes_are_not_repeated_in_the_query_model() -> None:
    """A query-time model is merged with the profile's, so repeating them would change the
    request body - and therefore every cache key - for no change in where the route goes."""
    model = to_custom_model(AVOID_HIGH_STRESS)

    assert "MOTORWAY" not in _conditions(model)
    assert "PRIVATE" not in _conditions(model)


@pytest.mark.parametrize("config", sorted(CONFIGS.glob("config-*.yml")))
def test_the_server_profile_still_carries_the_hard_excludes(config: Path) -> None:
    """The other half of the decision above, and the reason it is safe. Scope 7.1 requires
    these four; this module declines to emit them because the deployment already does. If
    that ever stops being true, the excludes vanish silently - so it is asserted here
    against the file rather than remembered."""
    text = config.read_text(encoding="utf-8")

    assert "!foot_access" in text, "foot=no is what !foot_access blocks"
    assert "road_access == PRIVATE" in text
    assert "road_class == MOTORWAY" in text


class _Graph:
    def __init__(self, *values: str) -> None:
        self.values, self.asked = frozenset(values), 0

    def encoded_values(self) -> frozenset[str]:
        self.asked += 1
        return self.values


def _hills(**grade: float) -> PreferenceProfile:
    return state_entry(load_defaults(), "grade", grade)


def _slope_rules(profile: PreferenceProfile, router: _Graph) -> dict[str, str]:
    model = costing(with_hills(drawn_with(profile), profile, router), profile) or {}
    return {rule["if"]: rule["multiply_by"] for rule in model.get("priority", [])}


def test_hills_are_routed_where_the_graph_has_slopes() -> None:
    """Scope 7.1: "surface and hills terms are set from the preference profile at query time"."""
    hilly = _Graph("lts", "average_slope")
    avoid = _slope_rules(_hills(hills=-1.0), hilly)
    assert avoid["average_slope >= 3 || average_slope <= -3"] == "0.6"
    assert avoid["average_slope >= 6 || average_slope <= -6"] == "0.6"
    half = _slope_rules(_hills(hills=-0.5), hilly)
    assert half["average_slope >= 3 || average_slope <= -3"] == "0.7746"
    # Seeking is written as the flat being dearer: the server refuses a priority above 1.
    seek = _slope_rules(_hills(hills=1.0), hilly)
    assert seek["!(average_slope >= 3 || average_slope <= -3)"] == "0.6"

    limits = _slope_rules(_hills(max_climb_pct=6, max_descent_pct=4.5), hilly)
    assert limits == {"average_slope > 6": "0.3", "average_slope < -4.5": "0.3"}


def test_a_flat_graph_gets_no_slope_and_the_plan_says_so() -> None:
    """A model naming a value the graph lacks is refused, which reads as "no route exists"."""
    profile = _hills(hills=-1.0)
    assert _slope_rules(profile, _Graph("lts")) == {}
    drawn = with_hills(drawn_with(profile), profile, _Graph("lts"))
    assert drawn.hills == "graph-has-no-slopes"
    assert "scored but not routed: this graph has no slopes" in drawn.text
    assert "slope" not in _conditions(to_custom_model(NEUTRAL, profile))


@pytest.mark.parametrize("tolerance", [1, 2, 3])
@pytest.mark.parametrize("avoid", [False, True])
@pytest.mark.parametrize(
    ("grade", "dearest"),
    [
        ({"hills": -1.0}, 0.36),
        ({"hills": 1.0}, 0.36),
        ({"hills": -1.0, "max_climb_pct": 3.0}, 0.108),
        ({"max_climb_pct": 6.0}, 0.3),
    ],
)
def test_no_slope_outweighs_a_stress_term(
    tolerance: int, avoid: bool, grade: dict[str, float], dearest: float
) -> None:
    """Hills are comfort. A road past the runner's tolerance is worth no more than the least
    the slope terms can leave a calmer one, whatever its own slope - and not much less, or
    `--avoid-high-stress` with a limit draws a detour of four times the route. The shipped
    vector has no stress terms, so there it takes the strict model."""
    profile = state_entry(_hills(**grade), "traffic_tolerance", tolerance)
    vector = drawn_with(profile, avoid_high_stress=avoid)
    drawn = with_hills(vector, profile, _Graph("lts", "average_slope"))
    rules = (costing(drawn, profile, strict_hills=True) or {})["priority"]
    if avoid and tolerance >= 2:
        assert costing(drawn, profile) == costing(drawn, profile, strict_hills=True)
    assert rules[-1]["else"] == "" and rules[-1]["do"]
    for level in range(1, 5):
        said = [r for r in rules if f"lts == {level}" in (r.get("if"), r.get("else_if"))]
        worth = math.prod(float(rule["multiply_by"]) for rule in said)
        stress = 0.2 if avoid and level >= 3 else 1.0
        busy = level > tolerance or level == 4
        assert worth == pytest.approx(min(stress, dearest) if busy else stress, rel=0.01)


def test_a_graph_that_does_not_rate_traffic_routes_no_hills() -> None:
    profile = _hills(hills=-1.0)
    drawn = with_hills(drawn_with(profile), profile, _Graph("average_slope"))
    assert drawn.hills == "graph-has-no-lts" and "does not rate traffic" in drawn.text
    assert costing(drawn, profile) is None


def test_neutral_asked_for_is_neutral_about_hills_too() -> None:
    profile, graph = _hills(hills=-1.0), _Graph("lts", "average_slope")
    drawn = with_hills(drawn_with(profile, neutral=True), profile, graph)
    assert costing(drawn, profile) is None
    assert drawn.text.startswith("neutral, as asked")
    assert drawn.text.endswith("your hills preference was not used")


def _limits(profile: PreferenceProfile) -> set[str]:
    rules = _slope_rules(profile, _Graph("lts", "average_slope"))
    return {rule for rule in rules if "||" not in rule}


def test_only_a_limit_somebody_stated_is_routed(tmp_path: Path) -> None:
    """Stating one part of `grade` marks the whole entry stated."""
    assert _limits(_hills(hills=-1.0)) == set()
    # Said out loud, the shipped number is a statement like any other, on disk as well.
    said = state_entry(_hills(hills=-1.0), "grade", {"max_climb_pct": 10})
    assert _limits(said) == {"average_slope > 10"}
    path = save_entry("grade", said.grade, tmp_path / "profile.yaml")
    assert _limits(load_profile(path)) == {"average_slope > 10"}


def test_a_limit_read_off_a_history_is_not_a_statement() -> None:
    steep = load_defaults().grade.value.model_copy(update={"max_climb_pct": 14.0})
    entry = PreferenceEntry(value=steep, provenance=Provenance.INFERRED)
    inferred = load_defaults().model_copy(update={"grade": entry})
    assert _limits(inferred) == set()
    assert _limits(state_entry(inferred, "grade", {"hills": -1.0})) == set()
    # Given for one run, it is somebody's word, over a stated entry and over this one.
    for held in (_hills(hills=-1.0), inferred):
        value = {**held.grade.value.model_dump(), "max_climb_pct": 5.0}
        assert _limits(apply_overrides(held, {"grade": value})) == {"average_slope > 5"}


def test_a_limit_stated_before_parts_were_recorded_still_counts() -> None:
    steep = load_defaults().grade.value.model_copy(update={"max_climb_pct": 14.0})
    entry = PreferenceEntry(value=steep, provenance=Provenance.STATED)
    before = load_defaults().model_copy(update={"grade": entry})
    assert "stated_parts" not in entry.model_dump()
    assert _limits(before) == {"average_slope > 14"}
    assert _limits(state_entry(before, "grade", {"hills": 1.0})) == {"average_slope > 14"}


def test_nothing_said_about_hills_asks_the_router_nothing() -> None:
    """The shipped 10% limits are nobody's statement: neutral stays neutral (ADR 0021)."""
    router = _Graph("average_slope")
    profile = load_defaults()
    assert with_hills(drawn_with(profile), profile, router) == drawn_with(profile)
    assert router.asked == 0


def test_a_graph_without_lts_drops_the_lts_terms_rather_than_failing() -> None:
    """A stock graph has no `lts` encoded value (ADR 0001) and the server rejects a model
    that names one."""
    model = to_custom_model(AVOID_HIGH_STRESS, has_lts=False)

    assert "lts" not in _conditions(model)
    assert model == {}


# --- the profile terms -------------------------------------------------------


def test_a_runner_who_says_dirt_gets_unpaved_and_paths_rewarded() -> None:
    """Scope 7.1: "surface ... terms are set from the preference profile at query time".
    Multiplied onto the fitted value rather than replacing it - a stated preference does
    not overrule a fitted one, and a fitted one does not overrule a person."""
    profile = load_defaults().model_copy(
        update={"surface": PreferenceEntry(value="dirt", weight=0.5)}
    )

    model = to_custom_model(NEUTRAL, profile)
    terms = {term["if"]: float(term["multiply_by"]) for term in model["priority"]}

    # Rewarded by making everything else dearer: a priority above 1 is a request the router
    # refuses outright (see `test_no_vector_asks_the_router_for_a_priority_above_one`).
    unpaved = next(value for condition, value in terms.items() if "DIRT" in condition)
    paths = next(value for condition, value in terms.items() if "FOOTWAY" in condition)
    assert unpaved == pytest.approx(1 / 1.5, abs=1e-4) and paths == pytest.approx(1 / 1.5, abs=1e-4)
    assert all(condition.startswith("!(") for condition in terms)


def test_a_runner_who_says_paved_gets_unpaved_penalised_and_no_path_bonus() -> None:
    profile = load_defaults().model_copy(
        update={"surface": PreferenceEntry(value="paved", weight=0.5)}
    )

    terms = {
        term["if"]: float(term["multiply_by"])
        for term in to_custom_model(NEUTRAL, profile)["priority"]
    }

    assert next(value for condition, value in terms.items() if "DIRT" in condition) < 1.0
    assert not any("FOOTWAY" in condition for condition in terms)


def test_the_default_profile_says_nothing_and_so_emits_nothing() -> None:
    """`surface` defaults to "mixed" at weight 0.1. A profile nobody has touched must not
    quietly start steering routes, or every plan this project has produced changes."""
    assert to_custom_model(NEUTRAL, load_defaults()) == {}


# --- the vector round trip ---------------------------------------------------


def test_a_vector_survives_the_round_trip_in_a_fixed_order() -> None:
    """`tuning.py` searches over tuples and never sees a field name, so the order has to be
    the same going in and coming out or the fitted vector is silently permuted."""
    params = CustomModelParams(lts2=0.9, lts3=0.5, lts4=0.2, unpaved=1.4, path_bonus=2.0)

    assert CustomModelParams.from_vector(params.as_vector()) == params
    assert params.as_vector()[PARAMETER_NAMES.index("lts4")] == 0.2


def test_a_vector_of_the_wrong_length_is_refused() -> None:
    with pytest.raises(ValueError, match="expected 6"):
        CustomModelParams.from_vector([1.0, 1.0, 1.0])


@pytest.mark.parametrize("value", [0.0, MIN_MULTIPLIER / 2, MAX_MULTIPLIER + 1])
def test_a_multiplier_outside_the_bounds_is_refused(value: float) -> None:
    """The bottom bound is the interesting one: 0.001 is an exclusion wearing a
    preference's clothes, and a fitter would reach for it to win a pair."""
    with pytest.raises(ValueError):
        CustomModelParams(lts4=value)


# --- what the sheet says -----------------------------------------------------


def test_a_neutral_model_says_so_in_words() -> None:
    """Risk R1 is open, so a plan has to say which parameters drew its route."""
    assert "unfitted" in describe(NEUTRAL)
    assert "lts3=0.2" in describe(AVOID_HIGH_STRESS)
    assert "lts2" not in describe(AVOID_HIGH_STRESS)


def test_a_multiplier_never_reaches_the_router_in_exponent_form() -> None:
    """`str(1e-05)` is "1e-05", which GraphHopper's expression parser rejects."""
    model = to_custom_model(CustomModelParams(lts4=MIN_MULTIPLIER))

    assert "e-" not in str(model)


# --- what the router will accept ---------------------------------------------


def _grid_vectors() -> list[CustomModelParams]:
    """Every pairing of an extreme, a middle and a neutral level, across all six fields."""
    levels = (MIN_MULTIPLIER, 0.25, 1.0, 2.0, 4.0, MAX_MULTIPLIER)
    return [
        CustomModelParams(lts2=a, lts3=b, lts4=a, unpaved=b, path_bonus=a, missing_sidewalk=b)
        for a in levels
        for b in levels
    ]


@pytest.mark.parametrize("surface", ["dirt", "paved", "mixed"])
def test_no_vector_asks_the_router_for_a_priority_above_one(surface: str) -> None:
    """GraphHopper answers a priority above 1 with "maximum of value cannot be larger than
    1" and no route at all. Found in M23 on the first seek vector ever sent to a live graph:
    until then every vector that sought anything, and every `surface: dirt` profile, was a
    request the router refused - and nothing had sent one."""
    profile = load_defaults().model_copy(
        update={"surface": PreferenceEntry(value=surface, weight=1.0)}
    )
    for params in _grid_vectors():
        for term in to_custom_model(params, profile).get("priority", []):
            assert 0.0 < float(term["multiply_by"]) <= 1.0, (params, term)


def test_a_seek_keeps_the_ratio_it_states() -> None:
    """ "Paths are worth 4x the rest" is `!(paths) * 0.25`: the same ratio between a path and
    anything else, which is all a priority means and all `tuning.cost` reasons about."""
    (term,) = to_custom_model(CustomModelParams(path_bonus=4.0))["priority"]

    assert term["if"] == "!(road_class == PATH || road_class == FOOTWAY)"
    assert float(term["multiply_by"]) == 0.25


def test_an_avoid_is_written_as_it_always_was() -> None:
    """Every recorded request carries only avoids - a seek was refused, so none was ever
    recorded - and an avoid's body, and so its cache key, must not move."""
    assert to_custom_model(AVOID_HIGH_STRESS) == {
        "priority": [
            {"if": "lts == 3", "multiply_by": "0.2"},
            {"if": "lts == 4", "multiply_by": "0.2"},
        ]
    }


# --- the vector a plan is drawn with (M24, ADR 0051) -----------------------------------

FITTED = CustomModelParams(lts3=0.25, path_bonus=0.5)


def _fitted_profile() -> PreferenceProfile:
    from datetime import date

    record = FittedRouting(
        params=FITTED, labeler="runner-1", pairs=50, held_out=0.649, neutral_held_out=0.377
    )
    return PreferenceProfile(
        routing=PreferenceEntry(
            value=record, provenance=Provenance.INFERRED, updated=date(2026, 10, 23)
        )
    )


def test_a_runner_with_no_saved_fit_is_drawn_neutral_and_told_so() -> None:
    drawn = drawn_with(PreferenceProfile())

    assert (drawn.params, drawn.source) == (NEUTRAL, "neutral")
    assert drawn.text == describe(NEUTRAL)
    assert drawn_with(None) == drawn


def test_a_saved_fit_is_what_a_plan_is_drawn_with() -> None:
    """ADR 0021: "the fitted vector becomes the default for the runner it was fitted for"."""
    drawn = drawn_with(_fitted_profile())

    assert (drawn.params, drawn.source) == (FITTED, "fitted")
    assert drawn.text == (
        "fitted for runner-1 on 2026-10-23 from 50 pairs: lts3=0.25, path_bonus=0.5; "
        "held out 65% against neutral's 38%"
    )


def test_neutral_asked_for_over_a_fit_does_not_call_the_runner_unfitted() -> None:
    """They have a fit and asked not to use it. "Unfitted" would be a false sentence."""
    drawn = drawn_with(_fitted_profile(), neutral=True)

    assert (drawn.params, drawn.source) == (NEUTRAL, "asked-neutral")
    assert "your fitted vector (lts3=0.25, path_bonus=0.5) was not used" in drawn.text
    assert "unfitted" not in drawn.text


def test_the_flag_beats_a_fit_and_says_so() -> None:
    drawn = drawn_with(_fitted_profile(), avoid_high_stress=True)

    assert (drawn.params, drawn.source) == (AVOID_HIGH_STRESS, "avoid-high-stress")
    assert drawn.text.endswith("was not used")
    assert (
        drawn_with(PreferenceProfile(), avoid_high_stress=True).text
        == "avoid-high-stress, as asked: lts3=0.2, lts4=0.2"
    )


def test_two_named_vectors_at_once_is_refused() -> None:
    with pytest.raises(ValueError, match="two different vectors"):
        drawn_with(PreferenceProfile(), neutral=True, avoid_high_stress=True)


def test_a_hand_written_vector_is_drawn_with_and_says_whose_word_it_is() -> None:
    """No labeler, no fit record: somebody wrote six numbers into their profile. That is
    theirs to do, and the sheet says the vector came from the profile as stated."""
    profile = PreferenceProfile(
        routing=PreferenceEntry(value=FittedRouting(params=FITTED), provenance=Provenance.STATED)
    )

    drawn = drawn_with(profile)

    assert drawn.source == "fitted"
    assert drawn.text == "from your profile (stated): lts3=0.25, path_bonus=0.5"


def test_a_saved_fit_reaches_the_router_as_the_model_any_vector_would() -> None:
    """Nothing new about the emitted body: the fitted vector goes through `to_custom_model`
    with the profile, so the stated surface still multiplies on and a seek is still an
    avoid on the complement (ADR 0021's amendment)."""
    profile = _fitted_profile()

    model = to_custom_model(drawn_with(profile).params, profile)

    assert {"if": "lts == 3", "multiply_by": "0.25"} in model["priority"]
    assert {"if": "road_class == PATH || road_class == FOOTWAY", "multiply_by": "0.5"} in model[
        "priority"
    ]


# --- scenery against directness (scope 6.3) ---------------------------------------


def test_scenery_reaches_the_router_as_paths_and_directness_as_distance() -> None:
    from longrun.core.preferences.store import load_defaults, state_entry
    from longrun.core.routing.custom_model import SERVER_DISTANCE_INFLUENCE

    def model(value: float) -> dict[str, object]:
        profile = state_entry(load_defaults(), "scenery_vs_directness", value)
        return dict(to_custom_model(NEUTRAL, profile))

    assert model(0.0) == {}, "no preference is no model, and every recorded request stands"
    assert model(-1.0) == {"distance_influence": 350}
    # GraphHopper 11 refuses a request that lowers the server's own figure.
    assert float(str(model(-0.01)["distance_influence"])) >= SERVER_DISTANCE_INFLUENCE
    scenic = model(1.0)
    assert "distance_influence" not in scenic
    assert "road_class == PATH" in str(scenic["priority"])


# --- the line names every term that was sent (ADR 0133) ---------------------------


def _stating(**entries: object) -> PreferenceProfile:
    profile = _fitted_profile() if entries.pop("fit", False) else load_defaults()
    for name, value in entries.items():
        if name == "surface":
            preference = PreferenceEntry(value=value, weight=1.0, provenance=Provenance.STATED)
            profile = profile.model_copy(update={"surface": preference})
        else:
            profile = state_entry(profile, name, value)
    return profile


@pytest.mark.parametrize(
    ("profile", "says"),
    [
        (
            _stating(scenery_vs_directness=0.8),
            "from your profile: paths and footways preferred 1.8 to 1 for scenery",
        ),
        (
            _stating(scenery_vs_directness=-1.0),
            "from your profile: a detour must save 350 s for each km it adds (usually 70) "
            "for directness",
        ),
        (
            _stating(surface="dirt", scenery_vs_directness=0.5),
            "from your profile: unpaved ways preferred 2 to 1 for dirt, "
            "paths and footways preferred 3 to 1 for dirt and scenery",
        ),
        (
            _stating(surface="paved"),
            "from your profile: unpaved ways avoided 100 to 1 for paved",
        ),
        (
            _stating(fit=True, scenery_vs_directness=1.0),
            # The fit halved them and scenery doubles them: nothing of either is sent.
            "from your profile: paths and footways left alone, as scenery and the vector "
            "cancel out",
        ),
    ],
)
def test_what_the_profile_adds_is_on_the_line(profile: PreferenceProfile, says: str) -> None:
    for flags in ({}, {"neutral": True}, {"avoid_high_stress": True}):
        if profile.routing.value.params != NEUTRAL and flags:
            continue
        drawn = drawn_with(profile, **flags)
        assert drawn.text.endswith(says), drawn.text
        assert not drawn.text.startswith("neutral"), "something was sent"


def test_two_models_never_share_a_line_and_neutral_is_said_only_of_none() -> None:
    """Whatever is sent and however it was asked for. A term added to the model and given no
    words fails here: two profiles that differ in it alone would read the same."""
    lines: dict[str, object] = {}
    seen = 0
    for fit in (False, True):
        for surface in ("mixed", "dirt", "paved"):
            for scenery in (-1.0, -0.5, 0.0, 0.4, 1.0):
                profile = _stating(fit=fit, surface=surface, scenery_vs_directness=scenery)
                for flags in ({}, {"neutral": True}, {"avoid_high_stress": True}):
                    drawn = drawn_with(profile, **flags)
                    model = costing(drawn, profile)
                    assert lines.setdefault(drawn.text, model) == model, drawn.text
                    assert drawn.text.startswith("neutral") == (model is None), drawn.text
                    seen += model is not None
    assert seen > 40


def test_hills_that_are_routed_are_not_called_neutral_and_are_again_when_they_are_not() -> None:
    profile = _hills(hills=-1.0)
    drawn = on_graph(drawn_with(profile), profile, _Graph("lts", "average_slope"))
    assert drawn.text == (
        "stock foot_priority, with none of the six scope 7.1 parameters fitted; "
        "routed on your hills preference"
    )
    fell_back = hills_unused(drawn, "busier-roads", "it was busier")
    assert fell_back.text.startswith(describe(NEUTRAL)) and costing(fell_back, profile) is None
    assert hills_again(fell_back) == drawn
    # A plan stored before this called itself neutral, and its text is still read.
    old = drawn.model_copy(update={"text": f"{describe(NEUTRAL)}; routed on your hills preference"})
    assert drawn_again(old, profile) == drawn
    assert hills_unused(old, "busier-roads", "it was busier") == fell_back


def test_a_redraw_says_what_the_plans_profile_adds_now() -> None:
    """A plan is scored again against a profile that has changed since, and `costing` reads that
    one: the next line is drawn with it, so the record of the last one will not do."""
    dirt, scenic = _stating(surface="dirt"), _stating(scenery_vs_directness=0.8)
    for then in (load_defaults(), dirt, None):
        for now in (load_defaults(), scenic, dirt):
            assert drawn_again(drawn_with(then), now) == drawn_with(now)
            assert drawn_again(None, now) == drawn_with(now), "a plan with no record"
    fitted = _fitted_profile()
    both = fitted.model_copy(update={"surface": dirt.surface})
    assert drawn_again(drawn_with(fitted), both) == drawn_with(both)

    hilly, graph = _hills(hills=-1.0), _Graph("lts", "average_slope")
    drawn = on_graph(drawn_with(hilly), hilly, graph)
    assert drawn_again(drawn, scenic) == drawn_with(scenic), "hills they no longer have"
    more = hilly.model_copy(update={"surface": dirt.surface})
    assert drawn_again(drawn, more) == on_graph(drawn_with(more), more, graph)


# --- the sixth parameter is about roads with no sidewalk (ADR 0133) ----------------

WARY = CustomModelParams(missing_sidewalk=0.5)
COLLECTOR = "road_class == SECONDARY || road_class == TERTIARY"


def _wary() -> PreferenceProfile:
    value = FittedRouting(params=WARY, labeler="runner-1")
    return PreferenceProfile(routing=PreferenceEntry(value=value, provenance=Provenance.INFERRED))


def test_the_sidewalk_term_is_on_roads_known_to_have_none() -> None:
    drawn = on_graph(drawn_with(_wary()), _wary(), _Graph("lts", "no_sidewalk"))
    assert costing(drawn, _wary()) == {
        "priority": [{"if": f"no_sidewalk && ({COLLECTOR})", "multiply_by": "0.5"}]
    }
    assert drawn.text == "fitted for runner-1: missing_sidewalk=0.5"


def test_a_graph_that_cannot_say_has_the_term_on_every_collector_and_the_plan_says_so() -> None:
    drawn = on_graph(drawn_with(_wary()), _wary(), _Graph("lts"))
    assert costing(drawn, _wary()) == {"priority": [{"if": COLLECTOR, "multiply_by": "0.5"}]}
    assert drawn.text.endswith(
        "missing_sidewalk is on every secondary and tertiary road, because this graph does not "
        "say which have no sidewalk"
    )
    assert drawn_again(drawn, _wary()) == drawn, "a redraw is drawn as the plan was"


def test_a_vector_that_leaves_the_term_alone_asks_no_graph_about_sidewalks() -> None:
    graph = _Graph("lts", "no_sidewalk")
    for profile in (load_defaults(), _fitted_profile()):
        assert on_graph(drawn_with(profile), profile, graph) == drawn_with(profile)
    assert on_graph(drawn_with(_wary(), neutral=True), _wary(), graph).sidewalks is None
    assert graph.asked == 0


def test_a_replaced_stretch_adds_words_only_where_the_profile_adds_others() -> None:
    """Hills that were dropped for a busier road are tried again on a redraw, and any choice said
    that the preferences had asked for them since (results/219)."""
    hilly = _stating(grade={"hills": 1.0})
    dropped = hills_unused(drawn_with(hilly), "busier-roads", "it put the line on 5 m more")
    assert with_choice(dropped, hilly) == dropped

    dirt = _stating(surface="dirt")
    once = with_choice(drawn_with(None), dirt)
    assert "; a stretch was replaced later, when your profile added: unpaved ways" in once.text
    assert with_choice(once, dirt) == once and with_choice(drawn_with(dirt), dirt).text == (
        drawn_with(dirt).text
    )
    back = with_choice(drawn_with(dirt), load_defaults())
    assert back.text.endswith("when your profile added: nothing")
