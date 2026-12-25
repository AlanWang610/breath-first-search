"""One spelling for a street's name, on the map's side and on the runner's (scope 6.4)."""

from __future__ import annotations

import pytest

from longrun.core.data.street_names import (
    answers,
    bare,
    folded,
    fronted,
    road_of,
    same_road,
    says_a_street,
    spelled,
    telling,
    written_out,
)
from longrun.core.routing.street_match import what_it_took

KING = "Northeast Martin Luther King Junior Boulevard"

#: What a runner says, and what the map calls that street.
SAME = [
    ("Martin Luther King Jr Boulevard", KING),
    ("Martin Luther King Jr. Blvd", KING),
    ("McDowell Road SW", "McDowell Road Southwest"),
    ("McDowell Highway SW", "McDowell Highway Southwest"),
    ("MLK Blvd", KING),
    ("MLK", KING),
    ("Martin Luther King", "Dr. Martin Luther King, Jr. Boulevard"),
    ("Doctor Martin Luther King Junior Way", "Martin Luther King Jr Way"),
    ("St Marys Street", "Saint Mary's Street"),
    ("Saint James Ave", "St. James Avenue"),
    ("Sr. Marlene Drive", "Senior Marlene Dr"),
    ("Mt Auburn St", "Mount Auburn Street"),
    ("Mount Oread Dr", "Mt. Oread Drive"),
    ("Ft Hill Rd", "Fort Hill Road"),
    ("Ward Pkwy", "Ward Parkway"),
    ("Santa Monica Blvd", "Santa Monica Boulevard"),
    ("Fifth Avenue", "5th Avenue"),
    ("5th Ave", "Fifth Avenue"),
    ("Twenty-First Street", "21st St"),
    ("NE 5th Ave", "Northeast 5th Avenue"),
    ("5th Avenue", "Southeast 5th Avenue"),
    ("N Main St", "North Main Street"),
    ("Cesar Chavez Blvd", "Southeast César E. Chávez Boulevard".replace(" E.", "")),
    ("O'Farrell Street", "O\u2019Farrell St"),
    ("OFarrell St", "O'Farrell Street"),
    ("Shangri-La Road", "West Shangri La Road"),
    ("Southwest Trafficway", "SW Trafficway"),
    ("Frontage Avenue", "Frontage Avenue Eastbound"),
]

#: Two streets, however alike.
APART = [
    ("NE 5th Avenue", "SE 5th Avenue"),
    ("Northeast 5th Avenue", "Southeast 5th Avenue"),
    ("North Avenue", "South Avenue"),
    ("West 63rd Street", "East 63rd Street"),
    ("E Street", "East Street"),
    ("Avenue E", "East Avenue"),
    ("5th Avenue", "5th Street"),
    ("5th Avenue", "15th Avenue"),
    ("5th Avenue", "25th Avenue"),
    ("St James Street", "James Street"),
    ("Doctor Court", "Drive Court"),
    ("Penn Avenue", "Pennsylvania Avenue"),
    ("Mount Vernon Street", "Vernon Street"),
    ("King Street", KING),
    ("Martin Street", KING),
    ("Main Street", "Main Avenue"),
    ("Southwest Trafficway", "Broadway Trafficway"),
    ("Ward Parkway", "Ward Parkway Terrace"),
    ("Central Park", "Central Park West"),
]


@pytest.mark.parametrize(("asked", "called"), SAME)
def test_one_street_however_it_is_written(asked: str, called: str) -> None:
    """ "avoid Martin Luther King Jr Boulevard" closed the 7 pieces signed Jr of the 208 that
    are the street, and the line ran 287 m along the rest."""
    assert answers(spelled(asked), spelled(called))
    # A store leaves out what lacks these, before anybody compares a name.
    assert all(any(word in folded(called) for word in either) for either in telling(asked))


@pytest.mark.parametrize(("asked", "called"), APART)
def test_two_streets_stay_two(asked: str, called: str) -> None:
    assert not answers(spelled(asked), spelled(called))


@pytest.mark.parametrize(
    ("said", "meant"),
    [
        ("Mass Ave", "Massachusetts Avenue"),
        ("Comm Ave", "Commonwealth Avenue"),
        ("Main Street", "Main Street"),
        ("Mass Audubon Way", "Mass Audubon Way"),
    ],
)
def test_what_people_call_a_street_for_short_is_a_second_guess(said: str, meant: str) -> None:
    assert written_out(spelled(said)) == spelled(meant)
    assert all(any(word in folded(meant) for word in either) for either in telling(said))


@pytest.mark.parametrize(
    ("asked", "here", "same"),
    [
        ("Highway 19", "MO 19", True),
        ("Hwy 19", "MO 19", True),
        ("Route 106", "MO 106", True),
        ("Rte 9", "MA 9", True),
        ("MO 19", "MO 19", True),
        ("MO-19", "MO 19", True),
        ("Missouri Highway 19", "MO 19", True),
        ("Missouri Highway 19", "AR 19", False),
        ("Kansas Highway 10", "K 10", True),
        ("U.S. 71", "US 71", True),
        ("US Highway 71", "US 71", True),
        ("71 Highway", "US 71", True),
        ("I-35", "I 35", True),
        ("Interstate 35", "I 35", True),
        ("I-35 South", "I 35", True),
        ("K-10", "KS 10", True),
        ("State Route 99", "WA 99", True),
        ("Highway 99", "OR 99E", True),
        ("Loop 101", "AZ 101 Loop", True),
        ("Highway 101", "AZ 101 Loop", True),
        ("Route W", "MO W", True),
        ("Highway 19", "MO 119", False),
        ("Highway 19", "CR 19", False),
        ("MO 19", "AR 19", False),
        ("US 71", "MO 71", False),
        ("I-70", "US 70", False),
        ("US 71", "US 71 Business", False),
        ("OR 99W", "OR 99E", False),
    ],
)
def test_a_numbered_road_is_its_number_and_whose_it_is(asked: str, here: str, same: bool) -> None:
    wanted, found = road_of(asked), road_of(here)
    assert found is not None
    assert (wanted is not None and same_road(wanted, found)) is same


@pytest.mark.parametrize(
    "name",
    ["5th Avenue", "Old Highway 19", "Highway 87 Bikeway", "101", "MLK", "Avenue 19", "Pier 39"],
)
def test_a_name_with_a_number_in_it_is_not_a_numbered_road(name: str) -> None:
    assert road_of(name) is None


def test_the_direction_that_is_the_name_is_kept_and_a_towns_is_not() -> None:
    assert bare(spelled("SW Trafficway")) == "southwest trafficway"
    assert bare(spelled("West El Camino Real")) == "el camino real"
    assert bare(spelled("North Street")) == "north street"


def test_the_frontage_road_of_a_street_says_which() -> None:
    assert fronted(spelled("Commonwealth Avenue Frontage Road Eastbound")) == "commonwealth avenue"
    assert fronted(spelled("N Saguaro Blvd (Frontage Road)")) == "north saguaro boulevard"
    assert fronted(spelled("East Frontage Road")) is None
    assert fronted(spelled("Ward Parkway")) is None


def test_a_park_or_a_trail_may_be_a_place_and_a_street_may_not() -> None:
    assert all(says_a_street(n) for n in ("Ward Pkwy", "Highway 19", "Main St"))
    assert not any(says_a_street(n) for n in ("Loose Park", "Pier 39", "Indian Creek Trail"))


def test_what_was_closed_is_named_once_and_as_the_map_has_it() -> None:
    from shapely.geometry import LineString

    def line(at: float, metres: float) -> LineString:
        return LineString([(at, 0), (at, metres)])

    trafficway = ["Southwest Trafficway", "Southwest Trafficway"]
    assert what_it_took(trafficway, [line(0, 50), line(0, 60)]) == "Southwest Trafficway (2 pieces)"
    king = ["Northeast Martin Luther King Jr Boulevard", KING, "SE Martin Luther King Jr Blvd"]
    lines = [line(0, 50), line(1, 900), line(2, 60)]
    assert what_it_took(king, lines) == "Martin Luther King Junior Boulevard (3 pieces)"
