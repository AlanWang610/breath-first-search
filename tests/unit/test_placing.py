"""Which city a name means, when the same name is in several (ADR 0123).

`stop:Harvard` was a street corner in San Francisco, because the regions were looked through in
the order of their names and the first with any match won.
"""

from __future__ import annotations

from datetime import date
from itertools import permutations
from typing import Any

import pytest
from shapely.geometry import box

from longrun.agent import sentence
from longrun.agent.intent import Intent
from longrun.core.data import geocode as geocode_module
from longrun.core.data.cache import SqliteCache
from longrun.core.data.geocode import Geocoded, Place, with_lookups
from longrun.core.models.context import Budget
from longrun.core.models.coverage import CoverageManifest
from longrun.core.models.geometry import LatLon
from longrun.planning import BadRequest, Places, Where, build_request, read_say
from longrun.regions.placing import PART, WHOLE, Match, Named, choose
from longrun.regions.stops import NamedStop


class _Region:
    def __init__(self, *bounds: float) -> None:
        self._shape = box(*bounds)

    def shape(self) -> Any:
        return self._shape


#: Named so that the first in the alphabet is never the right one by luck.
SPECS = {
    "bayarea": _Region(-123.0, 37.0, -121.5, 38.2),
    "boston": _Region(-71.4, 42.1, -70.8, 42.6),
    "pdxvan": _Region(-123.0, 45.3, -122.4, 45.8),
}

STOPS = {
    "bayarea": [
        ("Felton St & Harvard St", LatLon(lat=37.7259, lon=-122.4205)),
        ("Bowers & Central", LatLon(lat=37.3777, lon=-121.9779)),
        ("Diridon", LatLon(lat=37.3303, lon=-121.9027)),
        ("Embarcadero", LatLon(lat=37.7930, lon=-122.3970)),
        ("Union Square", LatLon(lat=37.7880, lon=-122.4075)),
        ("Main St", LatLon(lat=37.3300, lon=-121.9000)),
        ("Main St", LatLon(lat=37.7800, lon=-122.4000)),
    ],
    "boston": [
        ("Harvard", LatLon(lat=42.3737, lon=-71.1191)),
        ("Central", LatLon(lat=42.3653, lon=-71.1036)),
        ("Union Square", LatLon(lat=42.3776, lon=-71.0945)),
        ("Union Square", LatLon(lat=42.3777, lon=-71.0946)),
    ],
    "pdxvan": [("Pioneer Square South", LatLon(lat=45.5185, lon=-122.6791))],
}

COMMON = "42.35843,-71.06477"
SAN_JOSE = "37.33000,-121.90000"
BEACON = Place(name="24, Beacon Street, Boston", lat=42.3586, lon=-71.0639)
HARVARD = (42.3737, -71.1191)
FELTON = (37.7259, -122.4205)


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """`Places` over these regions and stops, and a geocoder that knows what it is told."""
    known: dict[str, list[Place]] = {"24 Beacon Street, Boston, MA": [BEACON]}
    boxed: dict[tuple[str, float], list[Place]] = {}
    calls: list[tuple[str, Any]] = []

    def geocode(query: str, ctx: Any, limit: int = 5, viewbox: Any = None) -> Geocoded:
        calls.append((query, viewbox))
        places = known.get(query, []) if viewbox is None else boxed.get((query, viewbox[1]), [])
        return Geocoded(query=query, places=places, reason=None if places else "no match")

    lows = {round(spec.shape().bounds[1], 3): name for name, spec in SPECS.items()}
    monkeypatch.setattr(geocode_module, "geocode", geocode)
    monkeypatch.setattr("longrun.regions.routers.region_specs", lambda *a: SPECS)
    monkeypatch.setattr(
        Places, "_stops_near", lambda self, area: told["stops"][lows[round(area[0].bounds[1], 3)]]
    )
    told: dict[str, Any] = {"known": known, "boxed": boxed, "calls": calls, "stops": STOPS}
    return told


def _place(*texts: str, region: str | None = None) -> tuple[list[tuple[float, float]], Places]:
    with SqliteCache(offline=True) as cache:
        said: list[str] = []
        places = Places(Where(region=region), cache, Budget(), said.append)
        return [(p.lat, p.lon) for p in places.together(texts)], places


def test_a_whole_name_beats_a_part_of_one_in_another_region(asked: dict[str, Any]) -> None:
    [at], places = _place("stop:Harvard")
    assert at == HARVARD and places.doubts == []


@pytest.mark.parametrize("other", [COMMON, "24 Beacon Street, Boston, MA", "stop:Central"])
def test_the_rest_of_the_request_says_which_city_in_any_order(
    asked: dict[str, Any], other: str
) -> None:
    for order in permutations([other, "stop:Harvard"]):
        found, places = _place(*order)
        assert dict(zip(order, found, strict=True))["stop:Harvard"] == HARVARD
        assert places.doubts == []


@pytest.mark.parametrize("other", [SAN_JOSE, "stop:Diridon"])
def test_a_part_of_a_name_where_the_run_is_beats_a_whole_one_elsewhere(
    asked: dict[str, Any], other: str
) -> None:
    for order in permutations([other, "stop:Harvard"]):
        found, _ = _place(*order)
        assert dict(zip(order, found, strict=True))["stop:Harvard"] == FELTON
    [at], _ = _place("stop:Harvard", region="bayarea")
    assert at == FELTON, "and so does a region that was named"


def test_a_name_that_is_whole_in_two_regions_is_settled_and_said(asked: dict[str, Any]) -> None:
    [at], places = _place("stop:Union Square")
    assert at == (42.3776, -71.0945), "Boston has two stops of that name, so it is a station"
    [doubt] = places.doubts
    assert "at Union Square in boston (42.37760,-71.09450)" in doubt
    assert "There is also Union Square in bayarea (37.78800,-122.40750)" in doubt
    assert "?" not in doubt

    _, places = _place("stop:Union Square", COMMON)
    assert places.doubts == [], "nothing is in doubt where the rest of the run says"


def test_the_doubt_names_the_very_stop_the_run_is_at(asked: dict[str, Any]) -> None:
    """The sheet said "this run is at" a stop 55 km from the one the run was at: the first of the
    name in the region, where the run takes the nearest to its other points."""
    STOPS_TWICE = {
        "bayarea": [
            ("Main St", LatLon(lat=37.3300, lon=-121.9000)),
            ("Main St", LatLon(lat=37.7800, lon=-122.4000)),
            ("Main St", LatLon(lat=37.6000, lon=-122.1000)),
            ("Embarcadero", LatLon(lat=37.7930, lon=-122.3970)),
        ],
        "boston": [
            ("Main St", LatLon(lat=42.3600, lon=-71.0900)),
            ("Embarcadero", LatLon(lat=42.3610, lon=-71.0500)),
        ],
        "pdxvan": [],
    }
    asked["stops"] = STOPS_TWICE
    for order in permutations(["stop:Main St", "stop:Embarcadero"]):
        found, places = _place(*order)
        at = dict(zip(order, found, strict=True))
        assert at["stop:Main St"] == (37.78, -122.4)
        assert len(places.doubts) == 2
        for text, (lat, lon) in at.items():
            [doubt] = [d for d in places.doubts if d.startswith(repr(text.partition(":")[2]))]
            assert f"This run is at {text[5:]} in bayarea ({lat:.5f},{lon:.5f})" in doubt
            assert f"There is also {text[5:]} in boston (42.36" in doubt


def test_the_doubt_is_on_the_request_for_the_sheet(asked: dict[str, Any]) -> None:
    fields = {"from": "stop:Union Square", "loop": True, "target_km": 10, "date": "2027-03-06"}
    with SqliteCache(offline=True) as cache:
        places = Places(Where(), cache, Budget(), lambda line: None)
        made = build_request(fields, place=places)
    assert [note for note in made.read_as if "more than one region" in note]


def test_stops_alike_in_one_region_are_settled_by_the_others_in_any_order(
    asked: dict[str, Any],
) -> None:
    for near, at in (("stop:Diridon", (37.33, -121.9)), ("stop:Embarcadero", (37.78, -122.4))):
        for order in permutations(["stop:Main St", near]):
            found, _ = _place(*order)
            assert dict(zip(order, found, strict=True))["stop:Main St"] == at


def test_a_stop_that_is_only_somewhere_else_is_refused_and_named(asked: dict[str, Any]) -> None:
    with pytest.raises(BadRequest, match="'Diridon' inside boston. There is Diridon in bayarea"):
        _place("stop:Diridon", COMMON)
    with pytest.raises(BadRequest, match="no transit stop named 'Pioneer Square South' inside"):
        _place("stop:Pioneer Square South", "stop:Harvard", "stop:Central")


def test_a_place_the_geocoder_did_not_list_is_asked_for_where_the_run_is(
    asked: dict[str, Any],
) -> None:
    """It lists five for the whole world, and Portland's Union Station was not one of them."""
    asked["known"]["Union Station"] = [Place(name="Union Station, Toronto", lat=43.6, lon=-79.4)]
    here = Place(name="Union Station, Portland", lat=45.529, lon=-122.677)
    asked["boxed"][("Union Station", 45.3)] = [here]
    for order in permutations(["Union Station", "stop:Pioneer Square South"]):
        found, places = _place(*order)
        assert dict(zip(order, found, strict=True))["Union Station"] == (45.529, -122.677)
        said, stop = with_lookups(CoverageManifest(), places.budget.looked_up).entries
        assert said.reason == "'Union Station' is Union Station, Portland"
        assert stop.reason is not None and "is Pioneer Square South (45.51850" in stop.reason
    # With nothing to say where, it is asked for once and what was listed is kept.
    asked["calls"].clear()
    [at], _ = _place("Union Station")
    assert at == (43.6, -79.4) and asked["calls"] == [("Union Station", None)]


def test_a_place_name_follows_the_rest_of_the_request_too(asked: dict[str, Any]) -> None:
    """The first of the geocoder's five inside any region won, so a place had the same fault."""
    both = [
        Place(name="City Hall, San Francisco", lat=37.779, lon=-122.419),
        Place(name="City Hall, Boston", lat=42.360, lon=-71.058),
    ]
    asked["known"]["City Hall"] = both
    for order in permutations(["City Hall", COMMON]):
        found, places = _place(*order)
        assert dict(zip(order, found, strict=True))["City Hall"] == (42.360, -71.058)
        assert places.doubts == []
    [at], places = _place("City Hall")
    assert at == (37.779, -122.419)
    assert "City Hall, Boston in boston" in places.doubts[0]


def test_a_sentence_places_its_names_together(
    asked: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    asked["known"]["City Hall"] = [
        Place(name="City Hall, San Francisco", lat=37.779, lon=-122.419),
        Place(name="City Hall, Boston", lat=42.360, lon=-71.058),
    ]

    def read(*names: str, region: str | None = None) -> tuple[dict[str, Any], list[str]]:
        intent = Intent(start_name=names[0], end_name=names[-1])
        monkeypatch.setattr(sentence, "read_intent", lambda *a, **k: (intent, None, True))
        settled: list[str] = []
        with SqliteCache(offline=True) as cache:
            out = read_say(
                "x",
                today=date(2027, 3, 1),
                cache=cache,
                budget=Budget(),
                report=lambda line: None,
                settled=settled,
                region=region,
            )
        return out, settled

    beacon = "24 Beacon Street, Boston, MA"
    assert read("City Hall", beacon)[0]["from"] == "42.360000,-71.058000"
    assert read(beacon, "City Hall")[0]["to"] == "42.360000,-71.058000"
    _, settled = read("City Hall")
    assert settled and "more than one region" in settled[0], "said once for a sheet to carry"
    # One that was asked for by name is the one, as it is for `--from`.
    for region, at in (("boston", "42.360000,-71.058000"), ("bayarea", "37.779000,-122.419000")):
        assert read("City Hall", region=region) == ({"from": at, "to": at}, [])


def test_the_same_regions_in_any_order_give_the_same_one() -> None:
    def named(**fits: tuple[int, int]) -> Named:
        at = LatLon(lat=0.0, lon=0.0)
        return Named("n", {r: Match(r, at, fit, order) for r, (fit, order) in fits.items()})

    # A stop is where the feeds have it. A place may be where the geocoder did not list it.
    assert choose([], [named(b=(PART, 0))], [named(a=(WHOLE, 0))]).region == "b"
    # A coordinate is where it is.
    assert choose([["c"]], [named(b=(WHOLE, 0))], []).region == "c"
    even = choose([], [named(b=(WHOLE, -2), a=(WHOLE, -2), c=(WHOLE, -1))], [])
    assert (even.region, even.rivals) == ("a", ["b", "c"])
    assert choose([], [], []).region is None


def test_the_shell_carries_what_a_sentence_settled(monkeypatch: pytest.MonkeyPatch) -> None:
    from typer.testing import CliRunner

    from longrun.cli import plan as plan_module
    from longrun.cli.main import app

    def heard(*args: Any, settled: list[str], **kwargs: Any) -> dict[str, Any]:
        settled.append("said")
        regions.append(kwargs["region"])
        return {"from": COMMON, "to": COMMON, "via": [SAN_JOSE], "date": "2027-03-06"}

    def drawn(asked: Any, *args: Any, **kwargs: Any) -> Any:
        notes.append((asked.read_as, asked.notes))
        raise BadRequest("far enough")

    notes: list[Any] = []
    regions: list[Any] = []
    monkeypatch.setattr(plan_module, "read_say", heard)
    monkeypatch.setattr(plan_module, "run_plan", drawn)
    done = CliRunner().invoke(app, ["plan", "--say", "a run", "--region", "boston"])
    [(read_as, on_sheet)] = notes or [(done.output, "")]
    assert read_as == ["said"] and "said" in on_sheet
    assert regions == ["boston"]


def test_a_station_in_one_region_beats_a_street_corner_in_another(asked: dict[str, Any]) -> None:
    """`stop:Quincy` was a street in Cambridge, and with none there a corner across the country."""
    rail, bus = frozenset({"subway"}), frozenset({"bus"})
    quincy = LatLon(lat=42.2523, lon=-71.0054)
    asked["stops"] = {
        "bayarea": [NamedStop("Quincy St & Main St", LatLon(lat=37.33, lon=-121.9), modes=bus)],
        "boston": [NamedStop("Quincy Center", quincy, modes=rail)],
        "pdxvan": [],
    }
    [at], places = _place("stop:Quincy")
    assert at == (quincy.lat, quincy.lon) and places.doubts == []
    assert places.stops == {"Quincy": quincy}

    [at], places = _place("stop:Quincy", region="bayarea")
    assert at == (37.33, -121.9)
    [doubt] = places.doubts
    assert "'Quincy' is the name of no station here" in doubt and "?" not in doubt
