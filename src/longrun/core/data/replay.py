"""What a plan did that its answers do not show, kept so that it can be made again (ADR 0116).

A cache holds what the services said. It does not hold what the plan's clock decided: how many
stretches there was time for, which scorers were cut off, how finely the shade was cast. Nor does
it hold that a service was down, or that the calls had run out. Made again offline from the
answers alone, a plan had all the time there is and drew another line, with nothing to say so.

So a plan made online keeps a `Tape` beside its answers. The same request offline follows it: each
decision is the one that was made, each refusal is raised again where it was met, and an answer
that is no longer there is `missing` and stops the plan. So does one that is `renewed`: another
plan asked the same question since, and what is kept is no longer what this one was told.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import re
import threading
from collections import defaultdict
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.data.cache import CacheMiss

#: Changed when what a tape means does. One of another version is not followed.
VERSION = 3

#: The key an answer is kept under: the tool, the hash of what was asked, and the day.
Key = tuple[str, str, str]

#: Modules whose exceptions are made again as what they were, since a handler asks for them by
#: class. Any other keeps its name and its words, which is all a coverage line has of it.
_OURS = ("longrun.", "httpx")


def _short(text: str) -> str:
    """Enough of a hash to tell a few hundred answers apart, and little to keep of each."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


#: What a service writes on an answer about the writing of it: how long it took, and the moment it
#: was sent. A real time of issue is not among them (`updateTime` of an NWS grid, `data_time_stamp`
#: of the sensors), nor is a record's own date.
_OF_THE_SENDING = {
    "open_meteo.forecast": "generationtime_ms",
    "open_meteo.air_quality": "generationtime_ms",
    "purpleair.sensors": "time_stamp",
}

#: Where a work zone feed has its own date and those of its publishers. Arizona's, Maricopa's and
#: Missouri's are of the second they were asked, over records that are the same.
_ENVELOPE = re.compile(r'"(?:road_event_)?feed_info": (?=\{)')

#: How old such a date may be and say only that the feed is alive, and how far ahead of the clock
#: here: past either the closures are not checked (`adapters.wzdx.client`), and that is news.
ALIVE_WITHIN = timedelta(days=14)
AHEAD_AT_MOST = timedelta(days=1)


def _meant(tool: str, text: str, given: datetime) -> str:
    """An answer as it is stored, less what the service says of its own sending."""
    if (name := _OF_THE_SENDING.get(tool)) is not None:
        payload = json.loads(text)
        if not isinstance(payload, dict):
            return text
        return json.dumps({key: value for key, value in payload.items() if key != name})
    if not tool.startswith("adapter.") or (found := _ENVELOPE.search(text)) is None:
        return text
    envelope, end = json.JSONDecoder().raw_decode(text, found.end())
    listed = envelope.get("data_sources")
    for each in (envelope, *(listed if isinstance(listed, list) else ())):
        if isinstance(each, dict) and _alive(each.get("update_date"), given):
            each["update_date"] = "alive"  # and not absent, which leaves the closures unchecked
    return f"{text[: found.end()]}{json.dumps(envelope)}{text[end:]}"


def _alive(said: Any, given: datetime) -> bool:
    try:
        when = datetime.fromisoformat(said)
    except (TypeError, ValueError):
        return False
    when = when if when.tzinfo is not None else when.replace(tzinfo=UTC)
    return -AHEAD_AT_MOST <= given - when <= ALIVE_WITHIN


class Tape:
    """One plan's decisions and refusals: written as it is made, or followed when it is again."""

    def __init__(self, kept: Mapping[str, Any] | None = None) -> None:
        self.following = kept is not None
        self._kept = dict(kept or {})
        #: The request it is a plan of, once that is settled: a plan can fail before it is.
        self.of: dict[str, Any] | None = None
        self._decided: dict[str, list[Any]] = defaultdict(list)
        self._met: dict[str, list[dict[str, Any]]] = {}
        if kept is not None:
            self._decided.update({name: list(each) for name, each in kept["decided"].items()})
            self._met = {name: list(each) for name, each in kept["met"].items()}
        #: Each answer that was read: its key's hash, and its own.
        self._read: dict[str, str] = dict(self._kept.get("read") or {})
        #: The first decision this plan had to take that the one it follows never did.
        self.strayed: str | None = None
        #: The first answer it wanted that is not kept, and that was not refused then either.
        self.missing: CacheMiss | None = None
        #: The answers it read that are not what they were.
        self.renewed: dict[Key, None] = {}
        # Adapters are asked side by side.
        self._lock = threading.Lock()

    def __getitem__(self, name: str) -> Any:
        return self._kept.get(name)

    def decided[T](self, what: str, now: T) -> T:
        """`now`, kept; or what was decided at this point of the plan that is followed."""
        with self._lock:
            if not self.following:
                self._decided[what].append(now)
                return now
            if not self._decided[what]:
                self.strayed = self.strayed or what
                return now
            then: T = self._decided[what].pop(0)
            return then

    def read(self, key: Key, text: str, given: str) -> bool:
        """Keep which answer this was, as it is stored, and stored when (UTC). Followed, whether
        there was one then: what another plan was told since is nothing this one knew of.
        """
        which = _short("|".join(key))
        when = datetime.fromisoformat(given).replace(tzinfo=UTC)
        this = _short(_meant(key[0], text, when))
        with self._lock:
            if not self.following:
                self._read[which] = this
                return True
            if (then := self._read.get(which)) is None:
                return False
            if then != this:
                self.renewed[key] = None
            return True

    # -- what `cache.fetch` met -------------------------------------------------

    def refused(self, key: Key, exc: Exception) -> None:
        with self._lock:
            self._met.setdefault("|".join(key), []).append(described(exc))

    def aged(self, key: Key, when: str) -> None:
        """An answer past its age stood in for the one nobody gave."""
        with self._lock:
            self._met.setdefault("|".join(key), []).append({"as_of": when})

    def answered(self, key: Key) -> None:
        """Kept only for a question that had been refused: any other is answered every time."""
        with self._lock:
            if (met := self._met.get("|".join(key))) is not None:
                met.append({})

    def then(self, key: Key) -> str | None:
        """The age of an answer that was old then. Raises what was raised."""
        with self._lock:
            met = self._met.get("|".join(key))
            if not met:
                return None
            # The last holds for whatever is asked past it: a service does not come back.
            one = met.pop(0) if len(met) > 1 else met[0]
        if "class" in one:
            raise again(one)
        as_of: str | None = one.get("as_of")
        return as_of

    def lacks(self, miss: CacheMiss) -> None:
        with self._lock:
            self.missing = self.missing or miss

    def to_keep(self, **about: Any) -> dict[str, Any]:
        return {
            "version": VERSION,
            "decided": dict(self._decided),
            "met": self._met,
            "read": self._read,
            **about,
        }

    @property
    def made_at(self) -> datetime | None:
        said = self["made_at"]
        return None if said is None else datetime.fromisoformat(said)


def described(exc: Exception) -> dict[str, Any]:
    """An exception as JSON: its class, its words, and whatever plain values it carries."""
    cls = type(exc)
    status = getattr(getattr(exc, "response", None), "status_code", None)
    out: dict[str, Any] = {
        "class": f"{cls.__module__}:{cls.__qualname__}",
        "says": str(exc),
        "has": {
            name: value
            for name, value in vars(exc).items()
            if not name.startswith("_") and isinstance(value, str | int | float | bool | None)
        },
    }
    if status is not None:
        host = exc.response.url.host  # type: ignore[attr-defined]
        # Not httpx's own words, which are the whole address: some of them hold a key.
        out |= {"says": f"HTTP {status} from {host}", "answer": [status, host]}
    return out


def again(kept: Mapping[str, Any]) -> Exception:
    """The exception `described` was given, or one of its name that says the same."""
    module, _, name = str(kept["class"]).partition(":")
    cls: Any = None
    if module.startswith(_OURS):
        cls = getattr(importlib.import_module(module), name, None)
    if not (isinstance(cls, type) and issubclass(cls, Exception)):
        cls = type(name, (RuntimeError,), {})
    # Past the constructor, which may want what the exception was made from.
    exc: Any = cls.__new__(cls, kept["says"])
    exc.args = (kept["says"],)
    vars(exc).update(kept["has"])
    if (answer := kept.get("answer")) is not None:
        import httpx

        status, host = answer
        request = httpx.Request("GET", f"https://{host}/")
        exc.response = httpx.Response(status, request=request)
    made: Exception = exc
    return made


__all__ = ["VERSION", "Tape", "again", "described"]
