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
from longrun.core.models.profile import PreferenceProfile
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
    assert proposal.value == {"cool": 0.0, "hot": -0.8, "pivot_c": 22.0}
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
        length_delta_m=90.0,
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
    assert "+90 m" in proposal.summary
    assert "lines there are B" in _read("use C for segment 14", plan).text, "C joins nothing now"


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
                option="B", start_m=start, end_m=end, points=[(1, 2), (3, 4)], length_delta_m=7
            )
        ],
    )
    (proposal,) = _read("use B for segment 14", plan, shown=shown).proposals
    assert "+7 m" in proposal.summary
    stale = shown.model_copy(update={"line": "another"})
    (proposal,) = _read("use B for segment 14", plan, shown=stale).proposals
    assert "+90 m" in proposal.summary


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
    reply = _read("avoid Ward Parkway", _plan(repair=True))
    assert reply.proposals == [] and "no start and end" in reply.text


def test_two_instructions_in_one_sentence_are_not_half_read() -> None:
    """Reading "avoid X and lock 3" as staying off a street called "X and lock 3" is worse
    than not reading it."""
    reply = _read("avoid Ward Parkway and lock segment 3")
    assert reply.proposals == [] and reply.read_by == "none"


def test_with_no_key_an_unread_message_says_so_and_lists_what_works() -> None:
    reply = _read("what do you reckon to the middle bit")
    assert reply.read_by == "none"
    assert "ANTHROPIC_API_KEY" in reply.text and "use B for segment 14" in reply.text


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
