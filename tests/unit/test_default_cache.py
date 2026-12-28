"""The cache a person gets with nothing set: what it keeps, how long, and what it does when it
cannot (ADR 0145)."""

from __future__ import annotations

import os
import re
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest
import respx
from shapely.geometry import box

from longrun.adapters.base import AdapterContext
from longrun.adapters.portals.catalog import read
from longrun.adapters.state511 import midrive, nmroads
from longrun.core.data.cache import (
    KEPT_DAYS,
    NEVER_KEPT,
    STATIC_DAY,
    CacheMiss,
    SqliteCache,
    fetch,
    peek,
    said_of_miss,
)
from longrun.core.models.context import Budget
from longrun.runtime import runners_cache

TODAY = datetime.now(UTC).date()
ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A person who has set nothing. Returns the file their cache is in."""
    monkeypatch.delenv("LONGRUN_CACHE_DIR")
    monkeypatch.setattr("longrun.core.data.cache.USER_CACHE_DIR", tmp_path / "home" / "cache")
    return tmp_path / "home" / "cache" / "cache.sqlite"


def _given(path: Path, when: str) -> None:
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE cache SET stored_at = datetime('now', ?)", (when,))


def _rows(path: Path) -> list[tuple[Any, ...]]:
    with closing(sqlite3.connect(path)) as db:
        return db.execute("SELECT tool, day FROM cache ORDER BY tool, day").fetchall()


# --- where, and whose ---------------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="Windows has no such mode")
def test_only_the_runner_can_read_what_they_asked_about(home: Path) -> None:
    from longrun.core.geo.skylines import Skyline, SkylineStore

    with runners_cache() as cache:
        cache.put("nominatim.search", "k", STATIC_DAY, [])
    skylines = home.with_name("skylines.sqlite")
    SkylineStore(skylines, TODAY).write("s", {(0.0, 0.0): Skyline(np.zeros(3), 1.0, ())})
    assert [f.stat().st_mode & 0o777 for f in (home, skylines, home.parent)] == [
        0o600,
        0o600,
        0o700,
    ]


def test_offline_makes_no_file(home: Path) -> None:
    with runners_cache(offline=True) as cache, pytest.raises(CacheMiss):
        fetch(cache, "t", {}, TODAY, lambda: "never")
    assert not home.exists() and cache.trouble is None


# --- how long ----------------------------------------------------------------------


def test_what_is_over_a_month_old_is_dropped_when_the_runners_cache_is_opened(home: Path) -> None:
    with runners_cache() as cache:
        for tool, day in (("route", STATIC_DAY), ("weather", TODAY.isoformat())):
            cache.put(tool, "k", day, "x")
    _given(home, f"-{KEPT_DAYS - 1} days")
    with runners_cache():
        assert len(_rows(home)) == 2
    _given(home, f"-{KEPT_DAYS + 1} days")
    with runners_cache(offline=True) as cache:
        assert cache.get("route", "k", STATIC_DAY) == "x", "offline nothing is written"
    with runners_cache():
        assert _rows(home) == []


def test_a_cache_somebody_named_is_not_swept(home: Path, tmp_path: Path) -> None:
    """It may be a recording, which is committed and is years old."""
    named = tmp_path / "cassette.sqlite"
    with runners_cache(named) as cache:
        cache.put("route", "k", STATIC_DAY, "x")
    _given(named, "-400 days")
    with runners_cache(named) as cache:
        assert cache.get("route", "k", STATIC_DAY) == "x"


def test_a_forecast_does_not_become_final_when_its_day_is_over(tmp_path: Path) -> None:
    """What was said of Saturday on Monday was a forecast, and still is the week after."""
    over = TODAY - timedelta(days=5)
    with SqliteCache(tmp_path / "c.sqlite") as cache:
        fetch(cache, "weather", {}, over, lambda: "forecast")
        _given(tmp_path / "c.sqlite", "-9 days")
        assert fetch(cache, "weather", {}, over, lambda: "measured") == "measured"
        _given(tmp_path / "c.sqlite", "-4 days")
        assert fetch(cache, "weather", {}, over, lambda: "again") == "measured"


def test_a_refresh_is_told_what_changed_since_the_plan(tmp_path: Path) -> None:
    """A closure posted an hour after a plan was not in its refresh, which said nothing changed."""
    path = tmp_path / "c.sqlite"
    day = TODAY + timedelta(days=1)
    with SqliteCache(path) as cache:
        for tool, about in (("closures", day), ("nws.alerts", day), ("nws.points", STATIC_DAY)):
            cache.put(tool, "k", str(about), "then")
        _given(path, "-5 minutes")
        assert cache.get("closures", "k", str(day)) == "then"
        cache.ask_again()
        assert cache.get("closures", "k", str(day)) is cache.get("nws.alerts", "k", str(day))
        assert cache.get("closures", "k", str(day)) is None
        assert cache.get("nws.points", "k", STATIC_DAY) == "then", "a place has no news"
        assert cache.kept("closures", "k", str(day)) == "then", "for when nobody answers"
        cache.put("closures", "k", str(day), "now")
        assert cache.get("closures", "k", str(day)) == "now"


def test_an_answer_from_a_clock_that_was_ahead_is_not_fresh(tmp_path: Path) -> None:
    with SqliteCache(tmp_path / "c.sqlite") as cache:
        cache.put("closures", "k", str(TODAY), "then")
        _given(tmp_path / "c.sqlite", "+2 days")
        assert cache.get("closures", "k", str(TODAY)) is None


@pytest.mark.parametrize("tool", ["nominatim.search", "nws.points", "noaa_coops.stations"])
def test_what_has_no_day_and_changes_is_asked_for_again_in_a_month(
    tool: str, tmp_path: Path
) -> None:
    with SqliteCache(tmp_path / "c.sqlite") as cache:
        fetch(cache, tool, {}, STATIC_DAY, lambda: "old")
        fetch(cache, "graphhopper.route", {}, STATIC_DAY, lambda: "old")
        _given(tmp_path / "c.sqlite", "-29 days")
        assert fetch(cache, tool, {}, STATIC_DAY, lambda: "new") == "old"
        _given(tmp_path / "c.sqlite", "-31 days")
        assert fetch(cache, tool, {}, STATIC_DAY, lambda: "new") == "new"
        # A route is a function of the graph in its key, whenever it was drawn.
        assert fetch(cache, "graphhopper.route", {}, STATIC_DAY, lambda: "new") == "old"


def test_a_feed_with_no_key_does_not_answer_from_when_there_was_one(tmp_path: Path) -> None:
    """The key was in the shell of three weeks ago and is not in this one: nothing on the sheet
    would say how old the closures were."""
    from longrun.adapters.wzdx import sfbay
    from longrun.adapters.wzdx.client import wzdx_args
    from longrun.core.data.cache import args_hash

    path, ahead = tmp_path / "c.sqlite", TODAY + timedelta(days=3)
    name = sfbay.CLOSURES.name
    for offline, answered in ((False, False), (True, True)):
        with SqliteCache(path) as cache:
            key = args_hash(wzdx_args(name, ahead))
            cache.put(f"adapter.{name}", key, ahead.isoformat(), {"features": []})
        _given(path, "-20 days")
        with SqliteCache(path, offline=offline) as cache:
            ctx = AdapterContext(cache=cache, budget=Budget(), offline=offline)
            said = sfbay.CLOSURES.fetch(None, ahead, ctx)
            assert (not said.key_missing) is answered
            assert peek(cache, f"adapter.{name}", wzdx_args(name, ahead), ahead) is not None


# --- what may not be kept -----------------------------------------------------------


def _never_kept(cache: Any) -> list[Any]:
    """Ask each source that publishes no terms, as a plan does. Their answers."""
    from longrun.adapters.portals.client import fetch_portal

    ctx = AdapterContext(cache=cache, budget=Budget(), offline=cache.offline)
    (oklahoma,) = [e for e in read().adopted if e.source == "portal_okdot"]
    corridor = box(-97.6, 35.4, -97.5, 35.5)
    return [
        midrive.CLOSURES.fetch(None, TODAY, ctx),
        nmroads.CLOSURES.fetch(None, TODAY, ctx),
        fetch_portal(oklahoma, corridor, TODAY, ctx),
    ]


@pytest.mark.parametrize("named", [None, "mine.sqlite"])
def test_answers_with_no_terms_of_use_never_reach_the_disk(
    named: str | None, home: Path, tmp_path: Path
) -> None:
    """Scope-status says of these three that nothing is stored. A named cache stored them."""
    path = None if named is None else tmp_path / named
    edited = datetime.now(UTC).timestamp() * 1000
    with respx.mock:
        lists = {"events": []}
        michigan = respx.get(midrive.URL).mock(return_value=httpx.Response(200, json=[]))
        respx.get(url__startswith=nmroads.URL).mock(return_value=httpx.Response(200, json=lists))
        respx.get(url__startswith="https://services.arcgis.com").mock(
            return_value=httpx.Response(
                200, json={"features": [], "editingInfo": {"dataLastEditDate": edited}}
            )
        )
        with runners_cache(path) as cache:
            for _ in range(2):  # asked once: it is held for the run
                assert [one.reason for one in _never_kept(cache)] == [None, None, None]
            assert michigan.call_count == 1
    written = b"".join(f.read_bytes() for f in (path or home).parent.glob("*.sqlite*"))
    assert _rows(path or home) == []
    for name in (b"midrive", b"nmroads", b"oklahoma"):
        assert name not in written
    with runners_cache(path, offline=True) as cache:
        for one in _never_kept(cache):
            assert NEVER_KEPT in (one.reason or ""), one.reason


def test_a_miss_of_what_is_never_kept_is_not_called_unasked() -> None:
    with SqliteCache(offline=True) as cache, pytest.raises(CacheMiss) as caught:
        fetch(cache, "adapter.x", {}, TODAY, lambda: "never", kept=False)
    assert said_of_miss(caught.value) == f"offline, and {NEVER_KEPT}"


# --- a file that cannot be used ------------------------------------------------------


def _damaged(path: Path) -> None:
    path.parent.mkdir(parents=True)
    path.write_bytes(b"this is no database " * 400)


def _no_place(path: Path) -> None:
    path.parent.parent.mkdir(parents=True)
    path.parent.write_text("a file where the directory would be", encoding="utf-8")


@pytest.mark.parametrize("spoil", [_damaged, _no_place])
def test_a_file_that_cannot_be_used_costs_the_cache_and_not_the_plan(
    spoil: Any, home: Path
) -> None:
    spoil(home)
    said: list[str] = []
    with runners_cache() as cache:
        cache.tell(said.append)
        assert fetch(cache, "t", {}, TODAY, lambda: "answer") == "answer"
        assert fetch(cache, "t", {}, TODAY, lambda: "asked twice") == "answer"
    assert len(said) == 1 and "the cache could not be used" in said[0]
    assert str(home.parent.parent) not in said[0], "a sheet is passed on, and this is a name"


def test_a_full_disk_keeps_what_was_read_and_holds_the_rest(home: Path) -> None:
    said: list[str] = []
    with runners_cache() as cache:
        cache.tell(said.append)
        fetch(cache, "t", {"n": 0}, TODAY, lambda: "kept")
        pages = cache._conn.execute("PRAGMA page_count").fetchone()[0]
        cache._conn.execute(f"PRAGMA max_page_count = {pages}")
        for n in (1, 2):
            assert fetch(cache, "t", {"n": n}, TODAY, lambda n=n: str(n) * 90_000)[0] == str(n)
        assert fetch(cache, "t", {"n": 0}, TODAY, lambda: "asked twice") == "kept"
        assert fetch(cache, "t", {"n": 1}, TODAY, lambda: "asked twice")[0] == "1"
    assert len(said) == 1 and "full" in said[0]
    assert len(_rows(home)) == 1


def test_a_file_another_run_holds_is_waited_for_once(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: real(*a, **{**k, "timeout": 0.05}))
    said: list[str] = []
    with runners_cache() as cache:
        cache.tell(said.append)
        with closing(real(home)) as other:
            other.execute("BEGIN EXCLUSIVE")
            for n in range(3):
                fetch(cache, "t", {"n": n}, TODAY, lambda: "answer")
            other.rollback()
        assert fetch(cache, "t", {"n": 1}, TODAY, lambda: "asked twice") == "answer"
    assert len(said) == 1 and "locked" in said[0]


def test_two_runs_at_once_keep_what_both_were_told(home: Path) -> None:
    with runners_cache() as one, runners_cache() as other:
        for n in range(20):
            fetch(one, "one", {"n": n}, TODAY, lambda: "x")
            fetch(other, "other", {"n": n}, TODAY, lambda: "x")
        assert one.trouble is None and other.trouble is None
    assert len(_rows(home)) == 40


# --- through the tools ---------------------------------------------------------------


def test_the_second_call_of_a_tool_asks_nobody(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from longrun.tools.base import ToolSettings
    from longrun.tools.server import build_server

    asked: list[str] = []

    def get(url: str, **_: Any) -> httpx.Response:
        asked.append(url)
        kind = {"content-type": "image/jpeg"}
        return httpx.Response(200, content=b"x", headers=kind, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", get)
    settings = ToolSettings.from_env()
    assert settings.cache_path == home, "what the page and `longrun serve` are given"
    server = build_server(settings)
    tool = next(t for t in server._tool_manager.list_tools() if t.name == "imagery_tile")
    for _ in range(2):
        assert tool.fn(lat=37.7715, lon=-122.4686, zoom=15)["checked"] is True
    assert len(asked) == 1 and home.exists()


def test_a_tool_told_to_keep_nothing_keeps_nothing(home: Path) -> None:
    from longrun.tools.base import ToolSettings

    settings = ToolSettings(cache_path=Path("none"))
    with runners_cache(settings.cache_path) as cache:
        assert cache.path is None
    assert not home.parent.exists()


# --- .env.example ---------------------------------------------------------------------

#: Read by the code and set by it, or by deploy/'s own scripts, and never by a person.
OURS = {
    "LONGRUN_BESIDE",
    "LONGRUN_VINTAGE",
    "LONGRUN_ROUTER_CONFIG",
    "LONGRUN_ROUTER_HEAP",
    "LONGRUN_ROUTER_JAR",
    "LONGRUN_ROUTER_USER",
    # deploy/graphhopper/start.sh says it at its top.
    "LONGRUN_ROUTER_WAIT",
    # Named in prose: one the program had until its feed turned out to need no key, and the start
    # of a region's.
    "LONGRUN_AZ511_API_KEY",
    "LONGRUN_ODOT_API_KEY",
    "LONGRUN_GRAPHHOPPER_URL_",
}


def _example() -> str:
    return (ROOT / ".env.example").read_text(encoding="utf-8")


def test_a_copy_of_the_example_sets_nothing() -> None:
    """`uv run --env-file` puts every line in force: a placeholder address was sent to Nominatim
    with each place looked up, and the cache was wherever the command was started."""
    lines = [line for line in _example().splitlines() if line and not line.startswith("#")]
    assert lines
    for line in lines:
        name, _, value = line.partition("=")
        assert not value.partition("#")[0].strip(), f"{name} is in force with a value"
    assert not re.search(r"^LONGRUN_NWS_USER_AGENT", _example(), re.M), "blank turns NWS off"


def test_the_example_names_what_the_program_reads_and_nothing_else() -> None:
    names = re.compile(r"\b(?:LONGRUN_[A-Z0-9_]+|ANTHROPIC_API_KEY)\b")
    read = {
        name
        for folder, kinds in (("src", ("*.py",)), ("deploy", ("*.yml", "*.sh")))
        for kind in kinds
        for path in (ROOT / folder).rglob(kind)
        for name in names.findall(path.read_text(encoding="utf-8"))
    }
    listed = set(re.findall(r"^(?:# )?((?:LONGRUN_|ANTHROPIC_)[A-Z0-9_]+)=", _example(), re.M))
    assert read - OURS - listed == set(), "read by the program and not in .env.example"
    assert {n for n in listed - read if not n.startswith("LONGRUN_GRAPHHOPPER_URL_")} == set()


@pytest.mark.parametrize("blank", ["", "  "])
def test_every_setting_the_example_leaves_empty_reads_as_not_set(
    blank: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from longrun.adapters.keys import ALL_KEYS
    from longrun.agent.model import settings_from_env
    from longrun.core.data.geocode import user_agent
    from longrun.core.data.purpleair import KEY_ENV_VAR
    from longrun.core.data.tiles import DEFAULT_PROVIDER, provider_from_env
    from longrun.core.labels.ledger import labeler_from_env

    empty = set(re.findall(r"^([A-Z0-9_]+)=", _example(), re.M))
    env = dict.fromkeys(empty, blank)
    tiles = {"LONGRUN_TILE_PROVIDER", "LONGRUN_TILE_URL", "LONGRUN_TILE_ATTRIBUTION"}
    tiles.add("LONGRUN_TILE_MAXZOOM")
    tried = tiles | {key.env_var for key in ALL_KEYS} | {KEY_ENV_VAR, "LONGRUN_LABELER"}
    assert empty == tried | {"LONGRUN_NOMINATIM_USER_AGENT"}, "a new one needs a line below"
    assert [key.value(env) for key in ALL_KEYS] == [None] * len(ALL_KEYS)
    provider = provider_from_env(env)
    assert provider is not None and provider.id == DEFAULT_PROVIDER
    assert settings_from_env(env).available is False
    assert user_agent(env) is None and labeler_from_env(env) is None


def test_a_key_that_is_not_set_says_how_to_set_it() -> None:
    from longrun.adapters.keys import NPS
    from longrun.agent.chat import no_model_note
    from longrun.agent.model import settings_from_env

    for said in (NPS.missing_reason(), settings_from_env({}).missing_reason, no_model_note()):
        assert "set it as .env.example says" in said
    assert "uv run --env-file .env longrun" in _example()
