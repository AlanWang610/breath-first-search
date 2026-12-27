"""The router behind the cache (scope 4.4, 6.4; M5.4).

No server. A fake engine records what it was asked and returns paths, so what is tested is
the wrapper's four promises: a hit costs nothing, a miss is charged, a failure is never
recorded, and a missing recording is loud.

Proven end to end against a live GraphHopper before these were written - recorded three
keys at a cost of three API calls, then replayed all three against a router pointed at a
closed port for **0 API calls** and identical geometry. These tests are what keep that
true without a server.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from longrun.core.data.cache import STATIC_DAY, CacheMiss, SqliteCache, args_hash
from longrun.core.models.context import Budget, BudgetExceeded
from longrun.core.models.geometry import LatLon, Route, RoutePoint
from longrun.core.plan.cues import cues_for, keep_calls_for_turns
from longrun.core.routing.base import NoRouteError, RouterTooSlow, RouterUnavailable
from longrun.core.routing.cached import (
    LEAST_TURNS_WAIT_S,
    LEAST_WAIT_S,
    LINE_WAIT_S,
    MATCH_TOOL,
    ROUTE_TOOL,
    CachedRouter,
    _rounded_track,
    route_args,
)
from longrun.core.routing.graphhopper import (
    FOOT_PROFILE,
    MATCH_NODES,
    WAY_ID_DETAIL,
    GraphHopperRouter,
    no_route,
    route_body,
)

FERRY = LatLon(lat=37.7955, lon=-122.3937)
DEYOUNG = LatLon(lat=37.7715, lon=-122.4686)


def _path(*coords: tuple[float, float]) -> dict[str, Any]:
    return {"points": {"coordinates": [[lon, lat] for lon, lat in coords]}, "distance": 100.0}


class FakeEngine:
    """An engine that counts what it was asked, and can be told to fail."""

    def __init__(self, *, fail: Exception | None = None) -> None:
        self.calls = 0
        self.matches = 0
        self.fail = fail

    def paths(self, body: dict[str, Any], waypoints: Any) -> list[dict[str, Any]]:
        self.calls += 1
        if self.fail is not None:
            raise self.fail
        return [_path((-122.3937, 37.7955), (-122.4686, 37.7715))]

    def map_match(self, track: Route) -> tuple[Route, list[int | None]]:
        self.matches += 1
        return track, [7] * len(track.points)


def _track() -> Route:
    return Route(
        id="track",
        points=[
            RoutePoint(lat=37.7955 - i * 0.001, lon=-122.3937 - i * 0.001, cum_dist_m=i * 140.0)
            for i in range(4)
        ],
    )


@pytest.fixture
def cache(tmp_path: Path) -> Any:
    with SqliteCache(tmp_path / "routes.sqlite", offline=False) as store:
        yield store


# --- the four promises -------------------------------------------------------


def test_a_second_identical_request_costs_nothing(cache: Any) -> None:
    """Spent inside the producer, so a replay is free - `forecast.py`'s rule, and the
    reason scope 6.4's cap can survive five rounds of rerouting."""
    budget = Budget()
    router = CachedRouter(FakeEngine(), cache, budget, graph="g1")

    router.route([FERRY, DEYOUNG])
    router.route([FERRY, DEYOUNG])

    assert router.inner.calls == 1  # type: ignore[attr-defined]
    assert budget.api_calls_used == 1


def test_every_router_call_is_charged_to_the_plan(cache: Any) -> None:
    """`grep Budget core/routing/` returned nothing before M5.4: the calls scope 8.1
    step 6 makes most of were the ones the 200-call cap did not count."""
    budget = Budget()
    router = CachedRouter(FakeEngine(), cache, budget, graph="g1")

    router.route([FERRY, DEYOUNG])
    router.map_match(_track())

    assert budget.api_calls_used == 2


def test_a_match_from_before_ids_stayed_on_their_ground_is_asked_again(cache: Any) -> None:
    """A runner's cache outlives the bug that filled it (ADR 0017)."""
    track = _track()
    before = {"graph": "g1", "points": _rounded_track(track), "profile": FOOT_PROFILE}
    points = [[p.lon, p.lat] for p in track.points]
    stale = {"points": points, "way_ids": [99] * len(points)}
    for args in (before, {**before, "ids": "distance"}):
        cache.put(MATCH_TOOL, args_hash(args), STATIC_DAY, stale)
    router = CachedRouter(FakeEngine(), cache, Budget(), graph="g1")

    _, way_ids = router.map_match(track)

    assert router.inner.matches == 1  # type: ignore[attr-defined]
    assert 99 not in way_ids


def test_a_router_outage_is_never_recorded(cache: Any) -> None:
    """`alternatives` turns an outage into the same empty list an undetourable span
    produces. Recording that would pin "no alternatives here" into a cassette for good -
    and a cassette is permanent by design."""
    router = CachedRouter(FakeEngine(fail=RouterUnavailable("down")), cache, Budget(), graph="g1")

    assert router.alternatives(_track(), None, k=2) == []
    assert cache.keys() == []


def test_an_unrecorded_request_is_loud_rather_than_silent(cache: Any, tmp_path: Path) -> None:
    """The one guarantee the whole cassette design rests on."""
    router = CachedRouter(FakeEngine(), cache, Budget(), graph="g1")
    router.route([FERRY, DEYOUNG])

    with SqliteCache(tmp_path / "routes.sqlite", offline=True) as replay:
        offline = CachedRouter(FakeEngine(), replay, Budget(), graph="g1")
        offline.route([FERRY, DEYOUNG])  # recorded, so it answers

        with pytest.raises(CacheMiss):
            offline.route([FERRY, LatLon(lat=37.80, lon=-122.41)])


# --- the key -----------------------------------------------------------------


def test_two_graphs_do_not_share_an_answer(cache: Any) -> None:
    """A route is a function of the graph it was drawn on, and scope 13 rebuilds that.

    This is the whole reason the key is not `(tool, args, date)` like every other one: a
    route does not change with the day, it changes with the graph, so the graph goes in
    the args and the day is `STATIC_DAY`.
    """
    engine = FakeEngine()
    CachedRouter(engine, cache, Budget(), graph="2026-09-11").route([FERRY, DEYOUNG])
    CachedRouter(engine, cache, Budget(), graph="2026-10-02").route([FERRY, DEYOUNG])

    assert engine.calls == 2
    assert len(cache.keys()) == 2


def test_a_coordinate_recomputed_still_finds_its_recording(cache: Any) -> None:
    """`args_hash` does no rounding of its own, so every key builder applies
    `COORD_PRECISION` - otherwise a point that has been through arithmetic misses a
    cassette it is identical to at any resolution anyone cares about."""
    engine = FakeEngine()
    router = CachedRouter(engine, cache, Budget(), graph="g1")

    router.route([FERRY, DEYOUNG])
    router.route([LatLon(lat=37.79550000001, lon=-122.39370000002), DEYOUNG])

    assert engine.calls == 1


def test_what_is_stored_is_the_servers_answer_and_not_a_route(cache: Any) -> None:
    """`SqliteCache.put` stores `json.dumps(value, default=str)`, so a pydantic model
    would be stored as its *repr* and come back a `str` - which a scorer's blanket handler
    reports as "scorer failed" three layers away from the cause."""
    router = CachedRouter(FakeEngine(), cache, Budget(), graph="g1")
    router.route([FERRY, DEYOUNG])

    tool, key, day = cache.keys()[0]
    stored = cache.get(tool, key, day)

    assert tool == ROUTE_TOOL
    assert day == "static"
    assert isinstance(stored, dict)
    assert isinstance(stored["paths"][0]["points"]["coordinates"], list)


# --- the manifest ------------------------------------------------------------


def test_the_cache_logs_the_hash_and_whether_it_was_a_hit(cache: Any) -> None:
    """`ToolCall.args_hash` and `.cached` were declared in M1 and written by nothing.

    The cache is the one door every external call goes through and it is opened once per
    plan, so it is the only place that can answer "did this plan touch the network".
    """
    router = CachedRouter(FakeEngine(), cache, Budget(), graph="g1")

    router.route([FERRY, DEYOUNG])
    router.route([FERRY, DEYOUNG])

    assert [call.cached for call in cache.calls] == [False, True]
    assert all(call.tool == ROUTE_TOOL for call in cache.calls)
    assert len({call.args_hash for call in cache.calls}) == 1


def test_an_outage_is_not_logged_as_a_call(cache: Any) -> None:
    """It did not happen, and why it did not is already reported through coverage."""
    router = CachedRouter(FakeEngine(fail=RouterUnavailable("down")), cache, Budget(), graph="g")

    with pytest.raises(RouterUnavailable):
        router.route([FERRY, DEYOUNG])

    assert cache.calls == []


def test_no_route_is_the_graphs_answer_and_replays_as_one(cache: Any, tmp_path: Path) -> None:
    """M28: kc-say's loop asked for a detour that the avoid left no way around. Live, the
    router said so; in replay the answer was missing, because only paths were recorded,
    and the golden met a `CacheMiss` where the loop should have met "no route"."""
    detail = "Connection between locations not found"
    engine = FakeEngine(fail=NoRouteError(FERRY, DEYOUNG, detail=detail))
    router = CachedRouter(engine, cache, Budget(), graph="g")

    with pytest.raises(NoRouteError, match=detail):
        router.route([FERRY, DEYOUNG])
    assert router.alternatives(_track(), None, k=2) == []

    with SqliteCache(tmp_path / "routes.sqlite", offline=True) as replay:
        offline = CachedRouter(FakeEngine(), replay, Budget(), graph="g")
        with pytest.raises(NoRouteError, match=detail):
            offline.route([FERRY, DEYOUNG])
        assert offline.alternatives(_track(), None, k=2) == []
    assert engine.calls == 2  # once each, never asked again


def test_an_alternative_of_no_length_is_left_out_and_ends_nothing(cache: Any) -> None:
    """The two ends of a flagged stretch can be one place, on a line that runs up a street and
    back. The router then answers with a path that goes nowhere, and `longrun repair` ended in
    a traceback on it."""
    nowhere = _path((-122.3937, 37.7955), (-122.3937, 37.7955))
    somewhere = _path((-122.3937, 37.7955), (-122.4686, 37.7715))

    class Engine(FakeEngine):
        def paths(self, body: dict[str, Any], waypoints: Any) -> list[dict[str, Any]]:
            return [nowhere, somewhere]

    class Live(GraphHopperRouter):
        def paths(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
            return [nowhere, somewhere]

    for router in (CachedRouter(Engine(), cache, Budget(), graph="g"), Live("http://unused")):
        found = router.alternatives(_track(), None, k=2)
        assert [line.id for line in found] == ["alt-1"]


# --- the key learning a field, and not re-keying anything --------------------------------

#: The args hash `loop-bayarea`'s opening route call has carried since M9 re-recorded it.
#:
#: Read off the committed cassette with sqlite3, never computed by the code under test - a
#: constant this file derived would move whenever the derivation moved, which is the one
#: thing it exists to catch.
HISTORICAL_ROUTE_KEY = "b7c326780d10196cbf8b4485d730a9ade662fdc1d696b9d2e4d6807d44463c9b"

_FERRY = LatLon(lat=37.7955, lon=-122.3937)
_DEYOUNG = LatLon(lat=37.7715, lon=-122.4686)
_GRAPH = "2026-09-04+lts1"


def test_an_instruction_free_request_still_hashes_as_it_always_did() -> None:
    """The pin that says no cassette needs re-recording.

    If this fails, every recorded route in this repository has just been orphaned, and the
    fix is not to update the constant - it is to elide the new field rather than add it.
    """
    body = route_body([_FERRY, _DEYOUNG])
    assert args_hash(route_args(body, [_FERRY, _DEYOUNG], _GRAPH)) == HISTORICAL_ROUTE_KEY


def test_the_body_still_tells_the_router_not_to_send_instructions() -> None:
    """The elision is a property of the cache key, never of the request.

    GraphHopper's own default for `instructions` is *true*, so dropping the key from the
    body would silently turn them on and grow every response. Blurring the two is how this
    gets built wrong.
    """
    assert route_body([_FERRY, _DEYOUNG])["instructions"] is False
    assert route_body([_FERRY, _DEYOUNG], instructions=True)["instructions"] is True


def test_asking_for_instructions_is_a_different_question() -> None:
    """Not merely a different key - a different recording.

    A cassette taken without instructions must never be served to a request that wants them:
    the result would be a cue sheet with no turns in it, which is indistinguishable from a
    route that has none. That is the failure `tools/runnability.py` recorded and refused to
    ship.
    """
    plain = args_hash(route_args(route_body([_FERRY, _DEYOUNG]), [_FERRY, _DEYOUNG], _GRAPH))
    cues = args_hash(
        route_args(route_body([_FERRY, _DEYOUNG], instructions=True), [_FERRY, _DEYOUNG], _GRAPH)
    )
    assert plain != cues


def test_no_two_distinct_requests_share_a_key() -> None:
    """The general invariant, of which `instructions` is one instance.

    The guard is not really about this field. A *new* body field that changes the answer and
    is not added to `route_args` fails here, rather than three milestones later on a cue
    sheet with no turns in it.
    """
    pair = [_FERRY, _DEYOUNG]
    variants = {
        "plain": route_body(pair),
        "cues": route_body(pair, instructions=True),
        "model": route_body(pair, custom_model={"priority": [{"if": "true", "multiply_by": "2"}]}),
        "alts": route_body(pair, alternatives=3),
        "cues+alts": route_body(pair, alternatives=3, instructions=True),
        "other-profile": route_body(pair, profile="car"),
        "details": route_body(pair, details=("lts", "surface", "road_class")),
        "details+alts": route_body(pair, alternatives=3, details=("lts", "surface", "road_class")),
    }
    keys = {name: args_hash(route_args(body, pair, _GRAPH)) for name, body in variants.items()}
    assert len(set(keys.values())) == len(keys), f"two distinct requests collide: {keys}"


def test_the_rule_every_run_has_is_in_the_request_and_not_in_its_key() -> None:
    """Every cassette was recorded before it (ADR 0130)."""
    pair = [_FERRY, _DEYOUNG]
    mine = {"priority": [{"if": "lts >= 3", "multiply_by": "0.2"}], "distance_influence": 70}
    area = {"id": "a", "geometry": {"type": "Polygon", "coordinates": []}}
    assert route_args(route_body(pair), pair, _GRAPH)["custom_model"] is None
    keyed = route_args(route_body(pair, custom_model=mine), pair, _GRAPH)["custom_model"]
    assert keyed == mine
    keyed = route_args(route_body(pair, avoid_polygons=[area]), pair, _GRAPH)["custom_model"]
    assert [rule["if"] for rule in keyed["priority"]] == ["in_a"]


def test_the_fields_the_key_ignores_are_the_ones_that_never_vary() -> None:
    """`route_args` reads six of nine body fields. The other three are safe to ignore only
    because no input can change them; the moment one becomes variable it must be keyed."""
    pair = [_FERRY, _DEYOUNG]
    for body in (
        route_body(pair),
        route_body(pair, instructions=True),
        route_body(pair, alternatives=2),
        route_body(pair, profile="car"),
    ):
        assert body["points_encoded"] is False
        assert body["elevation"] is False
        assert body["ch.disable"] is True


def test_turns_along_a_line_are_recorded_under_their_own_key() -> None:
    """`/match` with instructions is a different question from `/match`, so asking it must
    neither re-key a recorded match nor be answered by one."""
    from longrun.core.data.cache import CacheMiss

    class Turning(FakeEngine):
        def match_path(self, track: Route) -> dict[str, Any]:
            self.matches += 1
            return {
                **_path((-122.3937, 37.7955), (-122.3967, 37.7925)),
                "instructions": [
                    {"interval": [0, 1], "sign": 0, "text": "Continue", "street_name": "A St"},
                    {"interval": [1, 1], "sign": 4, "text": "Arrive", "street_name": ""},
                ],
                "ascend": 3.0,
            }

    engine = Turning()
    cache = SqliteCache(":memory:")
    router = CachedRouter(engine, cache, Budget(), graph="g")
    router.map_match(_track())
    sheet = router.match_cues(_track())
    assert [c.manoeuvre for c in sheet.cues] == ["straight", "arrive"]
    assert router.match_cues(_track()) == sheet
    assert engine.matches == 2, "one for the match, one for the turns, none for the replay"
    assert router.budget.api_calls_used == 2

    replay = CachedRouter(engine, SqliteCache(":memory:", offline=True), Budget(), graph="g")
    with pytest.raises(CacheMiss):
        replay.match_cues(_track())


def test_a_match_that_named_no_way_is_an_outage_and_never_a_recording(cache: Any) -> None:
    """One timeout used to leave a line without its ways in every later plan of it."""

    class _Down(FakeEngine):
        def map_match(self, track: Route) -> tuple[Route, list[int | None]]:
            self.calls += 1
            return track, [None] * len(track.points)

    down = _Down()
    line, ways = CachedRouter(down, cache, Budget(), graph="g").map_match(_track())
    assert line == _track() and set(ways) == {None}

    up = FakeEngine()
    _, ways = CachedRouter(up, cache, Budget(), graph="g").map_match(_track())
    assert up.matches == 1 and any(way is not None for way in ways)


def test_a_router_is_waited_for_no_longer_than_the_plan_has_left(cache: Any) -> None:
    class _Slow(FakeEngine):
        timeout_s = 30.0

    fresh, late = _Slow(), _Slow()
    CachedRouter(fresh, cache, Budget(latency_budget_s=180.0), graph="a").map_match(_track())
    assert fresh.timeout_s == 30.0

    spent = Budget(latency_budget_s=180.0)
    spent.started_at -= 170.0
    CachedRouter(late, cache, spent, graph="b").map_match(_track())
    assert LEAST_WAIT_S <= late.timeout_s <= 10.0


def test_the_line_itself_is_waited_for_longer_than_what_improves_it(cache: Any) -> None:
    """The one request a plan cannot do without: 80 km over a wide graph took 42 s under load."""

    class _Slow(FakeEngine):
        timeout_s = 30.0

    engine = _Slow()
    router = CachedRouter(engine, cache, Budget(latency_budget_s=180.0), graph="a")
    router.route([FERRY, DEYOUNG])
    assert engine.timeout_s == LINE_WAIT_S
    router.alternatives(_track(), k=2)
    assert engine.timeout_s == 30.0


class _Answer:
    status_code = 400
    text = ""

    def json(self) -> dict[str, Any]:
        return {"message": "Connection between locations not found"}


@pytest.mark.parametrize(
    ("took_s", "error"), [(0.5, NoRouteError), (12.0, RouterTooSlow)], ids=["no path", "cut off"]
)
def test_a_search_cut_off_at_its_limit_is_not_read_as_no_route(
    took_s: float, error: type[Exception], monkeypatch: pytest.MonkeyPatch, cache: Any
) -> None:
    """GraphHopper answers both in the same words, and only one of them may be recorded."""
    clock = iter([0.0, took_s])
    sent: list[dict[str, Any]] = []

    def post(url: str, *, json: dict[str, Any], timeout: float) -> _Answer:
        sent.append({**json, "waited": timeout})
        return _Answer()

    monkeypatch.setattr("httpx.post", post)
    monkeypatch.setattr("longrun.core.routing.graphhopper.time.monotonic", lambda: next(clock))
    body = route_body([FERRY, DEYOUNG])
    with pytest.raises(error):
        GraphHopperRouter("http://router.invalid", timeout_s=10.0).paths(body, [FERRY, DEYOUNG])
    # The server stops when nobody is waiting, and the question it is keyed on is unchanged.
    assert sent[0]["timeout_ms"] == 10_000 and sent[0]["waited"] > 10.0
    assert "timeout_ms" not in body


def test_what_a_graph_holds_is_recorded_for_that_graph_and_not_for_an_unnamed_one(
    cache: Any,
) -> None:
    class _Engine(FakeEngine):
        asked = 0

        def encoded_values(self) -> frozenset[str]:
            self.asked += 1
            return frozenset({"average_slope"})

    engine = _Engine()
    for graph, asked in (("g1", 1), ("g1", 1), ("g2", 2), (None, 3), (None, 4)):
        router = CachedRouter(engine, cache, Budget(), graph=graph)
        assert router.encoded_values() == {"average_slope"}
        assert engine.asked == asked


# --- another city's router ----------------------------------------------------

#: Portland's graph, refusing two points in San Francisco, in GraphHopper's own words.
PORTLAND = (
    "Point 0 is out of bounds: 37.7955,-122.3937, the bounds are: "
    "-122.774534,-122.5504656,45.467067,45.671753,1.9,388.8"
)
NEAR = "Point 1 is out of bounds: 37.7715,-122.4686, the bounds are: -122.45,-122.3,37.7,37.9,0,9"


@pytest.mark.parametrize("graph", ["graph-a", None])
def test_another_citys_refusal_is_not_remembered_as_this_ones(
    cache: Any, graph: str | None
) -> None:
    """Kansas City's router went on refusing with Portland's edges after one wrong request."""
    wrong = FakeEngine(fail=no_route([FERRY, DEYOUNG], PORTLAND))
    with pytest.raises(NoRouteError):
        CachedRouter(wrong, cache, Budget(), graph=graph).route([FERRY, DEYOUNG])
    assert CachedRouter(FakeEngine(), cache, Budget(), graph=graph).route([FERRY, DEYOUNG]).points


def test_one_recorded_before_that_was_checked_is_asked_again(cache: Any, tmp_path: Path) -> None:
    body = route_body([FERRY, DEYOUNG], FOOT_PROFILE)
    key = args_hash(route_args(body, [FERRY, DEYOUNG], "graph-a"))
    cache.put(ROUTE_TOOL, key, STATIC_DAY, {"paths": [], "no_route": PORTLAND})
    with SqliteCache(tmp_path / "routes.sqlite", offline=True) as replay:
        with pytest.raises(NoRouteError):
            CachedRouter(FakeEngine(), replay, Budget(), graph="graph-a").route([FERRY, DEYOUNG])
    engine = FakeEngine()
    for _ in range(2):
        assert CachedRouter(engine, cache, Budget(), graph="graph-a").route([FERRY, DEYOUNG])
    assert engine.calls == 1


def test_a_point_past_the_edge_of_the_right_graph_is_still_recorded(cache: Any) -> None:
    """The search for a loop asks past the edge on purpose, and a golden replays the refusal."""
    engine = FakeEngine(fail=no_route([FERRY, DEYOUNG], NEAR))
    for _ in range(2):
        with pytest.raises(NoRouteError) as refused:
            CachedRouter(engine, cache, Budget(), graph="graph-a").route([FERRY, DEYOUNG])
        assert refused.value.bounds == (-122.45, 37.7, -122.3, 37.9)
    assert engine.calls == 1


def test_an_answer_from_an_unnamed_graph_is_this_routers_only(cache: Any, tmp_path: Path) -> None:
    """Every router nobody pinned shares one key, and the next one may be another city's."""
    first, second = FakeEngine(), FakeEngine()
    router = CachedRouter(first, cache, Budget(), graph=None)
    router.route([FERRY, DEYOUNG])
    router.route([FERRY, DEYOUNG])
    CachedRouter(second, cache, Budget(), graph=None).route([FERRY, DEYOUNG])
    assert (first.calls, second.calls) == (1, 1)
    with SqliteCache(tmp_path / "routes.sqlite", offline=True) as replay:
        assert CachedRouter(FakeEngine(), replay, Budget(), graph=None).route([FERRY, DEYOUNG])


def test_a_router_that_is_down_is_stood_in_for_by_what_was_drawn_here(cache: Any) -> None:
    ends = [FERRY, DEYOUNG]
    CachedRouter(FakeEngine(), cache, Budget(), graph=None).route(ends)
    down, budget = FakeEngine(fail=RouterUnavailable("no GraphHopper")), Budget()
    router = CachedRouter(down, cache, budget, graph=None)
    assert router.route(ends).points and router.route(ends).points
    assert down.calls == 1, "one wait for a router that does not answer"
    assert ["did not answer" in note for note in budget.degradation] == [True]
    with pytest.raises(RouterUnavailable):
        router.route([DEYOUNG, FERRY])


@pytest.mark.parametrize("held", ["elsewhere", "refused", "nothing"])
def test_only_a_line_on_the_ground_asked_about_stands_in(cache: Any, held: str) -> None:
    """The key every unpinned router shares may hold another city's answer (8b0e645)."""
    key = args_hash(
        route_args(
            route_body([FERRY, DEYOUNG], FOOT_PROFILE, details=(WAY_ID_DETAIL,)),
            [FERRY, DEYOUNG],
            None,
        )
    )
    portland = {"points": {"coordinates": [[-122.68, 45.52], [-122.6, 45.5]]}}
    answers = {"elsewhere": {"paths": [portland]}, "refused": {"paths": [], "no_route": PORTLAND}}
    if held in answers:
        cache.put(ROUTE_TOOL, key, STATIC_DAY, answers[held])
    down = FakeEngine(fail=RouterUnavailable("no GraphHopper"))
    with pytest.raises(RouterUnavailable):
        CachedRouter(down, cache, Budget(), graph=None).route([FERRY, DEYOUNG])


@pytest.mark.parametrize("fault", ["down", "busy", "another city", "no match"])
@respx.mock
def test_only_the_graphs_own_no_match_is_remembered(cache: Any, fault: str) -> None:
    """An outage was recorded as a line with no ways, and read back so when it was over."""
    here = [-122.6, 37.6, -122.3, 37.9]
    respx.get("http://r.test/info").respond(
        json={"bbox": [-122.7, 45.4, -122.5, 45.7] if fault == "another city" else here}
    )
    match = respx.post(url__startswith="http://r.test/match")
    if fault == "down":
        match.mock(side_effect=httpx.ConnectError("refused"))
    else:
        match.respond(503 if fault == "busy" else 400, json={"message": "Sequence is broken"})
    broken = CachedRouter(GraphHopperRouter("http://r.test"), cache, Budget(), graph="graph-a")
    track = _track()
    assert set(broken.map_match(track)[1]) == {None}
    engine = FakeEngine()
    _, ids = CachedRouter(engine, cache, Budget(), graph="graph-a").map_match(track)
    remembered = fault == "no match"
    assert engine.matches == (0 if remembered else 1)
    assert set(ids) == {None if remembered else 7}


@respx.mock
def test_the_wrong_router_is_named(cache: Any) -> None:
    respx.get("http://r.test/info").respond(json={"bbox": [-122.7, 45.4, -122.5, 45.7]})
    respx.post("http://r.test/route").respond(400, json={"message": PORTLAND})
    respx.post(url__startswith="http://r.test/match").respond(400, json={"message": "broken"})
    router = CachedRouter(GraphHopperRouter("http://r.test"), cache, Budget(), graph="graph-a")
    for ask in (lambda: router.route([FERRY, DEYOUNG]), lambda: router.match_cues(_track())):
        with pytest.raises(NoRouteError, match=r"router at http://r\.test is another area's"):
            ask()
    assert cache.keys() == []


def test_a_long_line_is_matched_whole_and_in_one_request(
    cache: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In pieces, a 55.6 km line lost 6.4 km where they were joined and the turns there with it.
    Joined cleanly, a line that came back past a corner was still told one turn too few."""
    points = [
        RoutePoint(lat=38.0 + i * 0.0002, lon=-94.0, cum_dist_m=i * 22.2) for i in range(4_000)
    ]
    sent: list[int] = []

    def post(url: str, *, content: bytes, **_: Any) -> httpx.Response:
        sent.append(content.count(b"<trkpt"))
        path = {
            "points": {"coordinates": [[p.lon, p.lat] for p in points]},
            "instructions": [{"sign": 0, "text": "Continue", "interval": [0, 3_999]}],
            "details": {"osm_way_id": [[0, 3_999, 7]]},
        }
        return httpx.Response(200, json={"paths": [path]}, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", post)
    budget = Budget()
    router = CachedRouter(GraphHopperRouter("http://here"), cache, budget, graph="g")
    line = Route(id="t", points=points, source="generated")
    assert set(router.map_match(line)[1]) == {7}
    assert router.match_cues(line).checked
    assert sent == [4_000, 4_000] and budget.api_calls_used == 2


def _close_set(gap_m: float = 50.0) -> Route:
    return Route(
        id="t",
        points=[
            RoutePoint(lat=37.8 + i / 2000, lon=-122.4, cum_dist_m=i * gap_m) for i in range(9)
        ],
        source="generated",
    )


class MatchServer:
    """Answers `/match`, and with a limit on how far it looks only when `reaches` says so."""

    def __init__(self, reaches: bool) -> None:
        self.reaches = reaches
        self.asked: list[tuple[Any, float]] = []

    def post(self, url: str, *, params: Any, timeout: float, **_: Any) -> httpx.Response:
        limit = params.get("max_visited_nodes")
        self.asked.append((limit, timeout))
        request = httpx.Request("POST", url)
        if limit and not self.reaches:
            return httpx.Response(400, json={"message": "Sequence is broken"}, request=request)
        path = {
            "points": {"coordinates": [[-122.4, 37.8], [-122.4, 37.804]]},
            "instructions": [{"sign": 0, "text": "Continue", "interval": [0, 1]}],
        }
        return httpx.Response(200, json={"paths": [path]}, request=request)


@pytest.mark.parametrize(
    ("gap_m", "reaches", "limits"),
    [(50.0, True, [MATCH_NODES]), (50.0, False, [MATCH_NODES, None]), (500.0, True, [None])],
    ids=["a drawn line", "one that needs a long way round", "points far apart"],
)
def test_a_match_looks_no_further_than_it_has_to(
    cache: Any, monkeypatch: pytest.MonkeyPatch, gap_m: float, reaches: bool, limits: list[Any]
) -> None:
    """The 3 km where a plan left Boston by ferry took the server 18 s, and it had no turns.
    A line the limit keeps from being matched is asked about as it always was, and counted."""
    server = MatchServer(reaches)
    monkeypatch.setattr(httpx, "post", server.post)
    monkeypatch.setattr(GraphHopperRouter, "_bounds", lambda self: None)
    budget = Budget()
    router = CachedRouter(GraphHopperRouter("http://here"), cache, budget, graph="g")
    assert router.match_cues(_close_set(gap_m)).checked
    assert [limit for limit, _ in server.asked] == limits
    assert budget.api_calls_used == len(limits)
    assert sum(wait for _, wait in server.asked[1:]) <= server.asked[0][1]


def test_a_second_match_is_not_made_past_the_plans_calls(
    cache: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = MatchServer(reaches=False)
    monkeypatch.setattr(httpx, "post", server.post)
    monkeypatch.setattr(GraphHopperRouter, "_bounds", lambda self: None)
    router = CachedRouter(
        GraphHopperRouter("http://here"), cache, Budget(api_calls_max=1), graph="g"
    )
    sheet = cues_for(_close_set(), router)
    assert not sheet.checked and "budget exhausted" in str(sheet.reason)
    assert len(server.asked) == 1 and cache.keys() == []


@pytest.mark.parametrize(
    ("url", "here"),
    [
        ("http://localhost:8995", True),
        ("http://127.0.0.1:9", True),
        ("http://127.1.2.3", True),
        ("http://[::1]:8989/", True),
        ("http://192.168.1.4:8989", False),
        ("https://localhost.example.org", False),
        ("http://router", False),
        ("nonsense", False),
    ],
)
def test_a_router_on_this_machine_has_calls_of_its_own(
    cache: Any, monkeypatch: pytest.MonkeyPatch, url: str, here: bool
) -> None:
    """Scope 6.4 caps external calls. The second request a match may need is charged alike, and so
    is what is kept back for the turns (ADR 0154)."""
    server = MatchServer(reaches=False)
    monkeypatch.setattr(httpx, "post", server.post)
    monkeypatch.setattr(GraphHopperRouter, "_bounds", lambda self: None)
    budget = Budget()
    router = CachedRouter(GraphHopperRouter(url), cache, budget, graph="g")
    keep_calls_for_turns(budget, router)
    assert (budget.reserve_calls, budget.reserve_router_calls) == ((0, 1) if here else (1, 0))
    cues_for(_close_set(), router, budget=budget)
    assert (budget.api_calls_used, budget.router_calls_used) == ((0, 2) if here else (2, 0))
    assert budget.reserve_calls == budget.reserve_router_calls == 0


def test_the_router_here_has_a_hard_cap_too(cache: Any) -> None:
    engine = FakeEngine()
    engine.here = True  # type: ignore[attr-defined]
    budget = Budget(api_calls_max=0, router_calls_max=1)
    router = CachedRouter(engine, cache, budget, graph="g")  # type: ignore[arg-type]
    router.route([FERRY, DEYOUNG])
    with pytest.raises(BudgetExceeded, match=r"this machine's router exhausted \(1 calls\)"):
        router.route([DEYOUNG, FERRY])
    assert engine.calls == 1 and budget.calls_spent == "external API budget exhausted (0 calls)"
    budget.api_calls_max = 1
    assert budget.calls_spent == "budget for this machine's router exhausted (1 calls)"


def test_the_turns_are_waited_for_when_the_plans_clock_has_run_out(
    cache: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = MatchServer(reaches=True)
    monkeypatch.setattr(httpx, "post", server.post)
    budget = Budget(latency_budget_s=0.0)
    router = CachedRouter(GraphHopperRouter("http://here"), cache, budget, graph="g")
    router.map_match(_close_set())
    assert router.match_cues(_close_set()).checked
    assert [wait for _, wait in server.asked] == [LEAST_WAIT_S, LEAST_TURNS_WAIT_S]


def test_a_detour_between_two_ends_in_one_place_is_no_detour(cache: Any) -> None:
    """A line that runs up a street and back can have both ends of a flagged stretch on one
    spot. The repair of an 80 km GPX died on it."""

    class Engine(FakeEngine):
        def paths(self, body: dict[str, Any], waypoints: Any) -> list[dict[str, Any]]:
            here = (-122.4, 37.79)
            return [_path(here, here), *super().paths(body, waypoints)]

    (found,) = CachedRouter(Engine(), cache, Budget(), graph="a").alternatives(_track())
    assert found.length_m > 7_000
