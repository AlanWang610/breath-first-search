"""Scope 1's first sentence: a request in words becomes a plan's endpoints (M28).

`intent.parse` and `to_request` existed from M5, and the `IntentParser` call site was
declared on `CallSites` - but `call_sites_from_env` never filled it and no surface took a
sentence, so the one thing §1 says this project does had never been done. This is the
missing half: a sentence is read once, recorded, and its place names resolved, before any
route exists.

**A reading is recorded the way a tier-4 reading is** (M22.10, ADR 0063): keyed by what was
asked - the sentence and the day it was asked on - with the model and the prompt version in
the value, so a golden recorded under one wording still replays after the prompt changes, and
says which wording produced it. A recorded reading is replayed before a model is asked, so a
golden needs no key; an offline run with no recording says so rather than calling out.

**Place names are resolved here, not by the model** (scope 4.1: the model never draws, and a
model guessing coordinates plans a run somewhere nobody asked about). Nominatim answers with
up to five places; the first one inside a built region wins, because "Union Station" is in
every other city and a plan can only be drawn where a graph exists. When none is inside one,
the best match is kept and the note says so - the router's region resolution then refuses it
in words, which is more useful than a guess.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date as date_type
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover
    from longrun.agent.intent import Intent
    from longrun.core.data.base import Cache
    from longrun.core.models.context import Budget
    from longrun.core.models.geometry import LatLon

#: The cache tool a reading of a sentence is recorded under.
INTENT_TOOL = "intent.read"


@dataclass(frozen=True)
class Resolved:
    """One place name from the sentence, and what it became."""

    name: str
    point: LatLon | None = None
    #: The place Nominatim named, so the runner can see which "Union Station" this was.
    place: str | None = None
    #: Why there is no point, or what is uncertain about the one there is.
    note: str | None = None


@dataclass
class SentenceReading:
    """A sentence, read and resolved - or the reason it could not be."""

    text: str
    intent: Intent | None = None
    #: Why `intent` is `None`: no model, nothing recorded offline, or the model said nothing.
    reason: str | None = None
    recorded: bool = False
    start: Resolved | None = None
    end: Resolved | None = None
    via: list[Resolved] = field(default_factory=list)

    @property
    def unresolved(self) -> list[Resolved]:
        names = [r for r in (self.start, self.end, *self.via) if r is not None]
        return [r for r in names if r.point is None]


@dataclass(frozen=True)
class _Lookups:
    cache: Cache
    budget: Budget


def intent_args(text: str, today: date_type) -> dict[str, str]:
    """What a reading is keyed by. Not the model or prompt version - those are the value's."""
    return {"text": text.strip(), "today": today.isoformat()}


def read_intent(
    text: str, *, today: date_type, cache: Cache, budget: Budget
) -> tuple[Intent | None, str | None, bool]:
    """`(intent, reason, recorded)`: a recorded reading first, then a model, then a reason."""
    from longrun.agent import intent as intent_site
    from longrun.agent import prompts
    from longrun.agent.intent import Intent
    from longrun.agent.model import settings_from_env
    from longrun.core.data.cache import args_hash, peek

    args = intent_args(text, today)
    recorded = peek(cache, INTENT_TOOL, args, today)
    if recorded is not None:
        try:
            return Intent.model_validate(recorded["intent"]), None, True
        except Exception as exc:  # noqa: BLE001 - a recording that will not load is a reason
            return None, f"the recorded reading will not load ({exc})", True

    if cache.offline:
        return None, "offline, and this sentence has no recorded reading", False
    settings = settings_from_env()
    if not settings.available:
        return None, f"a sentence needs a model: {settings.missing_reason}", False

    read = intent_site.parse(text, today=today, budget=budget)
    if read is None:
        return None, "the model returned no reading (refused, failed, or over budget)", False
    record = {
        "intent": read.model_dump(mode="json"),
        "model": settings.name,
        "prompt_version": prompts.VERSION,
        "read_on": today.isoformat(),
    }
    cache.put(INTENT_TOOL, args_hash(args), today.isoformat(), record)
    return read, None, False


def resolve_name(name: str, lookups: Any, specs: dict[str, Any]) -> Resolved:
    """A place name to a point, preferring a match inside a region that has a graph."""
    from longrun.core.data.geocode import geocode, to_latlon
    from longrun.regions.routers import region_for

    found = geocode(name, lookups)
    if not found.places:
        return Resolved(name=name, note=found.reason or f"no match for {name!r}")

    for place in found.places:
        point = to_latlon(place)
        match = region_for([point], specs)
        if match.region is not None:
            return Resolved(name=name, point=point, place=place.name)

    best = found.places[0]
    return Resolved(
        name=name,
        point=to_latlon(best),
        place=best.name,
        note=f"none of {len(found.places)} match(es) is inside a built region",
    )


def read_sentence(
    text: str,
    *,
    today: date_type,
    cache: Cache,
    budget: Budget,
    specs: dict[str, Any] | None = None,
) -> SentenceReading:
    """Read a sentence and resolve the places it names. Never raises for a bad sentence."""
    intent, reason, recorded = read_intent(text, today=today, cache=cache, budget=budget)
    reading = SentenceReading(text=text, intent=intent, reason=reason, recorded=recorded)
    if intent is None:
        return reading

    if specs is None:
        from longrun.regions.routers import region_specs

        specs = region_specs()
    lookups = _Lookups(cache=cache, budget=budget)
    if intent.start_name:
        reading.start = resolve_name(intent.start_name, lookups, specs)
    if intent.end_name:
        reading.end = resolve_name(intent.end_name, lookups, specs)
    reading.via = [resolve_name(name, lookups, specs) for name in intent.via_names]
    return reading


__all__ = [
    "INTENT_TOOL",
    "Resolved",
    "SentenceReading",
    "intent_args",
    "read_intent",
    "read_sentence",
    "resolve_name",
]
