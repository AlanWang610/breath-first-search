"""External-result cache, keyed by (tool, args hash, date) (scope 4.4).

This module does double duty, deliberately. It is the production cache that keeps a plan
inside its external-call budget (scope 6.4), and it is the **test cassette store**: a
pre-populated cache opened in offline mode is a recorded fixture, and a miss becomes a
loud, specific failure instead of a silent network call. That is why there is no separate
recording library anywhere in this project.

The date is part of the key because almost everything cached here is a forecast or a
closure list, which are only meaningful for the day they describe. It also means a golden
route's date is frozen forever: a forecast for a past date can never be re-fetched, so
fixtures pin an explicit date and never a relative one.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from longrun.core.data.base import Cache
    from longrun.core.data.replay import Tape
    from longrun.core.models.plan import ToolCall  # pragma: no cover

#: Set to 1 to make a cache miss an error. Golden and contract tests run this way.
OFFLINE_ENV_VAR = "LONGRUN_OFFLINE"

#: Where to keep the cache between runs. Unset means `USER_CACHE_DIR` (ADR 0145).
CACHE_DIR_ENV_VAR = "LONGRUN_CACHE_DIR"

#: Beside the profile (`preferences.store.USER_PROFILE_PATH`), and never under the folder a
#: command was started in.
USER_CACHE_DIR = Path.home() / ".longrun" / "cache"

#: As the variable or as `--cache`: keep nothing between runs. The word that turns off the region
#: database and the map tiles too.
NO_CACHE = "none"

CACHE_HELP = (
    "File to keep outside answers in, or `none`. Overrides LONGRUN_CACHE_DIR. Default: "
    "~/.longrun/cache/cache.sqlite."
)

IN_MEMORY = ":memory:"

#: Accepted spellings of "yes". A bare `LONGRUN_OFFLINE=0` must not read as truthy, which
#: a plain truthiness check on the string would get wrong.
_TRUTHY = frozenset({"1", "true", "yes", "on"})

#: ~11 m. Finer than this and a cache key depends on floating-point noise: a point
#: recomputed rather than re-read misses a cassette it is identical to. `args_hash`
#: deliberately does no rounding of its own, so every key builder applies this.
COORD_PRECISION = 4

#: For a lookup whose answer does not vary with the date: a coordinate's forecast grid,
#: a geocode, a route. Keying those by the plan date would re-fetch them daily for
#: nothing and multiply cassette size. A deliberate, named abuse of the `day` column
#: rather than an accident - and what a route depends on instead goes in the args,
#: because a route is a function of the graph it was drawn on.
STATIC_DAY = "static"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS cache (
    tool      TEXT NOT NULL,
    args_hash TEXT NOT NULL,
    day       TEXT NOT NULL,
    value     TEXT NOT NULL,
    stored_at TEXT NOT NULL,
    PRIMARY KEY (tool, args_hash, day)
);
"""


class CacheMiss(LookupError):
    """An offline cache was asked for something it does not hold.

    Carries the key so the failure names what was missing and, for a test, exactly which
    cassette needs recording. A runner, whose own cache it is, is told `why`, or with `own` what
    was asked for and is not there: a cassette is nothing they have.
    """

    def __init__(
        self,
        tool: str,
        args_hash: str,
        day: str,
        why: str | None = None,
        *,
        own: bool = False,
        never_kept: bool = False,
    ) -> None:
        of = "" if day == STATIC_DAY else f" for {day}"
        super().__init__(
            why
            or (own and f"offline, and this cache has no answer from {tool}{of}")
            or f"offline cache miss: {tool}(args={args_hash[:12]}) for {day}. "
            f"Record this cassette, or mark the test `network`."
        )
        self.tool = tool
        self.args_hash = args_hash
        self.day = day
        self.own = own or why is not None
        #: Whether nobody could have it: its publisher gives no terms to keep it under.
        self.never_kept = never_kept


#: Of an answer that is held for the run and not kept (`fetch(kept=False)`).
NEVER_KEPT = "its answers are not kept between runs, since it publishes no terms of use"


def said_of_miss(miss: CacheMiss) -> str:
    """Why a source has no answer, for a coverage line. One line for every source and place, so
    that two missing for the same reason read as one fact.

    A cassette is what a developer records. To a runner, offline on their own cache, the word said
    neither what was missing nor why.
    """
    if miss.never_kept:
        return f"offline, and {NEVER_KEPT}"
    if not miss.own:
        return "not in the cassette"
    return "offline, and no earlier plan on this machine was given an answer"


def args_hash(args: Any) -> str:
    """A stable hash of a tool's arguments.

    Stable across processes and platforms, which Python's `hash()` is not: it is salted
    per process, so using it would make cache keys — and therefore recorded cassettes —
    non-reproducible.
    """
    payload = json.dumps(args, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def offline_from_env(env: Mapping[str, str] | None = None) -> bool:
    """Whether `LONGRUN_OFFLINE` asks for no-miss mode.

    The environment variable and the CLI's `--offline` flag are two doors to one setting,
    and either one alone is enough to turn it on: a caller that has gone to the trouble of
    exporting it should not have that silently ignored.
    """
    source = os.environ if env is None else env
    return source.get(OFFLINE_ENV_VAR, "").strip().lower() in _TRUTHY


def cache_path_from_env(env: Mapping[str, str] | None = None) -> Path | str:
    """The runner's own cache file, or `IN_MEMORY` when they want none.

    The one place that decides it, for the command line, the API and the MCP tools. A plan made
    twice asks no service twice, and `--offline` works after it, with nothing to set up first. A
    test sets the variable to `none` (`tests/conftest.py`): this is a person's own directory.
    """
    source = os.environ if env is None else env
    directory = source.get(CACHE_DIR_ENV_VAR, "").strip()
    if directory.lower() == NO_CACHE:
        return IN_MEMORY
    return (Path(directory).expanduser() if directory else USER_CACHE_DIR) / "cache.sqlite"


def cache_file(named: Path | str | None) -> Path | str:
    """The file a command answers from: the one it was given, else `cache_path_from_env`'s."""
    if named is None:
        return cache_path_from_env()
    return IN_MEMORY if str(named).lower() == NO_CACHE else named


#: How long an answer about today or a day to come is believed. A forecast for Saturday read on
#: Monday was still Monday's on Friday, whatever was refreshed, because its key is Saturday
#: (ADR 0090). What was said on a day that is over, or since, is final, and nobody can ask again.
#: What was said before it was a forecast, and stays one.
FRESH_HOURS = 3

#: The same for a tool whose answer can fail a plan and can change at any minute. "No flood
#: warning" was still being read three hours after one was issued (ADR 0011).
#: The rest are kept with no day and are not for ever: a place on the map is renamed or was not
#: there yet, NWS moves its grid, a gauge is taken away.
_MONTH = 30 * 24 * 60
FRESH_MINUTES = {
    "nws.alerts": 30,
    "nominatim.search": _MONTH,
    "nws.points": _MONTH,
    "noaa_coops.stations": _MONTH,
}

#: How long the runner's own cache keeps an answer. Without an end the file only grows, and with it
#: a list of every place somebody asked about.
KEPT_DAYS = 30


class SqliteCache:
    """A `Cache` backed by SQLite. Satisfies `core.data.base.Cache`.

    A file that is locked, damaged or full, or that may not be written, costs calls and never a
    plan: what cannot be kept there is held here for as long as this is open, and `trouble` says
    why.
    """

    def __init__(self, path: Path | str = IN_MEMORY, offline: bool = False) -> None:
        self._path = None if str(path) == IN_MEMORY else Path(path)
        self._offline = offline
        #: Scope 6.4's tool-call record. Kept on the cache rather than passed to every
        #: call site because the cache is already the one door and already per-plan.
        self.calls: list[ToolCall] = []
        #: What the plan being made decides and is refused, or the plan being followed did.
        self.tape: Tape | None = None
        #: Whether this is the runner's own and not a recording (`runtime.runners_cache`).
        self.own = False
        #: Why the file is not used, or no longer, once it is not.
        self.trouble: str | None = None
        #: Where to say so, once there is a plan to say it on (`tell`).
        self._say: Callable[[str], object] | None = None
        #: Answers that are not in the file, as they would be there: the text and when it was given.
        self._held: dict[tuple[str, str, str], tuple[str, str]] = {}
        #: From when an answer has to be to do, once that has been asked for (`ask_again`).
        self._since: str | None = None
        self._opened: list[sqlite3.Connection] = []
        self._conn = self._open()

    @property
    def path(self) -> Path | None:
        """The file behind it, or None in memory: what else is kept is kept beside it."""
        return self._path

    @property
    def offline(self) -> bool:
        return self._offline

    def _open(self) -> sqlite3.Connection:
        """The file, or an empty cache in memory where it cannot be used."""
        # Offline a file that is not there has no answers, and none is made for it.
        wanted = self._path is not None and (not self._offline or self._path.exists())
        if self._path is not None and wanted and self.trouble is None:
            try:
                make_private(self._path)
                return self._connect(self._path)
            except (sqlite3.Error, OSError) as exc:
                self._lose(exc)
        return self._connect(IN_MEMORY)

    def _connect(self, path: Path | str) -> sqlite3.Connection:
        conn = sqlite3.connect(path, check_same_thread=False)
        self._opened.append(conn)
        conn.executescript(_SCHEMA)
        conn.commit()
        return conn

    def _lose(self, exc: Exception) -> None:
        """Go on without the file, and say so the first time."""
        if isinstance(exc, sqlite3.ProgrammingError):
            raise exc  # a cache used after it was closed is a mistake here, and not the file's
        if self.trouble is not None:
            return
        # Not where the file is: a sheet is passed on, and the path has the runner's name in it.
        why = (exc.strerror if isinstance(exc, OSError) else None) or exc
        if any(said in str(exc) for said in ("not a database", "malformed")):
            why = f"{why}: delete it and a new one is made"
        self.trouble = (
            f"the cache could not be used ({why}), so this was made without it, and what was "
            "asked will be asked again next time"
        )
        if self._say is not None:
            self._say(self.trouble)

    def tell(self, say: Callable[[str], object]) -> None:
        """Say `trouble` here: what there was already, and what comes."""
        self._say = say
        if self.trouble is not None:
            say(self.trouble)

    def ask_again(self) -> None:
        """Take no answer from before now for what changes, however fresh: for a refresh, which is
        run to be told of a closure since. One is still there for a service that does not answer."""
        self._since = self._now()

    def _now(self) -> str:
        # The database's clock, as for a row in it: `core/` reads none of its own (scope 3.3).
        (now,) = self._conn.execute("SELECT datetime('now')").fetchone()
        return str(now)

    def forget_old(self) -> None:
        """Drop what was given over `KEPT_DAYS` ago. For the runner's own cache and no recording.

        By an index, since a row's age is stored after its value and some values are megabytes.
        """
        try:
            self._conn.execute("CREATE INDEX IF NOT EXISTS cache_age ON cache (stored_at)")
            self._conn.execute(
                f"DELETE FROM cache WHERE stored_at < datetime('now', '-{KEPT_DAYS} days')"
            )
            self._conn.commit()
        except sqlite3.OperationalError:  # another run is writing: the next one drops them
            self._conn.rollback()
        except sqlite3.Error as exc:
            self._lose(exc)
            self._conn = self._open()

    def get(self, tool: str, key: str, day: str) -> Any | None:
        """Return a cached value, or None on a miss.

        Offline mode raises `CacheMiss` instead of returning None, because a caller that
        treats a miss as "no data" would silently produce a plan with an unreported gap.

        Online, an answer about today or later that is over `FRESH_HOURS` old, or over the
        tool's own `FRESH_MINUTES`, is a miss.
        """
        return self._read(tool, key, day, any_age=self._offline)

    def kept(self, tool: str, key: str, day: str) -> Any | None:
        """`get`, however old the answer is: for `peek`, whose caller will not ask again."""
        return self._read(tool, key, day, any_age=True)

    def stored_at(self, tool: str, key: str, day: str) -> str | None:
        """When an answer was put here, in UTC, for one that is used past its age."""
        row = self._row((tool, key, day))
        return None if row is None else row[1]

    def _row(self, key: tuple[str, str, str], fresh: str = "") -> tuple[str, str] | None:
        """An answer as it is stored and when it was given, from here or from the file."""
        if (held := self._held.get(key)) is not None:
            return held
        try:
            row = self._conn.execute(
                f"SELECT value, stored_at FROM cache WHERE tool=? AND args_hash=? AND day=?{fresh}",
                key,
            ).fetchone()
        except sqlite3.Error as exc:
            self._lose(exc)
            self._conn = self._open()
            return None
        return None if row is None else (str(row[0]), str(row[1]))

    def _read(self, tool: str, key: str, day: str, *, any_age: bool) -> Any | None:
        # Days are ISO dates, so they compare as text; `STATIC_DAY` sorts after every one.
        minutes = FRESH_MINUTES.get(tool, FRESH_HOURS * 60)
        lasts = day == STATIC_DAY and tool not in FRESH_MINUTES
        news = self._since is not None and day != STATIC_DAY  # A gauge is where it was.
        since = f"'{self._since}'" if news else f"datetime('now', '-{minutes} minutes')"
        # None from later than now: a clock that was ahead would keep it fresh until then.
        fresh = (
            ""
            if any_age or lasts
            else " AND ((day < date('now', '-1 day') AND stored_at >= day)"
            f" OR stored_at BETWEEN {since} AND datetime('now', '+1 minutes'))"
        )
        row = self._row((tool, key, day), fresh)
        if row is None or (self.tape is not None and not self.tape.read((tool, key, day), *row)):
            if self._offline:
                raise CacheMiss(tool, key, day, own=self.own)
            return None
        return json.loads(row[0])

    def put(self, tool: str, key: str, day: str, value: Any) -> None:
        """Store a value. A no-op in offline mode, so a cassette is never mutated."""
        if self._offline:
            return
        text = json.dumps(value, default=str)
        if self.trouble is None:
            try:
                self._conn.execute(
                    "INSERT OR REPLACE INTO cache (tool, args_hash, day, value, stored_at) "
                    "VALUES (?, ?, ?, ?, datetime('now'))",
                    (tool, key, day, text),
                )
                self._conn.commit()
            except sqlite3.Error as exc:
                # What is in the file can still be read. Nothing more is written: each try at a
                # locked one waits five seconds.
                self._lose(exc)
                with suppress(sqlite3.Error):
                    self._conn.rollback()
        if self.trouble is not None:
            self._hold((tool, key, day), text)
        self._put((tool, key, day), text)

    def hold(self, tool: str, key: str, day: str, value: Any) -> None:
        """`put`, for an answer that may not be kept: it is here until this is closed."""
        if self._offline:
            return
        text = json.dumps(value, default=str)
        self._hold((tool, key, day), text)
        self._put((tool, key, day), text)

    def _hold(self, key: tuple[str, str, str], text: str) -> None:
        self._held[key] = (text, self._now())

    def _put(self, key: tuple[str, str, str], text: str) -> None:
        if self.tape is not None and (given := self.stored_at(*key)) is not None:
            self.tape.read(key, text, given)

    def fetch(
        self,
        tool: str,
        args: Any,
        day: date | str,
        producer: Any,
    ) -> Any:
        """Convenience wrapper over the module-level `fetch`; see its docstring."""
        return fetch(self, tool, args, day, producer)

    def keys(self) -> list[tuple[str, str, str]]:
        """Every key held, for inspecting a cassette."""
        return [
            (t, h, d)
            for t, h, d in self._conn.execute(
                "SELECT tool, args_hash, day FROM cache ORDER BY tool, day, args_hash"
            )
        ]

    def close(self) -> None:
        for conn in self._opened:
            conn.close()

    def __enter__(self) -> SqliteCache:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def make_private(path: Path) -> None:
    """Make an empty file at `path` that only its owner may read, where there is none.

    What was asked for says where somebody runs, and when. On Windows the mode does nothing.
    """
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with suppress(FileExistsError):
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))


class RoutedCache:
    """A cache that keeps some tools somewhere else (M22.11).

    `freeze-cassette` records into a golden's `cache.sqlite`, which is committed. A tier-4
    page's text may never be (ADR 0063) - it carries its publisher's terms - so it goes to a
    scratch cache that is thrown away, and everything else to the cassette. Offline-ness and
    the call log are the cassette's: this is one door with two rooms behind it.
    """

    def __init__(self, primary: Cache, elsewhere: Cache, tools: tuple[str, ...]) -> None:
        self.primary = primary
        self.elsewhere = elsewhere
        self.tools = tools
        #: The cassette's own log, shared rather than copied, so a trip through either room
        #: is a trip through the one door.
        self.calls = primary.calls

    @property
    def offline(self) -> bool:
        return self.primary.offline

    def _to(self, tool: str) -> Cache:
        return self.elsewhere if tool.startswith(self.tools) else self.primary

    def get(self, tool: str, args_hash: str, day: str) -> Any | None:
        return self._to(tool).get(tool, args_hash, day)

    def kept(self, tool: str, args_hash: str, day: str) -> Any | None:
        room = self._to(tool)
        return getattr(room, "kept", room.get)(tool, args_hash, day)

    def stored_at(self, tool: str, args_hash: str, day: str) -> str | None:
        found = getattr(self._to(tool), "stored_at", None)
        return None if found is None else found(tool, args_hash, day)

    def put(self, tool: str, args_hash: str, day: str, value: Any) -> None:
        self._to(tool).put(tool, args_hash, day, value)

    def hold(self, tool: str, args_hash: str, day: str, value: Any) -> None:
        room = self._to(tool)
        getattr(room, "hold", room.put)(tool, args_hash, day, value)


def fetch(
    cache: Cache,
    tool: str,
    args: Any,
    day: date | str,
    producer: Callable[[], Any],
    *,
    fresh: bool = False,
    kept: bool = True,
) -> Any:
    """Return a cached value, calling `producer()` only on a miss.

    **The single path every external call takes.** A free function rather than a method on
    the `Cache` protocol, because this is where the offline guarantee lives: a second
    implementation that had to write its own `fetch` could forget to let `CacheMiss` escape,
    and the failure would be a golden test quietly reaching the network instead of failing.
    One implementation, one guarantee, and any two-method `Cache` gets it.

    A producer returning `None` is an error rather than a cached nothing. SQLite stores the
    value as JSON, so `None` round-trips to a value indistinguishable from a miss and the
    producer would be re-called on every subsequent request — spending budget and, offline,
    raising `CacheMiss` for a key that was recorded. Callers that mean "no data here" return
    a structured empty payload, which is also what makes the absence reportable.

    `fresh` asks again whatever is held, and holds the new answer in its place: for a caller
    whose key cannot tell a good recording from a bad one. Offline it changes nothing, since
    a recording is then the only answer there is.

    `kept=False` is for a source that gives no terms to keep its answers under: one is held for
    the run and never reaches the disk, and offline there is none.

    An answer too old to be believed is still the last one there is when nobody will give
    another: it is used, and the call is logged with when it was given, for the sheet to say.
    """
    key = args_hash(args)
    day_str = day.isoformat() if isinstance(day, date) else str(day)
    started = time.perf_counter()
    ask = fresh and not getattr(cache, "offline", False)
    tape: Tape | None = getattr(cache, "tape", None)
    whole = (tool, key, day_str)
    if tape is not None and tape.following:
        as_of = tape.then(whole)
        try:
            again = _held_or_said(cache, whole, kept)
        except CacheMiss as miss:
            tape.lacks(miss)
            raise
        _record(cache, tool, key, started, cached=True, as_of=as_of, day=day_str)
        return again
    hit = None if ask else _held_or_said(cache, whole, kept)
    if hit is not None:
        if tape is not None:
            tape.answered(whole)
        _record(cache, tool, key, started, cached=True, day=day_str)
        return hit
    try:
        value = producer()
    except Exception as exc:
        # One asked again for not being believed is no better for being the last one there is.
        old = None if ask else _aged(cache, tool, key, day_str)
        if tape is not None:
            if old is None:
                tape.refused(whole, exc)
            else:
                tape.aged(whole, old[1])
        if old is None:
            raise
        _record(cache, tool, key, started, cached=True, as_of=old[1])
        return old[0]
    if value is None:
        raise ValueError(
            f"{tool} producer returned None; return a structured empty payload instead, "
            "or None will read as a cache miss on every later call"
        )
    (cache.put if kept else getattr(cache, "hold", cache.put))(tool, key, day_str, value)
    if tape is not None:
        tape.answered(whole)
    _record(cache, tool, key, started, cached=False)
    return value


def _held_or_said(cache: Cache, whole: tuple[str, str, str], kept: bool) -> Any | None:
    """`cache.get`, whose miss says so where the answer is one that is never kept."""
    try:
        return cache.get(*whole)
    except CacheMiss as miss:
        if kept:
            raise
        why = f"offline, and nothing is held from {miss.tool}: {NEVER_KEPT}"
        raise CacheMiss(*whole, why=why, never_kept=True) from miss


def _aged(cache: Cache, tool: str, key: str, day: str) -> tuple[Any, str] | None:
    """An answer past its age and when it was given, or `None` when there never was one."""
    kept, stored_at = (getattr(cache, name, None) for name in ("kept", "stored_at"))
    if cache.offline or kept is None or stored_at is None:
        return None
    value, when = kept(tool, key, day), stored_at(tool, key, day)
    return None if value is None or when is None else (value, when)


def past_its_age(cache: Cache, tool: str, args: Any, day: date | str) -> str | None:
    """When the answer `fetch` last gave for this was given, if nobody would give a newer one."""
    key = args_hash(args)
    for call in reversed(getattr(cache, "calls", None) or []):
        if call.tool == tool and call.args_hash == key:
            return None if call.as_of is None else str(call.as_of)
    return None


@dataclass(frozen=True)
class Ahead:
    """One answer that is about to be asked for with `fetch`, and how to get it."""

    tool: str
    args: Any
    day: date | str
    #: The request. It runs on another thread, so it may not touch the cache, and the budget
    #: only through `outage.ask`, which counts under a lock.
    call: Callable[[], Any]


#: Requests in flight at once, to one service. Its answers are small and it is a public one.
AHEAD_AT_ONCE = 6


def fetch_ahead(
    cache: Cache, wanted: Sequence[Ahead], spend: Callable[[], None] = lambda: None
) -> dict[tuple[str, str, str], Exception]:
    """Fetch what a loop of `fetch` calls is about to ask for, several at a time.

    A hundred kilometres is a dozen to two dozen sites of weather, asked one after another at
    up to a second each: a sixth of a 110 km plan (ADR 0090). What arrives is in the cache for
    `fetch` to find, so nothing downstream changes, and what failed is returned by key for the
    caller to raise where it would have failed. `spend` is called here, once for each request
    that does not charge itself; when it refuses, the rest are left for `fetch`, which will be
    refused in turn.

    Offline this does nothing: `fetch` says what is missing, and says it once.
    """
    if cache.offline:
        return {}
    todo: dict[tuple[str, str, str], Ahead] = {}
    for each in wanted:
        day = each.day.isoformat() if isinstance(each.day, date) else str(each.day)
        key = (each.tool, args_hash(each.args), day)
        if key in todo or cache.get(*key) is not None:
            continue
        try:
            spend()
        except RuntimeError:
            break
        todo[key] = each
    if not todo:
        return {}

    def attempt(each: Ahead) -> tuple[Any, Exception | None]:
        try:
            return each.call(), None
        except Exception as exc:  # noqa: BLE001 - handed back, to be raised where it belongs
            return None, exc

    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=AHEAD_AT_ONCE) as pool:
        answers = list(pool.map(attempt, todo.values()))
    # Each is logged with its share of the wait and not its own time, so that what a plan
    # spent fetching adds up to the time it spent.
    share = (time.perf_counter() - started) / len(todo)
    failed: dict[tuple[str, str, str], Exception] = {}
    for key, (value, refusal) in zip(todo, answers, strict=True):
        if refusal is not None:
            failed[key] = refusal
        elif value is not None:
            cache.put(*key, value)
            _record(cache, key[0], key[1], time.perf_counter() - share, cached=False)
    return failed


def answer(
    cache: Cache,
    failed: Mapping[tuple[str, str, str], Exception],
    tool: str,
    args: Any,
    day: date | str,
    producer: Callable[[], Any],
) -> Any:
    """`fetch`, after `fetch_ahead`: a request that failed there fails here, unasked again.

    What decides whether a service is asked at all (`outage.ask`) belongs in `producer` and
    never around this. Only what the cache does not hold goes through it: a service that has
    gone does not take back what it said.
    """
    key = (tool, args_hash(args), day.isoformat() if isinstance(day, date) else str(day))

    def produce() -> Any:
        if key in failed:
            raise failed[key]
        return producer()

    return fetch(cache, tool, args, day, produce)


def peek(
    cache: Cache, tool: str, args: Any, day: date | str, *, any_age: bool = True
) -> Any | None:
    """A recorded value, or `None`. Never the network, and never `CacheMiss`.

    For a source that cannot be asked because its key is not set (M17). It may still hold a
    recorded answer - a golden's cassette, a public-domain NPS payload - and refusing
    before looking would make that cassette unreplayable in CI, which has no keys by
    design. So a keyless adapter peeks: a hit replays exactly as `fetch` would have, and a
    miss is `None`, for the adapter to turn into its key's own reason.

    Offline or not, a miss is `None` rather than `CacheMiss`: the caller never meant to
    fetch, so "not in the cassette" would misstate why nothing came back.

    Whatever its age: a model has been paid for its answer already, and the reading carries the
    day it was read. Not so for a feed or a sensor whose key is not set (`any_age=False`): what it
    said to somebody with the key three weeks ago is no answer about today, and nothing on the
    sheet would say how old it was.
    """
    key = args_hash(args)
    day_str = day.isoformat() if isinstance(day, date) else str(day)
    started = time.perf_counter()
    try:
        hit = (getattr(cache, "kept", cache.get) if any_age else cache.get)(tool, key, day_str)
    except CacheMiss:
        return None
    if hit is not None:
        _record(cache, tool, key, started, cached=True, day=day_str)
    return hit


def _record(
    cache: Cache,
    tool: str,
    key: str,
    started: float,
    *,
    cached: bool,
    as_of: str | None = None,
    day: str = STATIC_DAY,
) -> None:
    """Log one trip through the door, hit or miss.

    A miss that *raised* - an offline `CacheMiss`, a dead endpoint, a budget refusal - is
    deliberately not logged: it did not happen, and the reason it did not is already
    reported through the coverage manifest, which is where scope 3.6 puts it.

    Offline, an answer about a `day` is logged with when it was given: nobody was asked for a
    newer one, and the plan has to say so.
    """
    from longrun.core.models.plan import ToolCall

    log = getattr(cache, "calls", None)
    if log is None:  # pragma: no cover - every cache in this codebase keeps one
        return
    given = None
    if cached and day != STATIC_DAY and cache.offline:
        look = getattr(cache, "stored_at", None)
        given = None if look is None else look(tool, key, day)
    log.append(
        ToolCall(
            tool=tool,
            elapsed_s=time.perf_counter() - started,
            args_hash=key,
            cached=cached,
            as_of=as_of,
            given=given,
        )
    )
