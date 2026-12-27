"""Which stop a name means, among a region's feeds (scope 6.1, ADR 0146).

`stop:Palo Alto` was the veterans' hospital five kilometres from the station: the names that
began with the words were alike, and the nearest to the run's other end won. A person who gives
the name of a town means its station. So the stops that hold a name are put together into the
places they are, and the places are ranked by what the feeds know of them:

1. One whose name it is, whole or but for what says that it is a station ("Quincy Center"). Of
   those, a station first.
2. A station before a stop at a corner: rail or a boat calls there, or the feed gives it a
   station of its own (`parent_station`), or its name says that it is one.
3. A name that begins with the words before one that has them further on.
4. One that is no airport, where the words do not say airport: San Francisco is not SFO.
   An airport is no more than one that has the words further on.
5. The nearest to the run's other points, and what is no more than a town's width further off.
6. Of stations in one town, those with more than half as many lines as the one with most.
7. The middle of the place, where the name says so, and one that is not called after a crossing.
8. The nearest to the run's other points.

Below the first, whatever is taken is a guess, and the plan says that it is one (`doubt`). No order
gets every short name right: the only station of the feeds with "Phoenix" in its name is the zoo's.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence, Set
from dataclasses import dataclass, field
from math import inf
from typing import Any, NamedTuple

from longrun.core.data.geocode import with_lookups
from longrun.core.data.timetable import CLUSTER_M
from longrun.core.geo.gpx import haversine_m, off_line_m
from longrun.core.models.coverage import CoverageEntry, CoverageManifest
from longrun.core.models.geometry import LatLon, Route
from longrun.core.plan.warnings import CORNER_SAID, GUESSED_SAID, TWO_STATIONS_SAID
from longrun.core.scorers.transit import STOPS_LAYER
from longrun.regions.placing import PART, WHOLE, fit

#: Modes that stop only at a station or a landing.
STATION_MODES = frozenset(
    {"rail", "subway", "tram", "ferry", "cable_tram", "funicular", "monorail"}
)

#: What a bus station is called where its feed has no `parent_station` for it. TriMet's have none.
_CALLED_ONE = re.compile(
    r"\b(station|terminal|tc|(transit|transportation) (center|centre))\b", re.I
)

#: Two streets, or a street and a door on it.
_CORNER = re.compile(r"[&@/]|\s(and|at|opp)\s|^(on|opp)\s", re.I)

#: What comes after a street's name, and makes a street of what might have been a town.
_STREET_WORD = (
    r"(st|street|ave?|avenue|blvd|boulevard|rd|road|dr|drive|wa?y|pkwy|parkway|ln|lane|hwy)"
)
_STREET = re.compile(rf"\s+{_STREET_WORD}\b", re.I)
_A_STREET = re.compile(rf"\w\s+{_STREET_WORD}\b", re.I)

#: What a name has besides the place's own, to say that it is a station. Whose it is, the feeds
#: say (`NamedStop.feed`): "caltrain" and "mbta" are what their own are loaded as.
_OF_A_STATION = frozenset(
    "station stations sta stn terminal tc pnr transit transportation center centre central "
    "downtown town platform northbound southbound eastbound westbound inbound outbound rail bus "
    "light metro max wes amtrak".split()
)

#: What a name says that is no place's own: "University-Santa Clara" and "Metro/Airport" are
#: crossings.
_IN_EVERY_CITY = frozenset("airport university college hospital mall school".split())

#: How a street's kind is written in one feed and asked for by another's way.
_SHORT_FOR = {
    "st": "street",
    "av": "avenue",
    "ave": "avenue",
    "bl": "boulevard",
    "blvd": "boulevard",
}

#: Between the two names that one station can have.
_TWO_NAMES = re.compile(r"[/(),-]")

_AIRPORT = re.compile(r"\bairport\b", re.I)

#: What says that a station is the one in the middle, of several that have the place's name.
_MIDDLE = re.compile(r"\b(center|centre|central|downtown|tc)\b", re.I)

#: How many of the others are named, and how near one is not worth naming: the light rail's
#: platform at the railway's station.
_NAMED, _SAME_PLACE_M = 3, 500.0

#: Farther apart than this, two stations are in different towns, and how many lines one has says
#: nothing of the other: Portland's airport has one line, and an airfield 28 km from it is on two.
_ONE_TOWN_M = 10_000.0

#: Nearer to the line than this, a stop is beside it and there is no walk to tell of.
_BESIDE_M = 10.0


class NamedStop(NamedTuple):
    """A stop of the feeds, by its name, and what its feed knows of it."""

    name: str
    at: LatLon
    #: The station its feed says it is part of, or nothing where it is of none.
    station_key: str = ""
    station: str = ""
    #: The feed's own names for what calls there.
    lines: frozenset[str] = frozenset()
    modes: frozenset[str] = frozenset()
    #: The feed it is of, as that is loaded: `mbta`.
    feed: str = ""

    @classmethod
    def of(cls, row: Mapping[str, Any], key: str, station_key: str, station: str) -> NamedStop:
        """From a row of the stop layer, and what the timetable has as its station."""

        def listed(column: str) -> frozenset[str]:
            value = row.get(column)
            each = value.split(",") if isinstance(value, str) else ()
            return frozenset(part.strip() for part in each if part.strip())

        at = LatLon(lat=row["geometry"].y, lon=row["geometry"].x)
        own = station_key == key
        return cls(
            str(row["name"]),
            at,
            "" if own else station_key,
            "" if own else station,
            listed("routes"),
            listed("modes"),
            key.partition(":")[0].lower(),
        )

    @property
    def is_station(self) -> bool:
        if self.station_key or self.modes & STATION_MODES:
            return True
        return bool(_CALLED_ONE.search(self.name)) and not _CORNER.search(self.name)

    def fits(self, wanted: str) -> int | None:
        """How well a name is this stop's or its station's (`placing.fit`)."""
        found = [fit(wanted, self.name), fit(wanted, self.station)]
        if self.is_station and wanted.lower().rstrip().endswith(" station"):
            # "Harvard Station" is Harvard, which its feed calls only that.
            bare = wanted.rstrip()[: -len(" station")]
            found += [WHOLE for full in (self.name, self.station) if fit(bare, full) == WHOLE]
        return min((how for how in found if how is not None), default=None)


@dataclass
class StopPlace:
    """One place that has a name: a station with all that calls at it, or a stop."""

    label: str
    fit: int
    is_station: bool
    #: Its name has the words as a street's, or is two streets'.
    is_corner: bool
    stops: list[NamedStop]
    #: As `is_corner`, and one of its names is a street's: it does not say where a town is.
    at_a_street: bool = False
    #: The words are the station's name, but for what says that it is one.
    is_named_so: bool = False
    #: Its name says that it is an airport, and the words asked for do not.
    an_airport: bool = False
    lines: set[str] = field(default_factory=set)
    #: How many stops of the feeds have the name here: two sides of a street are one place.
    held: int = 0
    #: Another that fits as well is nearer the run by more than the width of a town.
    elsewhere: bool = False
    #: No more than half the lines of a busier one in its town that fits as well.
    lesser: bool = False
    at: LatLon = field(default_factory=lambda: LatLon(lat=0.0, lon=0.0))
    away_m: float = 0.0

    @property
    def at_a_corner(self) -> bool:
        """Known only by a street that has the name: Olathe Boulevard is 25 km from Olathe."""
        return self.fit != WHOLE and not self.is_station and self.is_corner

    @property
    def standing(self) -> int:
        """How sure a name is to mean this, the surest first, in one region or in several."""
        if self.fit == WHOLE or self.is_named_so:
            return WHOLE
        if self.is_station:
            return PART if self.an_airport else self.fit
        return self.fit + (2 * PART if self.at_a_corner else PART)

    @property
    def rank(self) -> tuple[object, ...]:
        return (
            self.standing,
            self.an_airport,
            self.elsewhere,
            not self.is_station,
            self.lesser,
            not (self.is_station and _MIDDLE.search(self.label)),
            self.is_corner,
            self.away_m,
            self.label,
            self.at.lat,
            self.at.lon,
        )

    def __str__(self) -> str:
        return f"{self.label} ({self.at.lat:.5f},{self.at.lon:.5f})"


def places_named(
    wanted: str, stops: Sequence[NamedStop | tuple[str, LatLon]], near: Sequence[LatLon] = ()
) -> list[StopPlace]:
    """Every place in the feeds that has a name, the one it most likely means first.

    The same words always give the same one, whatever order the stops come in.
    """

    def away(stop: NamedStop) -> tuple[float, float, float]:
        at = stop.at
        metres = min((haversine_m(at.lat, at.lon, p.lat, p.lon) for p in near), default=0.0)
        return metres, at.lat, at.lon

    held: dict[object, StopPlace] = {}
    listed = [NamedStop(*each) for each in stops]
    besides = _OF_A_STATION | {stop.feed for stop in listed}
    for stop in listed:
        if (how := stop.fits(wanted)) is None:
            continue
        station = stop.is_station
        # A stop at a corner is a place of its own, and a station's are one.
        key = stop.station_key or (stop.name, stop.at.lat, stop.at.lon)
        place = held.get(key)
        if place is None:
            named = stop.station if fit(wanted, stop.station) is not None else stop.name
            crossing, street = bool(_CORNER.search(named)), _is_street(wanted, named)
            place = held[key] = StopPlace(named, how, station, crossing or street, [])
            # A station can have two names: "Civic Center / UN Plaza" is no crossing.
            place.at_a_street = street or (crossing and bool(_A_STREET.search(named)))
            place.is_named_so = station and _is_name_of(wanted, named, besides)
            place.an_airport = bool(_AIRPORT.search(named)) and not _AIRPORT.search(wanted)
        place.fit = min(place.fit, how)
        place.stops.append(stop)
        place.held += 1
        place.lines |= stop.lines
    found = _together(list(held.values()))
    for place in found:
        nearest = min(place.stops, key=away)
        place.at, place.away_m = nearest.at, away(nearest)[0]
    # A station at a street of the name does not say which town is near: Phoenix has a Glendale
    # Avenue, and Glendale is past it.
    first_m: dict[int, float] = {}
    for place in found:
        if not (place.at_a_street or place.an_airport):
            first_m[place.standing] = min(first_m.get(place.standing, inf), place.away_m)
    for place in found:
        place.elsewhere = place.away_m > first_m.get(place.standing, inf) + _ONE_TOWN_M
        place.lesser = place.is_station and any(
            2 * len(place.lines) <= len(other.lines)
            and other.standing == place.standing
            and other is not place
            and _apart_m(place, other) <= _ONE_TOWN_M
            for other in found
        )
    return sorted(found, key=lambda place: place.rank)


def _is_street(wanted: str, name: str) -> bool:
    words = r"\s+".join(map(re.escape, wanted.split()))
    return any(_STREET.match(name, each.end()) for each in re.finditer(words, name, re.I))


def _is_name_of(wanted: str, name: str, besides: Set[str]) -> bool:
    """Whether a station's name, or one of its two, is these words and only `besides` more."""
    want, parts = _words(wanted), (name, *_TWO_NAMES.split(name))
    # Only what comes after it: "Center/Main St" is not Main Street's.
    if (own := _but_last(want, besides)) and own == _but_last(_words(name), besides):
        return True
    # "Metro Church Station/Downtown" is not the downtown of every city near it.
    if all(word in _IN_EVERY_CITY or word in besides for word in want):
        return False
    if _A_STREET.search(name):
        # "Gateway/NE 99th Ave TC" is Gateway's, and "Buckeye/Central Ave" is at two streets.
        parts = parts[1:2] if _CALLED_ONE.search(name) else ()
    for part in parts:
        have = _words(part)
        for at in range(len(have) - len(want) + 1):
            if have[at : at + len(want)] == want:
                rest = [*have[:at], *have[at + len(want) :]]
                if all(word in besides for word in rest):
                    return True
    return False


def _but_last(words: list[str], besides: Set[str]) -> list[str]:
    """Without those of `besides` that they end with."""
    while words and words[-1] in besides:
        words = words[:-1]
    return words


def _words(name: str) -> list[str]:
    return [_SHORT_FOR.get(word, word) for word in re.findall(r"[\w']+", name.lower())]


def _together(places: list[StopPlace]) -> list[StopPlace]:
    """Those that a board would show as one: a railway's station and the bus station beside it are
    two in the feeds, and the railway's gives the name and the point."""

    def first(place: StopPlace) -> tuple[object, ...]:
        rail = any(stop.modes & STATION_MODES for stop in place.stops)
        return place.fit, not rail, -len(place.lines), place.label, place.stops[0].at.lat

    kept: list[StopPlace] = []
    for place in sorted((p for p in places if p.is_station), key=first):
        beside = next((each for each in kept if _touch(each, place)), None)
        if beside is None:
            kept.append(place)
        else:
            beside.lines |= place.lines
            beside.held += place.held
    corners = [p for p in places if not p.is_station]
    for corner in corners:
        beside = next((each for each in kept if _touch(each, corner)), None)
        if beside is None or corner.fit < beside.fit:
            kept.append(corner)
        elif corner.fit == beside.fit:
            beside.held += corner.held
    return kept


def _touch(one: StopPlace, other: StopPlace) -> bool:
    return any(
        abs(a.at.lat - b.at.lat) < 0.002
        and haversine_m(a.at.lat, a.at.lon, b.at.lat, b.at.lon) <= CLUSTER_M
        for a in one.stops
        for b in other.stops
    )


def _apart_m(one: StopPlace, other: StopPlace) -> float:
    return haversine_m(one.at.lat, one.at.lon, other.at.lat, other.at.lon)


def also_named(found: Sequence[StopPlace]) -> str:
    """The places a name could have meant as well as the first of `found`, in words, or nothing."""
    alike = [
        each
        for each in found[1:]
        if each.standing == found[0].standing and _apart_m(each, found[0]) > _SAME_PLACE_M
    ]
    return f"also of that name: {_listed(alike)}" if alike else ""


def doubt(name: str, found: Sequence[StopPlace]) -> str | None:
    """What a plan warns of where the first of `found` may not be what was meant, or `None`: where
    the words are not its name, or are as much another's that is about as near."""
    taken = found[0]
    if taken.at_a_corner:
        return (
            f"{name!r}{CORNER_SAID}: it is part of a street's, and this run is at the stop "
            f"{taken}. If you meant another place, give its lat,lon"
        )
    others = [each for each in found[1:] if _apart_m(each, taken) > _SAME_PLACE_M]
    if taken.standing != WHOLE:
        also = f". It is part of these names too: {_listed(others)}" if others else ""
        return (
            f"{name!r}{GUESSED_SAID}, and this run is at the likeliest that has it, {taken}{also}. "
            "If you meant another place, give its lat,lon or more of its name"
        )
    for each in others:
        apart_m = _apart_m(each, taken)
        if (
            each.standing == WHOLE
            and each.is_station
            and apart_m > _ONE_TOWN_M
            and each.away_m <= 2 * taken.away_m
        ):
            return (
                f"{name!r}{TWO_STATIONS_SAID}: this run is at {taken}, and {each} is "
                f"{apart_m / 1000:.0f} km from it. If you meant that one, give its lat,lon"
            )
    return None


def _listed(places: Sequence[StopPlace]) -> str:
    more = f" and {len(places) - _NAMED} more" if len(places) > _NAMED else ""
    return f"{', '.join(map(str, places[:_NAMED]))}{more}"


def _said(name: str, taken: str) -> str:
    return f"the stop {name!r} is {taken}"


def stop_taken(name: str, taken: str) -> CoverageEntry:
    """What a plan says a stop's name was taken for, as it says it of an address (ADR 0135)."""
    said = _said(name, taken)
    return CoverageEntry(
        source=STOPS_LAYER, kind="stop_name", checked=True, reason=said, looked_up={name: said}
    )


def with_walks(
    coverage: CoverageManifest, stops: Mapping[str, LatLon], route: Route
) -> CoverageManifest:
    """`coverage` with how far each of these stops is from the line that was drawn for it. A line
    begins on a street, and a platform is beside one."""
    told = {name: said for entry in coverage.entries for name, said in entry.looked_up.items()}
    walks = []
    for name, at in stops.items():
        away = off_line_m(route.points, at.lat, at.lon)
        if name in told and away >= _BESIDE_M:
            taken = told[name].removeprefix(_said(name, ""))
            walks.append(stop_taken(name, f"{taken}; {away:.0f} m from the line as it was drawn"))
    return with_lookups(coverage, walks) if walks else coverage


__all__ = [
    "NamedStop",
    "StopPlace",
    "also_named",
    "doubt",
    "places_named",
    "stop_taken",
    "with_walks",
]
