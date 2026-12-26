"""What is kept, joined with what was scored again, is what scoring the line afresh would say.

`test_kept_sequences.py` asks that no hazard goes. This asks that none is said twice, or of
ground it is not on: a city's closure kept on one side of a detour and the state's own copy of it
on the other were two closures on the sheet (ADR 0092). What is out there does not change here.
Feeds go quiet and the line is redrawn, and beside each plan the same line is scored from
nothing, with everybody answering.
"""

from __future__ import annotations

import random
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from tests.unit.test_kept_ground import CA, SF, START, Desk, _lonlat, _route
from tests.unit.test_kept_warnings import _alert

from longrun.adapters.base import AdapterResult, Covers
from longrun.core.data import alerts
from longrun.core.data.alerts import Alert, RouteAlerts, Unread
from longrun.core.data.jurisdictions import JurisdictionScan
from longrun.core.geo.unmoved import Span, joined, shared, unmoved_pieces, within
from longrun.core.models.features import Feature
from longrun.core.models.geometry import Route
from longrun.core.models.jurisdiction import Jurisdiction
from longrun.core.models.measurement import Flag
from longrun.core.models.plan import Plan
from longrun.core.scorers import access_hours, closures, hazards, registry, trail_status
from longrun.core.scorers.base import unavailable
from longrun.core.scorers.registry import SCORERS

BLOCK, BLOCKS = 200, 8
PARKS = Jurisdiction(
    id="padus:agency:city:ca", level="place", name="City Parks", agency="CITY", source="padus"
)
#: The park lies over these blocks, and the runner is in it while on the street there.
PARK = (2, 5)

SCORED = {
    "closures": closures.score,
    "trail_status": trail_status.score,
    "access_hours": access_hours.score,
    "hazards": hazards.score,
}


def _line(start: float, end: float) -> dict[str, Any]:
    return {"type": "LineString", "coordinates": [_lonlat(start, 0.0), _lonlat(end, 0.0)]}


def _spot(at: float, off: float = 0.0) -> dict[str, Any]:
    return {"type": "Point", "coordinates": _lonlat(at, off)}


def _record(kind: Any, detail: str, geometry: dict[str, Any], **more: Any) -> Feature:
    given: dict[str, Any] = {
        "category": "full-closure" if kind == "closures" else "alert",
        "tier": 1,
        "confidence": 0.95,
        "start": START - timedelta(days=2),
        "end": START + timedelta(days=20),
    }
    return Feature(kind=kind, detail=detail, geometry=geometry, **{**given, **more})


def _area(start: float, end: float) -> dict[str, Any]:
    ring = [(start, -15.0), (end, -15.0), (end, 15.0), (start, 15.0), (start, -15.0)]
    return {"type": "Polygon", "coordinates": [[_lonlat(*corner) for corner in ring]]}


#: Two of each kind of thing a feed says, and who says it. `resurfacing` is long and `old bridge`
#: is a standing condition, which is shut and fails nothing. The state has the works at a lower
#: tier than the city does, as an aggregator may.
_WORKS = _record("closures", "works", _line(1070, 1330))
_GATE = {"start": None, "end": None, "category": "hours"}
_NORTH = _record("access_hours", "", _spot(610), name="north gate", hours="12:00-13:00", **_GATE)
_HOURS = _record(
    "access_hours", "", {}, name="park hours", hours="12:00-13:00", jurisdiction=PARKS.id, **_GATE
)
_EVERYWHERE = _record("closures", "every path is shut", {}, tier=3, jurisdiction=SF.id)
SAID: dict[str, tuple[Feature, ...]] = {
    "city.sf": (
        _record("closures", "resurfacing", _line(270, 930)),
        _record("closures", "gas main", _line(270, 330)),
        _record("closures", "parade", _area(685, 715)),
        _record("closures", "old bridge", _line(870, 1130), end=None),
        _record("closures", "sewer", _spot(500)),
        _EVERYWHERE,
        _WORKS,
    ),
    "wzdx.state": (
        _record("closures", "resurfacing", _line(270, 930)),
        _record("closures", "old bridge", _line(870, 1130), end=None),
        _record("closures", "sewer", _spot(500)),
        _record("closures", "culvert", _spot(1300)),
        _WORKS.model_copy(update={"tier": 3, "confidence": 0.6}),
    ),
    "parks.one": (
        _record("trail_status", "washed out", _line(470, 530)),
        _record("trail_status", "washed out", _line(870, 930)),
        _record("trail_status", "goats", {}, jurisdiction=PARKS.id),
    ),
    "parks.two": (
        _record("trail_status", "washed out", _line(870, 930)),
        _record("trail_status", "goats", {}, jurisdiction=PARKS.id),
    ),
    "gates.one": (_NORTH, _HOURS),
    "gates.two": (_NORTH, _HOURS),
}
ZONES = {"zone.a": [_alert("A"), _alert("both")], "zone.b": [_alert("B"), _alert("both")]}
EVERY = (*SAID, *ZONES)


class _Feed:
    tier: Any = 1
    covers = Covers(
        roads="both",
        said="every road",
        at="https://example.gov/feed",
        read_on=START.date(),
        places=(CA.id, SF.id),
    )

    def __init__(self, world: World, name: str) -> None:
        self.world, self.kind, self.name = world, SAID[name][0].kind, name
        self.source = name.replace(".", "_")
        where = {"city.sf": SF, "wzdx.state": CA}.get(name, PARKS)
        self.jurisdictions = (where.id,)

    def fetch(self, *_: Any) -> AdapterResult:
        if self.name not in self.world.up:
            return AdapterResult(reason="HTTP 500")
        return AdapterResult(features=list(SAID[self.name]))


class World:
    """A street with laps of it, what is on it, and who is answering."""

    def __init__(self, tmp: Path, seed: int) -> None:
        self.dice, self.tmp = random.Random(seed), tmp
        self.up = set(EVERY)
        out = [(b, False) for b in range(BLOCKS)]
        there = [*out, *((b, True) for b in reversed(range(BLOCKS))), *out]
        #: Each block run, which way, and how far to the side of the street.
        self.runs: list[tuple[int, bool, float]] = [
            (b, back, 0.0) for b, back in there[: BLOCKS * self.dice.choice((1, 2, 3))]
        ]

    def turn(self) -> None:
        """Some blocks are gone round or come back to, and somebody else is quiet."""
        for i in self.dice.sample(range(len(self.runs)), self.dice.choice((0, 1, 1, 2, 4))):
            block, back, off = self.runs[i]
            self.runs[i] = (block, back, 0.0 if off else self.dice.choice((90.0, 700.0)))
        self.up = {each for each in EVERY if self.dice.random() < 0.6}

    def route(self) -> Route:
        places: list[tuple[float, float]] = []
        for block, back, off in self.runs:
            ends = (block * BLOCK, (block + 1) * BLOCK)
            here, there = reversed(ends) if back else ends
            middle = [(here + (there - here) * i / 5, off) for i in range(bool(off), 5)]
            places += [(here, 0.0), *middle] if off else middle
        block, back, _ = self.runs[-1]
        return _route([*places, ((block + (not back)) * BLOCK, 0.0)])

    def scan(self, route: Route, _: Any) -> JurisdictionScan:
        """Everybody's ground, and the park's by where the line is on it."""
        inside: list[Span] = []
        for one, two in zip(route.points, route.points[1:], strict=False):
            x, y = (one.lon + two.lon) / 2, (one.lat + two.lat) / 2
            (west, south), (east, north) = (
                _lonlat(PARK[0] * BLOCK, -50.0),
                _lonlat(PARK[1] * BLOCK, 50.0),
            )
            if west <= x <= east and south <= y <= north:
                inside.append((one.cum_dist_m, two.cum_dist_m))
        return JurisdictionScan(
            [CA, SF, PARKS],
            boundaries_checked=True,
            parks_checked=True,
            spans={PARKS.id: tuple(joined(inside))},
        )

    def weather(self, *_: Any) -> RouteAlerts:
        found: dict[str, Alert] = {}
        for zone in filter(self.up.__contains__, ZONES):
            for alert in ZONES[zone]:
                before = found.get(alert.identity)
                zones = (*(before.zones if before else ()), zone)
                found[alert.identity] = replace(alert, zones=zones)
        quiet = [zone for zone in ZONES if zone not in self.up]
        if len(quiet) == len(ZONES):
            return RouteAlerts(unknown="HTTP 500")
        return RouteAlerts(
            alerts=list(found.values()),
            zones=tuple(zone for zone in ZONES if zone in self.up),
            unread=[Unread((0.0, 1.0), 37.0 + len(z), -122.0, "HTTP 500") for z in quiet],
        )

    def desk(self) -> Desk:
        return Desk(self.tmp, *(_Feed(self, name) for name in SAID))  # type: ignore[arg-type]

    def afresh(self) -> Plan:
        quiet, self.up = self.up, set(EVERY)
        try:
            return self.desk().first(self.route())
        finally:
            self.up = quiet


#: What a reader would call each thing, and everybody who says it.
BY: dict[str, set[str]] = {}
for _who, _records in SAID.items():
    for _each in _records:
        BY.setdefault(_each.name or _each.detail or "", set()).add(_who)
for _who, _said in ZONES.items():
    for _alert_ in _said:
        BY.setdefault(_alert_.headline, set()).add(_who)


def _flags(plan: Plan) -> dict[str, list[Flag]]:
    out: dict[str, list[Flag]] = {each: [] for each in BY}
    for flag in (flag for result in plan.results for flag in result.flags):
        for each in BY:
            if each in (flag.detail or ""):
                out[each].append(flag)
    return out


@pytest.fixture(autouse=True)
def only_what_is_published(monkeypatch: pytest.MonkeyPatch) -> None:
    load = {SCORERS[name]: score for name, score in SCORED.items()}
    monkeypatch.setattr(
        registry, "load_scorer", lambda path: load.get(path, lambda *_: unavailable("x", "none"))
    )


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seed: int) -> World:
    out = World(tmp_path, seed)
    for scorer in (closures, trail_status, access_hours):
        monkeypatch.setattr(scorer, "route_jurisdictions", out.scan)
    monkeypatch.setattr(alerts, "route_alerts", out.weather)
    return out


def _ground(flags: list[Flag]) -> list[Span]:
    return joined([span for flag in flags for span in flag.ground_m])


def _apart(some: list[Span], other: list[Span], by_m: float = 1.5) -> list[Span]:
    """What is in the one and not in the other, past the metre each may be rounded by."""
    wide = [(a - by_m, b + by_m) for a, b in other]
    return [span for span in some if not any(a <= span[0] and span[1] <= b for a, b in wide)]


def _agrees(world: World, before: Plan, plan: Plan) -> None:
    was, now, fresh = _flags(before), _flags(plan), _flags(world.afresh())
    heard = _flags(world.desk().first(world.route()))
    pieces = unmoved_pieces(before.route, plan.route)
    for thing, by in BY.items():
        flags, whole = now[thing], fresh[thing]
        told = f"{thing}, heard from {sorted(by & world.up)}\nis    {flags}\nafresh {whole}"
        # Nothing goes that is still there and was on the line.
        stays = [p for f in was[thing] for span in f.ground_m for p in within(pieces, span)]
        lost = _apart(shared(joined(stays), _ground(whole)), _ground(flags))
        assert not [span for span in lost if span[1] - span[0] > 1.0], told
        if thing == "park hours":
            # Said at each way in, and where a detour left a few metres of one they are kept.
            flags = [f for f in flags if any(b - a > 10.0 for a, b in f.ground_m)]
        else:
            assert len(flags) <= 1, told
        if not by & world.up:
            continue
        if thing == "washed out":
            # Drawn in pieces, and one of them by an agency that may not have seen this ground.
            assert not _apart(_ground(heard[thing]), _ground(flags)), told
            whole = whole if flags else []
        assert len(flags) == len(whole), told
        for one, two in zip(flags, whole, strict=True):
            mine, theirs = list(one.ground_m), list(two.ground_m)
            if one.scorer == "trail_status":
                # A redrawn line is compared in steps of 5 m, and what is kept of a notice, which
                # is not one record but all that say the same, may have a step too much.
                over = [(a, b) for a, b in _apart(mine, theirs, 6.0) if b - a > 6.0]
            else:
                over = _apart(mine, theirs)
            assert not over, told
            assert thing == "washed out" or not _apart(theirs, mine), told
            # On ground the city was never asked about, nobody has said it may fail a route.
            unasked = thing == "works" and "city.sf" not in world.up
            allowed = {two.reason_code} | ({closures.CLOSED_ON_LINE} if unasked else set())
            assert one.reason_code in allowed, told


@pytest.mark.parametrize("seed", range(24))
def test_what_is_kept_and_what_is_scored_again_say_each_thing_as_often_as_a_first_scoring(
    world: World, seed: int
) -> None:
    plan = world.desk().first(world.route())
    for _ in range(5):
        world.turn()
        before, plan = plan, world.desk().again(plan, world.route())
        plan = Plan.model_validate_json(plan.model_dump_json())
        _agrees(world, before, plan)


# --- a gate is asked place by place ----------------------------------------------------------


def _hours(world: World, monkeypatch: pytest.MonkeyPatch, rule: Feature, hours: str) -> None:
    """The agency whose word is kept goes quiet, and the other one has new hours."""
    monkeypatch.setitem(SAID, "gates.two", (rule.model_copy(update={"hours": hours}),))
    world.up = set(EVERY) - {"gates.one"}


@pytest.mark.parametrize("seed", [0])
@pytest.mark.parametrize(
    ("silent", "back"),
    [("12:00-13:00", {"gates.one", "gates.two"}), ("07:10-13:00", {"gates.two"})],
    ids=["shut both times", "shut on the way out"],
)
def test_a_park_open_on_the_way_out_is_not_answered_for_by_the_way_back(
    world: World, monkeypatch: pytest.MonkeyPatch, seed: int, silent: str, back: set[str]
) -> None:
    """The silent agency has it shut on the way out, and the other one only on the way back."""
    out = [(b, False, 0.0) for b in range(BLOCKS)]
    world.runs = [*out, *((b, True, 0.0) for b in reversed(range(BLOCKS)))]
    monkeypatch.setitem(SAID, "gates.one", (_HOURS.model_copy(update={"hours": silent}),))
    monkeypatch.setitem(SAID, "gates.two", SAID["gates.one"])
    first = world.desk().first(world.route())
    _hours(world, monkeypatch, _HOURS, "06:00-07:10")
    again = _flags(world.desk().again(first, world.route()))["park hours"]
    assert {f.ground_m[0][0] < 1600: set(f.sources) for f in again} == {
        True: {"gates.one"},
        False: back,
    }
    assert len(again) == 2


@pytest.mark.parametrize("seed", [0])
def test_what_one_agency_says_of_a_park_stays_where_the_other_opens_it(
    world: World, monkeypatch: pytest.MonkeyPatch, seed: int
) -> None:
    """One stay in the park became two, and the other agency has it open for the second."""
    world.runs = [(b, False, 0.0) for b in range(BLOCKS)]
    first = world.desk().first(world.route())
    assert len(_flags(first)["park hours"]) == 1
    _hours(world, monkeypatch, _HOURS, "07:04-08:00")
    world.runs[3] = (3, False, 90.0)
    again = _flags(world.desk().again(first, world.route()))["park hours"]
    assert {f.ground_m[0][0] < 700: set(f.sources) for f in again} == {
        True: {"gates.one", "gates.two"},
        False: {"gates.one"},
    }


@pytest.mark.parametrize("seed", [0])
def test_a_shut_park_is_not_one_whose_hours_the_other_agency_cannot_say(
    world: World, monkeypatch: pytest.MonkeyPatch, seed: int
) -> None:
    world.runs = [(b, False, 0.0) for b in range(BLOCKS)]
    first = world.desk().first(world.route())
    _hours(world, monkeypatch, _HOURS, "see the board")
    again = _flags(world.desk().again(first, world.route()))["park hours"]
    assert {f.reason_code: f.sources for f in again} == {
        "gate_closed_at_eta": ("gates.one",),
        "gate_hours_unknown": ("gates.two",),
    }
