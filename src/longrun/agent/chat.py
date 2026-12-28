"""A runner's reply about a stored plan becomes operations they can press (scope 10.2, 10.3).

Scope 10.2: *"the user replies in natural language ("use B for segment 14", "avoid Foothill
Expressway", "I don't mind sun when it's cool") and those become locks, constraints, or
confirmed profile entries."* This is the one function that does it, for the web UI's chat
pane, `longrun chat` and an MCP client alike (scope 3.9).

**Reading and doing are two calls, and a person stands between them.** `read_message` answers
and proposes; it changes nothing. A `Proposal` says what it will do in a sentence, and
`apply` runs it through `agent.edits` - the same lock, choose, avoid and reroute the map and
the CLI use. A preference is not applicable here at all: saving one is
`core.preferences.store`'s, on the runner's own confirmation (scope 6.3).

**The exact forms are read without a model**, first and always. "lock segment 14" has one
meaning, so a key would buy nothing but a wait and a bill, and with no key they are what the
pane can still do. Anything else goes to the model when there is one, whose answer is turned
into the same `Proposal`s by the same resolvers - so a segment that does not exist, or a
floor somebody asked to lower, is refused in the same words whoever read the sentence.

**The meter ADR 0044 said was missing is per message.** One message may spend
`MODEL_CALLS_PER_MESSAGE` calls: one to read it, and one to `profile_updates.propose` when it
was about a preference. Nothing here loops, nothing streams, and the server holds no session:
the last few turns arrive with the message or not at all.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from datetime import date as date_type
from datetime import datetime
from datetime import time as time_type
from itertools import pairwise
from math import ceil, cos, floor, radians
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from longrun.agent import prompts
from longrun.agent.model import ask, build_agent, settings_from_env
from longrun.core.geo.gpx import haversine_m
from longrun.core.models.coverage import HOW_TO_SET
from longrun.core.plan.explain import (
    explain_close_calls,
    explain_plan,
    explain_segment,
    explain_topic,
    find_segment,
    topic_of,
)

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.data.geocode import Place
    from longrun.core.models.context import Budget
    from longrun.core.models.coverage import CoverageEntry
    from longrun.core.models.geometry import LatLon, RoutePoint, Segment
    from longrun.core.models.plan import Alternative, Plan
    from longrun.core.models.profile import PreferenceProfile
    from longrun.core.plan.alternatives import StretchAlternatives
    from longrun.tools.base import ToolSettings

#: One to read the message, one to turn "I don't mind sun" into a profile entry.
MODEL_CALLS_PER_MESSAGE = 2

#: Longer than anybody types at a map, and short of a pasted page.
MAX_MESSAGE_CHARS = 2000

#: How many earlier turns a model is shown, so "and lock it" can mean something.
MAX_TURNS = 6

#: Flags described to the model. A 100 km plan can carry a thousand.
_DIGEST_FLAGS = 60

#: "Keep that": what this one plan was run with, and not a place on it. "Keep segment 14" and
#: "keep this stretch" name a place, and are a lock.
_KEEP = (
    r"(?:(?:yes|ok|okay)[ ,]+)?keep\s+(?:(that|this|it)|them|these|those"
    r"|(?:my|the|this|these|those) (?:changes?|overrides?|preferences?|settings?))"
    r"(?:\s+(?:in|to|on) my profile|\s+for (?:next time|good|every run|all my runs)"
    r"|\s+from now on)?"
)

Operation = Literal["lock", "unlock", "choose", "avoid", "via", "reroute", "refresh", "preference"]


class Turn(BaseModel):
    """One line of the conversation so far, held by the client."""

    model_config = ConfigDict(extra="forbid")

    who: Literal["runner", "planner"]
    text: str = Field(max_length=4000)


class Selection(BaseModel):
    """What is selected on the map, which is what "this" means."""

    model_config = ConfigDict(extra="forbid")

    start_m: float
    end_m: float


class Proposal(BaseModel):
    """One change, described and not made.

    Everything `apply` needs is in it, the alternative's own points included, so what a
    runner is shown is what pressing the button does. `summary` is for reading and is never
    read back.
    """

    #: The page sends it back whole, so a field nobody knows is a mistake and not an extra.
    model_config = ConfigDict(extra="forbid")

    operation: Operation
    summary: str
    start_m: float | None = Field(default=None, ge=0)
    end_m: float | None = Field(default=None, gt=0)
    #: `choose`: the replacement line for `start_m`-`end_m`, as [lat, lon].
    points: list[tuple[float, float]] = Field(default_factory=list)
    #: The line `start_m` and `end_m` were measured on. A stretch of a line that has been
    #: redrawn since names other ground, so `apply` refuses it.
    line: str | None = None
    #: `avoid`: a street or place name. `via`: a name or 'lat,lon'.
    place: str | None = None
    #: `refresh`: the day and the hour, local.
    date: date_type | None = None
    start_time: time_type | None = None
    #: `unlock`: only the runner's own locks, as "Unlock mine" on the page.
    mine: bool = False
    #: `preference`: a scope 6.3 axis, what it would become and what it is.
    key: str | None = None
    value: Any = None
    weight: float | None = None
    was: Any = None


class Reply(BaseModel):
    """What the planner says back, and what it offers to do."""

    text: str
    proposals: list[Proposal] = Field(default_factory=list)
    #: `exact`: read by rule. `model`: read by the configured model. `none`: not read.
    read_by: Literal["exact", "model", "none"] = "exact"


class ReadOperation(BaseModel):
    """One operation as the model read it: names and numbers, nothing resolved."""

    operation: Operation | Literal["keep"]
    segment: int | None = Field(None, description="The segment number, when one was named.")
    last_segment: int | None = Field(None, description="For 'segments 3 to 6': 6.")
    from_km: float | None = Field(None, description="Only for a stretch given in distances.")
    to_km: float | None = None
    option: str | None = Field(None, description="For choose: the letter, A, B, C.")
    place: str | None = Field(None, description="For avoid and via: the name as written.")
    date: date_type | None = Field(None, description="For refresh.")
    start_time: str | None = Field(None, description="For refresh: HH:MM.")
    statement: str | None = Field(
        None, description="For preference: the runner's own words about what they like."
    )


class MessageReading(BaseModel):
    """What the model makes of one message."""

    reply: str = Field(description="The answer, in at most four short sentences.")
    operations: list[ReadOperation] = Field(default_factory=list, max_length=4)


class CannotDo(ValueError):
    """A message that was understood and cannot be done, with the reason."""


#: `(start_m, end_m)` to the lines the router offers there, best first, each as the stretch
#: it replaces and the points it replaces it with. Injected, so reading needs no router.
Offers = Callable[[float, float], "list[Offer]"]


class Offer(BaseModel):
    """One other line past a stretch, under the letter a runner would name it by."""

    option: str = "B"
    start_m: float
    end_m: float
    points: list[tuple[float, float]]
    length_delta_m: float
    #: What taking it would change, or that nobody has scored it. The length alone is accepted
    #: blind.
    #: What it would undo of what was asked for: a point it no longer goes by.
    against: str | None = None
    says: str = 'Nobody has scored it yet: "Find other ways" on the map does'


_OFFER = set(Offer.model_fields) - {"says"}
_UNSCORED = Offer.model_fields["says"].default


def read_message(
    text: str,
    plan: Plan,
    profile: PreferenceProfile,
    *,
    today: date_type,
    selection: Selection | None = None,
    history: Sequence[Turn] = (),
    shown: StretchAlternatives | None = None,
    offers: Offers | None = None,
    budget: Budget | None = None,
) -> Reply:
    """Answer a message and propose what it asks for. Changes nothing.

    `shown` is what the map last drew dashed, so "use B" is the B on the screen.
    """
    said = " ".join(text.split())[:MAX_MESSAGE_CHARS]
    if not said:
        return Reply(text=HELP)
    reader = _Reader(plan, profile, today, selection, shown, offers)
    try:
        exact = reader.exact(said)
    except CannotDo as exc:
        return Reply(text=str(exc))
    if exact is not None:
        return exact

    settings = settings_from_env()
    if not settings.available:
        return Reply(text=f"I could not read that. {no_model_note()}\n\n{HELP}", read_by="none")
    return _ask_model(said, reader, history, budget)


def no_model_note() -> str:
    return (
        f"No language model is configured (ANTHROPIC_API_KEY is not set; {HOW_TO_SET}), so only "
        "exact forms are read. Say help to see them."
    )


HELP = """\
What I can read exactly:
- explain, explain segment 14, why is this flagged, how is the water, close calls
- use B for segment 14
- lock segment 14, lock km 2 to 3.5, unlock segment 14
- avoid Main Street, avoid segment 14 (or "avoid this", with it selected)
- go via 39.0452,-94.5812 (or a place name)
- reroute
- refresh for 2026-10-04 at 06:30
- set water gap to 60, set traffic tolerance to 3, I don't mind sun when it's cool
- keep that (the preferences this plan alone was run with, for every plan from now on)
A segment goes by its id too, as the sheet writes it: lock s00014, avoid s00060 to s00092.
Nothing changes until you press the button beside it."""


# --- the exact forms ----------------------------------------------------------

#: A segment as the sheet writes it, which needs no word before it. Nothing shorter does: "S1"
#: is a train line, "S 54th Street" a street, and "avoid 14" a road.
_ID = r"s\d{5}(?!\d)"
_SEG = (
    rf"(?:(?:segments?|seg\.?|stretch)\s*|(?={_ID}))(#?s?\d+)"
    r"(?:\s*(?:to|-|–|through)\s*(?:segments?\s*)?(#?s?\d+))?"
)
_NUM = r"(\d+(?:\.\d+)?)"
_KM = r"(?:kms?|k|kilometres?|kilometers?)"
_MI = r"(?:mi|miles?)"


def _range(unit: str) -> str:
    """`km 2 to 3.5` or `2-3.5 km`."""
    span = rf"{_NUM}\s*(?:to|-)\s*{_NUM}"
    return rf"(?:{unit}\s*{span}|{span}\s*{unit}\b)"


_THIS_ONE = (
    r"(this|here|that|it)(?: (?:segment|stretch|one|bit|part|section|street|road|hill|climb))?"
)

#: What a runner stays off that is not a place: "avoid hills" is about every hill. Read as a
#: name it was geocoded, and somewhere is always called Hills.
_KINDS_OF_GROUND = frozenset(
    "traffic cars trucks roads streets highways freeways motorways hills climbs climbing slopes "
    "descents stairs steps heat sun sunlight sunshine shade dark darkness night wind rain ice "
    "snow mud flooding puddles smoke pollution noise dogs people crowds cyclists bikes crossings "
    "intersections junctions lights signals stops signs gravel dirt trails tracks pavement "
    "asphalt concrete sidewalks bridges tunnels construction closures".split()
)
_WHAT_SORT = frozenset(
    "busy main major big large steep long short any all too much many more most unlit unpaved "
    "paved wet icy hot sunny loud fast quiet lonely stop traffic the a as of lots".split()
)
#: One on its own is a kind of place; with a name before it, it is that place.
_ONE_OF_A_KIND = frozenset(
    "road street highway freeway motorway hill bridge tunnel trail path sidewalk park".split()
)

#: A second instruction in one sentence. One rule per message is what makes the exact forms
#: safe to act on, so a sentence with two goes to the model or gets the help text.
_COMPOUND = re.compile(
    r"(?:,|;|\band\b|\bbut\b|\bthen\b)\s+(?:also\s+)?(?:please\s+)?"
    r"(?:lock|unlock|use|take|avoid|add|set|reroute|re-route|redraw|refresh|go|i|don'?t|stay|keep)\b",
    re.IGNORECASE,
)

#: The axes in a runner's words. Dotted keys are one part of a value that has several.
_AXES: dict[str, str] = {
    "sun cool": "sun.cool",
    "sun hot": "sun.hot",
    "sun pivot": "sun.pivot_c",
    "water gap": "water_gap_max_min",
    "toilet gap": "toilet_gap_max_min",
    "carry": "carry_capacity_ml",
    "carry capacity": "carry_capacity_ml",
    "traffic": "traffic_tolerance",
    "surface": "surface",
    "max climb": "grade.max_climb_pct",
    "max descent": "grade.max_descent_pct",
    "hills": "grade.hills",
    "detour": "detour_tolerance_pct",
    "detour tolerance": "detour_tolerance_pct",
    "stops": "stops_tolerance",
    "darkness": "darkness_tolerance",
    "scenery": "scenery_vs_directness",
}

#: What a verb is worth on a -1..1 weight. "Don't mind" is 0 and not a mild liking: a runner
#: who does not mind sun wants it reported and not scored (scope 6.3).
_FEELING = (
    (r"(?:do not|don'?t) mind|am fine with|am ok(?:ay)? with", 0.0),
    (r"(?:do not|don'?t) (?:like|enjoy)|dislike", -0.5),
    (r"hate|can'?t stand", -1.0),
    (r"love", 1.0),
    (r"like|enjoy|prefer", 0.5),
)


class _Reader:
    """One message against one plan. Every resolver here serves the exact forms and the model."""

    def __init__(
        self,
        plan: Plan,
        profile: PreferenceProfile,
        today: date_type,
        selection: Selection | None,
        shown: StretchAlternatives | None,
        offers: Offers | None,
    ) -> None:
        from longrun.core.plan.alternatives import line_digest

        self.plan = plan
        self.line = line_digest(plan.route)
        self.profile = profile
        self.today = today
        self.selection = selection
        self.shown = shown
        self.offers = offers

    def exact(self, said: str) -> Reply | None:
        said = re.sub(r"`([^`]*)`", r"\1", said)  # the Markdown sheet writes an id as `s00014`
        text = re.sub(r"^(?:please|can you|could you)\s+", "", said.strip(), flags=re.I)
        text = re.sub(
            r"[\s,]+(?:please|pls|thanks|thank you)$", "", text.rstrip(" .!?"), flags=re.I
        )
        if match := re.fullmatch(_KEEP, text.lower()):  # "yes, keep that" is one instruction
            return self.keep(place=match.group(1) is not None)
        if _COMPOUND.search(text):
            return None
        return self._question(text) or self._instruction(text)

    def _question(self, text: str) -> Reply | None:
        low = text.lower()
        if low in {"help", "what can you do", "commands"}:
            return Reply(text=HELP)
        if low in {"explain", "summary", "summarise", "summarize", "explain the plan", "overview"}:
            return Reply(text="\n".join(explain_plan(self.plan)))
        if re.fullmatch(r"(?:explain |show |list )?(?:the )?(?:close calls?|trade-?offs?)", low):
            return Reply(text="\n".join(explain_close_calls(self.plan)))
        match = re.fullmatch(
            r"(?:explain|why(?: is| was)?|tell me about"
            r"|what(?:'s| is)?(?: wrong)?(?: with| about)?)"
            rf"\s+(?:{_SEG}|{_THIS_ONE})(?:\s+flagged| wrong)?",
            low,
        )
        if match:
            segments = (
                self._selected()
                if match.group(3)
                else self._segments(match.group(1), match.group(2))
            )
            return Reply(
                text="\n".join(line for s in segments[:5] for line in explain_segment(self.plan, s))
            )
        match = re.fullmatch(
            r"(?:how(?:'s| is| are| about)|what about|explain|show|where(?:'s| is| are)|any)"
            r"\s+(?:the |my )?([a-z ]+)",
            low,
        )
        if match and len(match.group(1).split()) <= 3 and (scorer := topic_of(match.group(1))):
            return Reply(text="\n".join(explain_topic(self.plan, scorer)))
        return None

    def _instruction(self, text: str) -> Reply | None:
        low = text.lower()
        match = re.fullmatch(
            rf"(?:use|take|choose|pick|switch to)\s+(?:option\s+|alternative\s+)?(\d*[a-e])\s+"
            rf"(?:for|on|at|in)\s+(?:{_SEG}|{_THIS_ONE})",
            low,
        )
        if match:
            segments = (
                self._selected()
                if match.group(4)
                else self._segments(match.group(2), match.group(3))
            )
            return _one(self.choose(match.group(1), *_extent(segments)))
        match = re.fullmatch(r"(lock|unlock|free|release|keep)\s+(.+)", low)
        if match and (extent := self._where(match.group(2))) is not None:
            locks = match.group(1) in {"lock", "keep"}
            return _one(self.lock(*extent) if locks else self.unlock(*extent))
        match = re.fullmatch(
            r"(?:avoid|(?:stay|keep|get)(?: me)? (?:off|away from|out of))\s+(?:the )?(.+)",
            text,
            re.I,
        )
        if match:
            return self._avoid(match.group(1).strip())
        match = re.fullmatch(
            r"(?:go|run|route)(?: me)? (?:via|through|past|by)\s+(.+)|(?:add |insert )?(?:a )?via"
            r"(?: point)?(?: at| through)?\s+(.+)",
            text,
            re.I,
        )
        if match:
            return _one(self.via(match.group(1) or match.group(2)))
        if re.fullmatch(r"(?:re-?route|re-?draw)(?: it| the (?:line|route|plan))?", low):
            return _one(self.reroute())
        match = re.fullmatch(
            r"(?:refresh|re-?score|re-?check)(?: it| the plan| this plan)?"
            r"(?:\s+(?:for|on)\s+(today|tomorrow|\d{4}-\d{2}-\d{2}))?(?:\s+at\s+(\d{1,2}:\d{2}))?",
            low,
        )
        if match:
            return _one(self.refresh(self._day(match.group(1)), _clock(match.group(2))))
        return self._preference(text)

    def _avoid(self, what: str) -> Reply | None:
        """A stretch, a liking or a place: three things people say in the same words."""
        if (extent := self._where(what.lower())) is not None:
            return _one(self.around(*extent))
        match = re.fullmatch(
            r"(sun|hills|dark|darkness)"
            r"(?:\s+(?:when|if)\s+(?:it'?s|it is)\s+(cool|cold|hot|warm))?",
            what.lower(),
        )
        if match:
            return self._feeling(match.group(1), match.group(2), -1.0)
        # Not a name, and what it means is a judgement: the model's, when there is one.
        return None if _names_no_place(what) else _one(self.avoid(what))

    # --- one resolver per operation --------------------------------------------

    def lock(self, start_m: float, end_m: float) -> Proposal:
        return Proposal(
            operation="lock",
            line=self.line,
            start_m=start_m,
            end_m=end_m,
            summary=f"Lock {self._stretch(start_m, end_m)}: no reroute will move it.",
        )

    def unlock(self, start_m: float, end_m: float) -> Proposal:
        held = [k for k in self.plan.request.locked if k.holds(start_m, end_m)]
        if not held:
            raise CannotDo(f"Nothing is locked in {self._stretch(start_m, end_m)}.")
        return Proposal(
            operation="unlock",
            line=self.line,
            start_m=start_m,
            end_m=end_m,
            summary=f"Unlock {self._stretch(start_m, end_m)}: the planner may move it again.",
        )

    def choose(self, option: str, start_m: float, end_m: float) -> Proposal:
        """`A` is the line the plan runs; `B` onward are the others, in order.

        The letter means what the runner can see: the lines the map is showing for this
        stretch, else the ones the sheet prints. Only with neither is the router asked. `2B` is
        the B of the second try, which is what the sheet and the map call a line passed over.
        """
        asked = re.fullmatch(r"(\d*)([A-Z]).*", option.strip().upper())
        tried, letter = (asked[1], asked[2]) if asked else ("", "")
        if letter == "A":
            held = self.lock(start_m, end_m)
            return held.model_copy(
                update={"summary": f"A is the line the plan already runs. {held.summary}"}
            )
        if tried:
            found = self._stored_offers(start_m, end_m, int(tried))
        else:
            found = self._shown_offers(start_m, end_m) or self._stored_offers(start_m, end_m)
            found = found or self._router_offers(start_m, end_m)
        chosen = next((offer for offer in found if offer.option == letter), None)
        if chosen is None:
            listed = self._listed_here(int(tried), letter, start_m, end_m) if tried else None
            if listed is not None and listed.since == "taken":
                raise CannotDo(f"{tried}{letter} is the way the line runs there now.")
            if listed is not None and listed.against is not None:
                raise CannotDo(f"{tried}{letter} is not offered: {listed.against}.")
            if listed is not None:
                whose = "is a way from an earlier line of this plan, and "
                raise CannotDo(
                    f"{tried}{letter} {whose if listed.since == 'earlier' else ''}does not fit the "
                    "line as it is now, so it cannot be put in."
                )
            have = ", ".join(offer.option for offer in found)
            raise CannotDo(
                f"There is no {tried}{letter} for {self._stretch(start_m, end_m)}: "
                + (f"the other lines there are {have}." if have else "no other line was found.")
            )
        return self._use(chosen, f"Use {tried}{letter} for {self._stretch(start_m, end_m)}")

    def around(self, start_m: float, end_m: float) -> Proposal:
        """The first other line that leaves the whole stretch out: "avoid segment 14".

        An avoid area over the stretch would do it too, and would also redraw the rest of the
        line. This is the smaller change, and the one the map can show before it is made.
        """

        def clears(offers: list[Offer]) -> list[Offer]:
            return [o for o in offers if o.start_m <= start_m + 1 and o.end_m >= end_m - 1]

        known = [*self._shown_offers(start_m, end_m), *self._stored_offers(start_m, end_m)]
        found = clears(known) or clears(self._router_offers(start_m, end_m))
        # One that keeps every point asked for before one that does not.
        found.sort(key=lambda offer: offer.against is not None)
        where = self._stretch(start_m, end_m)
        if not found:
            raise CannotDo(f"No other line past {where} was found, so the plan cannot avoid it.")
        return self._use(found[0], f"Go around {where} by {found[0].option}")

    def _use(self, chosen: Offer, what: str) -> Proposal:
        begins, ends = chosen.start_m / 1000, chosen.end_m / 1000
        # A spur leaves the line and joins it at one place.
        spur = f"{begins:.2f}" == f"{ends:.2f}"
        where = f"goes off and back at km {begins:.2f}" if spur else None
        return Proposal(
            operation="choose",
            line=self.line,
            start_m=chosen.start_m,
            end_m=chosen.end_m,
            points=chosen.points,
            summary=(
                f"{what}: {where or f'replaces km {begins:.2f} to {ends:.2f}'} "
                f"({chosen.length_delta_m:+.0f} m), locks it and re-scores the plan. "
                f"{chosen.says}."
            ),
        )

    def _router_offers(self, start_m: float, end_m: float) -> list[Offer]:
        if self.offers is None:
            raise CannotDo("Choosing another line needs a router, and none is available here.")
        return self.offers(start_m, end_m)

    def _shown_offers(self, start_m: float, end_m: float) -> list[Offer]:
        """The lettered lines the map is showing for this stretch, while they are current."""
        shown = self.shown
        if shown is None or shown.end_m <= start_m or shown.start_m >= end_m:
            return []
        if shown.line != self.line:
            return []
        return [
            Offer(
                **o.model_dump(include=_OFFER),
                says="; ".join([f"It {o.verdict}", *o.changes]),
            )
            for o in shown.options
        ]

    def _listed_here(
        self, tried: int, letter: str, start_m: float, end_m: float
    ) -> Alternative | None:
        """The way the sheet lists by this name for this stretch, whether or not it still fits."""
        return next(
            (
                option
                for attempt in (self.plan.attempts[tried - 1 : tried] if tried > 0 else [])
                if attempt.start_m is not None and attempt.end_m is not None
                if attempt.start_m < end_m and attempt.end_m > start_m
                for option in attempt.options
                if option.option == letter
            ),
            None,
        )

    def _stored_offers(self, start_m: float, end_m: float, tried: int | None = None) -> list[Offer]:
        """The lines the loop passed over here, as the sheet letters them (scope 9).

        The latest attempt wins, being the one the sheet prints for ground tried twice. An
        option is kept as the stretch where it leaves the line, so its two ends are found on
        the line as it is now; one that no longer meets it cannot be spliced in.
        """
        from longrun.core.plan.attempts import way_on

        route = self.plan.route
        out: list[Offer] = []
        for at, attempt in enumerate(self.plan.attempts, 1):
            if tried is not None and at != tried:
                continue
            begins, ends = attempt.start_m, attempt.end_m
            if begins is None or ends is None or begins >= end_m or ends <= start_m:
                continue
            found = []
            for option in attempt.options:
                if option.since == "taken" or option.against is not None:
                    continue
                place = way_on(route, option, begins, ends)
                if place is not None:
                    leaves, joins, more_m = place
                    found.append(
                        Offer(
                            option=option.option,
                            start_m=leaves,
                            end_m=joins,
                            points=option.points,
                            length_delta_m=more_m,
                            says=f"The planner passed it over: {option.difference}",
                        )
                    )
            out = found or out
        return out

    def avoid(self, place: str) -> Proposal:
        name = place.strip(" \"'.")
        if not name:
            raise CannotDo("Say which street or place to stay off.")
        if _names_no_place(name):
            raise CannotDo(
                f"{name!r} is not the name of a street or place, so it cannot be avoided."
            )
        return Proposal(
            operation="avoid",
            place=name,
            summary=f"Stay off {name}: {self._does('off that ground')}.",
        )

    def via(self, place: str) -> Proposal:
        name = place.strip(" \"'.")
        return Proposal(
            operation="via", place=name, summary=f"Go via {name}: {self._does('there')}."
        )

    def _does(self, where: str) -> str:
        """What becomes of a place to go by or to stay off."""
        from longrun.core.plan.edits import has_ends

        if has_ends(self.plan.request):
            return "add it to the plan, draw the line again and re-score it"
        # A line the runner brought is moved by a repair and by nothing here (ADR 0140, 0144).
        return (
            f"add it to the plan. The line is yours, so the next repair takes it {where}: Repair "
            "on the page, or `longrun repair`"
        )

    def reroute(self) -> Proposal:
        self._needs_ends(
            "draw the line again",
            "or have it repaired, which keeps the rest of it: Repair on the page, or "
            "`longrun repair plan.json`",
        )
        return Proposal(
            operation="reroute",
            summary="Draw the whole line again through the plan's points, and re-score it.",
        )

    def refresh(self, day: date_type | None, at: time_type | None) -> Proposal:
        from longrun.core.plan.edits import scored_at

        when = day or self.plan.request.date
        # Named by the start's own day: 00:30 in a window past midnight is the day after the
        # plan's.
        said = when if at is None else scored_at(self.plan, on=when, at=at).date()
        return Proposal(
            operation="refresh",
            date=when,
            start_time=at,
            summary=(
                f"Re-score this line for {said.isoformat()}"
                + (f" at {at:%H:%M}" if at else "")
                + ". The line stays where it is."
            ),
        )

    def preference(self, key: str, value: Any, weight: float | None = None) -> Proposal:
        """A stated entry, validated and floor-checked now, saved only when the runner says.

        The proposal carries **what was said and no more**: `{"cool": 1}` and not the whole of
        `sun`. It may be saved minutes later, after another proposal or an edit in the panel,
        and a whole value read back then would quietly undo that.
        """
        from longrun.core.preferences.floors import FloorViolation
        from longrun.core.preferences.standing import floor_note
        from longrun.core.preferences.store import ProfileError, state_entry

        if key not in type(self.profile).model_fields:
            raise CannotDo(f"There is no preference called {key!r}.")
        try:
            stated = state_entry(self.profile, key, value, weight=weight, on=self.today)
        except (ProfileError, FloorViolation) as exc:
            raise CannotDo(f"That cannot be saved: {exc}.") from exc
        entry, held = getattr(stated, key), getattr(self.profile, key)
        now, was = entry.model_dump(mode="json"), held.model_dump(mode="json")
        shown = _changes(was["value"], now["value"])
        if now["weight"] != was["weight"]:
            shown.append(f"weight {was['weight']:g} -> {now['weight']:g}")
        change = ", ".join(shown) or f"{_text(now['value'])} (as it is, now in your own words)"
        held_back = floor_note(key, entry.value)
        return Proposal(
            operation="preference",
            key=key,
            value=value if isinstance(value, dict) else now["value"],
            weight=weight,
            was=was["value"],
            summary=f"Save to your profile as stated: {key.replace('_', ' ')}: {change}."
            + (f" But {held_back}." if held_back else ""),
        )

    def keep(self, *, place: bool = False) -> Reply:
        """Scope 6.3's "keep that": this plan's own overrides, each a preference to save.

        `place` is whether the words could also mean ground: "keep that" with a stretch selected.
        The preferences come first where there are any, and the answer says how to lock instead.
        Where there are none the stretch is all that is left to mean, so the lock is offered, and
        the answer says that it is one. Either way nothing happens until the runner presses it.
        """
        from longrun.core.preferences.floors import FloorViolation
        from longrun.core.preferences.store import ProfileError, state_overrides

        ground: Proposal | None = None
        if place and self.selection is not None:
            try:
                ground = self.lock(*_extent(self._selected()))
            except CannotDo:  # the line has moved out from under it
                pass
        overrides = self.plan.request.overrides
        try:
            _, kept = state_overrides(self.profile, overrides, on=self.today)
        except (ProfileError, FloorViolation) as exc:
            raise CannotDo(f"What this plan was run with cannot be saved: {exc}.") from exc
        if not kept:
            said = (
                "Your profile already says what this plan was run with"
                if overrides
                else "This plan was run with your profile as it stands"
            )
            if ground is None:
                return Reply(
                    text=f"{said}, so there is no preference to keep. To hold a stretch of the "
                    'line where it is, say "lock segment 14".'
                )
            return Reply(
                text=f"{said}, so there is no preference to keep. The stretch you have selected "
                f"can be held where it is.\n{ground.summary}",
                proposals=[ground],
            )
        found = [self.preference(key, value, weight) for key, (value, weight) in kept.items()]
        what = "a preference" if len(found) == 1 else f"{len(found)} preferences"
        lines = [
            f"This plan was run with {what} for this run only. What you save here holds for every "
            "plan after it."
        ]
        if len(found) == 1:
            lines.append(found[0].summary)
        if ground is not None:
            assert ground.start_m is not None and ground.end_m is not None
            where = self._stretch(ground.start_m, ground.end_m)
            lines.append(f'To hold {where} where it is instead, say "lock this".')
        return Reply(text="\n".join(lines), proposals=found)

    def _preference(self, text: str) -> Reply | None:
        low = text.lower()
        # "set water gap to 60", or with the "to" left out when a number says where it was.
        match = re.fullmatch(
            r"set (?:my )?([a-z_. ]+?)(?:\s+to\s+|\s*=\s*)(\S.*)", low
        ) or re.fullmatch(r"set (?:my )?([a-z_. ]+?)\s+([-+.]?\d.*)", low)
        if match:
            named = re.sub(r"[_.]+", " ", match.group(1)).strip()
            dotted = _AXES.get(named) or _AXES.get(named.removesuffix(" tolerance"))
            if dotted is None:
                known = match.group(1).strip().replace(" ", "_")
                dotted = known if known in type(self.profile).model_fields else None
            if dotted is None:
                return None
            key, _, part = dotted.partition(".")
            value = _value(match.group(2).strip(), dotted)
            return _one(self.preference(key, {part: value} if part else value))
        for verb, weight in _FEELING:
            match = re.fullmatch(
                rf"i(?:'m| am)?\s*(?:{verb})\s+(?:the )?"
                r"(sun|hills|dark|darkness|dirt|trails?|pavement|paved roads?)"
                r"(?:\s+(?:when|if)\s+(?:it'?s|it is)\s+(cool|cold|hot|warm))?",
                low,
            )
            if match:
                return self._feeling(match.group(1), match.group(2), weight)
        return None

    def _feeling(self, subject: str, when: str | None, weight: float) -> Reply | None:
        if subject == "sun":
            cool, hot = {"cool": weight}, {"hot": weight}
            parts = cool if when in {"cool", "cold"} else hot if when else {**cool, **hot}
            return _one(self.preference("sun", parts))
        if when is not None:
            return None
        if subject == "hills":
            return _one(self.preference("grade", {"hills": weight}))
        if subject in {"dark", "darkness"}:
            return _one(self.preference("darkness_tolerance", weight >= 0))
        if weight <= 0:
            return None
        return _one(self.preference("surface", "dirt" if subject[0] in "dt" else "paved"))

    # --- places on the line ----------------------------------------------------

    def _where(self, text: str) -> tuple[float, float] | None:
        """`segment 14`, `segments 3 to 6`, `km 2 to 3.5`, `miles 1-2` or `this`."""
        text = text.strip()
        if match := re.fullmatch(_SEG, text):
            return _extent(self._segments(match.group(1), match.group(2)))
        for pattern, metres in ((_range(_KM), 1000.0), (_range(_MI), 1609.344)):
            if match := re.fullmatch(pattern, text):
                low, high = (float(g) * metres for g in match.groups() if g is not None)
                return self.stretch(low, high)
        if re.fullmatch(_THIS_ONE, text):
            return _extent(self._selected())
        return None

    def stretch(self, start_m: float, end_m: float) -> tuple[float, float]:
        total = self.plan.route.length_m
        if end_m <= start_m or start_m >= total:
            raise CannotDo(
                f"{start_m / 1000:.2f} to {end_m / 1000:.2f} km is not a stretch of this "
                f"{total / 1000:.2f} km plan."
            )
        return start_m, min(end_m, total)

    def _segments(self, first: str, last: str | None = None) -> list[Segment]:
        begin, end = find_segment(self.plan, first), find_segment(self.plan, last or first)
        if begin is None or end is None:
            raise CannotDo(
                f"This plan has no segment {last if begin is not None else first}; its "
                f"{len(self.plan.segments)} segments are numbered from 0."
            )
        if end.index < begin.index:
            raise CannotDo(
                f"Segments {first} to {last} run backwards; say segments {last} to {first}."
            )
        return [s for s in self.plan.segments if begin.index <= s.index <= end.index]

    def _selected(self) -> list[Segment]:
        chosen = self.selection
        if chosen is None:
            raise CannotDo("Click a segment on the map first, or name one: segment 14.")
        found = [
            s
            for s in self.plan.segments
            if s.cum_start_m < chosen.end_m and s.cum_start_m + s.length_m > chosen.start_m
        ]
        if not found:
            raise CannotDo("What is selected is not on this plan any more; click it again.")
        return found

    def _stretch(self, start_m: float, end_m: float) -> str:
        for segment in self.plan.segments:
            if (
                abs(segment.cum_start_m - start_m) < 1
                and abs(segment.cum_start_m + segment.length_m - end_m) < 1
            ):
                return segment.id
        return f"km {start_m / 1000:.2f} to {end_m / 1000:.2f}"

    def _needs_ends(self, what: str, instead: str) -> None:
        from longrun.core.plan.edits import OWN_LINE

        request = self.plan.request
        if request.start is None or request.end is None:
            raise CannotDo(
                f"I cannot {what}: {OWN_LINE}. Ask for another way past a stretch of it instead, "
                f"{instead}."
            )

    def _day(self, word: str | None) -> date_type | None:
        from datetime import timedelta

        if word is None:
            return None
        if word in {"today", "tomorrow"}:
            return self.today + timedelta(days=word == "tomorrow")
        try:
            return date_type.fromisoformat(word)
        except ValueError:
            raise CannotDo(f"{word} is not a date.") from None


# --- the model ------------------------------------------------------------------


def _ask_model(said: str, reader: _Reader, history: Sequence[Turn], budget: Budget | None) -> Reply:
    from longrun.core.models.context import Budget as PlanBudget

    budget = budget or PlanBudget(model_calls_max=MODEL_CALLS_PER_MESSAGE)
    agent = build_agent(MessageReading, prompts.CHAT)
    reading = ask(agent, _prompt(said, reader, history), budget=budget)
    if reading is None:
        return Reply(
            text=f"The model did not answer, so nothing was read.\n\n{HELP}", read_by="none"
        )
    text = [reading.reply.strip()]
    proposals: list[Proposal] = []
    for operation in reading.operations:
        try:
            if operation.operation == "keep":
                kept = reader.keep()
                text.append(kept.text)
                proposals += kept.proposals
                continue
            found = _resolve(operation, reader, budget)
        except CannotDo as exc:
            text.append(str(exc))
            continue
        if found is not None:
            proposals.append(found)
    return Reply(text="\n".join(t for t in text if t), proposals=proposals, read_by="model")


def _resolve(read: ReadOperation, reader: _Reader, budget: Budget) -> Proposal | None:
    """The model's operation through the resolvers the exact forms use."""
    if read.operation == "avoid" and read.place:
        named = re.fullmatch(_SEG, read.place.replace("`", "").strip().lower())
        if named:
            return reader.around(*_extent(reader._segments(named.group(1), named.group(2))))
        return reader.avoid(read.place)
    if read.operation == "via":
        return reader.via(read.place or "")
    if read.operation == "reroute":
        return reader.reroute()
    if read.operation == "refresh":
        return reader.refresh(read.date, _clock(read.start_time))
    if read.operation == "preference":
        from longrun.agent.profile_updates import propose

        update = propose(read.statement or "", reader.profile, budget=budget)
        if update is None:
            raise CannotDo("I could not turn that into a preference, so nothing is proposed.")
        value = update.value
        if isinstance(value, dict):
            # The call site may answer with the whole axis; what it changed is what was said.
            held = getattr(reader.profile, update.axis).value.model_dump()
            value = {k: v for k, v in value.items() if v != held.get(k)} or value
        return reader.preference(update.axis, value, getattr(update, "weight", None))

    if read.operation == "avoid" and read.segment is None and read.from_km is None:
        if reader.selection is None:
            raise CannotDo("Say which street or place to stay off.")
    if read.segment is not None:
        last = None if read.last_segment is None else str(read.last_segment)
        extent = _extent(reader._segments(str(read.segment), last))
    elif read.from_km is not None and read.to_km is not None:
        extent = reader.stretch(read.from_km * 1000, read.to_km * 1000)
    else:
        extent = _extent(reader._selected())
    if read.operation == "avoid":
        return reader.around(*extent)
    if read.operation == "choose":
        return reader.choose(read.option or "B", *extent)
    return reader.lock(*extent) if read.operation == "lock" else reader.unlock(*extent)


def _prompt(said: str, reader: _Reader, history: Sequence[Turn]) -> str:
    plan = reader.plan
    flags = [f for r in plan.results for f in r.flags]
    flags.sort(key=lambda f: (int(f.tier), -int(f.kind), -f.severity, f.segment_id))
    lines = ["<<<PLAN", *explain_plan(plan), "", f"{len(plan.segments)} segments, from 0."]
    lines += [
        f"{f.segment_id} {f.scorer} {f.kind.name.lower()} {f.tier.name.lower()}: "
        f"{f.detail or f.reason_code}"
        for f in flags[:_DIGEST_FLAGS]
    ]
    if len(flags) > _DIGEST_FLAGS:
        lines.append(f"... and {len(flags) - _DIGEST_FLAGS} more flags")
    lines.append("PLAN>>>")
    if reader.selection is not None:
        try:
            ids = ", ".join(s.id for s in reader._selected()[:10])
            lines.append(f"Selected on the map: {ids}")
        except CannotDo:  # a selection the line has moved out from under
            pass
    lines.append(f"Today is {reader.today.isoformat()}.")
    lines += [f"{turn.who}: {turn.text}" for turn in list(history)[-MAX_TURNS:]]
    lines.append(f"runner: {said}")
    return "\n".join(lines)


# --- doing it ---------------------------------------------------------------------


def apply(proposal: Proposal, path: Path, settings: ToolSettings, report: Any) -> Plan:
    """Run one accepted proposal on the stored plan at `path`.

    Through `agent.edits` and nothing else, so a sentence and a click cannot do different
    things. Raises `CannotDo` for a proposal missing what its operation needs - a client sends
    these back, and what arrives is checked rather than trusted.
    """
    from longrun.agent import edits
    from longrun.core.models.geometry import LatLon
    from longrun.core.plan.edits import (
        has_ends,
        how_to_pass,
        insert_via,
        lock_range,
        on_line,
        scored_at,
        told_of,
        unlock_range,
    )

    op = proposal.operation
    if op == "preference":
        raise CannotDo("a preference is saved to the profile, not applied to a plan")
    if proposal.line is not None:
        from longrun.core.plan.alternatives import line_digest

        if proposal.line != line_digest(edits.load_plan(path).route):
            raise CannotDo("the line has changed since this was proposed; ask again")
    if op == "refresh":
        stored = edits.load_plan(path)
        start_at = scored_at(stored, on=proposal.date, at=proposal.start_time)
        return edits.refresh(path, start_at, settings, report)
    if op == "reroute":
        return edits.reroute(path, settings, report)
    if op == "avoid":
        name = _given(proposal.place, "avoid", "a name")
        if not has_ends(edits.load_plan(path).request):
            return edits.stay_off(path, name, settings, report)

        def with_name(plan: Plan) -> tuple[Plan, str]:
            names = [*plan.request.avoid_names]
            if name not in names:
                names.append(name)
            return edits.with_request(plan, avoid_names=names), f"staying off {name}"

        return edits.reroute(path, settings, report, change=with_name, must_honour=[name])
    if op == "via":
        point, looked_up, called = _place(_given(proposal.place, "via", "a place"), path, settings)

        def with_via(plan: Plan) -> tuple[Plan, str]:
            via, index = insert_via(plan.request.via, point, plan.route)
            plan = told_of(edits.with_request(plan, via=via), looked_up)
            where = f", {called}" if called else ""
            said = f"via {index + 1} of {len(via)}{where}"
            if not has_ends(plan.request):
                said += f"; the line runs where it did, and {how_to_pass(plan.request, path)}"
            return plan, said

        if not has_ends(edits.load_plan(path).request):
            return edits.edit_request(path, with_via, report)
        return edits.reroute(path, settings, report, change=with_via)

    start_m = _given(proposal.start_m, op, "a stretch")
    end_m = _given(proposal.end_m, op, "a stretch")
    if end_m <= start_m:
        raise CannotDo("a range must have positive length")
    if op != "unlock":
        start_m, end_m = on_line(edits.load_plan(path).route, start_m, end_m)
    if op == "choose":
        if len(proposal.points) < 2:
            raise CannotDo("choose needs the line to use instead")
        points = [LatLon(lat=lat, lon=lon) for lat, lon in proposal.points]
        return edits.choose(path, start_m, end_m, points, settings, report)

    def change(plan: Plan) -> tuple[Plan, str]:
        if op == "lock":
            locked = lock_range(plan.request.locked, start_m, end_m, "locked in chat")
            note = f"locked {start_m:.0f}-{end_m:.0f} m"
        else:
            locked, freed = unlock_range(
                plan.request.locked, start_m, end_m, source="user" if proposal.mine else None
            )
            note = f"released {len(freed)} lock(s) in {start_m:.0f}-{end_m:.0f} m"
        return edits.with_request(plan, locked=locked), note

    return edits.edit_request(path, change, report)


def router_offers(path: Path, settings: ToolSettings) -> Offers:
    """`Offers` from the live router, lettered as `longrun edit alternatives` letters them.

    The lines only, unscored: scoring each takes a full pass, and a message is answered while
    somebody waits. The map's own alternatives and `plan_alternatives` carry the deltas.
    """
    from longrun.agent.edits import load_plan, open_router
    from longrun.alternatives import lines_past
    from longrun.core.data.cache import CacheMiss
    from longrun.core.routing.base import NoRouteError, RouterUnavailable

    def offers(start_m: float, end_m: float) -> list[Offer]:
        plan = load_plan(path)
        points = plan.route.points
        try:
            with open_router([points[0], points[-1]], plan, settings, lambda _: None) as opened:
                router, cache, budget = opened
                lines = lines_past(
                    plan,
                    start_m,
                    end_m,
                    router,
                    root=settings.root,
                    cache=cache,
                    budget=budget,
                    offline=settings.offline,
                )
        except RouterUnavailable as exc:
            raise CannotDo(f"The router could not be asked for another line: {exc}.") from exc
        except NoRouteError as exc:
            raise CannotDo(
                "The router does not know the ground the line is on, so it cannot say whether "
                f"there is another way: {exc}."
            ) from exc
        except CacheMiss as exc:
            raise CannotDo(
                "The router cannot be asked for another line offline, and none is recorded for "
                "that stretch."
            ) from exc
        return [
            Offer(
                option=chr(ord("B") + i),
                start_m=line.start_m,
                end_m=line.end_m,
                points=line.points,
                length_delta_m=_length(line.points) - (line.end_m - line.start_m),
                against=line.against,
                says=f"It goes against what you asked for: {line.against}. {_UNSCORED}"
                if line.against
                else _UNSCORED,
            )
            for i, line in enumerate(lines)
        ]

    return offers


def _length(points: Sequence[tuple[float, float]]) -> float:
    from longrun.core.geo.gpx import normalize

    return normalize([(lat, lon, None) for lat, lon in points])[-1].cum_dist_m


def _place(
    text: str, path: Path, settings: ToolSettings
) -> tuple[LatLon, list[CoverageEntry], str | None]:
    """A via as `lat,lon`, or a name looked up the way a sentence's places are; what the plan
    should say of the lookup, and what the name was taken for."""
    from longrun.agent.edits import load_plan
    from longrun.core.data.geocode import geocode, to_latlon
    from longrun.core.data.street_names import spelled
    from longrun.core.models.context import Budget
    from longrun.core.models.geometry import LatLon
    from longrun.core.routing.avoid import GROUNDS
    from longrun.runtime import runners_cache

    if match := re.fullmatch(r"\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*", text):
        return LatLon(lat=float(match.group(1)), lon=float(match.group(2))), [], None

    class Lookups:
        def __init__(self, cache: Any) -> None:
            self.cache = cache
            self.budget = Budget()

    route = load_plan(path).route
    reach_m = max(route.length_m, 5000.0)

    def away(place: Place) -> float:
        return min(haversine_m(place.lat, place.lon, p.lat, p.lon) for p in route.points)

    def titled(place: Place) -> str:
        return place.name.partition(",")[0].strip()

    def at_door(place: Place) -> bool:
        # "One Beacon, 1, Beacon Street, Boston": what is in the house may come before its number.
        parts = place.name.split(", ")
        doors = (f"{number} {street}" for number, street in pairwise(parts) if number[:1].isdigit())
        return wanted in map(spelled, doors)

    def named(place: Place) -> bool:
        return wanted == spelled(titled(place)) or at_door(place)

    def surely(place: Place) -> bool:
        """What nothing of the same name elsewhere is put before: a station is called after a
        place somewhere else as often as not, and a door is a door."""
        return at_door(place) or (named(place) and place.kind in _STATIONS)

    # The nearest of the matches, because there is a Union Station in every other city. A via that
    # is still far off would draw a line across the state rather than fail.
    #
    # Round the route first: of a name every city has, the first five in the world may all be
    # somewhere else. What is found there may only have the name in it, as the bridge to Oakland
    # has, or be a restaurant called after the Golden Gate. So a town or a piece of ground that is
    # called just that comes before either, wherever it is; and of what is called that and more,
    # only a park or the like will do.
    wanted = spelled(text.partition(",")[0])
    with runners_cache(settings.cache_path, offline=settings.offline, root=settings.root) as cache:
        round_it = geocode(text, Lookups(cache), viewbox=_box_round(route.points, reach_m))
        here = sorted((p for p in round_it.places if away(p) <= reach_m), key=away)
        ground = [p for p in round_it.places if p in here and p.category in GROUNDS]
        found = round_it
        used = next((p for p in here if p in ground and named(p)), None) or next(
            (p for p in here if surely(p)), None
        )
        if used is None:
            found = geocode(text, Lookups(cache))
            used = min(found.places, key=away, default=None)
            if used is None or away(used) > reach_m:
                everywhere = [*found.places, *round_it.places]
                elsewhere = any(named(p) and p.category in GROUNDS for p in everywhere)
                town = any(named(p) and p.kind in _TOWNS for p in found.places)
                nearby = [p for p in here if named(p)] if not elsewhere else []
                if not (town or found.failed):
                    # In the geocoder's own order, the best known first.
                    nearby += [p for p in ground if spelled(titled(p)).startswith(f"{wanted} ")]
                if nearby:
                    used, found = nearby[0], round_it
    if used is None:
        raise CannotDo(f"{text!r} could not be found: {found.reason or 'no match'}.")
    if away(used) > reach_m:
        words = set(wanted.split())
        like = [p for p in (*ground, *here) if words < set(spelled(titled(p)).split())]
        said = f", but there is {titled(like[0])!r}; give that name to go there" if like else ""
        raise CannotDo(
            f"The nearest {text!r} that was found is {away(used) / 1000:,.0f} km from "
            f"this route{said}."
        )
    return to_latlon(used), [found.coverage(used.name)], used.name


#: `Place.kind` of somewhere people live, which a runner who gives its name means.
_TOWNS = frozenset(
    "administrative city town village hamlet suburb municipality county state".split()
)


#: And of where a train stops.
_STATIONS = frozenset({"station", "halt"})


def _box_round(points: Sequence[RoutePoint], reach_m: float) -> tuple[float, ...]:
    """(west, south, east, north) of the line and `reach_m` round it, outward to a tenth of a
    degree, so that a line drawn a little otherwise asks the same."""
    lats, lons = [p.lat for p in points], [p.lon for p in points]
    up = reach_m / 111_000
    across = up / max(cos(radians(max(map(abs, lats)))), 0.1)
    low = [floor(v * 10) / 10 for v in (min(lons) - across, min(lats) - up)]
    return (*low, *(ceil(v * 10) / 10 for v in (max(lons) + across, max(lats) + up)))


# --- small things -------------------------------------------------------------------


def _one(proposal: Proposal) -> Reply:
    return Reply(text=proposal.summary, proposals=[proposal])


def _extent(segments: Sequence[Segment]) -> tuple[float, float]:
    return segments[0].cum_start_m, segments[-1].cum_start_m + segments[-1].length_m


def _given[T](value: T | None, operation: str, what: str) -> T:
    if value is None:
        raise CannotDo(f"{operation} needs {what}")
    return value


def _clock(text: str | None) -> time_type | None:
    if not text:
        return None
    try:
        return datetime.strptime(text, "%H:%M").time()
    except ValueError:
        raise CannotDo(f"{text} is not a time of day.") from None


def _names_no_place(what: str) -> bool:
    """Whether "avoid X" was about a kind of ground rather than somewhere with a name."""
    if re.search(rf"\b{_ID}", what, re.I):
        return True  # "s00014 and s00020": segments, whatever else is said of them
    if re.search(r"\d", what):
        return False  # "Highway 40"
    words = [w for w in re.findall(r"[a-z']+", what.lower()) if w not in {"the", "a", "any"}]
    if len(words) == 1 and words[0] in _ONE_OF_A_KIND:
        return True
    # "the busy road" is a kind; "Main Street", and "main street" with no "the", is a name.
    if (
        what == what.lower()
        and what != "main street"
        and words
        and words[-1] in _ONE_OF_A_KIND
        and all(w in _KINDS_OF_GROUND or w in _WHAT_SORT for w in words[:-1])
    ):
        return True
    return any(w in _KINDS_OF_GROUND for w in words) and all(
        w in _KINDS_OF_GROUND or w in _WHAT_SORT for w in words
    )


def _each(words: str, times: float) -> dict[str, float]:
    return dict.fromkeys(words.split(","), times)


_MINUTES = _each("min,mins,minute,minutes", 1) | _each("h,hr,hrs,hour,hours", 60)
_PERCENT = _each("%,percent,per cent,pct", 1)

#: What each axis may be given in, as a multiple of what it is stored in. An axis that is not
#: here has no unit, and a unit that is not here is refused: "2 gallons" read as 2 ml is a
#: runner whose plan has them carrying nothing.
_UNITS: dict[str, dict[str, float]] = {
    "water_gap_max_min": _MINUTES,
    "toilet_gap_max_min": _MINUTES,
    "carry_capacity_ml": _each("ml,millilitre,millilitres,milliliter,milliliters", 1)
    | _each("l,litre,litres,liter,liters", 1000)
    | _each("oz,fl oz,ounce,ounces,fluid ounces", 29.5735),
    "detour_tolerance_pct": _PERCENT,
    "grade.max_climb_pct": _PERCENT,
    "grade.max_descent_pct": _PERCENT,
    "sun.pivot_c": _each("c,\N{DEGREE SIGN}c,celsius,degrees,degrees c,degrees celsius", 1),
    "stops_tolerance": _each("per km,a km,/km,per kilometre,per kilometer", 1)
    | _each("per mile,a mile,/mi,/mile", 1 / 1.609344),
}


def _value(text: str, dotted: str) -> Any:
    """What followed "set X to": a number in the axis's own unit, a yes or no, or a word."""
    if text in {"yes", "true", "on"}:
        return True
    if text in {"no", "false", "off"}:
        return False
    match = re.fullmatch(r"([-+]?(?:\d+(?:\.\d+)?|\.\d+))\s*(.*)", text)
    if match is None:
        return text
    number, unit = float(match.group(1)), match.group(2).strip(" .")
    known = _UNITS.get(dotted, {})
    if unit and unit not in known:
        named = dotted.replace("_", " ").replace(".", " ")
        # One spelling of each, the way the list was written.
        kinds = {times: name for name, times in reversed(known.items())}
        raise CannotDo(
            f"I do not know {unit!r} for {named}: "
            + (
                f"say it in {' or '.join(reversed(kinds.values()))}."
                if kinds
                else "it has no unit."
            )
        )
    number = round(number * known.get(unit, 1.0), 2)
    return int(number) if number == int(number) else number


def _changes(was: Any, now: Any) -> list[str]:
    if isinstance(was, dict) and isinstance(now, dict):
        return [
            f"{part.replace('_', ' ')} {_text(was.get(part))} -> {_text(value)}"
            for part, value in now.items()
            if was.get(part) != value
        ]
    return [] if was == now else [f"{_text(was)} -> {_text(now)}"]


def _text(value: Any) -> str:
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return f"{value:g}"
    if isinstance(value, dict):
        return ", ".join(f"{k.replace('_', ' ')} {_text(v)}" for k, v in value.items())
    return str(value)


__all__ = [
    "HELP",
    "MAX_MESSAGE_CHARS",
    "MODEL_CALLS_PER_MESSAGE",
    "CannotDo",
    "MessageReading",
    "Offer",
    "Proposal",
    "ReadOperation",
    "Reply",
    "Selection",
    "Turn",
    "apply",
    "no_model_note",
    "read_message",
    "router_offers",
]
