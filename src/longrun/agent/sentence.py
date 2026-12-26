"""Scope 1's first sentence: a request in words becomes a plan's endpoints (M28).

`intent.parse` existed from M5, and the `IntentParser` call site was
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
up to five places, and the one in the region the rest of the request is in wins, because "Union
Station" is in every other city and a plan can only be drawn where a graph exists
(`regions.placing`). When none is inside a region, the best match is kept and the note says so -
the router's region resolution then refuses it in words, which is more useful than a guess.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from datetime import date as date_type
from typing import TYPE_CHECKING, Any

from longrun.regions.placing import PART, Choice, Match, Named, choose, fit

if TYPE_CHECKING:  # pragma: no cover
    from longrun.agent.intent import Intent
    from longrun.core.data.base import Cache
    from longrun.core.data.geocode import Geocoded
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
    #: That it is in another region as well, and nothing said which: for the sheet.
    doubt: str | None = None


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


def resolve_names(
    names: Sequence[str],
    lookups: Any,
    specs: dict[str, Any],
    *,
    fixed: Sequence[Collection[str]] = (),
    stops: Sequence[Named] = (),
) -> tuple[list[Resolved], Choice]:
    """Place names to points, all in the region that the whole request is in (ADR 0123).

    `fixed` is the regions of points that are known already, and `stops` the transit stops asked
    for beside these names. The geocoder lists five places for the whole world, so where none of
    a name's is in the region the rest is in, it is asked once more for that region alone.
    """
    from longrun.core.data.geocode import geocode, to_latlon
    from longrun.regions.routers import region_for

    def within(name: str, found: Geocoded) -> Named:
        best: dict[str, Match] = {}
        for order, place in enumerate(found.places):
            point = to_latlon(place)
            how = fit(name.partition(",")[0], place.name.partition(",")[0])
            match = Match(place.name, point, PART if how is None else how, order)
            for region in region_for([point], specs).candidates:
                held = best.get(region)
                if held is None or (match.fit, match.order) < (held.fit, held.order):
                    best[region] = match
        return Named(name, best)

    lists = {name: geocode(name, lookups) for name in dict.fromkeys(names)}
    named = {name: within(name, found) for name, found in lists.items()}
    choice = choose(fixed, stops, list(named.values()))

    def used(found: Geocoded, resolved: Resolved) -> Resolved:
        lookups.budget.looked_up.append(found.coverage(resolved.place))
        return resolved

    def settle(name: str) -> Resolved:
        found, each, region = lists[name], named[name], choice.region
        if region is not None and region not in each.by_region and not found.failed:
            again = geocode(name, lookups, viewbox=specs[region].shape().bounds)
            near = within(name, again)
            if region in near.by_region:
                found = again
                # With what the first list had elsewhere, for the note on a tie.
                each = Named(name, {**each.by_region, **near.by_region})
        if region is not None and (match := each.by_region.get(region)) is not None:
            return used(
                found, Resolved(name, match.point, match.label, doubt=choice.doubt(each, match))
            )
        if not found.places:
            return Resolved(name=name, note=found.reason or f"no match for {name!r}")
        elsewhere = min(each.by_region.values(), key=lambda match: match.order, default=None)
        if elsewhere is not None:
            note = f"it is not in {region}, where the rest of the run is"
            return used(found, Resolved(name, elsewhere.point, elsewhere.label, note))
        best = found.places[0]
        note = f"none of {len(found.places)} match(es) is inside a built region"
        return used(found, Resolved(name=name, point=to_latlon(best), place=best.name, note=note))

    settled = {name: settle(name) for name in lists}
    return [settled[name] for name in names], choice


def read_sentence(
    text: str,
    *,
    today: date_type,
    cache: Cache,
    budget: Budget,
    specs: dict[str, Any] | None = None,
    region: str | None = None,
) -> SentenceReading:
    """Read a sentence and resolve the places it names, in `region` where one was asked for.
    Never raises for a bad sentence."""
    intent, reason, recorded = read_intent(text, today=today, cache=cache, budget=budget)
    reading = SentenceReading(text=text, intent=intent, reason=reason, recorded=recorded)
    if intent is None:
        return reading

    if specs is None:
        from longrun.regions.routers import region_specs

        specs = region_specs()
    names = [name for name in (intent.start_name, intent.end_name, *intent.via_names) if name]
    fixed = [[region]] if region in specs else []
    found, _ = resolve_names(names, _Lookups(cache=cache, budget=budget), specs, fixed=fixed)
    placed = {each.name: each for each in found}
    reading.start = placed.get(intent.start_name or "")
    reading.end = placed.get(intent.end_name or "")
    reading.via = [placed[name] for name in intent.via_names if name]
    return reading


__all__ = [
    "INTENT_TOOL",
    "Resolved",
    "SentenceReading",
    "intent_args",
    "read_intent",
    "read_sentence",
    "resolve_names",
]
