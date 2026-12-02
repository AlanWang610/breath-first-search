"""Tier 4 with a model in it (scope 7.10; ADR 0013, 0015).

`NullExtractor` said "M5 owns the model call sites" and this is that. What it does *not*
change is the shape: the registry takes an `Extractor` and this is one, so wiring it is the
single constructor argument `registry.py` said it would be.

**This is the fifth call site and the weakest one, on purpose.** A tier-4 record is an
unverified reading of a page nobody wrote for a machine. Two mechanisms already make that
safe and neither is new here:

* `Feature`'s validator rejects tier 4 above `MAX_EXTRACTION_CONFIDENCE = 0.5`, so nothing
  this produces can clear `MIN_HARD_FLAG_TIER = 2`. A verification gate that could be
  tripped by a model reading a PDF is worse than no gate, and this one provably cannot.
* Every answer is a `CoverageEntry` at tier 4, so a sheet says which tier answered for each
  jurisdiction - scope 7.6's requirement, and the reason the tier reaches the sheet at all.

What is genuinely missing is the *search*: there is no crawler, no page fetcher and no URL
to read. So this extracts from text it is **given** and reports honestly when it is given
none, rather than inventing a source. That is a smaller claim than §7.10's
"search-and-extract" and it is the claim this build can actually support.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

if TYPE_CHECKING:  # pragma: no cover
    from longrun.adapters.base import AdapterContext, AdapterResult
    from longrun.adapters.extraction.seam import ExtractionRequest
    from longrun.core.models.context import Budget

#: The ceiling `Feature` enforces anyway, restated where the value is produced so the two
#: cannot drift apart quietly.
MAX_CONFIDENCE = 0.5

#: Where a page's text would come from, if anything fetched one. Named so the gap is a
#: named gap rather than an absence nobody wrote down.
NO_SOURCE_REASON = (
    "tier-4 extraction has no page to read: nothing in this build searches for or fetches "
    "a jurisdiction's closure page, so there is no text to extract from"
)


#: The geometry of every tier-4 record: none, which every scorer reads as "the whole
#: jurisdiction" (M22.3). A page says "the north trail is closed" and means somewhere its
#: reader is expected to know, and nothing here knows it.
#:
#: Until M22 a record carried the *corridor polygon* it was asked from. `closures` measured
#: the route's distance to that polygon's ring - about the corridor's 400 m half-width -
#: found it past `CLOSURE_BUFFER_M * 3` and dropped the record while the answer still
#: counted it: "tier 4 answered, 3 records" and no flag, the M13.5 symptom by another road.
#: `{}` reaches the paths written for a record about a jurisdiction: a soft route-level note
#: in `closures` (tier 3 and up, never hard), a park-wide alert placed where the route
#: enters the park in `trail_status`, and a rule tested at each park entry in
#: `access_hours`. And with no geometry a reading no longer depends on the corridor that
#: asked, so one reading can answer every candidate route. (`{}`, not an empty
#: `GeometryCollection`: `access_hours` tests `if first.geometry`, and that dict is truthy.)
WHOLE_JURISDICTION: dict[str, Any] = {}

#: Said when the plan's tier-4 reading pool is spent (M22.2). Read by the registry as a
#: ceiling rather than a failure: it is a statement about this plan's budget, not the page.
EXTRACTION_CEILING_REASON = "tier-4 extraction ceiling reached for this plan"


class ExtractedClosure(BaseModel):
    """One statement a page made, with its own uncertainty attached."""

    what: str = Field(description="What is closed or restricted, in the page's own terms.")
    where: str | None = Field(None, description="The road, trail or area named.")
    starts: str | None = Field(None, description="ISO date, only if the page gives one.")
    ends: str | None = Field(None, description="ISO date, only if the page gives one.")
    confidence: float = Field(0.3, ge=0.0, le=MAX_CONFIDENCE)
    ambiguity: str | None = Field(None, description="What the page left unclear.")
    #: **The link promotion was missing** (M13.5). §7.10 ends with "successful tier-4
    #: extractions can be promoted to a drafted adapter for human review", and
    #: `promote.draft_adapter(jurisdiction, kind, source_url)` takes a URL as a required
    #: argument - which nothing in the tree produced, because an extraction had no field to
    #: put one in. So the promotion path could be tested with a hand-written URL and could
    #: never be reached from a real extraction.
    #:
    #: A URL the *page* states, never one the model composes: the whole value of the field
    #: is that a reviewer can open it. That it is a model's claim about a page is precisely
    #: why `promote.DRAFT_TIER` is 4 and why a drafted `fetch` raises `NotImplementedError`
    #: instead of guessing a parser - a model's guess about an endpoint must not become a
    #: source of record.
    source_url: str | None = Field(
        None,
        description=(
            "The URL this page gives for the notice, copied exactly and only if the text "
            "states one. Never construct or guess a URL."
        ),
    )


class Extraction(BaseModel):
    """Everything one page said."""

    closures: list[ExtractedClosure] = Field(default_factory=list)
    says_nothing: bool = Field(False, description="True when the page states no closure.")


class ModelExtractor:
    """An `Extractor` that reads text it is handed.

    `pages` is a callable returning the text for a jurisdiction, or `None`. Injected rather
    than built in, because the thing that would fetch a page does not exist - and a default
    that quietly returned nothing would make this look wired when it is not.
    """

    tier = 4
    #: It reads pages, so the registry meters it - but only for a request it `wants`
    #: (M22.2). `NullExtractor` says `False` here and is never charged.
    live = True

    def __init__(self, pages: Any = None, budget: Budget | None = None) -> None:
        self.pages = pages
        self.budget = budget

    def wants(self, request: ExtractionRequest) -> bool:
        """Whether this request would make a reading - what the registry charges a slot for.

        A jurisdiction with no page to read is a sentence, not a fetch, and charging it
        spent the plan's per-kind ceiling on places nobody could have answered for.
        """
        return self.pages is not None

    def extract(self, request: ExtractionRequest, ctx: AdapterContext) -> AdapterResult:
        from longrun.adapters.base import AdapterResult
        from longrun.agent import prompts
        from longrun.agent.model import ModelUnavailable, ask, build_agent

        text = self.pages(request) if self.pages is not None else None
        if not text:
            return AdapterResult(reason=NO_SOURCE_REASON)

        try:
            agent = build_agent(Extraction, prompts.EXTRACTION)
        except ModelUnavailable as exc:
            # Nothing was tried, so it is a skip rather than a failure (ADR 0047 §4), the
            # way a keyed adapter with no key is: the attempt says so and spends nothing.
            return AdapterResult(reason=str(exc), key_missing=True)

        budget = self.budget or ctx.budget
        if budget.extraction_exhausted:
            note = f"tier-4 extraction ceiling ({budget.extraction_calls_max} readings) reached"
            if note not in budget.degradation:
                budget.degradation.append(note)
            return AdapterResult(reason=EXTRACTION_CEILING_REASON)

        answer = ask(agent, str(text), budget=budget, site="extraction")
        if answer is None:
            return AdapterResult(reason="tier-4 extraction returned nothing")
        if answer.says_nothing or not answer.closures:
            # "The page says nothing" is a *checked* answer and a useful one - it is the
            # difference between a jurisdiction nobody asked and one that was asked and had
            # nothing to report (scope 12's three states). So it carries no reason: a reason
            # is what makes an `AdapterResult` unanswered, and until M22 this one had
            # "the page states no closure" as its reason, which reported the page unread.
            return AdapterResult(features=[])

        features, dropped = self._features(answer.closures, request)
        if not features:
            # Every record was unreadable. That is not "nothing closed" - the page said
            # something and none of it could be held - so it is a reason, not an answer.
            return AdapterResult(
                reason=f"none of the page's {len(dropped)} record(s) could be read: {dropped[0]}"
            )
        return AdapterResult(
            features=features,
            reason=None,
            vintage=_dropped_note(dropped),
            # The first URL any record gave. `AdapterResult.source_url` is one string for
            # one answer and a page that cites two endpoints is not a reason to drop both;
            # the per-record URL is on the `Feature`, which is what `promote` reads.
            source_url=next((f.source_url for f in features if f.source_url), None),
        )

    def _features(
        self, closures: list[ExtractedClosure], request: ExtractionRequest
    ) -> tuple[list[Any], list[str]]:
        """Each record on its own: one that will not become a `Feature` loses only itself.

        Until M22 the list was built in one comprehension, so a single record whose end
        preceded its start raised out of `extract` and the registry reported the whole page
        as a failure - six good closures lost to one misread date. A record that fails is
        counted and named instead, as `catalog.to_features` does with a bad row.
        """
        from pydantic import ValidationError

        zone = zone_of(request.polygon)
        features: list[Any] = []
        dropped: list[str] = []
        for closure in closures:
            try:
                features.append(self._feature(closure, request, zone))
            except (ValidationError, ValueError) as exc:
                dropped.append(_first_error(exc))
        return features, dropped

    def _feature(
        self, closure: ExtractedClosure, request: ExtractionRequest, zone: str | None
    ) -> Any:
        from longrun.core.models.features import Feature

        return Feature(
            kind=request.kind,
            category="extracted",
            geometry=dict(WHOLE_JURISDICTION),
            # Whatever the model claimed, capped. The validator would reject a higher
            # value; capping here means an over-confident answer degrades rather than
            # raising, which is what every other unreliable source in this project does.
            confidence=min(float(closure.confidence), MAX_CONFIDENCE),
            tier=4,
            jurisdiction=request.jurisdiction.id,
            start=_when(closure.starts, zone, end=False),
            end=_when(closure.ends, zone, end=True),
            # What makes a record promotable: `draft_adapter` needs a URL and this is the
            # only place one can come from. `None` when the page named none, which is the
            # honest state and the one a promotion refuses rather than filling in.
            source_url=closure.source_url,
            detail=_describe(closure),
        )


def _when(value: str | None, zone: str | None, *, end: bool) -> Any:
    """A date the page gave, as the naive UTC instant it names (ADR 0046), or nothing.

    A page states local wall-clock dates, and a date alone is a whole local day: a start is
    its first second, an end its last - "closed through the 30th" includes the 30th. Until
    M22 this was a bare `fromisoformat`, which read "2026-09-30" as midnight at the *start*
    of the 30th and as UTC: a closure ending that day had lifted before anyone reached it,
    and every time on the page was off by the zone's offset. ADR 0046 named this function
    as the one producer still emitting local times.

    A stated offset is honoured. With no zone the clock is read as UTC, which is what it
    was read as before; `zone_of` finds one for any corridor on land. Never a date this
    invented: what will not parse is `None`, an open bound.
    """
    from datetime import UTC, datetime, time

    from longrun.adapters.base import local_to_utc

    if not value:
        return None
    text = value.strip()
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is not None:
        return moment.astimezone(UTC).replace(tzinfo=None)
    if len(text) == 10:  # a date alone: YYYY-MM-DD
        moment = datetime.combine(moment.date(), time(23, 59, 59) if end else time(0))
    return local_to_utc(moment, zone) if zone else moment


def zone_of(polygon: Any) -> str | None:
    """The IANA zone at a corridor's centre, for reading a page's local dates.

    The *place's* zone rather than the route's offset, for ADR 0046's reason: a date is
    converted at its own date, so a closure straddling a DST change is right at both ends.
    `None` when there is no shape to read or no zone covers it.
    """
    try:
        import tzfpy
        from shapely.geometry import shape

        geometry = shape(polygon) if isinstance(polygon, dict) else polygon
        centre = geometry.centroid
        return tzfpy.get_tz(float(centre.x), float(centre.y)) or None
    except Exception:  # noqa: BLE001 - no shape, or no zone covers it
        return None


def _first_error(exc: Exception) -> str:
    """One readable line for a record that failed, without pydantic's URL footer."""
    from pydantic import ValidationError

    if isinstance(exc, ValidationError) and exc.errors():
        return str(exc.errors()[0].get("msg", exc)).removeprefix("Value error, ")
    return str(exc)


def _dropped_note(dropped: list[str]) -> str | None:
    """What a partly readable page lost, for the coverage entry's vintage."""
    if not dropped:
        return None
    return f"{len(dropped)} record(s) dropped as unreadable ({dropped[0]})"


def _describe(closure: ExtractedClosure) -> str:
    parts = [closure.what]
    if closure.where:
        parts.append(f"at {closure.where}")
    if closure.starts or closure.ends:
        parts.append(f"({closure.starts or '?'} to {closure.ends or '?'})")
    if closure.ambiguity:
        # Carried into the description rather than dropped: an ambiguity the page had is
        # the most useful thing a tier-4 record can tell a reader about itself.
        parts.append(f"- unclear: {closure.ambiguity}")
    return " ".join(parts)


__all__ = [
    "EXTRACTION_CEILING_REASON",
    "MAX_CONFIDENCE",
    "NO_SOURCE_REASON",
    "Extraction",
    "ExtractedClosure",
    "ModelExtractor",
]
