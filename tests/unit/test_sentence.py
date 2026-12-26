"""A sentence becomes a plan's endpoints (M28): recorded first, then a model, then a reason.

No model is called here. A "fresh" reading is the model call site replaced by a function,
which is what lets the recording half be checked: what is written, under which key, and that
it replays with no key and no network.
"""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest
from shapely.geometry import box
from typer.testing import CliRunner

from longrun.agent import intent as intent_site
from longrun.agent import prompts
from longrun.agent.intent import Intent
from longrun.agent.sentence import (
    INTENT_TOOL,
    intent_args,
    read_intent,
    read_sentence,
    resolve_names,
)
from longrun.cli.main import app
from longrun.core.data import geocode as geocode_module
from longrun.core.data.cache import SqliteCache, args_hash
from longrun.core.data.geocode import Geocoded, Place
from longrun.core.models.context import Budget

TODAY = date(2026, 12, 18)
SAID = "Run from Union Station to Swope Park on Saturday at 7, about 20 km, avoid Paseo"
READ = Intent(
    start_name="Union Station, Kansas City",
    end_name="Swope Park",
    date=date(2026, 12, 19),
    start_time="07:00",
    target_km=20,
    avoid=["The Paseo"],
)


class _Region:
    """A region spec stand-in: `region_for` asks only for `shape()`."""

    def __init__(self, *bounds: float) -> None:
        self._shape = box(*bounds)

    def shape(self) -> Any:
        return self._shape


class _Asked:
    """What a lookup is made with. The geocoder is a function here, so there is no cache."""

    def __init__(self) -> None:
        self.budget = Budget()


KC = {"kcmetro": _Region(-94.80, 38.94, -94.40, 39.22)}


def _record(cache: SqliteCache, intent: Intent = READ, text: str = SAID) -> None:
    cache.put(
        INTENT_TOOL,
        args_hash(intent_args(text, TODAY)),
        TODAY.isoformat(),
        {"intent": intent.model_dump(mode="json"), "model": "m", "prompt_version": "2"},
    )


def _fresh(monkeypatch: pytest.MonkeyPatch, answer: Intent | None) -> list[str]:
    asked: list[str] = []

    def parse(text: str, *, today: date, budget: Any = None) -> Intent | None:
        asked.append(text)
        return answer

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-used")
    monkeypatch.setattr(intent_site, "parse", parse)
    return asked


def test_a_recorded_reading_replays_with_no_key_and_no_model() -> None:
    with SqliteCache() as cache:
        _record(cache)
        intent, reason, recorded = read_intent(SAID, today=TODAY, cache=cache, budget=Budget())
    assert recorded and reason is None
    assert intent == READ


def test_the_key_is_the_sentence_and_the_day_never_the_model() -> None:
    """A golden recorded under one wording must still replay after the prompt changes."""
    assert intent_args(f"  {SAID} ", TODAY) == {"text": SAID, "today": "2026-12-18"}


def test_offline_with_nothing_recorded_says_so_rather_than_calling_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked = _fresh(monkeypatch, READ)
    with SqliteCache(offline=True) as cache:
        intent, reason, _ = read_intent(SAID, today=TODAY, cache=cache, budget=Budget())
    assert intent is None and "no recorded reading" in (reason or "")
    assert not asked


def test_no_key_is_a_reason_that_names_the_key() -> None:
    with SqliteCache() as cache:
        intent, reason, _ = read_intent(SAID, today=TODAY, cache=cache, budget=Budget())
    assert intent is None and "ANTHROPIC_API_KEY" in (reason or "")


def test_a_fresh_reading_is_recorded_with_its_model_and_prompt_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked = _fresh(monkeypatch, READ)
    with SqliteCache() as cache:
        first, _, recorded = read_intent(SAID, today=TODAY, cache=cache, budget=Budget())
        again, _, replayed = read_intent(SAID, today=TODAY, cache=cache, budget=Budget())
        stored = cache.get(INTENT_TOOL, args_hash(intent_args(SAID, TODAY)), "2026-12-18")
    assert first == again == READ
    assert not recorded and replayed
    assert asked == [SAID], "a recorded reading is never asked again"
    assert stored["prompt_version"] == prompts.VERSION
    assert stored["read_on"] == "2026-12-18"


def test_a_model_that_says_nothing_is_a_reason_and_records_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fresh(monkeypatch, None)
    with SqliteCache() as cache:
        intent, reason, _ = read_intent(SAID, today=TODAY, cache=cache, budget=Budget())
        stored = cache.get(INTENT_TOOL, args_hash(intent_args(SAID, TODAY)), "2026-12-18")
    assert intent is None and "no reading" in (reason or "")
    assert stored is None


def _places(monkeypatch: pytest.MonkeyPatch, places: list[Place]) -> None:
    monkeypatch.setattr(
        geocode_module,
        "geocode",
        lambda query, ctx, limit=5: Geocoded(query=query, places=places),
    )


def test_a_name_resolves_to_the_first_match_inside_a_built_region(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _places(
        monkeypatch,
        [
            Place(name="Union Station, Denver", lat=39.7530, lon=-105.0000),
            Place(name="Union Station, Kansas City", lat=39.0849, lon=-94.5860),
        ],
    )
    [resolved], _ = resolve_names(["Union Station"], _Asked(), KC)
    assert resolved.place == "Union Station, Kansas City"
    assert resolved.note is None


def test_a_name_with_no_match_in_a_region_keeps_the_best_and_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _places(monkeypatch, [Place(name="Union Station, Denver", lat=39.7530, lon=-105.0)])
    [resolved], _ = resolve_names(["Union Station"], _Asked(), KC)
    assert resolved.point is not None
    assert "inside a built region" in (resolved.note or "")


def test_a_name_nothing_matches_has_no_point_and_a_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        geocode_module,
        "geocode",
        lambda query, ctx, limit=5: Geocoded(query=query, reason=f"no match for {query!r}"),
    )
    [resolved], _ = resolve_names(["Nowhere Park"], _Asked(), KC)
    assert resolved.point is None and "no match" in (resolved.note or "")


def test_two_names_that_are_each_listed_in_another_city_say_that_it_was_a_tie(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review #147: one city was picked, and the note was asked of the lookup in that city alone."""
    cities = {"boston": (42.35, -71.05), "kcmetro": (39.05, -94.55)}
    listed = {"Arsenal Park": "boston", "Sunset Court": "kcmetro"}

    def geocode(query: str, ctx: Any, limit: int = 5, viewbox: Any = None) -> Geocoded:
        at = next((c for c in cities.values() if viewbox and viewbox[0] < c[1] < viewbox[2]), None)
        lat, lon = at or cities[listed[query]]
        return Geocoded(query=query, places=[Place(name=query, lat=lat, lon=lon)])

    monkeypatch.setattr(geocode_module, "geocode", geocode)
    specs = KC | {"boston": _Region(-71.3, 42.2, -70.9, 42.5)}
    found, choice = resolve_names(list(listed), _Asked(), specs)
    assert choice.region == "boston" and all(
        each.point.lat == 42.35 for each in found if each.point
    )
    [said] = [each.doubt for each in found if each.doubt]
    assert "Sunset Court" in said and "in kcmetro (39.05000,-94.55000)" in said


def test_read_sentence_resolves_every_name_the_reading_holds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _places(monkeypatch, [Place(name="somewhere in KC", lat=39.05, lon=-94.55)])
    with SqliteCache() as cache:
        _record(cache, Intent(start_name="A", end_name="B", via_names=["C"]))
        reading = read_sentence(SAID, today=TODAY, cache=cache, budget=Budget(), specs=KC)
    assert reading.start is not None and reading.end is not None
    assert [r.name for r in reading.via] == ["C"]
    assert reading.unresolved == []


runner = CliRunner()


def test_plan_say_with_no_model_exits_2_and_names_the_key(tmp_path: Any) -> None:
    result = runner.invoke(
        app, ["plan", "--say", SAID, "--today", "2026-12-18", "--cache", str(tmp_path / "c.db")]
    )
    assert result.exit_code == 2
    assert "ANTHROPIC_API_KEY" in result.output


def test_plan_say_refuses_endpoints_given_twice(tmp_path: Any) -> None:
    result = runner.invoke(
        app, ["plan", "--say", SAID, "--from", "39.08,-94.58", "--cache", str(tmp_path / "c.db")]
    )
    assert result.exit_code == 2
    assert "not both" in result.output


def test_plan_say_prints_what_it_read_and_stops_on_a_name_it_cannot_place(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = tmp_path / "c.db"
    with SqliteCache(store) as cache:
        _record(cache)
    monkeypatch.setattr(
        geocode_module,
        "geocode",
        lambda query, ctx, limit=5: Geocoded(query=query, reason=f"no match for {query!r}"),
    )
    result = runner.invoke(
        app, ["plan", "--say", SAID, "--today", "2026-12-18", "--cache", str(store)]
    )
    assert result.exit_code == 2
    assert "read (recorded reading)" in result.output
    assert "could not place" in result.output
