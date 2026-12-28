"""Scope 9's explicit warnings: what a runner has to be told before they trust a plan.

`Plan.warnings` was declared in M1, rendered on both sheets and in the UI, and written by
nothing until M34. Both facts were in the plan all along - an untagged way as a `None` in
`surface_profile`, an unread jurisdiction as a line among forty in the coverage manifest -
and neither is one a runner finds by reading either.

The pacing extrapolation warning is the third the scope names; the pacing model writes that
one itself, in `Plan.pacing_caveats`.

**What goes here and what stays a note** (ADR 0117). A plan writes down much of how it was made,
in `Manifest.degradation`: a photo nobody looked at, a detour set aside for time. Four of them were
no such thing. A street the runner named and the planner did not find, a preference it refused,
a length it could not draw and a map it did not have were each one phrase at the end of the
manifest, which the web page never showed. So a note is a warning when the runner **asked for
something and did not get it**, or when it says that **something they rely on was not read**
(`runner_must_know`). A check that failed is one as well (`failed_checks`). Every surface shows the
warnings; the notes are for whoever wants to know how the plan came about.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import TYPE_CHECKING

from longrun.core.models.coverage import CoverageEntry, CoverageManifest, name_and_id
from longrun.core.models.geometry import Route, RoutePoint, Segment
from longrun.core.models.measurement import Flag, FlagKind, ScorerResult
from longrun.core.models.routing import FERRY_SIGN, Cue, CueSheet
from longrun.core.plan.attempts import CUT_SHORT_SAID, cut_short
from longrun.core.plan.lengths import SHUT_SCORERS
from longrun.core.plan.opening import SHUT_THEN_SAID, TIDE_THEN_SAID
from longrun.core.plan.unverified import gate_rows, sentences, unverified
from longrun.core.scorers.closures import closed_on_line
from longrun.core.scorers.transit import away_said

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.context import ScorerContext
    from longrun.core.models.plan import Plan
    from longrun.core.models.verification import CheckResult, VerifyReport

#: What each jurisdiction-scoped source would have told the runner, in a reader's words.
_ASKED: dict[str, str] = {
    "closures": "road and path closures",
    "trail_status": "trail conditions",
    "access_hours": "opening hours",
}

#: How a request's reading of a clock time as the next day is worded, and found again.
_NEXT_DAY = "is not after the start, so it was taken as"

#: Jurisdictions named before the rest are counted. The coverage section lists them all.
_NAMED = 4

#: Places a failed check is said by, before the rest are counted.
_PLACES = 6


def next_day(arrive_by: datetime) -> str:
    """A limit given as a clock that is before the start: which day it was read as."""
    return f"arrive by {arrive_by:%H:%M} {_NEXT_DAY} {arrive_by:%Y-%m-%d}, the next day"


def less_checked(scorers: Sequence[str], *, edited: bool) -> str:
    """What a new line or a new day lost of what was known (`evidence.unanswered`)."""
    than = "on this line than on the one it replaced" if edited else "this time than before"
    return (
        f"Less was checked {than}: {', '.join(name.replace('_', ' ') for name in scorers)}. A flag "
        f"that went from there may still be true."
    )


def said_of_the_start(warnings: Sequence[str]) -> list[str]:
    """What a stored plan says of how its request was read. No scoring pass can say it again,
    and it is true for as long as the plan starts when it did."""
    return [text for text in warnings if _NEXT_DAY in text]


def explicit_warnings(
    results: Sequence[ScorerResult],
    segments: Sequence[Segment],
    coverage: CoverageManifest,
    start: datetime | None = None,
) -> list[str]:
    """Everything a runner must be told that no flag can say, because no scorer measured it."""
    return [
        *closed_to_runners(results, segments),
        *private_ends(results, segments),
        *own_gates(results, segments),
        *heat_unread(results, segments, start),
        *past_the_floors(results, segments, start),
        *sun_unread(results, segments),
        *_said_to_be_shut(results),
        *_dry(results),
        *_old(results),
        *sentences(unverified(results, segments)),
        *_sidewalks(results, segments),
        *_lighting(results),
        *_no_board(results),
        *_jurisdictions(coverage, results),
    ]


#: How the line that comes before every other begins. The web page looks for it too.
CLOSED_SAID = "DO NOT RUN THIS LINE AS IT IS."

#: How the one after it begins: a road shut by a record that may not fail a plan.
SHUT_SAID = "This line runs along a road said to be closed"

#: And how the one about heat nobody read does.
HEAT_SAID = "HEAT WAS NOT CHECKED"

#: And how those about ground past a safety floor that is not shut: it may be run, and nobody
#: should without having been told.
TRAFFIC_SAID = "DANGEROUS TRAFFIC:"
HOT_SAID = "DANGEROUS HEAT:"

#: How the one about a run too far from water begins.
WATER_SAID = "A long way without open water:"

#: Stretches closer than this are said as one: a ramp's end between two parts of a motorway.
_ONE_STRETCH_M = 200.0

#: Private ground this long at the most, at the very start or finish, may be the runner's own
#: drive. A hotel's or a block of flats' is as long.
_OWN_DRIVE_M = 200.0

#: How far in from there its pieces may be: a drive, the street, and the path across it.
_DRIVE_WITHIN_M = 400.0
_AT_THE_END_M = 25.0
_PRIVATE = frozenset({"access_private", "foot_private"})

#: How long one of the lines above the distance may be, and how one that was cut ends.
_ONE_LINE = 200
_CUT = " … (in full under Warnings, below)"

#: Shorter than this, kilometres to one place say nothing: "km 0.0 to 0.0".
_IN_METRES_M = 100.0

#: From here on a length is said in kilometres.
_KM_FROM_M = 1000.0


@dataclass(frozen=True)
class _Shut:
    start_m: float
    end_m: float
    codes: frozenset[str]
    why: tuple[str, ...]
    #: Of it, what is shut: the pieces, and not the street between them.
    shut_m: float


#: How the warning about a plan made offline begins. Every other line is only as good as it is.
OFFLINE_SAID = "MADE OFFLINE:"


def closed_first(warnings: Iterable[str]) -> list[str]:
    """Warnings with how old they are first, then closed ground, then a road that is said to
    be shut, then what is shut or under water at that hour, then heat that nobody read, then
    traffic, heat and a dry stretch past a floor, then the checks that failed, whoever added
    theirs last."""
    first = _said_first()

    def place(text: str) -> int:
        return next((at for at, said in enumerate(first) if text.startswith(said)), len(first))

    return sorted(warnings, key=place)


def _said_first() -> tuple[str, ...]:
    return (
        OFFLINE_SAID,
        CLOSED_SAID,
        SHUT_SAID,
        TIDE_THEN_SAID,
        SHUT_THEN_SAID,
        HEAT_SAID,
        TRAFFIC_SAID,
        HOT_SAID,
        WATER_SAID,
        CHECK_SAID,
    )


def in_the_summary(plan: Plan) -> list[str]:
    """What the markdown sheet has above the distance: whatever comes before other warnings.

    The Warnings are the fifteenth heading of the markdown sheet, five hundred lines down. Closed
    ground is said here in full, as read from the results. The others are cut to a line, and the
    whole of each is under Warnings.
    """
    said = [text for text in plan.warnings if text.startswith(_said_first())]
    rest = [_in_a_line(text) for text in said if not text.startswith(CLOSED_SAID)]
    return closed_first([*do_not_run(plan), *dict.fromkeys(rest)])


def _in_a_line(text: str) -> str:
    line = " ".join(text.split())
    if len(line) <= _ONE_LINE:
        return line
    cut = line[: _ONE_LINE - len(_CUT)].rpartition(" ")[0]
    return f"{cut.rstrip(' ,;:.(')}{_CUT}"


def made_offline(ctx: ScorerContext, results: Sequence[ScorerResult] = ()) -> list[str]:
    """What to say, before anything else, of a plan nobody was asked anything for.

    Its sheet read like one made that hour: closures "checked", no alert in force, and nothing to
    say that the answers were a day old (ADR 0116). A replay of a recording says nothing.

    `results` are the plan's. Those brought from an earlier plan are as old as they were there, and
    a refresh of two scorers out of twenty-three does not make the others new.
    """
    from longrun.core.data.offline import answers_span, given_when, is_an_answer, spanning

    brought = [r for r in results if r.carried_from is not None or r.not_renewed is not None]
    old = {r.name: [e.given for e in r.coverage if e.given is not None] for r in brought}
    if not ctx.from_own_cache:
        span = spanning(when for each in old.values() for when in each)
        if span is None:
            return []
        of = ", ".join(name.replace("_", " ") for name, each in old.items() if each)
        return [
            f"{OFFLINE_SAID} in part, from what this machine was told before. What it says of {of} "
            f"was fetched {span} and not asked for again."
        ]
    now = answers_span(given_when(ctx))
    span = spanning([*([now] if now else []), *(when for each in old.values() for when in each)])
    if span is not None:
        said = (
            f"What it says of closures, weather and alerts was fetched {span}, and what has "
            "changed since is not in it."
        )
    elif any(is_an_answer(entry) for result in brought for entry in result.coverage):
        said = (
            "What it says of closures, weather and alerts is from the plan before it, and was not "
            "asked for again."
        )
    else:
        said = "It has no answer about closures, weather or alerts for this day."
    return [f"{OFFLINE_SAID} from what this machine was told before. {said}"]


#: How a refused `--set` begins. It is still refused when the plan is scored again.
REFUSED_SAID = "a preference for this run was refused: "

#: Notes about what the runner asked for, which hold until they ask for something else.
#: The second is how plans stored before ADR 0117 have it.
_ASKED_AND_NOT_GIVEN = (REFUSED_SAID, "per-run override refused: ", "your floor ")
_NAME_NOT_KEPT = (
    " was not honoured",
    "no street near this run is called",
    "no street of that name is within",
    "the line goes further than the names were looked up",
)

#: How a name that several regions have is said (`regions.placing`). The start stays where it was
#: taken to be, whatever is scored again.
SEVERAL_SAID = " is in more than one region, and nothing else asked for says which"

#: How a stop that only has the name of a street is said (`planning.Places`), for as long.
CORNER_SAID = " is the name of no station here"

#: How a name is said that is only a part of the station's that was taken for it.
GUESSED_SAID = " is not the whole name of a station here"

#: How a name is said that stations of two towns have, and one was taken (`planning.Places`).
TWO_STATIONS_SAID = " is the name of more than one station here"

#: How a chosen stretch that does not reach the line is said (`plan.jumps`).
JUMPS_SAID = "The line jumps "

#: Notes about how the line was come by, which hold for as long as it is this line.
_OF_THE_LINE = (
    "the shortest line found through",
    "nothing longer than ",
    "the closest line found is ",
    "the router did not answer, so what one drew",
    "the way round km ",
    "the way at km ",
    "scored as given, not improved",
)
_RUN_TWICE = " of this line is run twice"
_NO_HILLS = " was drawn without your hills preference"

#: How a scoring that ran out of time begins.
STOPPED_SAID = "stopped scoring after "

#: Notes about one scoring, which the next one makes again or has no need to.
_OF_THIS_PASS = (
    "no map",
    "no terrain",
    "a start at ",
    "what you said after earlier runs",
    "not to be compared",
    STOPPED_SAID,
)
_NOT_READ = ("of OSM, parks, transit or water was not scored", " did not answer this time; used ")


def _begins(note: str, starts: tuple[str, ...]) -> bool:
    return note.lower().startswith(tuple(start.lower() for start in starts))


def _of_the_request(note: str) -> bool:
    return (
        _begins(note, _ASKED_AND_NOT_GIVEN)
        or _begins(note, ("avoid ",))
        and any(said in note for said in _NAME_NOT_KEPT)
        or "avoid-by-name lookups were made" in note
        or bool(of_names([note]))
    )


def of_names(warnings: Iterable[str]) -> list[str]:
    """Those that say what a name was taken for, which hold for as long as the run is there."""
    said = (SEVERAL_SAID, CORNER_SAID, GUESSED_SAID, TWO_STATIONS_SAID)
    return [each for each in warnings if any(words in each for words in said)]


def _of_the_line(note: str) -> bool:
    return _begins(note, _OF_THE_LINE) or _RUN_TWICE in note or _NO_HILLS in note


def runner_must_know(note: str) -> bool:
    """Whether a note about how a plan was made is one the runner is misled without."""
    return (
        _of_the_request(note)
        or _of_the_line(note)
        or _begins(note, _OF_THIS_PASS)
        or any(said in note for said in _NOT_READ)
        # Where a place is does not change from one week to the next.
        and not _begins(note, ("nominatim",))
    )


def told_apart(notes: Iterable[str]) -> tuple[list[str], list[str]]:
    """What of a plan's notes is a warning, as a sentence, and what stays a note."""
    told: list[str] = []
    rest: list[str] = []
    for note in notes:
        (told if runner_must_know(note) else rest).append(note)
    return [f"{note[:1].upper()}{note[1:].rstrip('.')}." for note in told], rest


def still_told(warnings: Iterable[str], notes: Iterable[str], *, edited: bool) -> list[str]:
    """What a stored plan's warnings and notes say that another scoring of it cannot find out, and
    is still so: of what was asked for, and of the line where that has not been `edited`.

    The notes as well, for a plan stored while they were all there was.
    """
    return [
        said
        for said in dict.fromkeys([*warnings, *told_apart(notes)[0]])
        if _of_the_request(said) or (not edited and _of_the_line(said))
    ]


#: How a failed check is said, and found again when the checks have been made again.
CHECK_SAID = "Failed check "

#: How the checks nobody could make are said, all in one line.
SKIPPED_SAID = "Checks not made: "

#: Those that are skipped for want of something to read. Of the others, 7, 9 and 10 are skipped when
#: nothing was asked for.
_READ_FOR = (2, 4, 5, 6, 8, 12)

#: How it is said that nobody published a place's closures, which check 6 is skipped for. It is as
#: well where only a state's roads were read (ADR 0120), and then no other warning says so.
_NOBODY = "Nobody checked "

#: Warnings that have said so of some of them, with the reason.
_SKIPPED_FOR = {
    STOPPED_SAID: (5, 8, 12),
    "no map": (2, 5, 8),
    "no terrain": (4,),
    f"{_NOBODY}{_ASKED['closures']}": (6,),
}

#: What `CLOSED_SAID` says with the places: no ground closed to people on foot, and no closure.
_OF_CLOSED_GROUND = (5, 6)
_ILLEGAL_WAYS = 5
_PRIVATE_END = "a private way"

#: What each check of `verify.checks` is for, to somebody who has not read scope 7.9.
_CHECKED = {
    1: "a GPX file other programs can read",
    2: "every point on or beside a way",
    3: "no gaps in the line",
    4: "heights that can be true",
    5: "no ground closed to people on foot",
    6: "no closure in force",
    7: "the distance asked for",
    8: "no dangerous crossing",
    9: "the time limits",
    10: "locked stretches unchanged",
    11: "the places asked for are passed",
    12: "no flood or fire-weather warning",
    13: "off the ground you asked to avoid",
}


#: The checks that fail on a stretch of the line, for which the rounds look for a way round.
_ON_A_STRETCH = (5, 6, 8)


def failed_checks(
    verify: VerifyReport | None, segments: Sequence[Segment], notes: Sequence[str] = ()
) -> list[str]:
    """A sentence for each check that failed, by place where it is about places. `notes` are the
    plan's, which say whether its time ran out before a way round had been looked for enough.

    A plan that failed two of them was "complete" on the terminal, and on the web page nothing
    said that there are checks.
    """
    if verify is None:
        return []
    out = []
    for check in verify.failures:
        at_m, others = found_at(check, segments)
        places = list(dict.fromkeys(f"{at / 1000.0:.1f}" for at in at_m))
        said = [f"at km {_listed(places)}"] if places else []
        said += _first(others)
        said += [check.detail] if check.detail else []
        what = "; ".join(each.rstrip(".") for each in said)
        name = _CHECKED.get(check.number, check.name.replace("_", " "))
        said_of_it = f"{CHECK_SAID}{check.number}, {name}" + (f": {what}." if what else ".")
        if check.number in _ON_A_STRETCH and cut_short(notes):
            said_of_it += f" {CUT_SHORT_SAID[:1].upper()}{CUT_SHORT_SAID[1:]}."
        out.append(said_of_it)
    return out


def found_at(check: CheckResult, segments: Sequence[Segment]) -> tuple[list[float], list[str]]:
    """Where on the line a check failed, in metres, and what it names that is not a segment.

    A segment's id is for the planner to reroute. Nobody can find `s00228` on a road.
    """
    if check.at_m:
        return check.at_m, []
    begins = {segment.id: segment.cum_start_m for segment in segments}
    named = {begins[each] for each in check.offenders if each in begins}
    return sorted(named), [each for each in check.offenders if each not in begins]


def offenders_said(check: CheckResult, segments: Sequence[Segment]) -> list[str]:
    """What a check found, a line each, for the checklist."""
    at_m, others = found_at(check, segments)
    return [*dict.fromkeys(f"at km {at / 1000.0:.2f}" for at in at_m), *others]


def _listed(items: Sequence[str]) -> str:
    more = len(items) - _PLACES
    return ", ".join(items[:_PLACES]) + (f" and {more} more" if more > 0 else "")


def _first(items: Sequence[str]) -> list[str]:
    more = len(items) - _NAMED
    return [*items[:_NAMED], *([f"{more} more like it"] if more > 0 else [])]


def of_the_checks(
    verify: VerifyReport | None,
    segments: Sequence[Segment],
    beside: Sequence[str],
    notes: Sequence[str] = (),
) -> list[str]:
    """What to say of a report's checks that the warnings `beside` it have not said."""
    if verify is None:
        return []
    said_of: tuple[int, ...] = ()
    if any(text.startswith(CLOSED_SAID) for text in beside):
        said_of = _OF_CLOSED_GROUND
    elif any(_PRIVATE_END in text for text in beside):
        # The runner's own drive, most often, and all there is or it would say not to run.
        said_of = (_ILLEGAL_WAYS,)
    left = [check for check in verify.results if check.number not in said_of]
    verify = verify.model_copy(update={"results": left})
    told = {
        number
        for start, numbers in _SKIPPED_FOR.items()
        if any(_begins(text, (start,)) for text in beside)
        for number in numbers
    }
    skipped = [
        f"{check.number}, {_CHECKED[check.number]}"
        for check in verify.results
        if check.status == "skipped"
        and check.number in _READ_FOR
        and check.number not in told
        and not check.undecided  # by place, in `unverified.sentences`
    ]
    unmade = [f"{SKIPPED_SAID}{'; '.join(skipped)}. The checklist says why."] if skipped else []
    return [*failed_checks(verify, segments, notes), *unmade]


def with_failed_checks(plan: Plan) -> Plan:
    """`plan` with its warnings naming the checks its report says failed, and no others."""
    rest = [text for text in plan.warnings if not text.startswith((CHECK_SAID, SKIPPED_SAID))]
    notes = plan.manifest.degradation
    said = closed_first([*of_the_checks(plan.verify, plan.segments, rest, notes), *rest])
    return plan if said == plan.warnings else plan.model_copy(update={"warnings": said})


def closed_to_runners(results: Sequence[ScorerResult], segments: Sequence[Segment]) -> list[str]:
    """What to say, before anything else, where the line is on ground nobody may run on.

    A plan for Phoenix kept 3 km of motorway. Its sheet had that in a list of flags and in the
    tenth section, and the terminal had nothing: the distance and the finish time came first.
    """
    shut = [s for s in _shut(results, segments) if not _own_drive(s, segments)]
    if not shut:
        return []
    named = [
        # Four metres of a path say nothing. What is there is a gate.
        f"a gate at km {(s.start_m + s.end_m) / 2000:.2f}"
        if s.end_m - s.start_m < _IN_METRES_M and all(c.startswith("gate_") for c in s.codes)
        else _place(s.start_m, s.end_m, segments)
        for s in shut[:_NAMED]
    ]
    if len(shut) > _NAMED:
        named.append(f"{len(shut) - _NAMED} more")
    why = "; ".join(list(dict.fromkeys(each for s in shut for each in s.why))[:_NAMED])
    return [
        f"{CLOSED_SAID} Part of it is closed to people on foot: "
        f"{', '.join(named)}. Why: {why.rstrip('.')}."
    ]


def ferries(cues: CueSheet | None) -> list[Cue]:
    """Where the line gets on a boat, by its own turn list.

    By the router's number as well as the word: a plan stored before the word was known has
    "sign 9".
    """
    return [cue for cue in (cues.cues if cues else ()) if cue.sign == FERRY_SIGN]


def by_ferry(cues: CueSheet | None) -> list[str]:
    """What to say, before anything else, of a line that crosses water by ferry.

    A route drawn here takes none. One that was supplied can, and one drawn before that rule
    (ADR 0130). Its water is paced as running, so its length and every time on it are wrong too.
    """
    aboard = ferries(cues)
    if not aboard:
        return []
    named = [
        f"km {cue.cum_dist_m / 1000:.1f}-{(cue.cum_dist_m + cue.distance_m) / 1000:.1f}"
        + (f" ({cue.street_name})" if cue.street_name else "")
        for cue in aboard[:_NAMED]
    ]
    if len(aboard) > _NAMED:
        named.append(f"{len(aboard) - _NAMED} more")
    return [
        f"{CLOSED_SAID} Part of it is a ferry: {', '.join(named)}. The boat is counted as "
        "running, so the distance and every time after it are wrong, and nobody looked up "
        "when it sails."
    ]


def not_by_ferry(verify: VerifyReport | None, cues: CueSheet | None) -> VerifyReport | None:
    """`verify` with the check on ways nobody may run failed where the line is on a boat.

    The layer of ways has no ferries in it, so the scorer that reads them cannot say so.
    """
    aboard = ferries(cues)
    if verify is None or not aboard:
        return verify
    said = [f"ferry: {cue.street_name or 'unnamed'}" for cue in aboard]
    results = [
        check.model_copy(
            update={
                "status": "failed",
                "undecided": False,
                "offenders": [*check.offenders, *said],
                "detail": check.detail if check.status == "failed" else None,
            }
        )
        if check.number == _ILLEGAL_WAYS
        else check
        for check in verify.results
    ]
    return verify.model_copy(update={"results": results})


def do_not_run(plan: Plan) -> list[str]:
    """Why nobody should run this plan's line, from what it holds and not from its warnings: one
    stored before a reason was known has it as well."""
    return [*closed_to_runners(plan.results, plan.segments), *by_ferry(plan.cues)]


def private_ends(results: Sequence[ScorerResult], segments: Sequence[Segment]) -> list[str]:
    """What to say of a short private way the run starts or finishes on.

    It is the runner's own drive more often than not, and "do not run" on every run from home
    is a warning nobody reads when it is about a motorway.
    """
    return [
        f"This run {'starts' if s.start_m <= _AT_THE_END_M else 'ends'} with "
        f"{max(1, round(s.shut_m))} m on {_PRIVATE_END} ({'; '.join(s.why)}). That is "
        "fine if it is yours or you may use it. If not, use the street."
        for s in _shut(results, segments)
        if _own_drive(s, segments)
    ]


def own_gates(results: Sequence[ScorerResult], segments: Sequence[Segment]) -> list[str]:
    """What to say of a gate that is the only way out of where the run begins or ends: it is the
    runner's own more often than not, and no way round it is to be had."""
    length_m = segments[-1].cum_end_m if segments else 0.0
    out = []
    for row in (row for r in results for row in gate_rows(r, "own")):
        begins = row["at_m"] <= length_m / 2.0
        called = f"{row['name']}, " if row["name"] else ""
        out.append(
            f"This run {'starts' if begins else 'ends'} behind a gate that the map says is shut, "
            f"at km {row['at_m'] / 1000:.2f} ({called}{row['tags']}), and the map has no other way "
            f"{'out' if begins else 'in'} near it that is open. That is fine if it is yours "
            "or you may use it."
        )
    return out


def _shut(results: Sequence[ScorerResult], segments: Sequence[Segment]) -> list[_Shut]:
    """The stretches nobody may run on, those near each other as one."""
    extent = {s.id: (s.cum_start_m, s.cum_end_m) for s in segments}
    found = sorted(
        (*span, flag.reason_code, _reason(flag))
        for result in results
        if result.name in SHUT_SCORERS
        for flag in result.flags
        if flag.kind is FlagKind.HARD
        for span in (flag.ground_m or [extent.get(flag.segment_id)])
        if span is not None
    )
    out: list[_Shut] = []
    for start, end, code, why in found:
        if out and start - out[-1].end_m <= _ONE_STRETCH_M:
            last = out.pop()
            shut_m = last.shut_m + max(0.0, end - max(start, last.end_m))
            start, end = last.start_m, max(end, last.end_m)
            codes, whys = last.codes | {code}, tuple(dict.fromkeys([*last.why, why]))
        else:
            codes, whys, shut_m = frozenset({code}), (why,), end - start
        out.append(_Shut(start, end, codes, whys, shut_m))
    return out


def _reason(flag: Flag) -> str:
    why = flag.detail or flag.reason_code.replace("_", " ")
    if flag.measured_for is None:
        return why
    return f"{why.rstrip('.')} (as of {flag.measured_for:%Y-%m-%d %H:%M}, {_NOT[:-1]})"


def _own_drive(shut: _Shut, segments: Sequence[Segment]) -> bool:
    at_an_end = (
        shut.start_m <= _AT_THE_END_M or shut.end_m >= segments[-1].cum_end_m - _AT_THE_END_M
    )
    near = shut.end_m - shut.start_m <= _DRIVE_WITHIN_M
    return at_an_end and near and shut.codes <= _PRIVATE and shut.shut_m <= _OWN_DRIVE_M


def _place(start_m: float, end_m: float, segments: Sequence[Segment]) -> str:
    """A stretch as a runner would find it."""
    long_m = end_m - start_m
    if long_m >= _IN_METRES_M:
        return f"km {start_m / 1000:.1f} to {end_m / 1000:.1f}"
    metres = f"{max(1, round(long_m))} m"
    if start_m <= _AT_THE_END_M:
        return f"the first {metres}"
    if end_m >= segments[-1].cum_end_m - _AT_THE_END_M:
        return f"the last {metres}"
    return f"{metres} at km {start_m / 1000:.1f}"


#: What a heat reading is made without, and says so. Neither is why there is no reading.
_HEAT_DOES_WITHOUT = frozenset({"wind", "shade"})


def heat_unread(
    results: Sequence[ScorerResult], segments: Sequence[Segment], start: datetime | None = None
) -> list[str]:
    """What to say, first and in capitals, where nobody read the heat of a run.

    A loop in Phoenix in July had 708 hard heat flags, and none when it began a quarter of an
    hour later: its last hour had no forecast, and that took the rest with it (ADR 0090). A
    sheet with no heat flag on it reads as a cool day.

    `start` is when the run begins, to tell a reading for another start from an old one for this.
    """
    heat = next((r for r in results if r.name == "heat_stress"), None)
    if heat is None:
        return []
    read = {m.segment_id for m in heat.measurements if m.values.get("wbgt_c") is not None}
    total_m = sum(s.length_m for s in segments)
    unread_m = sum(s.length_m for s in segments if s.id not in read)
    earlier = _earlier_heat(heat, segments)
    if _of_another_start(heat, start) and total_m - unread_m >= _READ_M:
        # Moved to a day no forecast reaches yet, a run kept another start's readings: hot ones
        # headed it as if it were hot, and of cool ones only "not everything" was said. They need
        # not be all of the run, nor all of one day.
        hot = _hard_ground("heat_stress", [_flagged_for(heat, heat.carried_from)], segments)
        then = f"past the safety limit on {hot.long}" if hot else "within the safety limit"
        part = (
            f" on {(total_m - unread_m) / 1000:.1f} of {total_m / 1000:.1f} km"
            if unread_m > 0
            else ""
        )
        rest = (
            " The rest was not read then either, which means unknown, not cool."
            if unread_m > 0
            else ""
        )
        return [
            f"{HEAT_SAID} for this start. What is here was read for "
            f"{heat.carried_from:%Y-%m-%d %H:%M}{part}, when it was {then}{_wbgt(heat)}.{rest}"
            f"{earlier} Look at the forecast before you go."
        ]
    if unread_m <= 0:
        return []
    why = "; ".join(
        dict.fromkeys(
            e.reason
            for e in heat.coverage
            if not e.checked and e.reason and e.kind not in _HEAT_DOES_WITHOUT
        )
    )
    tail = (
        "No heat flag there means unknown, not cool." + earlier + (f" Why: {why}." if why else "")
    )
    if unread_m >= total_m:
        return [f"{HEAT_SAID}: no weather was read for any of this run. {tail}"]
    return [
        f"{HEAT_SAID} on {unread_m / 1000:.1f} of {total_m / 1000:.1f} km: no weather "
        f"was read there. {tail}"
    ]


#: Less of a line than this with a reading on it is a line nobody read.
_READ_M = 50.0


def _of_another_start(heat: ScorerResult, start: datetime | None) -> bool:
    """Whether what is here was read for another start, for want of an answer or of a question."""
    return heat.carried_from != start if start and heat.carried else heat.kept


def _flagged_for(heat: ScorerResult, when: datetime | None) -> ScorerResult:
    """`heat` with the flags of its own reading and those of `when`, and of no other start."""
    flags = [f for f in heat.flags if f.measured_for in (None, when)]
    return heat.model_copy(update={"flags": flags})


def _earlier_heat(heat: ScorerResult, segments: Sequence[Segment]) -> str:
    """What an earlier reading found past the limit, where nobody has looked since."""
    said = []
    since = heat.carried_from
    for when in sorted({f.measured_for for f in heat.flags if f.measured_for} - {since}):
        of_then = heat.model_copy(
            update={"flags": [f for f in heat.flags if f.measured_for == when]}
        )
        if hot := _hard_ground("heat_stress", [of_then], segments):
            long = hot.long.removeprefix("all ")
            said.append(f" For {when:%Y-%m-%d %H:%M} at least {long} was past the safety limit.")
    return "".join(said)


def sun_unread(results: Sequence[ScorerResult], segments: Sequence[Segment]) -> list[str]:
    """What to say where the runner has a weight for sun and nobody could apply it: it is one
    weight when cool and another when hot, and no temperature was read there."""
    sun = next((r for r in results if r.name == "sun_exposure"), None)
    unread_m = sum(end - start for start, end in sun.unread_m.get("cloud_cover", [])) if sun else 0
    if unread_m <= 0:
        return []
    total_m = sum(s.length_m for s in segments)
    where = (
        "any of this run"
        if unread_m >= total_m - 1.0
        else f"{unread_m / 1000:.1f} of the {total_m / 1000:.1f} km"
    )
    return [
        f"Your preference for sun or shade was not applied to {where}: it goes by the "
        "temperature, and none was read there."
    ]


#: Less of a dangerous road than this is a line that ends on it or goes over it, and the crossing is
#: judged on its own. The flag stays; "the last 1 m" at the head of a sheet teaches nobody anything.
_ACROSS_M = 25.0


def past_the_floors(
    results: Sequence[ScorerResult], segments: Sequence[Segment], start: datetime | None = None
) -> list[str]:
    """Roads and heat past a safety floor (scope 6.3), which no check of the ten fails for.

    A run at 33 C of WBGT and a kilometre of four-lane road both had a clean Summary, no warning
    and "7 passed, 0 failed". Only the flags said it, under the tenth heading.
    """
    out = []
    roads = _hard_ground("segment_hostility", results, segments)
    if roads and roads.long_m >= _ACROSS_M:
        of = sorted({f.reason_code.removeprefix("lts_") for f in roads.flags})
        highest = ", the highest there is" if of == ["4"] else ""
        out.append(
            f"{TRAFFIC_SAID} {roads.long} of this run is on roads at level {' and '.join(of)} of "
            f"traffic stress{highest}: {roads.places}."
        )
    # Another start's heat is not this one's (`heat_unread` says so of it).
    heat = [
        _flagged_for(r, start)
        for r in results
        if r.name == "heat_stress" and not _of_another_start(r, start)
    ]
    if hot := _hard_ground("heat_stress", heat, segments):
        out.append(
            f"{HOT_SAID} heat stress past the safety limit on {hot.long}{_wbgt(heat[0])}: "
            f"{hot.places}. Start at a cooler hour or pick another day."
        )
    return out


def _wbgt(heat: ScorerResult) -> str:
    """The most of it that was read, in brackets."""
    read = [
        float(value)
        for measured in heat.measurements
        if isinstance(value := measured.values.get("wbgt_c"), int | float)
    ]
    return f" (WBGT up to {max(read):.1f} C)" if read else ""


@dataclass(frozen=True)
class _HardGround:
    flags: list[Flag]
    long_m: float
    long: str
    places: str


def _hard_ground(
    name: str, results: Sequence[ScorerResult], segments: Sequence[Segment]
) -> _HardGround | None:
    """The ground one scorer flags hard, those pieces near each other as one place."""
    flags = [f for r in results if r.name == name for f in r.flags if f.kind is FlagKind.HARD]
    flagged = {f.segment_id for f in flags}
    ground = [s for s in segments if s.id in flagged]
    if not ground:
        return None
    joined: list[tuple[float, float]] = []
    for segment in ground:
        if joined and segment.cum_start_m - joined[-1][1] <= _ONE_STRETCH_M:
            joined[-1] = (joined[-1][0], segment.cum_end_m)
        else:
            joined.append((segment.cum_start_m, segment.cum_end_m))
    long_m = sum(s.length_m for s in ground)
    long = f"{long_m / 1000:.1f} km" if long_m >= _KM_FROM_M else f"{max(1, round(long_m))} m"
    if long_m >= sum(s.length_m for s in segments) - 1.0:
        return _HardGround(flags, long_m, f"all {long}", "from the start to the finish")
    return _HardGround(flags, long_m, long, _listed([_place(a, b, segments) for a, b in joined]))


def no_turns(cues: CueSheet) -> list[str]:
    """What to say where a plan has no turn list. It was in the cue section and in no other
    place, so a runner loaded a course with no turns and met that at the first corner."""
    if cues.checked:
        return []
    return [
        "NO TURN LIST: this plan does not say where to turn, and neither will a watch course made "
        f"from it. Follow the line on the map. Why: {cues.reason or 'none was recorded'}."
    ]


#: How the warning about a day that is over begins, for the terminal to find it.
PAST_SAID = "THIS DATE HAS PASSED:"


def past_day(
    day: date, made_at: datetime | None, place: RoutePoint, again_at: datetime | None = None
) -> list[str]:
    """What to say of a plan for a day that is over where it is run. `made_at` is `None` in a
    replay of a recording, which has no today. A plan made again offline, at `again_at`, was still
    made when it was first."""
    from longrun.core.geo.solar import local_day

    if made_at is None or day >= local_day(again_at or made_at, place.lat, place.lon):
        return []
    made = local_day(made_at, place.lat, place.lon)
    return [
        f"{PAST_SAID} the plan is for {day:%Y-%m-%d} and was made on {made:%Y-%m-%d}. Closures, "
        "trail conditions and weather warnings are what was published on the day it was made, "
        "not what held on the day of the run."
    ]


def kept_line(result: ScorerResult) -> str | None:
    """What of a result is an earlier pass's, from when, and why it was not measured again."""
    if result.not_renewed is None:
        return None
    if result.kept:
        flags = f" with {len(result.flags)} flag(s)" if result.flags else ""
        return (
            f"measured for {result.carried_from:%Y-%m-%d %H:%M}{flags}, {_NOT} {result.not_renewed}"
        )
    codes = Counter(
        f"{f.reason_code} from {f.measured_for:%Y-%m-%d %H:%M}" for f in result.old_flags
    )
    kept = ", ".join(f"{count} {code}" for code, count in codes.items())
    return f"{result.not_renewed}" + (f"; still flagged, {_NOT} {kept}" if kept else "")


_NOT = "not checked again:"


def _old(results: Sequence[ScorerResult]) -> list[str]:
    """Said first: everything else on the sheet reads as if it were about today."""
    old = [r for r in results if r.kept or r.old_flags]
    if not old:
        return []
    names = ", ".join(r.name.replace("_", " ") for r in old)
    flags = sum(len(r.old_flags) for r in old)
    return [
        f"Not everything here was checked for this start. From an earlier one: {names}"
        + (f", with {flags} flag(s) that may or may not still hold" if flags else "")
        + "."
    ]


#: Less than this is "0.0 km" on the sheet.
_SAID_FROM_M = 50.0


def _sidewalks(results: Sequence[ScorerResult], segments: Sequence[Segment]) -> list[str]:
    surface = next((r for r in results if r.name == "surface_profile"), None)
    if surface is None or not surface.measurements:
        return ["Sidewalks were not checked: no way tags were read for this route."]
    lengths = {s.id: s.length_m for s in segments}
    # `on_shoulder` is `None` only on a road whose tags do not settle it; a separated path is
    # `False` and needs no sidewalk. So this counts roads, not every untagged footway.
    unknown_m = sum(
        lengths.get(m.segment_id, 0.0)
        for m in surface.measurements
        if m.segment_id in lengths
        and m.values.get("on_shoulder") is None
        and m.values.get("sidewalk") is None
    )
    # Other roads than those: here it is known that there is no sidewalk. Not every such road,
    # so the sentence is about the shoulder: where that is known, a flag says what there is.
    unmapped_m = sum(
        lengths.get(m.segment_id, 0.0)
        for m in surface.measurements
        if m.values.get("shoulder_unmapped")
    )
    total_m = sum(lengths.values())
    said = []
    if unknown_m >= _SAID_FROM_M:
        said.append(
            f"Sidewalk data is missing on {unknown_m / 1000:.1f} of {total_m / 1000:.1f} km "
            f"({unknown_m / total_m:.0%}): OpenStreetMap does not say whether those roads have a "
            f"sidewalk. No flag there means unknown, not safe."
        )
    if unmapped_m >= _SAID_FROM_M:
        said.append(
            f"Shoulder data is missing on {unmapped_m / 1000:.1f} of {total_m / 1000:.1f} km "
            f"({unmapped_m / total_m:.0%}), on roads with no sidewalk: OpenStreetMap does not say "
            f"whether they have a shoulder. You may have to run in the roadway there."
        )
    return said


def _dry(results: Sequence[ScorerResult]) -> list[str]:
    """A run further without water than anybody should, with what to carry.

    Six hours of it in the Ozarks was one line among the flags, and `plan` printed none.
    """
    from longrun.core.scorers._common import ROUTE_SUMMARY_ID

    for result in results:
        if result.name != "resupply_schedule":
            continue
        gaps = [f for f in result.flags if f.reason_code == "dry_gap_above_hard_floor"]
        carry = next(
            (
                m.values.get("suggested_carry_ml")
                for m in result.measurements
                if m.segment_id == ROUTE_SUMMARY_ID
            ),
            None,
        )
        if not gaps:
            return []
        places = [
            "".join(f"km {a / 1000:.1f} to {b / 1000:.1f}, " for a, b in gap.ground_m)
            + (gap.detail or "longer than anybody should go")
            for gap in gaps
        ]
        take = (
            f" Carry about {carry / 1000:.1f} L, or have someone meet you with it."
            if isinstance(carry, int | float)
            else ""
        )
        return [f"{WATER_SAID} {'; '.join(places)}.{take}"]
    return []


def _lighting(results: Sequence[ScorerResult]) -> list[str]:
    """What to say of ground run in the dark that nobody says is lit.

    A 40 km loop in Phoenix at night had "0.00 km on ways tagged unlit", which is true, reads as
    lit, and left out the 35.6 km with no tag at all.
    """
    from longrun.core.scorers._common import ROUTE_SUMMARY_ID

    summary = next(
        (
            m.values
            for r in results
            if r.name == "lighting"
            for m in r.measurements
            if m.segment_id == ROUTE_SUMMARY_ID
        ),
        {},
    )
    # Neither on a plan stored before they were counted.
    dark = float(summary.get("dark_m") or 0.0)
    unknown = float(summary.get("unknown_lit_dark_m") or 0.0)
    if unknown < _SAID_FROM_M:
        return []
    return [
        f"Lighting is unknown on {unknown / 1000:.1f} of the {dark / 1000:.1f} km run in the dark "
        f"({unknown / dark:.0%}): OpenStreetMap does not say whether those ways are lit. No flag "
        "there means unknown, not lit."
    ]


#: How the warning about a finish nobody has the times of begins.
NO_BOARD_SAID = "Departures at the finish could not be read"


def _no_board(results: Sequence[ScorerResult]) -> list[str]:
    """That nobody knows when the last train or bus leaves the finish.

    The sheet had it in one line two hundred lines down, where the times would have been.
    """
    return [
        f"{NO_BOARD_SAID} for that day, from {board.station or 'the nearest stop'}"
        f"{_walk(result)}: {(board.reason or 'no reason given').rstrip('.')}. Look them up if you "
        "mean to go home by bus or train."
        for result in results
        if result.name == "transit"
        for board in result.departures[:1]
        if not board.checked
    ]


def _walk(result: ScorerResult) -> str:
    """How far from the finish the stop is that its board is of."""
    for each in result.measurements:
        if isinstance(metres := each.values.get("finish_stop_m"), (int, float)):
            walked = bool(each.values.get("finish_stop_walked"))
            return f", {away_said(float(metres), walked=walked)}"
    return ""


def _said_to_be_shut(results: Sequence[ScorerResult]) -> list[str]:
    """What to say of a road shut along the line by a record that may not fail it (ADR 0013, gates
    4 and 5). Among a hundred soft flags it is one, and it is the way that is shut."""
    found = closed_on_line(results)
    if not found:
        return []
    more = f"; and {len(found) - _NAMED} more" if len(found) > _NAMED else ""
    return [
        f"{SHUT_SAID} while you are on it: "
        f"{'; '.join(found[:_NAMED])}{more}. A record of this sort does not fail a plan. Look "
        "before you go."
    ]


#: A place nobody answered for: parks the line goes into, then towns, then parks beside it.
_PARK, _TOWN, _BESIDE = 0, 1, 2


def _places(entry: CoverageEntry) -> list[tuple[int, str]]:
    # Those beside are counted, so two towns' "City Park" are two.
    beside = [(_BESIDE, f"{park}, {entry.jurisdiction}") for park in entry.beside]
    parks = [(_PARK, park) for park in entry.parks] + beside
    # The id in brackets is for the coverage section; a warning names the place.
    return parks or [(_TOWN, name_and_id(entry.jurisdiction or "")[0])]


def _where(places: Sequence[tuple[int, str]]) -> str:
    """The ground nobody answered for, by name: every park the line goes into, the one it ends in
    first, then the towns, then how many parks it goes past. Who runs them is in the coverage."""
    towns = sorted(name for kind, name in places if kind == _TOWN)
    beside = sum(kind == _BESIDE for kind, _ in places)
    named = [name for kind, name in places if kind == _PARK] + towns[:_NAMED]
    if len(towns) > _NAMED:
        named.append(f"{len(towns) - _NAMED} more")
    if beside:
        named.append(f"{beside} park{'' if beside == 1 else 's'} beside the line")
    return f"{', '.join(named[:-1])} and {named[-1]}" if len(named) > 1 else named[0]


def _jurisdictions(coverage: CoverageManifest, results: Sequence[ScorerResult]) -> list[str]:
    out = []
    # What was not checked, by place and then the places by what: a city's closures are asked of
    # its state, and trail conditions of its park agency, and a list of parks silent about all of
    # it was read out twice with four towns more in one of them.
    silent: dict[tuple[int, str, str], list[str]] = {}
    # "Nobody checked" is about this pass; what an earlier one found is still on the sheet.
    kept = {r.name for r in results if r.kept}
    for source, asked in _ASKED.items():
        entries = [e for e in coverage.entries if e.source == source]
        answered = {e.jurisdiction for e in entries if e.checked}
        missing = [e for e in entries if not e.checked and e.jurisdiction not in answered]
        if not missing:
            continue
        again = " for this start" if source in kept else ""
        placed = [e for e in missing if e.jurisdiction]
        if placed:
            for kind, name in dict.fromkeys(place for e in placed for place in _places(e)):
                silent.setdefault((kind, name, again), []).append(asked)
        elif not answered:
            out.append(f"{_NOBODY}{asked} anywhere on this route{again}: {missing[0].reason}.")
    alike: dict[tuple[str, ...], list[tuple[int, str]]] = {}
    for (kind, name, again), what in silent.items():
        alike.setdefault((again, *what), []).append((kind, name))
    said = [
        f"{_NOBODY}{_either(what)} in {_where(places)}{again}. Coverage says why."
        for (again, *what), places in alike.items()
    ]
    return said + out


def _either(things: Sequence[str]) -> str:
    return " or ".join([*([", ".join(things[:-1])] if things[:-1] else []), things[-1]])


def clock_change(route: Route, etas: Sequence[datetime]) -> list[str]:
    """What to know when the clocks change while the run is out.

    Times on a plan are the start plus the time taken, on the clock the run starts by, so the
    sun and the weather are read at the right moment and only the hour printed is out.
    """
    from longrun.core.geo.solar import wall_clock

    if len(etas) < 2:
        return []
    # One place, the start: a long line can cross into another zone, and that is not a clock
    # being changed.
    start, finish = route.points[0], etas[-1]
    wall = wall_clock(etas[0], finish, start.lat, start.lon)
    if wall == finish:
        return []
    way = "forward" if wall > finish else "back"
    return [
        f"The clocks go {way} during this run. Times here are by the clock it starts on: it "
        f"finishes at {wall:%H:%M} by the new one, not {finish:%H:%M}, and an arrive-by time "
        f"is checked against the new one."
    ]


__all__ = [
    "CHECK_SAID",
    "CLOSED_SAID",
    "CORNER_SAID",
    "HEAT_SAID",
    "JUMPS_SAID",
    "OFFLINE_SAID",
    "PAST_SAID",
    "REFUSED_SAID",
    "SEVERAL_SAID",
    "GUESSED_SAID",
    "TWO_STATIONS_SAID",
    "of_names",
    "SHUT_SAID",
    "SKIPPED_SAID",
    "STOPPED_SAID",
    "clock_change",
    "closed_first",
    "closed_to_runners",
    "do_not_run",
    "explicit_warnings",
    "found_at",
    "offenders_said",
    "failed_checks",
    "heat_unread",
    "in_the_summary",
    "kept_line",
    "less_checked",
    "made_offline",
    "next_day",
    "no_turns",
    "of_the_checks",
    "past_day",
    "private_ends",
    "runner_must_know",
    "said_of_the_start",
    "still_told",
    "sun_unread",
    "told_apart",
    "with_failed_checks",
]
