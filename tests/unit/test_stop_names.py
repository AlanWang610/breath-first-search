"""Which stop `stop:NAME` is, and that a plan says so (scope 6.1, ADR 0146).

The stops here are as the feeds have them on 2026-12-27: names, stations, lines and places. The
nearest that held the words won, so Palo Alto was a hospital, Quincy a street in Cambridge and
Mountain View a crossing in another town.
"""

from __future__ import annotations

from itertools import permutations
from typing import Any

import pytest
from shapely.geometry import Point

from longrun.core.data.geocode import lookups_in, with_lookups
from longrun.core.models.coverage import CoverageManifest
from longrun.core.models.geometry import LatLon, Route, RoutePoint
from longrun.core.plan.warnings import GUESSED_SAID, TWO_STATIONS_SAID, runner_must_know
from longrun.regions.stops import (
    NamedStop,
    also_named,
    doubt,
    places_named,
    stop_taken,
    with_walks,
)


def _stop(
    name: str,
    lat: float,
    lon: float,
    lines: str = "1",
    modes: str = "bus",
    station: str = "",
    feed: str = "",
) -> NamedStop:
    key = f"f:{station}" if station else ""
    listed = frozenset(lines.split(","))
    return NamedStop(name, LatLon(lat=lat, lon=lon), key, station, listed, frozenset({modes}), feed)


BAY = [
    _stop("Palo Alto Veterans Hospital", 37.4039, -122.1414, "89,104,288"),
    _stop("California & Palo Alto", 37.3937, -122.0872, "21"),
    _stop("Palo Alto Medical Foundation", 37.4400, -122.1610),
    _stop("Palo Alto Caltrain Northbound", 37.4435, -122.1646, "L,X", "rail", "Palo Alto Station"),
    _stop("Palo Alto Transit Center (Bay 10)", 37.4438, -122.1658, "22,522", "bus", "Palo Alto TC"),
    _stop("Mountain View Blvd and Mynah Ct", 37.8900, -122.0300),
    _stop("Mountain View Caltrain Northbound", 37.3945, -122.0760, "L", "rail", "Mountain View St"),
    _stop("Fremont", 37.5575, -121.9767, "R,O,G,Y", "subway", "Fremont"),
    _stop("Fremont", 37.5591, -122.0074, "CC", "rail"),
    _stop("Fremont St & Market St", 37.7920, -122.3980, "5,6,7,38"),
    # The town's, with a bus station beside it, and light rail at a street of the name in San Jose.
    _stop(
        "Santa Clara Caltrain",
        37.3532,
        -121.9361,
        "L,X",
        "rail",
        "Santa Clara Caltrain Station",
        "caltrain",
    ),
    _stop("Santa Clara Transit Center", 37.3527, -121.9366, "10,21,22,53", "bus", "SCTC"),
    _stop("Santa Clara Station", 37.3359, -121.8904, "Blue,Green", "tram"),
]
BOSTON = [
    _stop("Quincy St @ Harvard St", 42.3730, -71.1150, "68,69"),
    _stop("Quincy Center", 42.2523, -71.0054, "Red,210,211,212", "subway", "Quincy Center"),
    _stop("Quincy Adams", 42.2334, -71.0072, "Red", "subway", "Quincy Adams"),
    _stop("North Quincy", 42.2760, -71.0290, "Red,210,211", "subway", "North Quincy"),
    _stop("Harvard", 42.3737, -71.1191, "Red,1,66", "subway", "Harvard"),
    _stop("Harvard Avenue", 42.3500, -71.1310, "B", "tram", "Harvard Avenue"),
    _stop("Harvard Sq @ Garden St", 42.3750, -71.1190, "1,68,69"),
]
WEST = [
    _stop("Tempe Beach Park/Rio Salado", 33.4295, -111.9420, "S", "tram"),
    _stop(
        "Tempe TC",
        33.4259,
        -111.9364,
        "1,30,44,45,48,56,62,65",
        "bus",
        "Tempe Transportation Center",
    ),
    _stop("Tempe Marketplace", 33.4313, -111.9046, "8,40,45,48", "bus", "Tempe Marketplace"),
    _stop("Mesa Riverview Dr & Home Depot", 33.4310, -111.8690, "30,96,104,535"),
    _stop("Mesa Dr/Main St", 33.4151, -111.8221, "A", "tram", "Mesa Dr/Main St"),
    _stop("Gresham City Hall MAX Station", 45.5060, -122.4363, "Blue", "tram"),
    _stop("Gresham Central TC MAX Station", 45.5027, -122.4274, "Blue", "tram"),
    # TriMet's bus stations have no station in its feed.
    _stop("Gresham Central Transit Center", 45.5028, -122.4272, "2,9,20,21,77,80,81,84"),
    _stop("Hollywood/NE 42nd Ave MAX Station", 45.5330, -122.6214, "Red,Blue", "tram"),
    _stop("NE Halsey & 42nd (Hollywood)", 45.5340, -122.6200, "66,75,77"),
    _stop("ON STATE LINE AT OLATHE BLVD SB", 39.0545, -94.6074, "11,107"),
]
SF, SAN_JOSE = LatLon(lat=37.7955, lon=-122.3937), LatLon(lat=37.3297, lon=-121.9020)
COMMON = LatLon(lat=42.3554, lon=-71.0656)
PHOENIX, PORTLAND = LatLon(lat=33.4484, lon=-112.0740), LatLon(lat=45.5231, lon=-122.6765)


@pytest.mark.parametrize(
    ("name", "near", "taken"),
    [
        ("Palo Alto", SAN_JOSE, "Palo Alto Station"),
        ("Mountain View", SF, "Mountain View St"),
        ("Fremont", SF, "Fremont"),
        ("Santa Clara", SAN_JOSE, "Santa Clara Caltrain Station"),
        ("Santa Clara Station", SAN_JOSE, "Santa Clara Station"),
        ("Quincy", COMMON, "Quincy Center"),
        ("Harvard", COMMON, "Harvard"),
        ("Harvard Station", COMMON, "Harvard"),
        ("Harvard Sq", COMMON, "Harvard Sq @ Garden St"),
        ("Tempe", PHOENIX, "Tempe Transportation Center"),
        ("Mesa", PHOENIX, "Mesa Dr/Main St"),
        ("Gresham", PORTLAND, "Gresham Central TC MAX Station"),
        ("Hollywood", PORTLAND, "Hollywood/NE 42nd Ave MAX Station"),
    ],
)
def test_a_name_is_the_station_a_person_means_by_it(name: str, near: LatLon, taken: str) -> None:
    for stops in (BAY + BOSTON + WEST, [*reversed(BAY + BOSTON + WEST)]):
        assert places_named(name, stops, [near])[0].label == taken


def test_the_busier_of_two_stations_of_one_name_is_taken_and_the_other_named() -> None:
    found = places_named("Fremont", BAY, [SF])
    assert found[0].at == LatLon(lat=37.5575, lon=-121.9767), "BART, with four lines to one"
    assert also_named(found) == "also of that name: Fremont (37.55910,-122.00740)"
    # What is at the same place is the same place, and nothing to tell of.
    assert also_named(places_named("Palo Alto", BAY, [SF])) == ""


def test_a_busier_station_in_another_town_says_nothing_of_this_one() -> None:
    """`stop:Airport` from downtown Portland was an airfield 28 km from the airport."""
    stops = [
        _stop("Portland Int'l Airport MAX Station", 45.5876, -122.5931, "Red", "tram"),
        _stop("Hillsboro Airport/Fairgrounds MAX Station", 45.5270, -122.9458, "Red,Blue", "tram"),
    ]
    for near in (PORTLAND, stops[0].at):
        assert places_named("Airport", stops, [near])[0].label == stops[0].name


def test_a_guess_is_said_to_be_one_and_a_station_s_own_name_is_not() -> None:
    """No order gets every short name right: the one station with "Phoenix" in it is the zoo's."""
    zoo = _stop("Phoenix Zoo", 33.4510, -111.9480, "56", "bus", "Phoenix Zoo")
    said = doubt("Phoenix", places_named("Phoenix", [zoo], [PHOENIX])) or ""
    assert said.startswith("'Phoenix' is not the whole name of a station here, and this run is at")
    assert "Phoenix Zoo (33.45100,-111.94800)" in said and "part of these names" not in said
    assert runner_must_know(said)
    everything = BAY + BOSTON + WEST
    for name, near in (
        ("Palo Alto", SF),
        ("Quincy", COMMON),
        ("Harvard Station", COMMON),
        ("Hollywood", PORTLAND),
    ):
        assert doubt(name, places_named(name, everything, [near])) is None
    crossing = _stop("Metro/Airport Station", 37.3670, -121.9170, "Green", "tram")
    for name, near in (("Mesa", PHOENIX), ("Airport", SAN_JOSE)):
        found = places_named(name, [*everything, crossing], [near])
        assert GUESSED_SAID in (doubt(name, found) or "")


def test_a_station_of_the_name_is_before_one_that_only_begins_with_it() -> None:
    """`stop:Castro` from San Francisco was Castro Valley, a run of 85 km."""
    here = _stop("Metro Castro Station/Downtown", 37.7625, -122.4353, "K,L,M", "tram", "Castro")
    here = here._replace(station="Metro Castro Station")
    there = _stop("Castro Valley", 37.6907, -122.0756, "B", "subway", "Castro Valley")
    found = places_named("Castro", [there, here], [SF])
    assert found[0].label == "Metro Castro Station" and doubt("Castro", found) is None


def test_two_towns_with_a_station_of_the_name_are_a_warning_where_either_may_be_meant() -> None:
    stops = [
        _stop("Civic Center / UN Plaza", 37.7794, -122.4138, "R,B,G,Y", "subway"),
        _stop("Civic Center Station", 37.3520, -121.9024, "Blue,Green", "tram"),
    ]
    palo_alto = LatLon(lat=37.4419, lon=-122.1430)
    said = doubt("Civic Center", places_named("Civic Center", stops, [palo_alto])) or ""
    assert TWO_STATIONS_SAID in said and "is 66 km from it" in said and runner_must_know(said)
    assert doubt("Civic Center", places_named("Civic Center", stops, [SF])) is None


def test_the_airport_that_was_taken_is_said_and_the_other_named() -> None:
    """From Beaverton either of two may be meant, and from further west it is the nearer."""
    stops = [
        _stop("Portland Int'l Airport MAX Station", 45.5876, -122.5931, "Red", "tram"),
        _stop("Hillsboro Airport/Fairgrounds MAX Station", 45.5270, -122.9458, "Red,Blue", "tram"),
    ]
    for near, taken in (((45.4871, -122.8037), 0), ((45.4923, -122.8677), 1)):
        found = places_named("Airport", stops, [LatLon(lat=near[0], lon=near[1])])
        assert found[0].label == stops[taken].name
        said = doubt("Airport", found) or ""
        assert f"part of these names too: {stops[1 - taken].name}" in said


def test_a_city_is_not_its_airport() -> None:
    """`stop:San Francisco` from Daly City was SFO, which is nearer and out of the city."""
    stops = [
        _stop("San Francisco International Airport", 37.6160, -122.3920, "R,Y", "subway", "SFIA"),
        _stop("San Francisco Caltrain Station", 37.7764, -122.3947, "L", "rail", "SF Caltrain"),
    ]
    daly_city = LatLon(lat=37.6879, lon=-122.4702)
    assert places_named("San Francisco", stops, [daly_city])[0].at == stops[1].at
    assert places_named("San Francisco Airport", stops, [daly_city]) == []
    assert places_named("Airport", stops, [daly_city])[0].at == stops[0].at


def test_a_station_with_two_names_is_no_street_corner() -> None:
    """`stop:Civic Center` from San Francisco was San Jose's, 66 km away, for the other's slash."""
    here = _stop("Civic Center / UN Plaza", 37.7794, -122.4138, "R,B,G,Y", "subway", "CIVC")
    there = _stop("Civic Center Station", 37.3520, -121.9024, "Blue,Green", "tram", "Civic")
    here, there = here._replace(station=here.name), there._replace(station=there.name)
    for near, taken in ((SF, here), (SAN_JOSE, there)):
        assert places_named("Civic Center", [there, here], [near])[0].label == taken.name


def test_a_station_at_a_street_of_the_name_is_not_the_town_that_is_near() -> None:
    town = _stop("Glendale PNR", 33.5400, -112.2600, "GUS,70", "bus", "Glendale PNR")
    street = _stop("Glendale/19th Ave", 33.5385, -112.1000, "B", "tram", "Glendale/19th Ave")
    assert places_named("Glendale", [street, town], [PHOENIX])[0].label == "Glendale PNR"


def test_a_name_is_not_the_middle_of_a_word() -> None:
    salesforce = [_stop("Salesforce Transit Center", 37.7897, -122.3966, "F,NL", "bus")]
    assert not places_named("SFO", salesforce, [SF])
    assert places_named("transit cen", salesforce, [SF])


def test_stations_alike_go_by_which_is_nearer() -> None:
    pair = [
        _stop("Milton North", 37.1, -122.0, "1", "rail"),
        _stop("Milton South", 37.0, -122.0, "1", "rail"),
    ]
    for at, taken in ((37.2, "Milton North"), (36.9, "Milton South")):
        for stops in permutations(pair):
            assert places_named("Milton", stops, [LatLon(lat=at, lon=-122.0)])[0].label == taken


@pytest.mark.parametrize(
    ("name", "corner"),
    [("Olathe", True), ("Tempe", False), ("Harvard Sq", True), ("Quincy", False)],
)
def test_a_street_of_the_name_is_known_for_one(name: str, corner: bool) -> None:
    assert places_named(name, BOSTON + WEST)[0].at_a_corner is corner


def test_what_a_stop_was_taken_for_is_kept_beside_what_a_geocoder_said() -> None:
    from longrun.core.data.geocode import Geocoded, Place

    address = Geocoded("Quincy", [Place(name="Quincy, Norfolk County", lat=42.25, lon=-71.0)])
    asked = [address.coverage("Quincy, Norfolk County"), stop_taken("Quincy", "Quincy Center")]
    once = with_lookups(CoverageManifest(), asked)
    assert [(e.source, e.kind) for e in once.entries] == [
        ("nominatim", "geocode"),
        ("transit_stops", "stop_name"),
    ]
    # Carried on by whatever makes the plan again, and said once.
    again = with_lookups(once, [*lookups_in(once), stop_taken("Tempe", "Tempe TC")])
    said = again.entries[1].reason or ""
    assert said == "the stop 'Quincy' is Quincy Center; the stop 'Tempe' is Tempe TC"


def test_the_walk_from_the_stop_to_the_line_is_said_where_there_is_one() -> None:
    line = Route(
        id="r",
        points=[
            RoutePoint(lat=42.0, lon=-71.0, cum_dist_m=0.0),
            RoutePoint(lat=42.01, lon=-71.0, cum_dist_m=1112.0),
        ],
    )
    stops = {"On": LatLon(lat=42.0, lon=-71.0), "Off": LatLon(lat=42.001, lon=-71.0006)}
    told = with_lookups(CoverageManifest(), [stop_taken("On", "On A"), stop_taken("Off", "Off B")])
    [entry] = with_walks(told, stops, line).entries
    assert entry.looked_up["On"] == "the stop 'On' is On A"
    assert entry.looked_up["Off"] == "the stop 'Off' is Off B; 50 m from the line as it was drawn"


def _spec() -> Any:
    from shapely.geometry import box

    class _Region:
        def shape(self) -> Any:
            return box(-122.6, 37.2, -121.6, 38.0)

    return {"bayarea": _Region()}


def test_every_stop_of_a_request_is_told(monkeypatch: pytest.MonkeyPatch) -> None:
    """Start, end and via, in the log and in what the plan will say; a corner is a warning too."""
    from longrun.core.data.cache import SqliteCache
    from longrun.core.models.context import Budget
    from longrun.core.plan.warnings import still_told
    from longrun.planning import Places, Where, build_request

    monkeypatch.setattr("longrun.regions.routers.region_specs", lambda *a: _spec())
    monkeypatch.setattr(Places, "_stops_near", lambda self, area: BAY)
    said: list[str] = []
    budget = Budget()
    fields = {
        "from": "stop:Palo Alto",
        "to": "stop:Fremont",
        "via": ["stop:Market St"],
        "date": "2026-12-29",
    }
    with SqliteCache(offline=True) as cache:
        asked = build_request(fields, place=Places(Where(), cache, budget, said.append))
    assert set(asked.stops) == {"Palo Alto", "Fremont", "Market St"}
    assert asked.request.start == LatLon(lat=37.4435, lon=-122.1646)
    [entry] = with_lookups(CoverageManifest(), budget.looked_up).entries
    for name, taken in (("Palo Alto", "Palo Alto Station"), ("Market St", "Fremont St & Market")):
        assert f"the stop {name!r} is {taken}" in (entry.reason or "")
        assert any(line.startswith(f"stop {name!r} -> {taken}") for line in said)
    assert "also of that name: Fremont (37.55910" in (entry.reason or "")
    [corner] = asked.read_as
    assert corner.startswith("'Market St' is the name of no station here")
    assert runner_must_know(corner) and still_told([corner], [], edited=True) == [corner]


def test_whose_a_station_is_comes_from_the_feeds() -> None:
    """The names of those who run them are not in the program (scope 13), so any feed's will do."""
    at = LatLon(lat=42.35, lon=-71.24)
    known = _stop("Woodland MBTA Station", 42.333, -71.243, "D", "tram", feed="mbta")
    loaded = [known]
    assert doubt("Woodland", places_named("Woodland", loaded, [at])) is None
    unknown = [each._replace(feed="") for each in loaded]
    assert GUESSED_SAID in str(doubt("Woodland", places_named("Woodland", unknown, [at])))
    row = {"name": "Antioch", "geometry": Point(-121.78, 38.0), "routes": "Y", "modes": "subway"}
    assert NamedStop.of(row, "bart:ANTC", "bart:ANTC", "").feed == "bart"


@pytest.mark.parametrize(
    ("name", "station", "guessed"),
    [
        # Half of a name that every city has is no station's own.
        ("Downtown", "Metro Church Station/Downtown", True),
        ("University", "University-Santa Clara", True),
        ("Church", "Metro Church Station/Downtown", False),
        # All of it is, with a street in it or not, however the street's kind is written.
        ("Goose Hollow/SW Jefferson St", "Goose Hollow/SW Jefferson St MAX Station", False),
        ("Goose Hollow", "Goose Hollow/SW Jefferson St MAX Station", False),
        ("Powell St", "Powell Street", False),
        ("Main St", "Center/Main St", True),
        ("Airport", "Metro/Airport Station", True),
        ("Jefferson St", "Goose Hollow/SW Jefferson St MAX Station", True),
    ],
)
def test_half_of_a_name_is_a_stations_own_where_it_names_a_place(
    name: str, station: str, guessed: bool
) -> None:
    found = places_named(name, [_stop(station, 37.77, -122.43, "J", "tram")])
    assert (doubt(name, found) is not None) is guessed
