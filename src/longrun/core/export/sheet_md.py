"""The plan sheet as markdown (scope 9).

The sheet's job is not to say a route is good. It is to say what was measured, what was
flagged, what was tried, and — this is the part that is easy to drop and hardest to add
back — **what was not checked at all**. A sheet that omits the coverage manifest reads as
more authoritative than the plan actually is.

Rendering order follows scope 9. Sections with nothing to say are still printed, saying
so, rather than silently vanishing: an absent "water and toilets" heading is
indistinguishable from a route with no water problems.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from datetime import datetime
from typing import Any

from longrun.core.export import attribution
from longrun.core.export.worst import Stretch, worst_stretches
from longrun.core.geo.dem import ElevationProfile
from longrun.core.models.geometry import Segment
from longrun.core.models.measurement import Flag, FlagKind, Tier
from longrun.core.models.plan import TAKEN_SAID, Attempt, Manifest, Plan
from longrun.core.models.verification import VerifyReport
from longrun.core.plan.attempts import CUT_SHORT_SAID, NOTHING_SAID, cut_short, tries, why_stopped
from longrun.core.plan.by_water import is_gap, no_stop_said, of_a_gap, tried_for
from longrun.core.plan.constraints import overruns_min, said_of, start_of
from longrun.core.plan.lengths import a_way_round_clears
from longrun.core.plan.start_time import moment_of
from longrun.core.plan.unverified import unverified_in
from longrun.core.plan.warnings import (
    closed_first,
    in_the_summary,
    kept_line,
    offenders_said,
    sun_unread,
)
from longrun.core.plan.weighting import weights_said
from longrun.core.verify.checks import gap_indices

WORST_N = 5

#: A stretch without one carrier's signal shorter than this is not named.
PHONE_GAP_KM = 1.0

#: Tool calls named on the sheet's "slowest" line.
SLOWEST_N = 3


def _fmt_duration(seconds: float) -> str:
    hours, rest = divmod(int(seconds), 3600)
    return f"{hours}h {rest // 60:02d}m"


def _fmt_time(when: datetime | None) -> str:
    return when.strftime("%H:%M") if when else "unknown"


def _next_day(plan: Plan, start: datetime) -> str:
    """Said of a start after midnight in a window that opened the evening before."""
    return "" if start.date() == plan.request.date else f" on {start:%Y-%m-%d}"


def at_km(plan: Plan, stretch: Stretch) -> str:
    """Where a flagged stretch is along the line, so that it is found without the map."""
    on = [s for s in plan.segments if s.id in stretch.ids]
    if not on:
        return ""
    if len(on) == 1:
        return f"{on[0].cum_start_m / 1000:.1f} km"
    return f"{on[0].cum_start_m / 1000:.1f} to {on[-1].cum_end_m / 1000:.1f} km"


def rest_of_them(plan: Plan, stretches: Sequence[Stretch]) -> str | None:
    """What a list of the worst leaves out. Every hard one by its place: what is left on a line is
    always listed (scope 8.4), and "51 segments" is nothing a runner can find."""
    rest = stretches[WORST_N:]
    if not rest:
        return None
    hard = sorted((s for s in rest if s.hard), key=lambda s: _starts_at(plan, s))
    places = list(dict.fromkeys(km for each in hard if (km := at_km(plan, each))))
    said = [f"{len(hard)} more hard: {', '.join(places) or 'nowhere on this line'}"] if hard else []
    if soft := len(rest) - len(hard):
        said.append(f"{soft} more soft")
    return "and " + ", and ".join(said)


def _starts_at(plan: Plan, stretch: Stretch) -> float:
    return next((s.cum_start_m for s in plan.segments if s.id in stretch.ids), 0.0)


def _flag_line(plan: Plan, stretch: Stretch) -> str:
    flag = stretch.worst
    mark = "HARD" if flag.kind is FlagKind.HARD else "soft"
    detail = f" — {stretch.detail}" if stretch.detail else ""
    on = [s for s in plan.segments if s.id in stretch.ids]
    where = f" at {km}" if (km := at_km(plan, stretch)) else ""
    line = (
        f"  - `{stretch.label}`{where} [{mark}/{Tier(flag.tier).name.lower()}] "
        f"`{flag.reason_code}` severity {flag.severity:.2f}{detail}{old_mark(plan, flag)}"
    )
    tried = [each for segment in on for each in attempts_for(plan, segment, flag)]
    tries = [str(at) for at, each in enumerate(plan.attempts, 1) if each in tried]
    said = [f"try {', '.join(tries)}, below"] if tries else []
    said += [CUT_SHORT_SAID] if clock_ended(plan, flag) else []
    return line + (f" ({'; '.join(said)})" if said else "")


def clock_ended(plan: Plan, flag: Flag) -> bool:
    """Whether a hard flag still stands when the plan's time ran out, and not the ways round it.

    Said beside the flag. The note at the end of the sheet says it of the plan, far below a
    dangerous crossing (ADR 0117). Of an edited line nothing was tried, so no clock ended that.
    """
    return (
        flag.kind is FlagKind.HARD
        and (a_way_round_clears(flag) or is_gap(flag))
        and plan.route.source != "edited"
        and cut_short(plan.manifest.degradation)
    )


def old_mark(plan: Plan, flag: Flag) -> str:
    """Beside a flag an earlier pass raised and this plan's own could not look at again."""
    result = plan.result(flag.scorer)
    kept_since = result.carried_from if result is not None and result.kept else None
    since = flag.measured_for or kept_since
    return f" (from {since:%Y-%m-%d %H:%M}, not checked again)" if since is not None else ""


def _dated(plan: Plan, *scorers: str) -> list[str]:
    """A line for the top of a section whose figures are an earlier start's."""
    since: dict[datetime, list[str]] = {}
    for name in scorers:
        result = plan.result(name)
        if result is not None and result.kept and result.carried_from is not None:
            since.setdefault(result.carried_from, []).append(name.replace("_", " "))
    return [
        line
        for when, names in since.items()
        for line in (
            f"**From {when:%Y-%m-%d %H:%M}, not checked again:** {', '.join(names)}.",
            "",
        )
    ]


def established(plan: Plan, scorer: str) -> bool:
    """Whether a scorer measured anything. `False` is not "found nothing".

    A scorer with no layer to read returns a result with no measurements and a coverage
    entry under its own name (`scorers.base.unavailable`). Testing only for the result made
    the sheet say "every segment has an exit within reach" about a route nobody had looked
    for exits on.
    """
    result = plan.result(scorer)
    return result is not None and bool(result.measurements or result.flags)


def attempts_on(plan: Plan, segment: Segment) -> list[Attempt]:
    """What the loop tried on this stretch of the final line."""
    start, end = segment.cum_start_m, segment.cum_start_m + segment.length_m
    return [
        a
        for a in plan.attempts
        if a.start_m is not None and a.end_m is not None and a.start_m < end and a.end_m > start
    ]


#: How far from a flag a stretch may end and still have been tried for it. A way round leaves the
#: line at a corner, so what is left of a crossing can begin just past the stretch it was for.
_BESIDE_M = 60.0


def attempts_for(plan: Plan, segment: Segment, flag: Flag) -> list[Attempt]:
    """What was tried for a flag: on its own ground, or for the same reason right beside it.

    Nothing ever is for a late finish or a flood warning: the tries on that ground were for a
    crossing there. A gap in water or toilets has its own, which are for nothing else on it.
    """
    if is_gap(flag):
        return tried_for(flag, plan.attempts)
    if not a_way_round_clears(flag):
        return []
    start, end = segment.cum_start_m, segment.cum_start_m + segment.length_m
    here = [a for a in attempts_on(plan, segment) if not of_a_gap(a)]
    return here or [
        a
        for a in plan.attempts
        if a.start_m is not None
        and a.end_m is not None
        and (a.scorer, a.reason_code) == (flag.scorer, flag.reason_code)
        and a.start_m - _BESIDE_M < end
        and a.end_m + _BESIDE_M > start
    ]


def render_markdown(
    plan: Plan,
    elevation: ElevationProfile | None = None,
    verify: VerifyReport | None = None,
    pacing_caveats: list[str] | None = None,
) -> str:
    """Render a plan as a markdown sheet.

    The three optional arguments default to the plan's own. Passing them explicitly is the
    older path and still wins, so a caller holding a fresher reading than the stored plan can
    say so. Until M34 only the caveats had a default, and `longrun refresh --out` wrote a
    sheet reading "no elevation data" beside a plan that had it.
    """
    if elevation is None:
        elevation = plan.elevation
    if verify is None:
        verify = plan.verify
    if pacing_caveats is None:
        pacing_caveats = plan.pacing_caveats
    out = [
        f"# Plan: {title_of(plan)}",
        "",
        f"{plan.request.date.isoformat()} — plan `{plan.id}`",
        "",
    ]
    for section in sections(plan, elevation, verify, pacing_caveats).values():
        out.extend(section)
    return "\n".join(out).rstrip() + "\n"


def title_of(plan: Plan) -> str:
    """The route's name, or its length: a drawn route's id is a hash and names nothing."""
    return plan.route.name or f"{plan.route.length_m / 1000:.1f} km route"


def sections(
    plan: Plan,
    elevation: ElevationProfile | None,
    verify: VerifyReport | None,
    pacing_caveats: list[str] | None,
) -> dict[str, list[str]]:
    """Every section of the sheet as markdown lines, in scope 9's order.

    Named, because the HTML sheet is these same sections with a map and tables where a page
    can do better. One reading of a plan, so the two formats cannot disagree about it.
    """
    return {
        "summary": _summary_section(plan, elevation),
        "inferred": _inferred_section(plan),
        "metrics": _metrics_section(plan),
        "elevation": _elevation_section(plan, elevation),
        "resupply": _resupply_section(plan),
        "sun_heat": _sun_heat_section(plan),
        "start_time": _start_time_section(plan),
        "flags": _flags_section(plan),
        "cross_at": _cross_at_section(plan),
        "kept": _kept_section(plan),
        "tried": _tried_section(plan),
        "trade_offs": _trade_offs_section(plan),
        "imagery": _imagery_section(plan),
        "logistics": _logistics_section(plan),
        "cues": _cue_section(plan),
        "watch": _watch_section(plan),
        "verify": _verify_section(verify, plan.segments),
        "warnings": _warnings_section(plan, pacing_caveats),
        "coverage": _coverage_section(plan),
        "manifest": _manifest_section(plan),
        "attribution": _attribution_section(plan),
    }


def _summary_section(plan: Plan, elevation: ElevationProfile | None) -> list[str]:
    out = ["## Summary", ""]
    out += [f"**{line}**\n" for line in in_the_summary(plan)]
    out.append(f"- Distance: {plan.route.length_m / 1000:.1f} km")
    if elevation and elevation.has_elevation:
        out.append(f"- Gain / loss: {elevation.gain_m:.0f} m / {elevation.loss_m:.0f} m")
    else:
        out.append("- Gain / loss: not computed (no elevation data)")
    if plan.etas:
        total = (plan.etas[-1] - plan.etas[0]).total_seconds()
        out.append(
            f"- Projected duration: {_fmt_duration(total)} "
            f"(start {_fmt_time(plan.etas[0])}{_next_day(plan, plan.etas[0])}, "
            f"finish {_fmt_time(plan.finish_time)})"
        )
    else:
        out.append("- Projected duration: not computed")
    water = _summary_of(plan, "resupply_schedule") or {}
    dry, carry = water.get("max_dry_gap_min"), water.get("suggested_carry_ml")
    if isinstance(dry, int | float) and isinstance(carry, int | float):
        out.append(f"- Longest without open water: {dry:.0f} min, about {carry:.0f} ml to carry")
    out.append("")
    return out


def _inferred_section(plan: Plan) -> list[str]:
    """What the runner's remarks after earlier runs infer in the profile this was made with.

    Omitted where there were none, as the metrics are: most plans have nothing to say here, and
    "nothing inferred" on each would read as something missing.
    """
    from longrun.core.preferences.remarks import inferred_lines

    lines = inferred_lines(plan.profile)
    if not lines:
        return []
    return [
        "## From what you said after earlier runs",
        "",
        *(f"- {line}" for line in lines),
        "",
        inferred_note(plan),
        "",
    ]


def inferred_note(plan: Plan) -> str:
    """What the lines above did to this plan, which is little."""
    from longrun.core.plan.leaning import leanings

    said = []
    if leanings(plan.profile):
        said.append(
            "What you said you like flags nothing and draws no line. It settles a draw between "
            "lines or start hours that are otherwise as good as each other."
        )
    if pace_moved(plan):
        said.append(
            "Your finish times moved the pace, and with it every arrival time and any flag that "
            "reads the clock."
        )
    said.append("`longrun profile set` overrides one, and `longrun profile undo` takes them back.")
    return " ".join(said)


def pace_moved(plan: Plan) -> bool:
    """Whether the runner's own finish times made this plan's pace faster or slower."""
    return any(each.counts and each.leaning for each in plan.profile.pacing.inferred_from)


def flags_from_pace(plan: Plan) -> str | None:
    """The one way a remark reaches a flag (ADR 0095), said beside the flags it can have raised.

    Whether a flag would be there at the old pace is not known without scoring the line again, so
    this names what read the arrival times and claims no more.
    """
    from longrun.core.plan.constraints import NAME
    from longrun.core.scorers.freshness import TIME_DEPENDENT

    if not pace_moved(plan):
        return None
    read_the_clock = [
        result.name
        for result in sorted(plan.results, key=lambda r: r.name)
        if result.name in TIME_DEPENDENT
        and result.flags
        # The earliest start is broken by the start, whatever the pace.
        or result.name == NAME
        and any(f.reason_code != "starts_early" for f in result.flags)
    ]
    if not read_the_clock:
        return None
    return (
        f"The pace here came from your own finish times, and these flags read the clock, so they "
        f"can follow from it: {', '.join(read_the_clock)}."
    )


def _metrics_section(plan: Plan) -> list[str]:
    """Scope 7.1's acceptance metrics, when there are any.

    Omitted entirely rather than printed as three "unknown"s on a plan nobody asked for
    them on - `longrun metrics` is what fills this, and a sheet that always carried an
    empty block would train a reader to skip it.

    The detour ratio says "not measured" where it was not, never 1.0. That distinction is
    the whole reason `AcceptanceMetrics` uses `None`: risk R1 turns on whether these
    numbers move, and a fabricated 1.0 would read as "this route is already shortest".
    """
    if not plan.metrics:
        return []
    out = ["## Acceptance metrics", ""]
    fraction = plan.metrics.get("fraction_lts3_plus")
    count = plan.metrics.get("lts4_count")
    ratio = plan.metrics.get("detour_ratio")
    shortest = plan.metrics.get("shortest_legal_m")
    out.append(
        "- Length at LTS 3 or worse: " + ("not measured" if fraction is None else f"{fraction:.1%}")
    )
    out.append("- LTS 4 segments: " + ("not measured" if count is None else str(count)))
    reasons = list(plan.metrics.get("reasons") or [])
    if ratio is None or shortest is None:
        # A reason that says so itself is the line, rather than a second one under it.
        if not any(str(reason).startswith("detour ratio not measured") for reason in reasons):
            out.append("- Detour vs shortest legal route: not measured")
    else:
        out.append(
            f"- Detour vs shortest legal route: {float(ratio):.3f}x "
            f"({float(shortest) / 1000:.2f} km shortest legal)"
        )
    for reason in reasons:
        out.append(f"- {reason}")
    out.append("")
    return out


#: A bar chart in one line of text: the profile, in a format that has no pictures.
_BARS = "▁▂▃▄▅▆▇█"
_BAR_COUNT = 60


def _profile_line(plan: Plan) -> str | None:
    """The elevation profile in sixty characters, or `None` when too little was sampled."""
    known = [(p.cum_dist_m, p.ele_m) for p in plan.route.points if p.ele_m is not None]
    if len(known) < 2 or plan.route.length_m <= 0:
        return None
    low, high = min(e for _, e in known), max(e for _, e in known)
    span = max(high - low, 1.0)
    bars: list[str] = []
    index = 0
    for step in range(_BAR_COUNT):
        at = plan.route.length_m * step / (_BAR_COUNT - 1)
        while index + 1 < len(known) and abs(known[index + 1][0] - at) <= abs(known[index][0] - at):
            index += 1
        bars.append(_BARS[round((known[index][1] - low) / span * (len(_BARS) - 1))])
    return "".join(bars)


#: The grade summary's bands, in percent, on `dem.GRADE_BIN_PCT`'s own edges.
_GRADE_BANDS: tuple[tuple[str, float, float], ...] = (
    ("steep down (over 6%)", float("-inf"), -6.0),
    ("down (2-6%)", -6.0, -2.0),
    ("flat (under 2%)", -2.0, 2.0),
    ("up (2-6%)", 2.0, 6.0),
    ("steep up (over 6%)", 6.0, float("inf")),
)


def _grade_lines(elevation: ElevationProfile) -> list[str]:
    """Scope 9's grade summary, from the histogram a plan has stored since M1."""
    bins = {float(lower): metres for lower, metres in elevation.grade_histogram.items()}
    total = sum(bins.values())
    if total <= 0:
        return []
    out = ["", "| Grade | Distance | Share |", "|---|---|---|"]
    for label, low, high in _GRADE_BANDS:
        metres = sum(m for lower, m in bins.items() if low <= lower < high)
        out.append(f"| {label} | {metres / 1000:.1f} km | {metres / total:.0%} |")
    return out


def _elevation_section(plan: Plan, elevation: ElevationProfile | None) -> list[str]:
    out = ["## Elevation", ""]
    if elevation is None or not elevation.has_elevation:
        out += ["No elevation data was sampled for this route.", ""]
        return out
    profile = _profile_line(plan)
    if profile is not None:
        out += [f"`{profile}`", ""]
    out.append(f"- Range: {elevation.min_ele_m:.0f}–{elevation.max_ele_m:.0f} m")
    if elevation.longest_climb:
        climb = elevation.longest_climb
        out.append(
            f"- Longest climb: {climb.length_m / 1000:.1f} km at "
            f"{climb.mean_grade_pct:.1f}% from {climb.start_m / 1000:.1f} km"
        )
    if elevation.longest_descent:
        drop = elevation.longest_descent
        out.append(
            f"- Longest descent: {drop.length_m / 1000:.1f} km at "
            f"{drop.mean_grade_pct:.1f}% from {drop.start_m / 1000:.1f} km"
        )
    if elevation.samples_missing:
        out.append(f"- Elevation missing at {elevation.samples_missing} points")
    out.extend(_grade_lines(elevation))
    out.append("")
    return out


def _flags_section(plan: Plan) -> list[str]:
    """Worst N per scorer with reasons (scope 3.4: no single aggregate score)."""
    from longrun.core.plan.warnings import heat_unread

    out = ["## Flagged segments", ""]
    if not plan.results:
        out += ["No scorers were run.", ""]
        return out

    start = plan.etas[0] if plan.etas else None
    # Before the flags: a section with none about heat says "cool" to whoever reads only it.
    out += [f"**{line}**\n" for line in heat_unread(plan.results, plan.segments, start)]

    any_flags = False
    for result in sorted(plan.results, key=lambda r: r.name):
        worst = worst_stretches(result, plan.segments, None)
        if not worst:
            continue
        any_flags = True
        out.append(f"- **{result.name}** ({len(result.flags)} flagged)")
        out.extend(_flag_line(plan, each) for each in worst[:WORST_N])
        if (rest := rest_of_them(plan, worst)) is not None:
            out.append(f"  - {rest}")
    doubts = unverified_in(plan)
    if doubts:
        out.append(f"- **not verified** ({len(doubts)} stretch(es), neither flagged nor cleared)")
        out.extend(f"  - {each.line}" for each in doubts[:WORST_N])
        if len(doubts) > WORST_N:
            out.append(f"  - and {len(doubts) - WORST_N} more")
    if not any_flags:
        out.append("No segment was flagged by any scorer that ran.")
    if said := flags_from_pace(plan):
        out += ["", said]
    silent = sorted(r.name for r in plan.results if not established(plan, r.name))
    if silent:
        # Beside the flags and not only under coverage: "no flags" from a scorer with nothing
        # to read is the one claim this section could make falsely.
        out += ["", f"Nothing was measured by: {', '.join(silent)}. Coverage says why."]
    out.append("")
    return out


def _kept_section(plan: Plan) -> list[str]:
    """What of this plan is an earlier pass's, and what an edit took off it (ADR 0092).

    A plan is scored again on machines and mornings that can see less than the first did. What
    they could not see again is still here, and this is where a runner reads how old it is.
    """
    kept = [(r.name, line) for r in plan.results if (line := kept_line(r)) is not None]
    lost = [
        (r.name, r.regrounded.describe())
        for r in plan.results
        if r.regrounded is not None and r.regrounded.lost_anything
    ]
    if not kept and not lost:
        return []
    out = ["## Not checked again", ""]
    if kept:
        out += [
            "This plan was scored again, and these could not be renewed. What they found before "
            "stands until something answers:",
            "",
            *(f"- **{name}** {line}" for name, line in kept),
            "",
        ]
    if lost:
        out += [
            "The line has moved since these were measured. What they said of the old ground is "
            "gone, and they have not looked at the new:",
            "",
            *(f"- **{name}** {line}" for name, line in lost),
            "",
        ]
    return out


_OUTCOMES = {
    "rerouted": "rerouted",
    "kept": "kept the line; no alternative scored better",
    "too_long": "kept the line; the better way round adds more than it is worth",
    "off_target": "kept the line; every way round takes the run off the distance asked for",
} | {why: f"kept the line; {said}" for why, said in NOTHING_SAID.items()}


def _tried_section(plan: Plan) -> list[str]:
    """Scope 9: the worst segments "with reasons and what was tried".

    Each alternative is named by its try and letter - `2B` - which is also its name on the
    HTML sheet's map, where it is a dashed line. By its try and not its round: a round ends when
    something is rerouted, and six tries that rerouted nothing were six times "Round 1" beside a
    terminal that said none.
    """
    out = ["## What was tried", ""]
    untried = _untried(plan)
    if not plan.attempts:
        why = (
            "this plan scores a line you supplied, and nothing was rerouted"
            if plan.request.mode == "repair"
            else "no alternative was drawn for any segment"
        )
        return [*out, f"Nothing: {why}.", "", *untried]
    heads = [_tried_head(each) for each in plan.attempts]
    joined = _windows(plan.attempts)
    for at, each in enumerate(plan.attempts):
        if at in joined:
            if (over := joined[at]) is not None:
                whole, ats = over
                said = f"{_tried_head(whole)} ({len(ats)} overlapping stretches)"
                out.append(f"- {_numbered(ats)}, {said}.")
            continue
        # Eight stretches with no place left to name and no line to describe read as one.
        if not each.options and heads[at] in heads[:at]:
            continue
        alike = [i for i, head in enumerate(heads) if head == heads[at] and i not in joined]
        ats = alike if not each.options else [at]
        times = f" ({len(ats)} such stretches)" if len(ats) > 1 else ""
        out.append(f"- {_numbered(ats)}, {heads[at]}{times}.")
        for option in each.options:
            name = "the line as it was" if option.label == "original" else option.label
            said = (
                TAKEN_SAID
                if option.since == "taken"
                else f"passed over: {option.length_delta_m:+.0f} m; {option.difference}"
            )
            out.append(f"  - `{at + 1}{option.option}` {name}, {said}")
    if any(each.options for each in plan.attempts) and (weighed := weights_said(plan.results)):
        out += ["", f"{weighed} The changes here are as measured."]
    count = tries(plan.attempts)
    out += ["", f"{count}. Every change is the passed-over line less the one kept.", ""]
    return [*out, *untried]


def _numbered(ats: Sequence[int]) -> str:
    """The tries one line is about, by the numbers that a flag further up gives them."""
    numbers = ", ".join(str(at + 1) for at in sorted(ats))
    return f"**{'Tries' if len(ats) > 1 else 'Try'} {numbers}**"


def _windows(attempts: Sequence[Attempt]) -> dict[int, tuple[Attempt, list[int]] | None]:
    """The attempts of one round at stretches that overlap, where none found another line, as one.

    The loop asks round a bad stretch with wider and wider margins, and one round in Portland had
    fifteen lines for the same four kilometres. By their place in `attempts`: the first of each
    group holds the whole of it and which they were, and the rest nothing.
    """
    alike: dict[tuple[object, ...], list[tuple[float, float, int]]] = {}
    for at, each in enumerate(attempts):
        if not each.options and each.start_m is not None and each.end_m is not None:
            key = (each.round, each.reason_code, each.scorer, each.outcome, each.past)
            alike.setdefault(key, []).append((each.start_m, each.end_m, at))
    out: dict[int, tuple[Attempt, list[int]] | None] = {}
    for spans in alike.values():
        groups: list[tuple[float, float, list[int]]] = []
        for start, end, at in sorted(spans):
            if groups and start < groups[-1][1]:
                first, last, ats = groups[-1]
                groups[-1] = (first, max(last, end), [*ats, at])
            else:
                groups.append((start, end, [at]))
        for start, end, ats in groups:
            if len(ats) > 1:
                out |= dict.fromkeys(ats)
                whole = attempts[min(ats)].model_copy(update={"start_m": start, "end_m": end})
                out[min(ats)] = (whole, ats)
    return out


def _tried_head(each: Attempt) -> str:
    where = (
        f"{each.start_m / 1000:.1f}-{each.end_m / 1000:.1f} km"
        if each.start_m is not None and each.end_m is not None
        else "ground this line no longer covers"
    )
    why = f" for `{each.reason_code}` ({each.scorer})" if each.reason_code else ""
    if each.outcome == "no_stop":
        return f"{where}{why}: kept the line; {no_stop_said(each)}"
    if each.past:
        why += f", by {each.past}"
    ended = _OUTCOMES[each.outcome]
    if each.scorer in ("gpx_verify", "avoided", "via") and each.outcome == "kept":
        ended = "kept the line; no alternative passed every check it has to"
    return f"{where}{why}: {ended}"


def _untried(plan: Plan) -> list[str]:
    """The hard flags no way round was looked for, the gaps no way across was, and what ended
    the looking.

    A plan that ran out of time names it under the manifest, 200 lines below a dangerous
    crossing it says nothing of. A supplied line that was only scored was never to be improved.
    """
    if plan.request.mode == "repair" and not plan.attempts:
        return []
    segments = {s.id: s for s in plan.segments}
    left = [
        f
        for f in plan.residual_flags
        if f.kind is FlagKind.HARD
        and (a_way_round_clears(f) or is_gap(f))
        and f.segment_id in segments
        and not attempts_for(plan, segments[f.segment_id], f)
    ]

    def begin(gaps: bool) -> list[float]:
        return sorted(segments[f.segment_id].cum_start_m for f in left if is_gap(f) is gaps)

    said = [
        ("Hard flags with no way round looked for", begin(False)),
        ("Long ways without water with no way past any looked for", begin(True)),
        ("Gaps in the line with no way across looked for", _untried_gaps(plan)),
    ]
    ended = why_stopped(plan.manifest.degradation)
    why = f": {ended}" if ended else ""
    done = sum(a.outcome == "rerouted" for a in plan.attempts)
    if plan.route.source == "edited":
        # An edit scores the line it is given and tries nothing, so the rounds are not the reason.
        why = ": the line was changed after the rounds. `longrun repair plan.json` looks for one"
    elif not ended and done:
        why = (
            f": {done} other stretch(es) were rerouted first. "
            "`longrun repair plan.json` goes on from here"
        )
    out = []
    for name, metres in said:
        places = list(dict.fromkeys(f"{m / 1000:.1f}" for m in metres))
        if places:
            more = f" and {len(places) - WORST_N} more" if len(places) > WORST_N else ""
            out += [f"**{name}**, at km {', '.join(places[:WORST_N])}{more}{why}.", ""]
    return out


def _untried_gaps(plan: Plan) -> list[float]:
    """Where the line jumps and the rounds never asked for a way across, less what the runner
    locked: check 3 says that itself."""
    check = next((c for c in plan.verify.results if c.number == 3), None) if plan.verify else None
    if check is None or check.status != "failed":
        return []
    asked = [
        (a.start_m, a.end_m)
        for a in plan.attempts
        if a.reason_code == check.name and a.start_m is not None and a.end_m is not None
    ]
    at = [point.cum_dist_m for point in plan.route.points]
    gaps = [(at[i - 1], at[i]) for i in gap_indices(plan.route)]
    return [
        begins
        for begins, ends in gaps
        if not any(start < ends and end > begins for start, end in asked)
        and not any(lock.holds(begins, ends) for lock in plan.request.locked)
    ]


def _imagery_section(plan: Plan) -> list[str]:
    """What the imagery spot-check saw (scope 8.1 step 8), and how far to believe it."""
    if not plan.observations:
        return []
    out = [
        "## Seen in aerial imagery",
        "",
        "A model looked at a photo of each of these. Advisory: it changed no flag.",
        "",
    ]
    out.extend(f"- `{o.segment_id}` ({o.reason}): {o.text}" for o in plan.observations)
    out.append("")
    return out


def _trade_offs_section(plan: Plan) -> list[str]:
    """Close calls the loop settled itself, so none is settled silently (scope 8.4, ADR 0067)."""
    if not plan.trade_offs:
        return []
    out = ["## Close calls the planner settled", ""]
    for trade in plan.trade_offs:
        if trade.chosen is not None and trade.passed_over is not None:
            out.append(f"- `{trade.segment_id}`: kept {trade.chosen} over {trade.passed_over}")
        else:
            out.append(f"- `{trade.segment_id}`: {trade.option_a} vs {trade.option_b}")
        out.append(f"  {trade.comparison}")
    out.append("")
    return out


def _verify_section(verify: VerifyReport | None, segments: Sequence[Segment]) -> list[str]:
    if verify is None:
        return []
    out = ["## Verification", "", f"{verify.summary()}.", ""]
    for check in verify.results:
        if check.status == "passed":
            continue
        label = "FAILED" if check.status == "failed" else "skipped"
        detail = f" — {check.detail}" if check.detail else ""
        out.append(f"- [{label}] {check.number}. {check.name}{detail}")
        found = offenders_said(check, segments)
        out.extend(f"  - {each}" for each in found[:WORST_N])
        if len(found) > WORST_N:
            out.append(f"  - {len(found) - WORST_N} more")
    out.append("")
    return out


def _warnings_section(plan: Plan, pacing_caveats: list[str] | None) -> list[str]:
    """Explicit warnings (scope 9): pacing extrapolation, missing data."""
    warnings = closed_first([*(pacing_caveats or []), *plan.warnings])
    if not warnings:
        return []
    out = ["## Warnings", ""]
    out.extend(f"- {w}" for w in warnings)
    out.append("")
    return out


def _coverage_section(plan: Plan) -> list[str]:
    """Which sources were checked and which were not (scope 3.6, 9).

    The unchecked list comes first and is never omitted. It is the part of the sheet that
    keeps the rest honest.
    """
    out = ["## Coverage", ""]
    unchecked = plan.coverage.unchecked()
    checked = plan.coverage.checked()

    if unchecked:
        out.append(f"**Not checked ({len(unchecked)}):**")
        out.append("")
        out.extend(f"- {entry}" for entry in unchecked)
        out.append("")
    else:
        out += ["Every source consulted for this plan returned data.", ""]

    if checked:
        out.append(f"**Checked ({len(checked)}):**")
        out.append("")
        # Nine scorers each read the ways, and one line says as much as nine.
        lines = Counter(str(entry) for entry in checked)
        out.extend(f"- {line}" + (f" ({n} times)" if n > 1 else "") for line, n in lines.items())
        out.append("")
    return out


def _manifest_section(plan: Plan) -> list[str]:
    """Data-snapshot pins and budgets used (scope 6.4, 9)."""
    out = ["## Manifest", ""]
    # ADR 0021 promised this line in September and nothing wrote it: the vector the router
    # drew with, said in words when it is neutral. Absent for a route nobody routed.
    if plan.manifest.drawn_with is not None:
        out.append(f"- Drawn with: {plan.manifest.drawn_with.text}")
    snapshot = plan.manifest.snapshot
    pins: dict[str, object] = {
        "Region": snapshot.region,
        "Routing graph": snapshot.graph,
        "OSM extract": snapshot.osm_extract_date,
        "HPMS vintage": snapshot.hpms_vintage,
        "DEM resolution (m)": (
            None if snapshot.dem_resolution_m is None else f"{snapshot.dem_resolution_m:.1f}"
        ),
        "Canopy version": snapshot.canopy_version,
        # Scope 6.4 names all three; each is a table, so one line a table.
        "GTFS feeds": _versions(snapshot.gtfs_feed_versions),
        "Adapters": _versions(snapshot.adapter_versions),
        "Layers": _versions(snapshot.layer_vintages),
        "Other": _versions(snapshot.extra),
    }
    recorded = {k: v for k, v in pins.items() if v}
    if recorded:
        out.extend(f"- {k}: {v}" for k, v in recorded.items())
    else:
        out.append("- No data-snapshot versions recorded.")

    manifest = plan.manifest
    if manifest.tool_calls:
        calls = Counter(call.tool for call in manifest.tool_calls)
        cached = sum(1 for call in manifest.tool_calls if call.cached)
        out.append(
            f"- {len(manifest.tool_calls)} tool calls, {manifest.total_elapsed_s:.1f} s total"
            + _of(manifest, "seconds", " s")
            + (f", {cached} from cache" if cached else "")
        )
        slowest = sorted(manifest.tool_calls, key=lambda c: -c.elapsed_s)[:SLOWEST_N]
        out.append("- Slowest: " + ", ".join(f"{c.tool} {c.elapsed_s:.1f} s" for c in slowest))
        repeated = [f"{tool} x{n}" for tool, n in sorted(calls.items())]
        out.append(f"- Calls: {', '.join(repeated)}")
    # Always, including the zero. Scope 6.4 puts budgets in the manifest and scope 9 puts
    # the manifest on the sheet, and "this plan replayed a cassette and called nothing" is
    # the more interesting of the two readings - a number that only appears when it is
    # non-zero cannot report that.
    # A plan stored before the router on this machine had a count of its own has it in the first.
    router = (
        f"{manifest.router_calls_used}{_of(manifest, 'router_calls')} to this machine's router, "
        if "router_calls" in manifest.caps
        else ""
    )
    out.append(
        f"- {manifest.api_calls_used}{_of(manifest, 'api_calls')} external API call(s), {router}"
        f"{manifest.imagery_tiles_used}{_of(manifest, 'imagery_tiles')} imagery tile(s), "
        f"{manifest.model_calls_used}{_of(manifest, 'model_calls')} model call(s)"
    )
    carried = sum(1 for r in plan.results if r.carried and not r.kept)
    if carried:
        out.append(f"- {carried} scorer result(s) carried from an earlier pass, not re-measured")
    if plan.manifest.degradation:
        out.append(f"- Notes: {'; '.join(plan.manifest.degradation)}")
    out.append("")
    return out


def _versions(pins: dict[str, str]) -> str:
    return ", ".join(f"{name} {version}" for name, version in sorted(pins.items()))


def _of(manifest: Manifest, what: str, unit: str = "") -> str:
    """` of 200`, or nothing for a plan stored before the caps were."""
    cap = manifest.caps.get(what)
    return "" if cap is None else f" of {cap:.0f}{unit}"


def _attribution_section(plan: Plan) -> list[str]:
    from longrun.core.export.departures import feed_credits

    credits = "".join(f"\n- {line}" for line in feed_credits(plan))
    return ["## Attribution", "", attribution.render(attribution.sources_of(plan)) + credits, ""]


def _cross_at_section(plan: Plan) -> list[str]:
    """The signals the plan counts on, for roads the line follows. Absent when there are none."""
    signals = plan.signals_to_cross_at
    if not signals:
        return []
    return [
        "## Cross at the signal",
        "",
        "The line runs along these roads and leaves on the other side. No crossing is flagged "
        "because there is a signal on the way, so cross there and nowhere else.",
        "",
        *(f"- {signal.label}" for signal in signals),
        "",
    ]


def _cue_section(plan: Plan) -> list[str]:
    """Scope 9's cue sheet - the artifact a runner actually carries.

    Always printed, per this module's rule. Every cue rather than a worst-N: a truncated
    cue sheet is useless, and 400 turns is ~24 kB against the 400 kB the sheet is capped at.

    The four "not produced" reasons are four different facts and are never collapsed into
    "no turns": a runner told a route has none, when it has forty, has been misinformed.
    """
    out = ["## Cue sheet", ""]
    sheet = plan.cues
    # Printed with or without the turns: the plan counts on each of them (ADR 0002).
    crossings = [
        (s.cum_dist_m, f"- {s.cum_dist_m / 1000:6.2f} km  {s.label}")
        for s in plan.signals_to_cross_at
    ]
    only = [line for _, line in crossings] + [""] if crossings else []
    if not sheet.checked:
        return [*out, f"Not produced: {sheet.reason or 'no reason recorded'}.", "", *only]
    if not sheet.cues:
        return [*out, "The router returned no turns for this route.", "", *only]

    ambiguous = len(sheet.ambiguous)
    summary = f"{sheet.turn_count} turn(s) over {plan.route.length_m / 1000:.1f} km."
    if ambiguous:
        summary += f" {ambiguous} flagged as ambiguous."
    if sheet.left_out:
        summary += (
            f" {sheet.left_out} more that the router read off this line were left out: they "
            f"are not turns this route makes."
        )
    out += [summary, ""]
    turns = []
    for cue in sheet.cues:
        street = cue.street_name or cue.way or "unnamed way"
        line = f"- {cue.cum_dist_m / 1000:6.2f} km  {cue.manoeuvre:<12} {street}"
        if cue.ambiguous and cue.ambiguity:
            line += f"  — {cue.ambiguity}"
        turns.append((cue.cum_dist_m, line))
    return [*out, *(line for _, line in sorted([*turns, *crossings], key=lambda t: t[0])), ""]


def _watch_section(plan: Plan) -> list[str]:
    """What a watch will not show, said where the runner reads it. Absent when it all fits."""
    from longrun.core.export.formats import watch_lines

    lines = watch_lines(plan)
    return ["## On a watch", "", *lines] if lines else []


def _summary_of(plan: Plan, scorer: str) -> dict[str, Any] | None:
    """One scorer's route-level measurement, or None if it did not run.

    Every section below is a *rendering* of numbers that have existed since the scorer that
    produces them landed. None of them measures anything new.
    """
    from longrun.core.scorers._common import ROUTE_SUMMARY_ID

    result = plan.result(scorer)
    if result is None:
        return None
    for measurement in result.measurements:
        if measurement.segment_id == ROUTE_SUMMARY_ID:
            return dict(measurement.values)
    return None


def _not_run(plan: Plan, scorer: str) -> str:
    """Why a scorer produced nothing, read from the coverage manifest rather than guessed."""
    for entry in plan.coverage.entries:
        if entry.source == scorer and not entry.checked:
            return entry.reason or "not checked"
    return "did not run"


#: A carry this much smaller, as a share, is worth a line of its own.
_BUYING_SAVES = 0.2


def _carry_if_bought(plan: Plan, carry_ml: float) -> str | None:
    """What the carry would be with water bought where food is sold, where that is much less.

    A tap counts as water and a shop does not, because a shop may be shut and sells rather than
    gives. "Carry 5982 ml" over a street with 178 shops on it still needs the other number. Where
    that number rests on shops whose hours are not known, the one that does not is beside it.
    """
    bought = _carry_past(plan, "minutes_to_open_food")
    if bought is None or carry_ml <= 0 or bought > carry_ml * (1 - _BUYING_SAVES):
        return None
    said = (
        f"- With water bought at the places selling food on the way: about **{bought:.0f} ml**, "
        "if they are open and sell it"
    )
    sure = _carry_past(plan, "minutes_to_food_known_open")
    if sure is None or bought > sure * (1 - _BUYING_SAVES):
        return said
    return f"{said}; **{sure:.0f} ml** counting only those known to be open"


def _carry_past(plan: Plan, food: str) -> float | None:
    """What to carry to the next tap or the next place of `food`, at the furthest from either."""
    from longrun.core.scorers.resupply_schedule import ML_PER_MINUTE

    result = plan.result("resupply_schedule")
    if result is None or not plan.etas:
        return None
    values = {m.segment_id: m.values for m in result.measurements}
    longest = 0.0
    for segment in plan.segments:
        here = values.get(segment.id)
        if here is None or food not in here:
            return None
        ahead = [here.get("minutes_to_open_water"), here[food]]
        known = [float(each) for each in ahead if isinstance(each, int | float)]
        left = (plan.etas[-1] - plan.etas[segment.start_idx]).total_seconds() / 60.0
        longest = max(longest, min([left, *known]))
    return longest * ML_PER_MINUTE


def _resupply_section(plan: Plan) -> list[str]:
    """Scope 9: water and toilet gaps **in minutes**, and a suggested carry.

    Minutes rather than metres is why `resupply_schedule` exists beside `services_along`: a
    fountain 400 m ahead and a cafe 400 m ahead are the same distance and not the same fact
    at 06:30.
    """
    out = ["## Water, toilets and carry", "", *_dated(plan, "resupply_schedule")]
    values = _summary_of(plan, "resupply_schedule")
    if values is None:
        out += [f"Not established: {_not_run(plan, 'resupply_schedule')}.", ""]
        return out

    from longrun.core.scorers.resupply_schedule import food_gap_said, without_hours_said

    def _minutes(key: str) -> str:
        value = values.get(key)
        return "none found" if not isinstance(value, int | float) else f"{float(value):.0f} min"

    out += [
        f"- Longest stretch with no **open water**: {_minutes('max_dry_gap_min')}",
        f"- Longest with no **open toilet**: {_minutes('max_toilet_gap_min')}",
        f"- Longest with no **open food**: {food_gap_said(values) or 'none found'}",
    ]
    if (unlisted := without_hours_said(values)) is not None:
        out.append(f"- {unlisted}")
    carry = values.get("suggested_carry_ml")
    capacity = values.get("carry_capacity_ml")
    if isinstance(carry, int | float):
        line = f"- Suggested carry: **{float(carry):.0f} ml**"
        if isinstance(capacity, int | float):
            line += f" against a {float(capacity):.0f} ml capacity"
            if float(carry) > float(capacity):
                refills = values.get("refills_needed")
                if isinstance(refills, int):
                    line += f" - you will need to refill at least {refills} time(s)"
                elif "refills_needed" in values:
                    line += " - and no choice of open water on the way covers it"
                else:  # a plan stored before the refills were counted
                    line += " - you will need to refill"
        out.append(line)
        if (bought := _carry_if_bought(plan, float(carry))) is not None:
            out.append(bought)
    from longrun.core.scorers.heat import WBGT_SOFT_C

    wbgt = values.get("wbgt_used_c")
    if not isinstance(wbgt, int | float):
        if "wbgt_used_c" in values:
            out.append("- The limits on dry gaps are those of a cool day: the heat is not known")
    elif float(wbgt) > WBGT_SOFT_C:
        out.append(f"- The limits on dry gaps are shorter for the heat: WBGT {float(wbgt):.1f} C")
    unreadable = values.get("services_with_unreadable_hours")
    if isinstance(unreadable, int | float) and unreadable:
        out.append(
            f"- {int(unreadable)} place(s) had opening hours this build cannot parse, and are "
            f"counted as available with reduced confidence"
        )
    out.append("")
    return out


def _dark_line(dark_m: float, lighting: Mapping[str, Any]) -> str:
    """How much of the ground run in the dark is lit, is not, and is not known to be either."""
    said = f"{dark_m / 1000:.2f} km is run in darkness"
    unlit_m = float(lighting.get("unlit_dark_m") or 0.0)
    unknown_m = lighting.get("unknown_lit_dark_m")
    if unknown_m is None:  # A plan stored before it was counted.
        return f"{said}, of which {unlit_m / 1000:.2f} km is on ways tagged unlit."
    # In whole tens of metres, so that the three come to the figure before them.
    whole, unlit = round(dark_m / 10), round(unlit_m / 10)
    unknown = min(round(float(unknown_m) / 10), whole - min(unlit, whole))
    lit = max(0, whole - unlit - unknown)
    return (
        f"{said}: {lit / 100:.2f} km on ways tagged lit, {unlit / 100:.2f} km on ways tagged "
        f"unlit, and {unknown / 100:.2f} km where the map does not say."
    )


def _light_lines(plan: Plan) -> list[str]:
    lighting = _summary_of(plan, "lighting")
    if lighting is None:
        return []
    starts = "in daylight" if lighting.get("starts_in_daylight") else "after dark"
    finishes = "in daylight" if lighting.get("finishes_in_daylight") else "after dark"
    out = [f"Daylight: starts {starts}, finishes {finishes}."]
    dark_m = lighting.get("dark_m")
    if isinstance(dark_m, int | float) and dark_m:
        out.append(_dark_line(float(dark_m), lighting))
    return [*out, ""]


def _sun_heat_section(plan: Plan) -> list[str]:
    """Scope 9: sun and heat **by hour**, and daylight status, with the air's figures."""
    from longrun.core.plan.by_hour import by_hour

    out = [
        "## Sun and heat by hour",
        "",
        *_dated(plan, "microclimate", "sun_exposure", "heat_stress", "lighting", "air_quality"),
    ]
    air, light = _air_quality_lines(plan), _light_lines(plan)
    if not established(plan, "heat_stress") and not established(plan, "sun_exposure"):
        return [
            *out,
            "Not established: neither heat stress nor sun exposure ran.",
            "",
            *light,
            *air,
        ]

    hours = by_hour(plan)
    if hours:
        out += [
            "| Hour | Km | Air | Max WBGT | Shade | Sun |",
            "|---|---|---|---|---|---|",
        ]
        for hour in hours:
            dark = hour.dark_fraction is not None and hour.dark_fraction >= 0.5
            energy = hour.energy_j_m2
            cells = (
                f"{hour.start:%H:%M}" + (" (dark)" if dark else ""),
                f"{hour.from_km:.1f}-{hour.to_km:.1f}",
                "-" if hour.temp_c is None else f"{hour.temp_c:.0f} C",
                "-" if hour.max_wbgt_c is None else f"{hour.max_wbgt_c:.1f} C",
                "-" if hour.shaded_fraction is None else f"{hour.shaded_fraction * 100:.0f}%",
                "-" if energy is None else f"{energy / 1e6:.2f} MJ/m2",
            )
            out.append("| " + " | ".join(cells) + " |")
        out.append("")
        if plan.result("sun_exposure") is not None:
            # Scope 9: exposure is reported neutrally, and scored only as the profile asks.
            out += [
                "Shade is a measurement, not a verdict: "
                + (
                    _sun_weighed(plan)
                    if plan.profile.scores_sun
                    else "your profile gives sun no weight, so it was never held against a line."
                ),
                "",
            ]

    return [*out, *light, *air]


def _sun_weighed(plan: Plan) -> str:
    """What the runner's own weight for sun was held against, and where it could not be."""
    said = "your profile gives sun a weight, and that is what any sun flag uses."
    missed = sun_unread(plan.results, plan.segments)
    return " ".join([said, *missed])


def _air_quality_lines(plan: Plan) -> list[str]:
    """Scope 7.4's AQI and PM2.5. No scorer flags them, so no other section would show them."""
    result = plan.result("air_quality")
    values = [m.values for m in result.measurements] if result is not None else []

    def worst(key: str) -> float | None:
        found = (v.get(key) for v in values)
        return max(
            (float(value) for value in found if isinstance(value, int | float)), default=None
        )

    said = []
    aqi, expected = worst("us_aqi"), worst("pm2_5_ug_m3")
    monitor, sensor = worst("observed_pm2_5_ug_m3"), worst("sensor_pm2_5_ug_m3")
    summary = _summary_of(plan, "air_quality") or {}
    source, agency = summary.get("source"), summary.get("worst_forecast_category")
    if aqi is not None:
        said.append(f"US AQI up to {aqi:.0f}" + (f", from {source}" if source else ""))
    if agency:  # An agency may give this and no number, and the number is then a model's.
        said.append(f'the agency\'s forecast is "{agency}"')
    if expected is not None:
        said.append(f"PM2.5 up to {expected:.1f} ug/m3 expected")
    if not said and (monitor is not None or sensor is not None):
        said.append("no forecast for the hours of this run")
    if monitor is not None:
        said.append(f"{monitor:.1f} ug/m3 at the nearest monitor when this was planned")
    if sensor is not None:
        said.append(f"{sensor:.1f} ug/m3 at the nearest PurpleAir sensor when this was planned")
    if not said:
        return ["Air quality: not established.", ""]
    # Kept from another start or day, for want of an answer about this one.
    old = result is not None and result.kept and result.carried_from
    of = f", as it was for {old:%Y-%m-%d %H:%M}" if old else ""
    return [f"Air quality{of}: {'; '.join(said)}. Measured only: no score uses it.", ""]


#: Whether anything still runs at the finish, as the page says it.
_SERVED = {"True": "running", "False": "none"}


#: What the table has for a start that meets nothing shut. Not that nothing is: a gate whose hours
#: are not on the map is not known of.
NOTHING_SHUT = "nothing known of"


def _start_time_section(plan: Plan) -> list[str]:
    """Scope 9's start-time table.

    Gated on the **scorer's candidates**, not on `PlanRequest.start_window`.

    That gate is unchanged since M10 and the reason for it is not. M10 wrote that the field
    "has two references in the whole tree - its own declaration and its own validator", so a
    section gated on it would render on zero plans. **M11.6 made that false**: `longrun plan
    --start-window` sets it, it reaches the scorers as `ScorerContext.start_window`, and
    `start_time_optimizer` sweeps within it rather than around the requested start. This
    paragraph survived the merge of M11 and M13 saying otherwise, because M11 never touched
    this file and M13 only corrected a golden count inside it - which is the merge hazard
    M13.6 wrote about, arriving in the file that described it.

    The gate still belongs on the candidates, for a better reason than the old one: a plan
    with **no** window still gets a sweep, so candidates render the section on every plan
    that ran the scorer, and a gate on the window would hide it from the majority that
    never set one.

    So the hours here are the sweep the optimizer ran. Where the runner gave a window the
    sweep is bounded by it, and where they did not it is the optimizer's own fixed span
    either side of the requested start - "when, within these hours" against "would earlier
    be better". The sheet must not present the second as though the runner had asked it.
    """
    from longrun.core.data.timetable import HORIZON_MIN
    from longrun.core.scorers.start_time_optimizer import CANDIDATE_PREFIX

    result = plan.result("start_time_optimizer")
    rows = [
        m
        for m in (result.measurements if result is not None else [])
        if m.segment_id.startswith(CANDIDATE_PREFIX)
    ]
    window = plan.request.start_window
    if not rows:
        if window is None:
            return []
        why = next((e.reason for e in result.coverage if e.reason), None) if result else None
        return [
            "## If you started at a different time",
            "",
            f"Not established: you gave {window.earliest:%H:%M} to {window.latest:%H:%M}, and no "
            f"start in it was compared{f' ({why})' if why else ''}.",
            "",
        ]
    limited = plan.request.time_constraints.any and bool(plan.etas)
    broken = _limits_broken(plan, [str(row.values["start"]) for row in rows]) if limited else {}
    # Only where some start meets something shut (ADR 0152).
    shut = any("on_arrival" in row.values for row in rows)
    out = [
        "## If you started at a different time",
        "",
        *_dated(plan, "start_time_optimizer"),
        "The optimizer's own sweep around the requested start, not a window you asked for."
        if window is None
        else f"Within the window you gave, {window.earliest:%H:%M} to {window.latest:%H:%M}.",
        *([f"You asked to {_limits_said(plan)}."] if limited else []),
        "",
        "| Start | Finish | Sunlit | Dark min | Peak WBGT | Water, food, toilets not shut | "
        f"Transit within {HORIZON_MIN // 60} h |"
        + (" Shut when you get there |" if shut else "")
        + (" Your time limits |" if limited else ""),
        "|---|---|---|---|---|---|---|" + "---|" * (shut + limited),
    ]
    requested = plan.etas[0].strftime("%H:%M") if plan.etas else None
    for row in rows:
        values = row.values

        def _num(key: str, digits: str, scale: float = 1.0, values: Any = values) -> str:
            value = values.get(key)
            if not isinstance(value, int | float):
                return "-"
            return format(float(value) * scale, digits)

        start = str(values.get("start") or row.segment_id[len(CANDIDATE_PREFIX) :])
        mark = " <-" if requested and start == requested else ""
        out.append(
            f"| {start}{mark} | {values.get('finish') or '-'} | "
            f"{_num('sunlit_fraction', '.0f', 100.0)}% | {_num('dark_minutes', '.0f')} | "
            f"{_num('peak_wbgt_c', '.1f')} | {_num('water_open', '.0f')} | "
            f"{_SERVED.get(str(values.get('finish_served')), '-')} |"
            + (f" {values.get('on_arrival') or NOTHING_SHUT} |" if shut else "")
            + (f" {broken.get(start) or 'kept'} |" if limited else "")
        )

    if broken and len(broken) == len(rows):
        out += ["", "No start here keeps every time limit you gave, so none is called the best."]
    elif hints := _best_starts(plan, [r.values for r in rows], broken):
        among = ", of the starts that keep your time limits" if broken else ""
        out += ["", f"Best on this route{among}: " + ", ".join(hints) + "."]
    if plan.start_choice is not None:
        # ADR 0067: the planner takes a choice rather than asking about it, and says so.
        chose = plan.start_choice
        when = f"{chose.start:%H:%M}{_next_day(plan, chose.start)}"
        out += ["", f"This plan starts at {when}: {chose.reason}."]
    out.append("")
    return out


def _limits_said(plan: Plan) -> str:
    """Scope 6.4's limits as they were given, for the table whose rows are held to them."""
    limits, said = plan.request.time_constraints, []
    for words, at in (
        ("start no earlier than", limits.earliest_start),
        ("finish by", limits.arrive_by),
    ):
        if at is not None:
            said.append(f"{words} {at:%H:%M}{_next_day(plan, at)}")
    if limits.total_budget is not None:
        whole = round(limits.total_budget.total_seconds() / 60)
        said.append(f"take no more than {whole // 60}:{whole % 60:02d}")
    return " and ".join(said)


def _limits_broken(plan: Plan, starts: Sequence[str]) -> dict[str, str]:
    """The starts of the sweep that break a time limit, each with which and by how much.

    Asked here and not of the scorer, which is never handed the request (ADR 0033). It is asked
    as `choose_start` asks it, so the table and the hour the planner took cannot disagree.
    """
    limits = plan.request.time_constraints
    takes, place = plan.etas[-1] - plan.etas[0], start_of(plan.route)
    out = {}
    for start in starts:
        at = moment_of({"start": start}, plan.etas[0], plan.request.start_window)
        if over := overruns_min(limits, at, at + takes, place):
            out[start] = "; ".join(said_of(code, minutes) for code, minutes in over.items())
    return out


def _best_starts(plan: Plan, rows: Sequence[dict[str, Any]], broken: Collection[str]) -> list[str]:
    """The coolest and the shadiest start, of those that keep the runner's time limits.

    The scorer's own where nothing is broken. It names them from every hour it swept.
    """
    summary = _summary_of(plan, "start_time_optimizer") or {}
    hints = []
    for word, axis in (("coolest", "peak_wbgt_c"), ("shadiest", "sunlit_fraction")):
        best = summary.get(f"{word}_start")
        if best in broken:
            kept = [r for r in rows if r["start"] not in broken and r.get(axis) is not None]
            best = min(kept, key=lambda r: float(r[axis]))["start"] if kept else None
        if best:
            row = next((r for r in rows if r["start"] == best), {})
            meets = f" ({row['on_arrival']})" if row.get("on_arrival") else ""
            hints.append(f"{word} {best}{meets}")
    return hints


def _departures_lines(plan: Plan) -> list[str]:
    """The finish's board and every bailout's next departures (M26.11, ADR 0065).

    Scope 9's "bailout points with times". The sheet listed the segments with no exit and
    never the exits themselves; a runner deciding at 32 km wants the station and the train.
    """
    from longrun.core.export.departures import bailout_rows, finish_board, unread
    from longrun.core.models.transit import bound_for, last_said, line_times
    from longrun.core.scorers.transit import away_said

    out: list[str] = []
    board = finish_board(plan)
    if board is not None:
        found = _summary_of(plan, "transit") or {}
        away, walked = found.get("finish_stop_m"), bool(found.get("finish_stop_walked"))
        walk = f"{away_said(away, walked=walked)}, " if isinstance(away, int | float) else ""
        out.append(
            f"**At the finish:** {board.station or board.stop_key}, "
            f"{walk}reached ~{board.arrive_at:%H:%M}{'' if walked else ' at the soonest'}."
        )
        if board.lines:
            for line in board.lines:
                times = ", ".join(line_times(line))
                last = f"; {last_said(line)}" if line.last else ""
                out.append(f"- {bound_for(line.route, line.headsign)}: {times}{last}")
        else:
            out.append(f"- {board.summary()}")
        out += [f"- ({note})" for note in board.notes()]
        out.append("")
    rows = bailout_rows(plan)
    if rows:
        out += [
            "| km | at the stop | station | straight line | next departures |",
            "|---:|---|---|---:|---|",
        ]
        for row in rows:
            reached = f"{row.reached:%H:%M}" if row.reached else "-"
            walk = f"{row.walk_m:.0f} m" if row.walk_m is not None else "-"
            out.append(f"| {row.km:.1f} | {reached} | {row.station} | {walk} | {row.departures} |")
        out.append("")
    lines = unread(plan)
    if lines:
        out += [f"{line.rstrip('.')}." for line in lines] + [""]
    return out


def _urgent_care_line(plan: Plan) -> list[str]:
    """The nearest place to be taken to, by name and distance, beside the ways to get out."""
    from longrun.core.scorers.services import (
        MEDICAL_REACH_M,
        NO_HOURS,
        OPEN_IN_PASSING,
        UNREAD_HOURS,
        who_for,
    )

    within = f"within {MEDICAL_REACH_M / 1000:.0f} km of the route"
    read = _summary_of(plan, "services_along")
    if read is None or "medical_count" not in read:
        return ["Urgent care: not established."]
    shut = int(read.get("medical_shut_count") or 0)
    first_shut = _shut_care(read) if shut else ""
    marked = sorted(
        (w for w in plan.waypoints if w.kind == "medical" and w.offset_m is not None),
        key=lambda w: (w.offset_m or 0.0, w.cum_dist_m),
    )
    near = marked[0] if marked else None
    if near is None or near.offset_m is None:
        if shut:
            none = f"**No urgent care {within} is open when you pass.**"
            return [f"{none} The nearest, {first_shut}."]
        return [f"No urgent care was found {within}."]
    others = int(read["medical_count"] or 0) - 1
    more = f"; {others} more {within}" if others > 0 else ""
    if shut and more:
        more += f", {shut} of them shut when you pass"
    every = (OPEN_IN_PASSING, NO_HOURS, UNREAD_HOURS)
    hours = next((f", {said}" for said in every if said in (near.detail or "")), "")
    nearer = float(read.get("nearest_shut_medical_m") or 0.0) < near.offset_m if shut else False
    known = next((w for w in marked if OPEN_IN_PASSING in (w.detail or "")), None)
    surer = (
        f" The nearest known to be open when you pass: {_named(known.label)}"
        f"{who_for(known.label)}, {known.offset_m or 0.0:.0f} m from the route at "
        f"{known.cum_dist_m / 1000:.1f} km."
        if known and known is not near
        else ""
    )
    return [
        f"**Nearest urgent care:** {_named(near.label)}{who_for(near.label)}, "
        f"{near.offset_m:.0f} m from the route at {near.cum_dist_m / 1000:.1f} km{hours}{more}."
        + surer
        + (f" Nearer, {first_shut}." if nearer else "")
    ]


def _shut_care(read: Mapping[str, Any]) -> str:
    """The nearest urgent care that is shut: where it is, when it is passed, and when it opens."""
    at = read.get("nearest_shut_medical_cum_m")
    opens = read.get("nearest_shut_medical_opens")
    return (
        f"{_named(str(read.get('nearest_shut_medical')))}, "
        f"{float(read.get('nearest_shut_medical_m') or 0.0):.0f} m from the route"
        + (f" at {at / 1000:.1f} km" if isinstance(at, int | float) else "")
        + f", is shut when you pass at {read.get('nearest_shut_medical_at')}"
        + (f" and opens at {opens}" if opens else "")
    )


def _named(label: str) -> str:
    return "one with no name on the map" if label == "medical" else label


def _phone_line(plan: Plan) -> list[str]:
    """What each carrier leaves without signal (scope 7.7). A flag is raised only where none of
    them has any, and a runner carries one phone."""
    result = plan.result("cell_coverage")
    summary = _summary_of(plan, "cell_coverage")
    longest = (summary or {}).get("longest_gap_by_carrier")
    if result is None or not longest:
        why = next((c.reason for c in (result.coverage if result else ()) if not c.checked), None)
        return [f"Phone signal: not established - {why or _not_run(plan, 'cell_coverage')}."]
    gaps = {}
    for each in str(longest).split("; "):
        carrier, _, gap = each.removesuffix(" km").rpartition(" ")
        gaps[carrier] = float(gap)
    length_km = plan.route.length_m / 1000.0
    none = [name for name, km in gaps.items() if km >= length_km - 0.1]
    some = {name: km for name, km in gaps.items() if name not in none and km >= PHONE_GAP_KM}
    said = []
    if none:
        said.append(f"none from {' or '.join(none)} anywhere on this line")
    said += [f"{name} has none for {km:.1f} km in one stretch" for name, km in some.items()]
    if rest := [name for name in gaps if name not in none and name not in some]:
        said.append(f"{', '.join(rest)}: no gap of {PHONE_GAP_KM:.0f} km")
    if lost := (summary or {}).get("carriers_not_read"):
        said.append(f"{lost}: not known, that part of the map could not be read")
    of = " in May 2021" if any(c.source == "fcc_lte" for c in result.coverage) else ""
    return [f"Phone signal, as the carriers filed it{of}: {'; '.join(said)}."]


def _logistics_section(plan: Plan) -> list[str]:
    """Scope 9: bailouts and crew points, with times.

    Bailouts render **without** a time in their measurement, and none is added to it: the
    renderer already has `plan.etas` and `plan.segments`, and putting an ETA into
    `SegmentMeasurement.values` would move `measurements_sha256` on seven routes for a value
    that is derivable right here.
    """
    from longrun.core.scorers.crew_points import (
        MEET_PREFIX,
        SHOWN_DRIVE_FROM,
        SHOWN_DRIVE_MIN,
        no_drives,
        shown_of,
    )

    out = [
        "## Getting out, and being met",
        "",
        *_dated(plan, "bailouts", "transit", "crew_points"),
    ]

    result = plan.result("bailouts")
    if result is None or not established(plan, "bailouts"):
        out.append(f"Bailouts: not established - {_not_run(plan, 'bailouts')}.")
    else:
        stranded = [f for f in result.flags if f.reason_code == "no_bailout_in_reach"]
        if not stranded:
            read = _summary_of(plan, "bailouts") or {}
            both = read.get("transit_checked", True) and read.get("roads_checked", True)
            only = "a road" if read.get("roads_checked", True) else "a transit stop"
            out.append(
                "Every segment has an exit within reach."
                if both
                else f"Every segment has {only} within reach; nothing else was looked for."
            )
        else:
            by_segment = {s.id: s for s in plan.segments}
            out.append(f"**{len(stranded)} segment(s) with no exit in reach:**")
            for flag in stranded[:WORST_N]:
                segment = by_segment.get(flag.segment_id)
                when = ""
                if segment is not None and plan.etas:
                    when = f" (~{plan.etas[min(segment.start_idx, len(plan.etas) - 1)]:%H:%M})"
                where = "" if segment is None else f"{segment.cum_start_m / 1000:.1f} km"
                out.append(f"- {where}{when} - {flag.detail or flag.reason_code}")
            if len(stranded) > WORST_N:
                out.append(f"- ...and {len(stranded) - WORST_N} more, in `plan.json`")
    out += ["", *_urgent_care_line(plan), "", *_phone_line(plan), ""]
    out += _departures_lines(plan)

    crew = plan.result("crew_points")
    if crew is None or not established(plan, "crew_points"):
        out += [f"Crew access: not established - {_not_run(plan, 'crew_points')}.", ""]
        return out

    meets = [m for m in crew.measurements if m.segment_id.startswith(MEET_PREFIX)]
    if not meets:
        out += ["No road-accessible parking was found near this route.", ""]
        return out

    shown = shown_of(crew, plan.route.length_m)
    thinned = len(shown) < len(meets)
    # From the row above it, whichever that is: where some points are not shown it was asked for
    # apart, since the drives past every one of them add up to more (ADR 0134).
    drives: dict[str, float] = {}
    for before, meet in zip([None, *shown], shown, strict=False):
        minutes = meet.values.get(SHOWN_DRIVE_MIN if thinned else "drive_min")
        after_row = before is not None and (
            not thinned or meet.values.get(SHOWN_DRIVE_FROM) == before.segment_id
        )
        if after_row and isinstance(minutes, int | float):
            drives[meet.segment_id] = float(minutes)
    driven = bool(drives)
    # Every row but the first is a drive from another.
    undriven = len(drives) < len(shown) - 1

    def _drive(meet: Any) -> str:
        minutes = drives.get(meet.segment_id)
        return " - |" if minutes is None else f" {minutes:.0f} min |"

    out += [
        f"**{len(meets)} meet point(s)**" + (f", {len(shown)} shown:" if thinned else ":"),
        "",
        f"| km | Runner ETA |{' Drive |' if driven else ''} Off route | To a road | Name |",
        f"|---|---|{'---|' if driven else ''}---|---|---|",
    ]
    for meet in shown:
        values = meet.values

        def _metres(key: str, values: Any = values) -> str:
            value = values.get(key)
            return "-" if not isinstance(value, int | float) else f"{float(value):.0f} m"

        at = values.get("cum_dist_m")
        km = f"{float(at) / 1000:.1f}" if isinstance(at, int | float) else "-"
        out.append(
            f"| {km} | {values.get('runner_eta') or '-'} |{_drive(meet) if driven else ''}"
            f" {_metres('offset_m')} | "
            f"{_metres('road_m')} | {values.get('name') or '-'} |"
        )
    if thinned:
        out += ["", f"The other {len(meets) - len(shown)} are in `plan.json`."]
    if driven:
        before_it = "row above" if thinned else "meet point before"
        out += ["", f"Drive is from the {before_it}, with no traffic."]
    if undriven:
        which = (
            "No drive time where there is a dash below the first row"
            if driven
            else "No drive times"
        )
        out += ["", f"{which}: {no_drives(crew) or 'this plan did not record why'}."]
    out.append("")
    return out
