"""A runner's reply becomes operations they can press (scope 10.2, 10.3; ADR 0086).

Two things are held here. **Reading changes nothing**: every message below yields a
`Proposal`, and the plan and the profile are the same afterwards. And **the exact forms need
no model**: scope 10.2's own three examples are read with no key set, and what is not read
says so instead of guessing. The model's half runs against pydantic-ai's `FunctionModel`.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import pytest

from longrun.agent import chat
from longrun.agent.chat import CannotDo, Offer, Proposal, Selection, Turn, read_message
from longrun.core.geo.gpx import normalize
from longrun.core.models.geometry import LatLon, Route, Segment
from longrun.core.models.measurement import Flag, FlagKind, ScorerResult, Tier
from longrun.core.models.plan import Plan, TradeOff
from longrun.core.models.profile import PreferenceProfile, Provenance
from longrun.core.models.request import LockedRange, PlanRequest
from longrun.core.preferences.store import load_defaults, load_profile

TODAY = date(2026, 9, 1)


def _plan(*, repair: bool = False, segments: int = 20, **fields: Any) -> Plan:
    points = normalize([(39.0, -94.6 + i * 0.001, None) for i in range(segments + 1)])
    route = Route(id="r", points=points)
    cut = [
        Segment(
            id=f"s{i:05d}",
            index=i,
            start_idx=i,
            end_idx=i + 1,
            cum_start_m=points[i].cum_dist_m,
            length_m=points[i + 1].cum_dist_m - points[i].cum_dist_m,
        )
        for i in range(segments)
    ]
    ends = (LatLon(lat=39.0, lon=-94.6), LatLon(lat=39.0, lon=-94.6 + segments * 0.001))
    request = (
        PlanRequest(mode="repair", date=date(2026, 9, 15))
        if repair
        else PlanRequest(date=date(2026, 9, 15), start=ends[0], end=ends[1])
    )
    flag = Flag(
        scorer="segment_hostility",
        segment_id="s00014",
        kind=FlagKind.HARD,
        tier=Tier.SAFETY,
        severity=1.0,
        reason_code="lts_4",
        detail="LTS 4 (highway:primary)",
    )
    begins = datetime(2026, 9, 15, 7, 0)
    return Plan(
        id="p",
        request=request,
        route=route,
        segments=cut,
        etas=[begins + timedelta(seconds=30 * i) for i in range(len(points))],
        results=[ScorerResult(name="segment_hostility", flags=[flag])],
        **fields,
    )


def _read(text: str, plan: Plan | None = None, **kwargs: Any) -> chat.Reply:
    return read_message(text, plan or _plan(), load_defaults(), today=TODAY, **kwargs)


def _offer(start_m: float, end_m: float) -> list[Offer]:
    return [
        Offer(
            start_m=start_m - 10,
            end_m=end_m + 10,
            points=[(39.001, -94.586), (39.001, -94.585)],
            length_delta_m=120.0,
        )
    ]


# --- scope 10.2's three sentences, with no key ---------------------------------------


def test_use_b_for_segment_14_shows_the_line_it_would_take() -> None:
    reply = _read("use B for segment 14", offers=_offer)

    (proposal,) = reply.proposals
    segment = _plan().segments[14]
    assert proposal.operation == "choose"
    assert proposal.start_m == pytest.approx(segment.cum_start_m - 10)
    assert proposal.points == [(39.001, -94.586), (39.001, -94.585)]
    assert "s00014" in proposal.summary and "+120 m" in proposal.summary
    assert "Nobody has scored it yet" in proposal.summary, "the length alone is not the choice"


def test_the_way_round_keeps_every_point_asked_for_where_one_does() -> None:
    """The first that cleared the stretch was taken, though it left out a via (results/188)."""

    def offers(start_m: float, end_m: float) -> list[Offer]:
        [one] = _offer(start_m, end_m)
        past = one.model_copy(update={"against": "it goes past via point 1 and not by it"})
        return [past, one.model_copy(update={"option": "C"})]

    (proposal,) = _read("avoid segment 14", offers=offers).proposals
    assert "by C" in proposal.summary
    (only,) = _read("avoid segment 14", offers=lambda *at: offers(*at)[:1]).proposals
    assert "by B" in only.summary


def test_avoid_foothill_expressway() -> None:
    (proposal,) = _read("Avoid Foothill Expressway.").proposals
    assert (proposal.operation, proposal.place) == ("avoid", "Foothill Expressway")


def test_i_dont_mind_sun_when_its_cool_is_a_proposal_and_not_a_change() -> None:
    """ "Don't mind" is weight 0: reported, not scored. It is not a mild liking for sun."""
    held = PreferenceProfile.model_validate(
        {**load_defaults().model_dump(), "sun": {"value": {"cool": -0.6, "hot": -0.8}}}
    )
    reply = read_message("I don't mind sun when it's cool", _plan(), held, today=TODAY)

    (proposal,) = reply.proposals
    assert (proposal.operation, proposal.key) == ("preference", "sun")
    assert proposal.value == {"cool": 0.0}, "what was said, and not the rest of the axis"
    assert "cool -0.6 -> 0" in proposal.summary
    assert held.sun.value.cool == -0.6
    assert load_profile().sun.provenance.name == "DEFAULT", "nothing was saved"


def _attempted(plan: Plan) -> Plan:
    from longrun.core.models.plan import Alternative, Attempt

    segment = plan.segments[14]
    leaves, joins = plan.route.points[12], plan.route.points[17]
    option = Alternative(
        option="B",
        label="alternative 1",
        points=[(leaves.lat, leaves.lon), (39.001, -94.585), (joins.lat, joins.lon)],
        length_delta_m=56.0,
    )
    gone = option.model_copy(update={"option": "C", "points": [(39.2, -94.5), (39.3, -94.5)]})
    attempt = Attempt(
        round=1,
        segment_id=segment.id,
        start_m=segment.cum_start_m,
        end_m=segment.cum_start_m + segment.length_m,
        outcome="kept",
        options=[option, gone],
    )
    return plan.model_copy(update={"attempts": [attempt]})


def test_b_is_the_line_the_sheet_printed_as_b_and_joins_where_it_does() -> None:
    """The stretch replaced is where B leaves the line and comes back, which is wider than
    the flagged segment: splicing it over the segment alone would jump across the street."""
    plan = _attempted(_plan())
    (proposal,) = _read("use B for segment 14", plan).proposals
    assert proposal.start_m == pytest.approx(plan.route.points[12].cum_dist_m)
    assert proposal.end_m == pytest.approx(plan.route.points[17].cum_dist_m)
    assert "+56 m" in proposal.summary
    assert "lines there are B" in _read("use C for segment 14", plan).text, "C joins nothing now"
    assert "passed it over: no scorer differs" in proposal.summary


def test_a_line_passed_over_goes_by_its_try_and_its_letter_as_the_sheet_and_the_map_say_it() -> (
    None
):
    plan = _attempted(_plan())
    elsewhere = plan.attempts[0].model_copy(update={"start_m": None, "end_m": None})
    plan = plan.model_copy(update={"attempts": [elsewhere, *plan.attempts]})
    (proposal,) = _read("use 2B for segment 14", plan, offers=_offer).proposals
    assert "Use 2B" in proposal.summary and "+56 m" in proposal.summary
    assert "There is no 1B" in _read("use 1B for segment 14", plan, offers=_offer).text

    # The sheet lists it here, and the line has since moved off both its ends (results/166).
    listed = plan.attempts[1]
    moved = [
        option.model_copy(update={"points": [(0.0, 0.0), (0.0, 0.1)]}) for option in listed.options
    ]
    gone = plan.model_copy(
        update={"attempts": [elsewhere, listed.model_copy(update={"options": moved})]}
    )
    said = _read("use 2B for segment 14", gone, offers=_offer).text
    assert "2B does not fit the line as it is now, so it cannot be put in" in said

    # Put in, and asked for again: it was to replace itself for "-432 m" (results/181).
    def since(what: str) -> Plan:
        was = {"since": what, "length_delta_m": -300.0}
        options = [option.model_copy(update=was) for option in listed.options]
        now = listed.model_copy(update={"options": options})
        return plan.model_copy(update={"attempts": [elsewhere, now]})

    said = _read("use 2B for segment 14", since("taken"), offers=_offer).text
    assert "2B is the way the line runs there now" in said
    (proposal,) = _read("use 2B for segment 14", since("earlier"), offers=_offer).proposals
    assert "+56 m" in proposal.summary, "-300 m was against the line as it was"
    assert "against the line as it was then" in proposal.summary


def test_b_on_the_map_wins_over_b_on_the_sheet_while_the_line_is_the_same() -> None:
    from longrun.core.plan.alternatives import (
        ScoredAlternative,
        StretchAlternatives,
        line_digest,
    )

    plan = _attempted(_plan())
    start, end = plan.segments[14].cum_start_m, plan.segments[15].cum_start_m
    shown = StretchAlternatives(
        plan_id="p",
        line=line_digest(plan.route),
        start_m=start,
        end_m=end,
        options=[
            ScoredAlternative(
                option="B",
                start_m=start,
                end_m=end,
                points=[(1, 2), (3, 4)],
                length_delta_m=7,
                changes=["crossings: +1 hard"],
            )
        ],
    )
    (proposal,) = _read("use B for segment 14", plan, shown=shown).proposals
    assert "+7 m" in proposal.summary
    assert "It scores no better; crossings: +1 hard." in proposal.summary
    stale = shown.model_copy(update={"line": "another"})
    (proposal,) = _read("use B for segment 14", plan, shown=stale).proposals
    assert "+56 m" in proposal.summary


# --- the other exact forms ------------------------------------------------------------


@pytest.mark.parametrize(
    ("said", "operation"),
    [
        ("lock segment 14", "lock"),
        ("Lock segments 3 to 6", "lock"),
        ("lock km 0.2 to 0.9", "lock"),
        ("lock 0.2-0.9 km", "lock"),
        ("keep segment s00014", "lock"),
        ("stay off Ward Parkway", "avoid"),
        ("please keep off the Trafficway", "avoid"),
        ("go via 39.0452,-94.5812", "via"),
        ("add a via at Union Station", "via"),
        ("reroute", "reroute"),
        ("re-route the line", "reroute"),
        ("refresh for tomorrow at 6:30", "refresh"),
        ("set water gap to 60 min", "preference"),
        ("set traffic tolerance to 3", "preference"),
        ("set sun.cool 0.4", "preference"),
        ("set carry to 1.5 l", "preference"),
        ("I prefer dirt", "preference"),
        ("I hate hills", "preference"),
        ("I don't mind the dark", "preference"),
    ],
)
def test_exact_forms_are_read_without_a_model(said: str, operation: str) -> None:
    reply = _read(said)
    assert reply.read_by == "exact", reply.text
    assert [p.operation for p in reply.proposals] == [operation], reply.text


@pytest.mark.parametrize(
    ("bare", "worded"),
    [
        ("lock s00014", "lock segment 14"),
        ("lock `s00014`", "lock segment 14"),
        ("unlock s00003", "unlock segment 3"),
        ("explain s00014", "explain segment 14"),
        ("why is s00014 flagged?", "why is segment 14 flagged?"),
        ("use B for s00014", "use B for segment 14"),
        ("avoid S00014", "avoid segment 14"),
        ("lock s00002 to s00004", "lock segments 2 to 4"),
        ("avoid `s00002 to s00004`", "avoid segments 2 to 4"),
        ("lock s00002–s00004", "lock segments 2 to 4"),
        ("lock segment s00002 to segment s00004", "lock segments 2 to 4"),
        ("lock s99999", "lock segment s99999"),
        ("avoid s99999", "avoid segment s99999"),
    ],
)
def test_a_segment_goes_by_its_id_alone_as_the_sheet_writes_it(bare: str, worded: str) -> None:
    """`avoid s00014` was staying off a street of that name, and the rest were not read."""
    request = _plan().request.model_copy(update={"locked": [LockedRange(start_m=0, end_m=900)]})
    plan = _plan().model_copy(update={"request": request})
    reply = _read(bare, plan, offers=_offer)
    assert reply.read_by == "exact"
    assert reply == _read(worded, plan, offers=_offer)
    assert ("has no segment s99999" in reply.text) == ("99999" in bare)


@pytest.mark.parametrize("name", ["14", "S1", "S54", "S 54th Street", "S000145", "US00014"])
def test_what_only_looks_like_an_id_is_still_a_name(name: str) -> None:
    (proposal,) = _read(f"avoid {name}", offers=_offer).proposals
    assert (proposal.operation, proposal.place) == ("avoid", name)
    assert _read(f"lock {name}").read_by == "none"


def test_an_id_among_other_words_is_no_street_either() -> None:
    reply = _read("avoid s00002 and s00014", offers=_offer)
    assert reply.proposals == [] and reply.read_by == "none"


def test_ranges_units_and_dates_become_the_numbers_they_name() -> None:
    plan = _plan()
    (km,) = _read("lock km 0.2 to 0.9").proposals
    assert (km.start_m, km.end_m) == (200.0, 900.0)
    (miles,) = _read("lock miles 0.1 to 0.5").proposals
    assert miles.start_m == pytest.approx(160.9344)
    (span,) = _read("lock segments 3 to 6").proposals
    assert span.start_m == pytest.approx(plan.segments[3].cum_start_m)
    assert span.end_m == pytest.approx(plan.segments[7].cum_start_m)
    (litres,) = _read("set carry to 1.5 l").proposals
    assert litres.value == 1500
    (when,) = _read("refresh for tomorrow at 6:30").proposals
    assert (when.date, when.start_time) == (date(2026, 9, 2), time(6, 30))


def test_this_is_whatever_is_selected_on_the_map() -> None:
    segment = _plan().segments[4]
    chosen = Selection(start_m=segment.cum_start_m, end_m=segment.cum_start_m + segment.length_m)
    (proposal,) = _read("lock this", selection=chosen).proposals
    assert proposal.start_m == pytest.approx(segment.cum_start_m)
    assert "Click a segment" in _read("lock this").text


@pytest.mark.parametrize(
    ("said", "because"),
    [
        ("lock segment 400", "no segment 400"),
        ("lock km 30 to 40", "not a stretch"),
        ("unlock segment 3", "Nothing is locked"),
        ("use C for segment 14", "no C"),
        ("set traffic tolerance to 4", "hard flag"),
        ("set water gap to 500", "hard dry-gap floor"),
        ("set water gap to -5", "at least 1"),
        ("refresh for 2026-13-45", "not a date"),
    ],
)
def test_what_cannot_be_done_is_refused_in_words(said: str, because: str) -> None:
    """The last three are scope 6.3's: a floor is never lowered, by whatever door."""
    reply = _read(said, offers=_offer)
    assert because in reply.text
    assert reply.proposals == []


def test_a_repaired_plan_has_nothing_to_route_between_and_says_so_before_the_button() -> None:
    reply = _read("reroute", _plan(repair=True))
    assert reply.proposals == [] and "no start and end" in reply.text


def test_a_street_to_avoid_on_a_repaired_plan_is_kept_for_the_repair_and_says_so() -> None:
    (proposal,) = _read("avoid Ward Parkway", _plan(repair=True)).proposals
    assert (proposal.operation, proposal.place) == ("avoid", "Ward Parkway")
    assert "the next repair takes it off that ground" in proposal.summary
    assert "draw the line again" not in proposal.summary


def test_two_instructions_in_one_sentence_are_not_half_read() -> None:
    """Reading "avoid X and lock 3" as staying off a street called "X and lock 3" is worse
    than not reading it."""
    reply = _read("avoid Ward Parkway and lock segment 3")
    assert reply.proposals == [] and reply.read_by == "none"


def test_with_no_key_an_unread_message_says_so_and_lists_what_works() -> None:
    reply = _read("what do you reckon to the middle bit")
    assert reply.read_by == "none"
    assert "ANTHROPIC_API_KEY" in reply.text and "use B for segment 14" in reply.text


# --- review #16: what the exact forms misread, and what they fell over on ---------------


def test_avoid_a_stretch_goes_round_it_and_not_to_a_place_of_that_name() -> None:
    plan = _plan()
    segment = plan.segments[14]
    chosen = Selection(start_m=segment.cum_start_m, end_m=segment.cum_start_m + segment.length_m)
    for said in ("avoid segment 14", "avoid this", "avoid this segment", "stay off this road"):
        (proposal,) = _read(said, plan, selection=chosen, offers=_offer).proposals
        assert (proposal.operation, proposal.place) == ("choose", None), said
        assert proposal.start_m == pytest.approx(segment.cum_start_m - 10)
        assert "Go around s00014" in proposal.summary

    assert "Click a segment" in _read("avoid this", offers=_offer).text
    none = _read("avoid segment 14", offers=lambda *_: [])
    assert none.proposals == [] and "No other line past s00014" in none.text


def test_a_line_that_leaves_only_part_of_the_stretch_does_not_avoid_it() -> None:
    def short(start_m: float, end_m: float) -> list[Offer]:
        return [o.model_copy(update={"start_m": start_m + 30}) for o in _offer(start_m, end_m)]

    assert _read("avoid segment 14", offers=short).proposals == []


@pytest.mark.parametrize(
    ("said", "key", "value"),
    [
        ("avoid hills", "grade", {"hills": -1.0}),
        ("avoid the sun", "sun", {"cool": -1.0, "hot": -1.0}),
        ("avoid the sun when it's hot", "sun", {"hot": -1.0}),
        ("avoid the dark", "darkness_tolerance", False),
    ],
)
def test_avoiding_what_has_an_axis_is_a_preference(said: str, key: str, value: Any) -> None:
    (proposal,) = _read(said).proposals
    assert (proposal.operation, proposal.key, proposal.value) == ("preference", key, value)


@pytest.mark.parametrize(
    "said",
    [
        "avoid traffic",
        "avoid busy roads",
        "stay off the main roads",
        "avoid the highway",
        "avoid the main road",
        "avoid busy road",
        "stay off the busy street",
        "avoid steep hill",
        "avoid dirt road",
        "avoid gravel path",
    ],
)
def test_a_kind_of_ground_is_not_looked_up_as_a_place(said: str) -> None:
    """Not read here, so that a model can be asked what it meant."""
    reply = _read(said)
    assert reply.read_by == "none" and reply.proposals == []


@pytest.mark.parametrize(
    ("said", "place"),
    [
        ("avoid Ward Parkway please", "Ward Parkway"),
        ("avoid ward parkway, thanks", "ward parkway"),
        ("avoid Main Street", "Main Street"),
        ("avoid main street", "main street"),
        ("avoid Gravel Path", "Gravel Path"),
        ("avoid Signal Hill", "Signal Hill"),
        ("avoid Hills Road", "Hills Road"),
        ("avoid Highway 40", "Highway 40"),
    ],
)
def test_a_name_is_still_a_name(said: str, place: str) -> None:
    (proposal,) = _read(said).proposals
    assert (proposal.operation, proposal.place) == ("avoid", place)


@pytest.mark.parametrize(
    ("said", "because"),
    [
        ("lock segment 14 to 3", "say segments 3 to 14"),
        ("unlock segments 9-2", "say segments 2 to 9"),
        ("explain segments 5 to 3", "say segments 3 to 5"),
        ("set water gap to nan", "water_gap_max_min"),
        ("set water gap to inf", "water_gap_max_min"),
        ("set carry to nan", "carry_capacity_ml"),
        ("set carry to 2 gallons", "'gallons'"),
        ("set water gap to 45 miles", "'miles'"),
        ("set traffic to 3 km", "no unit"),
        ("set max climb to 900", "between 1 and 40"),
        ("set sun pivot to -300", "between 0 and 40"),
    ],
)
def test_a_wrong_value_is_refused_in_words_and_never_proposed(said: str, because: str) -> None:
    reply = _read(said)
    assert because in reply.text, reply.text
    assert reply.proposals == []


@pytest.mark.parametrize(
    ("said", "value"),
    [
        ("set carry to 20 oz", 591.47),
        ("set carry to 500ml", 500),
        ("set water gap to 1.5 hours", 90),
        ("set max climb to 8%", {"max_climb_pct": 8}),
        ("set sun pivot to 18 c", {"pivot_c": 18}),
        ("set stops to 2 per km", 2),
        ("set surface to dirt", "dirt"),
    ],
)
def test_a_unit_it_knows_is_converted(said: str, value: Any) -> None:
    (proposal,) = _read(said).proposals
    assert proposal.value == value


def test_two_proposals_on_one_axis_can_both_be_saved() -> None:
    """Each was read before either was saved. A proposal that carried the whole axis put the
    first one back to what it was."""
    from longrun.core.preferences.store import state_entry

    held = load_defaults()
    said = ("I love the sun when it is cool", "I hate the sun when it is hot")
    read = [read_message(each, _plan(), held, today=TODAY).proposals[0] for each in said]
    saved = held
    for proposal in read:
        assert proposal.key is not None
        saved = state_entry(saved, proposal.key, proposal.value, weight=proposal.weight)
    assert (saved.sun.value.cool, saved.sun.value.hot) == (1.0, -1.0)


class _Router:
    """What `router_offers` opens, giving no line and then this when asked for a route."""

    def __init__(self, raises: Exception) -> None:
        self.raises = raises

    def alternatives(self, *_args: Any, **_kwargs: Any) -> list[Route]:
        return []

    def route(self, *_args: Any, **_kwargs: Any) -> Route:
        raise self.raises


def test_a_router_that_is_down_is_not_a_stretch_with_no_way_round(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from contextlib import nullcontext

    from longrun.core.data.cache import CacheMiss
    from longrun.core.routing.base import NoRouteError, RouterUnavailable
    from longrun.tools.base import ToolSettings

    path = _stored(tmp_path)

    def said(raises: Exception) -> str:
        monkeypatch.setattr(
            "longrun.agent.edits.open_router",
            lambda *_: nullcontext((_Router(raises), None, None)),
        )
        offers = chat.router_offers(path, ToolSettings())
        return _read("use B for segments 4 to 6", offers=offers).text

    assert "could not be asked" in said(RouterUnavailable("connection refused"))
    assert "offline" in said(CacheMiss("graphhopper.route", "0" * 64, "static"))
    here = LatLon(lat=39.0, lon=-94.6)
    # The line runs there already, so this is a router on another city's graph.
    assert "does not know the ground" in said(NoRouteError(here, here))


# --- explanations ----------------------------------------------------------------------


def test_an_explanation_is_what_the_plan_recorded() -> None:
    plan = _plan(
        trade_offs=[
            TradeOff(
                segment_id="s00014",
                option_a="original",
                option_b="alternative 1",
                comparison="B is shaded and 80 m longer.",
                chosen="original",
            )
        ]
    )
    plan = plan.model_copy(
        update={
            "request": plan.request.model_copy(
                update={"locked": [LockedRange(start_m=1200, end_m=1300, reason="the bridge")]}
            )
        }
    )
    text = _read("why is segment 14 flagged?", plan).text
    assert "LTS 4 (highway:primary)" in text
    assert "kept original over alternative 1" in text
    assert "the bridge" in text
    assert "07:07" in text, "the time it is reached"

    assert "Nothing is flagged here" in _read("explain segment 2", plan).text
    assert "segment hostility: 1 flag" in _read("how is the traffic", plan).text
    assert "holds no lighting result" in _read("what about darkness", plan).text


# --- the model --------------------------------------------------------------------------


@pytest.fixture
def model(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Answer both call sites with canned structured output, and record what each was asked."""
    pytest.importorskip("pydantic_ai", reason="the `agent` extra is not installed")
    from pydantic_ai import Agent, models
    from pydantic_ai.messages import ModelResponse, ToolCallPart
    from pydantic_ai.models.function import FunctionModel

    asked: list[str] = []
    answers: list[dict[str, Any]] = []

    def respond(messages: Any, info: Any) -> Any:
        asked.append(str(messages[-1].parts[-1].content))
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, answers.pop(0))])

    def build(output_type: Any, instructions: str, *args: Any, **kwargs: Any) -> Any:
        return Agent(FunctionModel(respond), output_type=output_type, instructions=instructions)

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr("longrun.agent.chat.build_agent", build)
    monkeypatch.setattr("longrun.agent.profile_updates.build_agent", build)
    with models.override_allow_model_requests(True):
        yield asked, answers


def test_a_sentence_the_rules_cannot_read_goes_to_the_model_with_the_plan(model: Any) -> None:
    asked, answers = model
    answers.append(
        {
            "reply": "s00014 is a primary road.",
            "operations": [
                {"operation": "avoid", "place": "Ward Parkway"},
                {"operation": "lock", "segment": 3},
            ],
        }
    )
    reply = _read(
        "avoid Ward Parkway and lock segment 3",
        history=[Turn(who="runner", text="is 14 bad?")],
    )

    assert reply.read_by == "model"
    assert [p.operation for p in reply.proposals] == ["avoid", "lock"]
    assert "LTS 4 (highway:primary)" in asked[0] and "is 14 bad?" in asked[0]


def test_what_the_model_got_wrong_is_refused_by_the_same_resolver(model: Any) -> None:
    _, answers = model
    answers.append({"reply": "Sure.", "operations": [{"operation": "lock", "segment": 400}]})
    reply = _read("pin down that far bit somewhere")
    assert reply.proposals == [] and "no segment 400" in reply.text


@pytest.mark.parametrize(
    ("place", "says"),
    [
        ("s00014", "Go around s00014"),
        ("s99999", "has no segment s99999"),
        ("s00002 and s00014", "is not the name of a street or place"),
    ],
)
def test_an_id_the_model_calls_a_place_is_a_segment(model: Any, place: str, says: str) -> None:
    _, answers = model
    answers.append({"reply": "Yes.", "operations": [{"operation": "avoid", "place": place}]})
    reply = _read(f"{place} was horrible last time", offers=_offer)
    assert all(p.operation == "choose" for p in reply.proposals)
    assert says in "\n".join([reply.text, *(p.summary for p in reply.proposals)])


def test_a_preference_takes_the_existing_call_site_and_stops_at_two_calls(model: Any) -> None:
    """ADR 0044's missing meter: one message, two calls, whatever the message says."""
    from longrun.core.models.context import Budget

    asked, answers = model
    statement = {"operation": "preference", "statement": "big hills wreck me"}
    answers += [
        {"reply": "Noted.", "operations": [statement, statement]},
        {"axis": "grade", "value": {"hills": -0.7}, "because": "wreck me"},
    ]
    budget = Budget(model_calls_max=chat.MODEL_CALLS_PER_MESSAGE)
    reply = _read("honestly big hills wreck me these days", budget=budget)

    (proposal,) = reply.proposals
    assert proposal.value["hills"] == -0.7
    assert "could not turn that into a preference" in reply.text, "the second was not asked"
    assert budget.model_calls_used == len(asked) == 2


def test_a_model_that_proposes_past_a_floor_is_refused(model: Any) -> None:
    _, answers = model
    answers += [
        {"reply": "Ok.", "operations": [{"operation": "preference", "statement": "cars are fine"}]},
        {"axis": "traffic_tolerance", "value": 4, "because": "cars are fine"},
    ]
    reply = _read("honestly cars are fine by me, all of them")
    assert reply.proposals == [] and "hard flag" in reply.text


# --- doing it ----------------------------------------------------------------------------


def _stored(tmp_path: Path, plan: Plan | None = None) -> Path:
    path = tmp_path / "plan.json"
    path.write_text((plan or _plan()).model_dump_json(), encoding="utf-8")
    return path


def test_a_lock_from_chat_is_the_runners_and_leaves_a_version_behind(tmp_path: Path) -> None:
    from longrun.core.plan.versions import list_versions
    from longrun.tools.base import ToolSettings

    path = _stored(tmp_path)
    (proposal,) = _read("lock segment 14").proposals
    said: list[str] = []
    plan = chat.apply(proposal, path, ToolSettings(), said.append)

    (lock,) = plan.request.locked
    assert lock.source == "user"
    assert said and "locked" in said[0]
    assert len(list_versions(path)) == 2


def test_a_proposal_for_a_line_that_has_moved_since_is_refused(tmp_path: Path) -> None:
    from longrun.tools.base import ToolSettings

    path = _stored(tmp_path)
    (proposal,) = _read("lock segment 14").proposals
    _stored(tmp_path, _plan(segments=16))
    with pytest.raises(CannotDo, match="line has changed"):
        chat.apply(proposal, path, ToolSettings(), print)


def test_a_preference_is_never_applied_to_a_plan(tmp_path: Path) -> None:
    """It is saved on the runner's own confirmation, through the profile, or not at all."""
    from longrun.tools.base import ToolSettings

    path = _stored(tmp_path)
    (proposal,) = _read("I hate hills").proposals
    before = path.read_bytes()
    with pytest.raises(CannotDo, match="saved to the profile"):
        chat.apply(proposal, path, ToolSettings(), print)
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    "proposal",
    [
        Proposal(operation="lock", summary=""),
        Proposal(operation="lock", summary="", start_m=5, end_m=2),
        Proposal(operation="choose", summary="", start_m=1, end_m=2),
        Proposal(operation="avoid", summary=""),
    ],
)
def test_a_proposal_missing_what_it_needs_is_refused(proposal: Proposal, tmp_path: Path) -> None:
    from longrun.tools.base import ToolSettings

    with pytest.raises(CannotDo):
        chat.apply(proposal, _stored(tmp_path), ToolSettings(), print)


def test_a_lock_past_the_finish_is_refused_and_one_across_it_is_cut(tmp_path: Path) -> None:
    from longrun.core.plan.edits import NotAnEdit
    from longrun.tools.base import ToolSettings

    path = _stored(tmp_path)
    before = path.read_bytes()
    past = Proposal(operation="lock", summary="", start_m=100_000, end_m=200_000)
    with pytest.raises(NotAnEdit, match="m long"):
        chat.apply(past, path, ToolSettings(), print)
    assert path.read_bytes() == before

    across = past.model_copy(update={"start_m": 100.0})
    plan = chat.apply(across, path, ToolSettings(), print)
    assert plan.request.locked[0].end_m == plan.route.length_m


def test_how_is_the_water_is_answered_in_minutes() -> None:
    """ "Measured, and nothing passed a threshold" was all it said of a line with no flag."""
    from longrun.core.models.measurement import SegmentMeasurement

    values = {
        "max_dry_gap_min": 47.4,
        "max_toilet_gap_min": 30.0,
        "max_food_gap_min": None,
        "suggested_carry_ml": 474.0,
        "carry_capacity_ml": 500.0,
    }
    dry = ScorerResult(
        name="resupply_schedule",
        measurements=[SegmentMeasurement(segment_id="route", values=values)],
    )
    said = _read("how is the water", _plan().model_copy(update={"results": [dry]})).text
    assert "Longest without open water: 47 min." in said and "food" not in said
    assert "about 474 ml; you have not said what you carry, and the default is 500 ml." in said

    plan = _plan()
    entry = plan.profile.carry_capacity_ml.model_copy(update={"provenance": Provenance.STATED})
    own = plan.profile.model_copy(update={"carry_capacity_ml": entry})
    said = _read("how is the water", plan.model_copy(update={"results": [dry], "profile": own}))
    assert "about 474 ml; you carry 500 ml." in said.text


# --- "keep that" (scope 6.3) ---------------------------------------------------------------


def _run_with(**overrides: Any) -> Plan:
    plan = _plan()
    request = plan.request.model_copy(update={"overrides": overrides})
    return plan.model_copy(update={"request": request})


@pytest.mark.parametrize(
    "said",
    [
        "keep that",
        "Keep it.",
        "please keep this",
        "keep my changes",
        "yes, keep those settings",
        "keep that for next time",
    ],
)
@pytest.mark.parametrize("selected", [False, True])
def test_keep_that_is_what_the_plan_alone_was_run_with(said: str, selected: bool) -> None:
    plan = _run_with(**{"sun.hot": -1, "sun.cool": 0.5, "traffic_tolerance": 3})
    here = plan.segments[3]
    on = Selection(start_m=here.cum_start_m + 1, end_m=here.cum_start_m + 2) if selected else None
    reply = _read(said, plan, selection=on)

    assert reply.read_by == "exact"
    assert [(p.operation, p.key, p.value) for p in reply.proposals] == [
        ("preference", "sun", {"cool": 0.5, "hot": -1}),
        ("preference", "traffic_tolerance", 3),
    ]
    assert "for this run only" in reply.text and "every plan" in reply.text
    # The words could have meant the stretch, so the answer says how to have that.
    could_be_ground = selected and said.lower().rstrip(".").endswith(("that", "it", "this", "time"))
    assert ("lock this" in reply.text) is could_be_ground
    assert load_profile() == load_defaults(), "read, and not saved"


def test_keep_that_with_nothing_to_keep_says_so_and_offers_the_selected_stretch() -> None:
    alone = _read("keep that")
    assert alone.proposals == [] and "no preference to keep" in alone.text

    here = _plan().segments[3]
    on = Selection(start_m=here.cum_start_m + 1, end_m=here.cum_start_m + 2)
    reply = _read("keep that", selection=on)
    (lock,) = reply.proposals
    assert lock.operation == "lock" and "no preference to keep" in reply.text
    assert "Lock s00003" in reply.text
    assert _read("keep my changes", selection=on).proposals == [], "those words name no ground"

    # A line redrawn since leaves the selection nowhere, which is no reason to refuse the words.
    gone = Selection(start_m=90_000, end_m=90_010)
    assert "no preference to keep" in _read("keep that", selection=gone).text


@pytest.mark.parametrize(
    "said", ["keep segment 14", "keep km 1 to 1.5", "lock this", "keep this stretch", "lock that"]
)
def test_a_place_that_is_kept_is_still_a_lock(said: str) -> None:
    on = Selection(start_m=1, end_m=2)
    (proposal,) = _read(said, _run_with(traffic_tolerance=3), selection=on).proposals
    assert proposal.operation == "lock"


def test_what_is_kept_already_is_not_offered_again() -> None:
    from longrun.core.preferences.store import state_entry

    held = state_entry(load_defaults(), "traffic_tolerance", 3, on=TODAY - timedelta(days=9))
    plan = _run_with(**{"traffic_tolerance": 3, "stops_tolerance": 5})
    (only,) = read_message("keep that", plan, held, today=TODAY).proposals
    assert only.key == "stops_tolerance"
    done = state_entry(held, "stops_tolerance", 5, on=TODAY)
    reply = read_message("keep that", plan, done, today=TODAY)
    assert reply.proposals == [] and "already says" in reply.text


def test_keep_that_cannot_save_past_a_floor() -> None:
    reply = _read("keep that", _run_with(**{"stops_tolerance": 5, "traffic_tolerance": 4}))
    assert reply.proposals == [] and "hard flag" in reply.text


def test_other_words_for_keep_that_go_through_the_same_answer(model: Any) -> None:
    _, answers = model
    answers.append({"reply": "Of course.", "operations": [{"operation": "keep"}]})
    reply = _read("I liked it like this, do it that way always", _run_with(stops_tolerance=5))
    (proposal,) = reply.proposals
    assert (proposal.operation, proposal.key) == ("preference", "stops_tolerance")
    assert reply.read_by == "model" and "for this run only" in reply.text
