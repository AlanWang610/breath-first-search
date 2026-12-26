"""When the answers of a plan made offline were given, for its coverage and its first warning.

A plan made online has answers of the last half hour or the last three. One made offline has
whatever was kept, and read exactly like it: "road closures: checked", of a day last week.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING

from longrun.core.models.coverage import CoverageEntry

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.context import ScorerContext

#: Which tools a coverage line that names a service stands on, by its source and its kind. An
#: adapter's line names the adapter, and its tools are called after it.
_ASKED: dict[tuple[str, str], tuple[str, ...]] = {
    ("nws", "forecast"): ("nws.gridpoints",),
    ("open_meteo", "forecast"): ("open_meteo.forecast",),
    ("open_meteo", "air_quality"): ("open_meteo.air_quality",),
    ("forecast", "bridge_wind"): ("nws.gridpoints", "open_meteo.forecast"),
    ("nws_alerts", "warnings"): ("nws.alerts",),
    ("airnow", "aqi_forecast"): ("airnow.areas",),
    ("airnow", "pm2_5_observed"): ("airnow.monitors",),
    ("purpleair", "pm2_5_observed"): ("purpleair.sensors",),
    ("noaa_coops", "tides"): ("noaa_coops.predictions",),
}

#: The live half of a timetable. The timetable itself is a file with a date of its own.
_LIVE = ("gtfs_rt.alerts", "gtfs_rt.trips")
_LIVE_ON = "transit_timetable"

#: What a line read off a page by a model stands on.
_READ = ("extraction.read", "extraction.page")

#: The first and the last time a tool's answers were given, in UTC to the minute.
Given = Mapping[str, tuple[str, str]]


def given_when(ctx: ScorerContext) -> Given:
    """By tool. Empty online, and in the replay of a recording, which has no today to be old by."""
    if not ctx.from_own_cache:
        return {}
    out: dict[str, tuple[str, str]] = {}
    for call in getattr(ctx.cache, "calls", None) or []:
        if call.given is not None:
            when = call.given[:16]
            first, last = out.get(call.tool, (when, when))
            out[call.tool] = min(first, when), max(last, when)
    return out


def dated(entry: CoverageEntry, given: Given) -> CoverageEntry:
    """The entry with when its answer was given, where it is one that has a date.

    One that has it already was answered for an earlier plan, and brought here from it.
    """
    if not entry.checked or not given or entry.given is not None:
        return entry
    if entry.source == _LIVE_ON:
        if not (live := [given[tool] for tool in _LIVE if tool in given]):
            return entry
        # `given` is printed beside it: the words are only whose date that is.
        said = "the date is that of its live departures and service alerts"
        reason = f"{entry.reason}; {said}" if entry.reason else said
        return entry.model_copy(update={"reason": reason, "given": _span(live)})
    tools = [*_ASKED.get((entry.source, entry.kind), ())]
    tools += [f"adapter.{name}" for name in entry.answered]
    tools += _READ if entry.tier == 4 else ()
    when = [given[tool] for tool in tools if tool in given]
    if not when:
        return entry
    return entry.model_copy(update={"given": _span(when)})


def answers_span(given: Given) -> str | None:
    """The oldest and the newest of them all, in words."""
    return _span(list(given.values())) if given else None


def is_an_answer(entry: CoverageEntry) -> bool:
    """Whether somebody outside this machine was asked for it, and told us."""
    asked = (entry.source, entry.kind) in _ASKED or bool(entry.answered) or entry.tier == 4
    return entry.checked and asked


def spanning(said: Iterable[str]) -> str | None:
    """Several of `CoverageEntry.given` as one: from the oldest to the newest."""
    times = [each.removesuffix(" UTC").split(" to ") for each in said]
    return _span([(each[0], each[-1]) for each in times]) if times else None


def _span(when: list[tuple[str, str]]) -> str:
    first, last = min(each[0] for each in when), max(each[1] for each in when)
    return f"{first} UTC" if first == last else f"{first} to {last} UTC"


__all__ = ["Given", "answers_span", "dated", "given_when", "is_an_answer", "spanning"]
