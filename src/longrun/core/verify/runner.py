"""Running the scope 7.9 checklist against a plan.

Collects every check into one report. The report distinguishes three states rather than
two — passed, failed, skipped — because a plan sheet that prints "10/10 checks passed"
when three of them never ran is worse than one that admits the gap.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence
from datetime import datetime

from longrun.core.data.jurisdictions import UNQUALIFIED
from longrun.core.geo.unmoved import LEFT_M
from longrun.core.models.coverage import CoverageEntry, name_and_id
from longrun.core.models.features import is_a_reading
from longrun.core.models.geometry import Route, Segment
from longrun.core.models.jurisdiction import UNNAMED_MANAGER, UNPLACED_MANAGER
from longrun.core.models.measurement import FlagKind, ScorerResult
from longrun.core.models.request import PlanRequest
from longrun.core.models.verification import VerifyReport
from longrun.core.scorers.closures import closed_on_line
from longrun.core.scorers.hazards import WARNING_CODES
from longrun.core.verify import checks


def _offenders_from(
    results: list[ScorerResult], scorer: str, requires: str | None = None
) -> list[str] | None:
    """Hard-flag segment ids from a scorer, or None if the check cannot be answered.

    None and [] are different answers: one means nobody looked, the other means nothing
    was found. Checks 5, 6 and 8 rely on that distinction to skip rather than pass.

    `requires` names the coverage *kind* a check actually depends on, which matters when
    a scorer half-ran. The crossings scorer can read the ways layer, emit soft flags, and
    still have no node layer to tell signalized crossings from unsignalized ones. Judging
    only by "did anything get flagged" would let check 8 - an explicit safety check for
    unsignalized crossings of fast roads - pass on a region where signalization was never
    known. A safety check that cannot run has to skip, not pass.

    **A hard flag fails the check whoever else was silent**, so that a failed check and a hard
    flag are one fact and never one without the other. What an earlier pass found can fail a
    route and cannot clear one (ADR 0092): a refresh that reached nobody has not checked it, and
    ground that an edit put there and nobody has scored since has not been checked either.
    """
    result = next((r for r in results if r.name == scorer), None)
    if result is None:
        return None
    if hard := [f.segment_id for f in result.flags if f.kind is FlagKind.HARD]:
        return hard
    unlooked = (
        result.kept
        or (requires is not None and (_silent(result, requires) or bool(result.unrenewed)))
        or (result.regrounded is not None and result.regrounded.new_ground_m > LEFT_M)
        or (bool(result.coverage) and all(not entry.checked for entry in result.coverage))
    )
    return None if unlooked else []


def _silent(result: ScorerResult, kind: str) -> bool:
    return any(entry.kind == kind and not entry.checked for entry in result.coverage)


#: What check 6 says of a plan from before each answer said whose roads it was about.
UNRECORDED = "whose roads were read was not recorded"

#: Bodies of one sort, or closures, that a reason names before it counts the rest. The coverage
#: section lists them all, with their ids.
_NAMED = 6


def _only_passed(entry: CoverageEntry) -> bool:
    """Whether this is about a manager whose parks are all beside the line: nothing the runner
    stands on is theirs, so what they did not say is a coverage line and no more."""
    return bool(entry.beside) and not entry.parks


def _bodies(labels: Iterable[str], of: Sequence[CoverageEntry]) -> str:
    """The bodies some coverage labels are of, by name and by what each looks after.

    `Kansas City (tiger:place:2938000)` is "Kansas City", and "Kansas City (Missouri)" on a line
    through the one in Kansas as well.
    """
    every = {entry.jurisdiction for entry in of if entry.jurisdiction}
    states = {
        place.rsplit(":", 1)[1]: name
        for name, place in map(name_and_id, every)
        if place.startswith("tiger:state:")
    }
    called = Counter(name for name, _ in map(name_and_id, every))
    sorts: dict[str, set[str]] = {"place": set(), "county": set(), "park": set(), "unnamed": set()}
    for label in labels:
        name, place = name_and_id(label)
        scheme, _, rest = place.partition(":")
        parts = rest.split(":")
        state = states.get(parts[1][:2]) if len(parts) > 1 else None
        if name in (UNNAMED_MANAGER, UNPLACED_MANAGER):
            sorts["unnamed"].add(f"parks{f' in {state}' if state else ''}")
            continue
        sort = "park" if scheme == "padus" else "county" if parts[0] == "county" else "place"
        sorts[sort].add(f"{name} ({state})" if state and called[name] > 1 else name)
    said = [_listed(sorts["place"])] if sorts["place"] else []
    if sorts["county"]:
        said.append(f"the count{'y' if len(sorts['county']) == 1 else 'ies'} of ")
        said[-1] += _listed(sorts["county"])
    if sorts["park"]:
        said.append(f"the parks of {_listed(sorts['park'])}")
    if sorts["unnamed"]:
        said.append(f"{_listed(sorts['unnamed'])} whose manager is not named")
    return ", and ".join(said)


def _listed(names: Iterable[str]) -> str:
    shown = sorted(names)
    if len(shown) > _NAMED + 1:
        shown = [*shown[:_NAMED], f"{len(shown) - _NAMED} more"]
    return shown[0] if len(shown) == 1 else f"{', '.join(shown[:-1])} and {shown[-1]}"


def _shut(results: list[ScorerResult]) -> list[str]:
    """The closures on the line that it may not be failed for: where, what, when, and who says."""
    found = closed_on_line(results)
    more = [f"{len(found) - _NAMED} more"] if len(found) > _NAMED else []
    return [*found[:_NAMED], *more]


def _unanswered(results: list[ScorerResult], scorer: str, kind: str) -> list[str]:
    """What a scorer was not told, as the parts of a skip reason (ADR 0013).

    Separate from `requires=` on purpose. `requires` throws the whole answer away when any
    entry of the kind is unchecked, which is right for check 8 - a crossing whose
    signalization was never known cannot be judged at all - and wrong for check 6, where a
    closure that *was* found is a fact regardless of who else stayed silent.

    **By feed as well as by place.** A place is checked when any of its feeds answered, and
    each publishes closures the others do not. So a feed that was asked and gave no answer is
    named, whoever answered beside it, and whether it has ever answered or not. So is one that
    could not be asked for want of a key, which is a different thing to put right.

    **A tier-4 answer is unanswered here** (M22.7). A model's reading of a page cannot fail
    a route - `MIN_HARD_FLAG_TIER` keeps its records soft - and it must not clear one
    either: "checked, nothing closed" from a reading would turn check 6 from skipped into
    passed on the strength of an unverified tier. So it is named, apart from the places nobody
    answered for: somebody did.

    **Nor does a state's feed answer for a town's streets** (ADR 0120). It covers the place and
    holds the state's roads, so its silence is not news of any other. A place whose own roads no
    source publishes is named beside whose roads were read.

    **Nor is a park beside the line what the runner stands on.** The parks within 500 m are asked
    about, and only the managers of those the line enters count here. In Phoenix and the cities
    round it, 32 of 120 lines were skipped for a park they went past and for nothing else.
    """
    result = next((r for r in results if r.name == scorer), None)
    if result is None:
        return []
    asked = [entry for entry in result.coverage if entry.kind == kind]
    entries = [entry for entry in asked if not _only_passed(entry)]
    places = {e.jurisdiction for e in entries if e.jurisdiction and not e.checked}
    read_only = {e.jurisdiction or "" for e in entries if e.checked and e.tier == 4} - places
    # Whose roads were read, where the place's own were not. A plan stored before this was asked
    # does not say, which is not the same as having been told that they were.
    others: dict[str, set[str]] = {}
    for entry in entries:
        if entry.checked and entry.tier != 4 and entry.jurisdiction and not entry.own_roads:
            others.setdefault(entry.limit or UNRECORDED, set()).add(entry.jurisdiction)
    keyless = {name for entry in entries for name in entry.keyless if not is_a_reading(name)}
    silent = {name for entry in entries for name in entry.silent if not is_a_reading(name)}
    needed = {name: key for entry in entries for name, key in entry.needs_key.items()}
    # What could not be asked of any place, and why. Not a park agency nobody can place, which is
    # among the places by name; nor an adapter that did not load, which is among the silent.
    why = {
        (entry.reason or "no reason given").partition(";")[0]
        for entry in entries
        if not entry.checked
        and entry.jurisdiction is None
        and not entry.silent
        and not (places and UNQUALIFIED in (entry.reason or ""))
    }
    # And one that answered an earlier pass and was not even asked in this one.
    unrenewed = [e for e in result.unrenewed if e.kind == kind and not _only_passed(e)]
    for entry in unrenewed:
        # Plans stored before `answered` do not always say which feed it was.
        known = {name for name in entry.heard if name != entry.subject and not is_a_reading(name)}
        silent |= known
        if not known:
            places.add(entry.jurisdiction or "a place whose agency is not known")
    if result.kept:
        why.add(f"nothing was asked again: {result.not_renewed or 'it did not run'}")
    if result.regrounded is not None and result.regrounded.new_ground_m > LEFT_M:
        why.add(f"{result.regrounded.new_ground_m:.0f} m of the line is new and was not looked at")
    of = [
        ("no source answered for", places),
        ("only a page was read, and by a model, for", read_only),
        *((f"{limit} for", named) for limit, named in sorted(others.items())),
    ]
    feeds = (
        ("no answer from", silent - keyless),
        (
            "switched off, with no key set for it:",
            {f"{name} ({needed[name]})" if name in needed else name for name in keyless},
        ),
        ("", why),
    )
    return [
        *(f"{said} {_bodies(named, [*asked, *unrenewed])}" for said, named in of if named),
        *(f"{said} {', '.join(sorted(names))}".strip() for said, names in feeds if names),
    ]


def _weather(results: list[ScorerResult]) -> tuple[list[str], str | None] | None:
    """The weather warnings in force during the run, and why some may not have been heard of.

    `None` when nobody scored hazards, which is a plan with no such question in it.
    """
    result = next((r for r in results if r.name == "hazards"), None)
    if result is None:
        return None
    warned = [
        f.detail or f.reason_code
        for f in result.flags
        if f.kind is FlagKind.HARD and f.reason_code in WARNING_CODES
    ]
    entries = [entry for entry in result.coverage if entry.kind == "warnings"]
    unheard = [entry.reason or "no reason given" for entry in entries if not entry.checked]
    for entry in entries:
        if entry.checked and entry.silent and not unheard:
            # A plan stored before each silence had an entry of its own.
            some = f"{len(entry.silent)} weather point(s) on the route did not answer"
            unheard.append(f"{some} ({entry.reason})" if entry.reason else some)
    kept = result.kept or any(entry.kind == "warnings" for entry in result.unrenewed)
    if not unheard and (kept or not entries):
        # Of the scorer as a whole, so only where the warnings have no reason of their own.
        unheard.append(result.not_renewed or "no weather service was asked")
    why = "; ".join(dict.fromkeys(unheard))
    return warned, f"flood and red-flag warnings were not looked up: {why}" if why else None


def gpx_verify(
    route: Route,
    request: PlanRequest,
    segments: list[Segment] | None = None,
    results: list[ScorerResult] | None = None,
    etas: list[datetime] | None = None,
    elevations: list[float | None] | None = None,
    snapped_distances_m: list[float] | None = None,
    original: Route | None = None,
) -> VerifyReport:
    """Run the scope 7.9 checklist.

    Every input except the route is optional, and each missing one turns its check into a
    skip rather than a pass — so a partially-built plan verifies honestly instead of
    claiming clearance it has not earned.
    """
    from longrun.core.plan.constraints import start_of
    from longrun.core.plan.unverified import places, unverified

    scorer_results = results or []
    legality = [r for r in scorer_results if r.name == "legality"]
    report = VerifyReport(
        results=[
            checks.check_1_valid_gpx(route),
            checks.check_2_on_network(route, snapped_distances_m),
            checks.check_3_no_gaps(route, request.locked),
            checks.check_4_elevation_sane(elevations, route),
            checks.check_5_no_illegal_ways(
                _offenders_from(scorer_results, "legality", requires="osm_access_tags"),
                f"the line may be on a prohibited way at {places(doubted)}, or beside it"
                if (doubted := unverified(legality, segments or []))
                else None,
            ),
            checks.check_6_no_active_closures(
                _offenders_from(scorer_results, "closures"),
                _unanswered(scorer_results, "closures", "closures"),
                _shut(scorer_results),
            ),
            checks.check_7_distance_in_tolerance(
                route, request.target_distance_km, request.distance_tolerance_pct
            ),
            checks.check_8_no_dangerous_crossings(
                _offenders_from(scorer_results, "crossings", requires="traffic_signals")
            ),
            checks.check_9_time_constraints(request.time_constraints, etas, start_of(route)),
            checks.check_10_locks_intact(route, request.locked, original),
        ]
    )
    through = checks.check_11_passes_through(route, request)
    if through is not None:
        report.results.append(through)
    weather = _weather(scorer_results)
    if weather is not None:
        report.results.append(checks.check_12_no_weather_warning(*weather))
    return _located(report, route, segments or [], snapped_distances_m, scorer_results)


def again_for_request(
    report: VerifyReport, route: Route, request: PlanRequest, etas: list[datetime] | None
) -> VerifyReport:
    """`report` with the checks that hold the line against its request made again: the length, the
    hours and the places to pass. The rest are of the line, which is the one they looked at.

    Not the locks: what was found of them is of the line before this one, and a lock added since
    is where the line is.
    """
    from longrun.core.plan.constraints import start_of

    made = {
        7: checks.check_7_distance_in_tolerance(
            route, request.target_distance_km, request.distance_tolerance_pct
        ),
        9: checks.check_9_time_constraints(request.time_constraints, etas, start_of(route)),
        11: checks.check_11_passes_through(route, request),
    }
    kept = [each for each in report.results if each.number not in made]
    results = [*kept, *(each for each in made.values() if each is not None)]
    return VerifyReport(results=sorted(results, key=lambda each: each.number))


#: Checks whose offenders are already segment ids, because a scorer's hard flags are.
_NAMES_SEGMENTS = {5: "legality", 6: "closures", 8: "crossings"}

#: Ground no longer than this is one place, said by its middle: a crossing is drawn with a few
#: metres either side. Longer is a stretch, said by where it begins.
_ONE_PLACE_M = 50.0


def _where_flagged(
    results: list[ScorerResult], scorer: str, segments: list[Segment]
) -> list[float]:
    """Where a scorer's hard flags are, in metres along the line."""
    begins = {segment.id: segment.cum_start_m for segment in segments}
    found: set[float] = set()
    for flag in (f for r in results if r.name == scorer for f in r.flags):
        if flag.kind is not FlagKind.HARD:
            continue
        found |= {
            (start + end) / 2.0 if end - start <= _ONE_PLACE_M else start
            for start, end in flag.ground_m
        }
        if not flag.ground_m and flag.segment_id in begins:
            found.add(begins[flag.segment_id])
    return sorted(found)


def _located(
    report: VerifyReport,
    route: Route,
    segments: list[Segment],
    snapped_distances_m: list[float] | None,
    results: list[ScorerResult],
) -> VerifyReport:
    """`report` with each failure's segments named, so step 9 has something to reroute."""
    known = {segment.id for segment in segments}
    points: dict[int, list[int]] = {
        2: [i for i, d in enumerate(snapped_distances_m or []) if d > checks.MAX_SNAP_DISTANCE_M],
        3: checks.gap_indices(route),
    }
    out = []
    for check in report.results:
        ids: list[str] = []
        at_m: list[float] = []
        if check.status == "failed" and check.number in _NAMES_SEGMENTS:
            ids = [offender for offender in check.offenders if offender in known]
            at_m = _where_flagged(results, _NAMES_SEGMENTS[check.number], segments)
        elif check.status == "failed" and check.number in points:
            wanted = points[check.number]
            # A gap is the step that ends at its point, and the segment that begins there has
            # none of it. A point off the network is in both of the segments that share it.
            first = 1 if check.number == 3 else 0
            ids = [
                s.id for s in segments if any(s.start_idx + first <= i <= s.end_idx for i in wanted)
            ]
        found = {"segment_ids": ids, "at_m": at_m}
        out.append(check.model_copy(update=found) if ids or at_m else check)
    return VerifyReport(results=out)
