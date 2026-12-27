"""Honest coverage reporting (scope 3.6, 9, 12).

"Every plan states which data sources were checked and which were not" is a design
principle, so it cannot be something a scorer returns only when it remembers to. The
manifest is a **sink**: scorers write into the one on their context, and a source that
could not be consulted produces an entry rather than an exception.

The distinction that matters throughout: a missing OSM tag means *unknown*, never
*absent* (scope 12). A scorer that saw no `lit=yes` has not established darkness.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

#: Adapter reliability tiers (scope 7.10). 1 is a standard feed, 4 is LLM extraction.
Tier = Literal[1, 2, 3, 4]

Confidence = Annotated[float, Field(ge=0.0, le=1.0)]

#: Ends every reason that names a setting nobody gave. The file says how one reaches the program,
#: which reads no `.env` by itself.
HOW_TO_SET = "set it as .env.example says"


def part_of(kind: str, which: str) -> str:
    """The name of one source of several that answer one question, each for its own part: a
    weather point among a route's. `whole` undoes it."""
    return f"{kind}@{which}"


def whole(source: str) -> str:
    """The question a source answers a part of, or the source when it answers all of it."""
    return source.partition("@")[0]


def name_and_id(label: str) -> tuple[str, str]:
    """What `CoverageEntry.jurisdiction` calls a place, and its id: a name can have brackets of
    its own, and the id is the last."""
    name, found, place = label.rpartition(" (")
    return (name, place.removesuffix(")")) if found else (label, "")


#: How many parks a line only passes are named. Every one it enters is.
_BESIDE = 3


def _and(names: tuple[str, ...]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


class CoverageEntry(BaseModel):
    """One source, for one jurisdiction, and whether it actually answered."""

    model_config = ConfigDict(frozen=True)

    source: str
    kind: str
    checked: bool
    jurisdiction: str | None = None
    tier: Tier | None = None
    reason: str | None = None
    confidence: Confidence | None = None
    vintage: str | None = None
    #: The coarser jurisdiction whose adapter answered for this one - a state's feed for a
    #: city inside it. Carried from `JurisdictionAnswer` since M17; it used to stop there, so
    #: the sheet could not say that one fetch had covered a dozen places.
    covered_by: str | None = None
    #: Whose data it was, as `attribution.LICENCES` names them, when `source` is a scorer that
    #: asked an adapter. Scope 14's credit is owed to these and not to `closures`.
    providers: tuple[str, ...] = ()
    #: The adapters asked for this one, by name: who answered, and who was asked and did not.
    #: `checked` is true when any of them answered, and another's silence is not covered by it:
    #: a closure only the city publishes is not cleared by the state's feed (ADR 0092).
    answered: tuple[str, ...] = ()
    silent: tuple[str, ...] = ()
    #: Those of `silent` that were never asked, because a key they need is not set here.
    keyless: tuple[str, ...] = ()
    #: The key each of those needs, by the adapter's name, so the runner is told what to set.
    needs_key: dict[str, str] = Field(default_factory=dict)
    #: When the answer was given (UTC, in words), in a plan made offline. `None` in any other,
    #: whose answers are of the hour it was made.
    given: str | None = None
    #: Of closures: whether a source for this place's own roads was read. A state's feed answers
    #: for a town and holds the state's roads (ADR 0120). `None` for any other question, for a
    #: page, and in a plan stored before it was asked.
    own_roads: bool | None = None
    #: Whose roads were read where the place's own were not: `state roads only`.
    limit: str | None = None
    #: Where `jurisdiction` manages parks: those the line enters, the one it ends in first, and
    #: those it only passes (ADR 0121). Not in the label, which has to stay the same when an
    #: edit takes the line out of one of them.
    parks: tuple[str, ...] = ()
    beside: tuple[str, ...] = ()
    #: Of places looked up by name: each name, and what became of it. One entry holds them all
    #: (ADR 0135), and a plan scored again is told by this what the one before it had asked.
    looked_up: dict[str, str] = Field(default_factory=dict)

    @property
    def ground(self) -> str:
        """Which of a manager's parks this is about, in words, or nothing for a place."""
        said = [_and(self.parks)] if self.parks else []
        if self.beside:
            near, more = self.beside[:_BESIDE], len(self.beside) - _BESIDE
            said.append("beside " + _and((*near, *([f"{more} more"] if more > 0 else []))))
        return ", and ".join(said)

    @property
    def subject(self) -> str:
        """What was asked and where, which is all the name an unnamed source has."""
        return f"{self.kind} [{self.jurisdiction}]" if self.jurisdiction else self.kind

    @property
    def heard(self) -> tuple[str, ...]:
        """Who this answer is from, as finely as it says. Nobody, when nothing answered.

        A layer or a forecast is known by what it was asked, since the question has one answer
        whichever service gives it. Plans stored before `answered` name licences at best.
        """
        if not self.checked:
            return ()
        return self.answered or self.providers or (self.subject,)

    def __str__(self) -> str:
        """One line of the plan sheet's coverage section.

        The tier is rendered, not just stored, because scope 7.6 asks a plan to report
        "which tiers returned data for each jurisdiction crossed" — and tiers 3 and 4 are
        brittle by design, so "checked" alone invites a reader to trust an LLM reading a
        PDF exactly as far as they trust a state DOT's feed.
        """
        state = "checked" if self.checked else "NOT CHECKED"
        where = f" [{self.jurisdiction}]" if self.jurisdiction else ""
        where += f" {'for ' if self.parks else ''}{self.ground}" if self.ground else ""
        how = f" (tier {self.tier}" if self.checked and self.tier is not None else ""
        if how:
            # Scope 9: "extraction confidence for scraped records". Tiers 3 and 4 are read off
            # a page, and how sure the reading is belongs beside the fact that there was one.
            scraped = self.tier in (3, 4) and self.confidence is not None
            how += f", confidence {self.confidence:.1f})" if scraped else ")"
        when = f", answered {self.given}" if self.given else ""
        why = f" - {self.reason}" if self.reason else ""
        return f"{self.source}{where}: {state}{how}{when}{why}"


class CoverageManifest(BaseModel):
    """Accumulates coverage across every scorer in a plan.

    Rendered verbatim into the plan sheet (scope 9), including — especially — the
    sources that returned nothing.
    """

    entries: list[CoverageEntry] = Field(default_factory=list)

    def record(self, entry: CoverageEntry) -> None:
        self.entries.append(entry)

    def checked(self) -> list[CoverageEntry]:
        return [e for e in self.entries if e.checked]

    def unchecked(self) -> list[CoverageEntry]:
        """The half of the manifest that exists to be reported, not hidden."""
        return [e for e in self.entries if not e.checked]

    def render(self) -> str:
        if not self.entries:
            return "No sources recorded."
        lines = [f"- {e}" for e in self.entries]
        return "\n".join(lines)
