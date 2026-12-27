"""A better start or a safer way is not given up for a source that has no say in it, nor for one
that breaks a limit (ADR 0090, addendum of 2026-12-27; scope 6.4, 7.7, 8.1 step 7)."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import pytest
from tests.unit.test_loop import _ctx, _repaired, _route, _shut_and_bad, _TwoWays
from tests.unit.test_planning import FERRY, PARK, _plan, engine

from longrun.agent import loop
from longrun.agent.loop import LoopOutcome, plan_route
from longrun.core.geo.segments import segment_route
from longrun.core.models.coverage import CoverageEntry, CoverageManifest
from longrun.core.models.geometry import Route
from longrun.core.models.measurement import (
    Flag,
    FlagKind,
    ScorerResult,
    SegmentMeasurement,
    Tier,
)
from longrun.core.models.plan import StartChoice
from longrun.core.models.request import PlanRequest, TimeConstraints, TimeWindow
from longrun.core.plan.pipeline import ScoredRoute, record_spend
from longrun.core.scorers.evidence import ALL_ALONG, MEASURED_ONLY, _why_not, hiding, silent_sources
from longrun.core.scorers.kept import READING

__all__ = ["engine"]

DAY = date(2026, 3, 15)
FIRST = datetime(2026, 3, 15, 5)


def _air(monkeypatch: pytest.MonkeyPatch, *, agency: str, model_until: datetime) -> None:
    """AirNow with a forecast for one day, and a model that answers for every hour and has nothing
    in those after its last."""
    from longrun.core.data import air, airnow

    area = (
        f"03/15/26|{agency}||PST|0|F|Y|San Francisco|CA|37.7900|-122.4100|PM2.5|40|Good|No||BAAQMD"
    )
    monkeypatch.setattr(
        airnow, "_get_text", lambda url, ctx: area if "reportingarea" in url else None
    )

    def model(args: dict[str, Any]) -> Any:
        hours = [datetime.fromisoformat(args["start_date"]) + timedelta(hours=h) for h in range(24)]
        given = [20.0 if at <= model_until else None for at in hours]
        stamps = [f"{at:%Y-%m-%dT%H:%M}" for at in hours]
        return {"hourly": {"time": stamps} | {field: given for field in air.AIR_FIELDS}}

    monkeypatch.setattr(air, "_get", model)


# --- through `longrun plan` ------------------------------------------------------


@pytest.mark.parametrize(
    ("model_until", "silent", "air"),
    [
        (datetime(2026, 3, 18), "airnow (aqi forecast)", "Air quality: US AQI up to 20"),
        (
            datetime(2026, 3, 16, 7),
            "air_quality (nothing for the hours of this run: the last hour the model gave is "
            "2026-03-16 00:00 local; no reporting area within 50 km has a forecast for this date)",
            # The evening's, which is not this run's.
            "Air quality, as it was for 2026-03-15 23:00: US AQI up to 40",
        ),
    ],
)
def test_a_night_keeps_its_earliest_start_when_the_air_is_known_for_the_evening_only(
    engine: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    model_until: datetime,
    silent: str,
    air: str,
) -> None:
    """Boston, 29 December, 23:00-06:00 and not before 05:00: it started at 23:00, "because
    air_quality had no answer", which it had."""
    _air(monkeypatch, agency="03/15/26", model_until=model_until)
    plan, _ = _plan(
        tmp_path,
        *("--from", FERRY, "--to", PARK, "--start-window", "23:00-06:00", "--rounds", "0"),
        *("--earliest-start", "05:00"),
    )
    assert plan is not None and plan.start_choice is not None and plan.verify is not None
    assert datetime(2026, 3, 16, 5) <= plan.etas[0] == plan.start_choice.start
    assert next(c for c in plan.verify.results if c.number == 9).status == "passed"
    [said] = [w for w in plan.warnings if w.startswith("A start at")]
    assert f"was taken, and less is known of it: {silent} had no answer for it" in said
    sheet = (tmp_path / "out" / "sheet.md").read_text(encoding="utf-8")
    assert said in sheet and air in sheet


def test_hours_the_model_has_nothing_for_are_not_down_as_checked(
    engine: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Of 21:00 on 31 December the sheet said "checked - 2 of 2 sites" and had no value for it."""
    where = ("--from", FERRY, "--to", PARK, "--rounds", "0")
    for until, checked, said in (
        (datetime(2026, 3, 18), True, "rather than measured"),
        (
            datetime(2026, 3, 16, 2),
            False,
            "nothing for the hours of this run: the last hour the model gave is 2026-03-15 19:00",
        ),
    ):
        _air(monkeypatch, agency="03/14/26", model_until=until)
        monkeypatch.setenv("LONGRUN_CACHE_DIR", str(tmp_path / f"cache-{checked}"))
        plan, _ = _plan(tmp_path, *where, "--start", "21:00")
        assert plan is not None
        result = plan.result("air_quality")
        assert result is not None
        [entry] = [e for e in result.coverage if e.source == "open_meteo"]
        assert entry.checked is checked and str(entry.reason).endswith(said) == checked
        assert said in str(entry.reason)


def test_a_reading_beside_no_forecast_is_said_to_be_that(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from longrun.core.export.sheet_md import _air_quality_lines

    row = SegmentMeasurement(segment_id="s00000", values={"observed_pm2_5_ug_m3": 5.9})
    air = ScorerResult(name="air_quality", measurements=[row])
    plan: Any = SimpleNamespace(result=lambda name: air, results=[air])
    [line, _] = _air_quality_lines(plan)
    assert line.startswith("Air quality: no forecast for the hours of this run; 5.9 ug/m3 at")


# --- which start is taken, and which is tried next -------------------------------


def _entry(name: str, *, checked: bool = True) -> CoverageEntry:
    return CoverageEntry(source=f"{name} feed", kind=name, checked=checked)


class _Window:
    """A line scored at any hour of 05:00 to 08:00, by scorers that are silent at some."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        dark: Mapping[str, float],
        silent: Mapping[str, tuple[str, ...]],
        **rows: Mapping[str, Any],
    ) -> None:
        self.asked: list[str] = []
        self.dark, self.silent, self.rows = dark, silent, rows
        self.warned: tuple[datetime, datetime] | None = None
        monkeypatch.setattr(loop, "score_once", self.score)

    def score(
        self, route: Route, request: Any, ctx: Any, *, start_at: datetime, **kw: Any
    ) -> ScoredRoute:
        at = f"{start_at:%H:%M}"
        self.asked.append(at)
        segments = segment_route(route, max_len_m=1000.0)
        results = []
        for name in ("hazards", "closures", "heat_stress", "air_quality", "microclimate"):
            key = READING.get(name) or ALL_ALONG.get(name, "seen")
            known = name not in self.silent.get(at, ())
            read = [SegmentMeasurement(segment_id=s.id, values={key: 1.0}) for s in segments]
            results.append(
                ScorerResult(
                    name=name,
                    measurements=read if known else [],
                    coverage=[_entry(name, checked=known)],
                )
            )
        if self.warned:
            results[0].flags = [
                Flag(
                    scorer="hazards",
                    segment_id=segments[0].id,
                    kind=FlagKind.HARD,
                    tier=Tier.SAFETY,
                    severity=1.0,
                    reason_code="flood_warning",
                    holds=self.warned,
                )
            ]
        sweep = [
            SegmentMeasurement(
                segment_id=f"start@{hour}",
                values={"start": hour, "dark_minutes": dark, "peak_wbgt_c": 20.0}
                | {key: values[hour] for key, values in self.rows.items() if hour in values},
            )
            for hour, dark in self.dark.items()
        ]
        results.append(ScorerResult(name="start_time_optimizer", measurements=sweep))
        etas = [start_at + timedelta(seconds=30 * i) for i in range(len(route.points))]
        # As the real one does after every pass: what is noted is in two places from then on.
        record_spend(kw["manifest"], ctx.budget)
        return ScoredRoute(route, segments, results, etas, coverage=CoverageManifest())

    def planned(self, tmp_path: Path, budget: Any = None, **limits: Any) -> LoopOutcome:
        request = PlanRequest(
            mode="repair",
            date=DAY,
            start_window=TimeWindow(earliest=time(5), latest=time(8)),
            time_constraints=TimeConstraints(**limits),
        )
        ctx = _ctx(tmp_path)
        if budget is not None:
            ctx.budget = budget
        return plan_route(request, ctx, start_at=FIRST, route=_route())


#: The later, the lighter: 08:00 is the best of them, and 05:00 is what the plan begins from.
DARK = {"05:00": 90.0, "06:00": 60.0, "07:00": 30.0, "08:00": 0.0}


def _said(outcome: LoopOutcome) -> list[str]:
    assert outcome.plan is not None
    return [w for w in outcome.plan.warnings if w.startswith("A start at")]


@pytest.mark.parametrize("name", ["hazards", "closures", "heat_stress"])
def test_the_next_best_start_is_tried_where_the_best_could_not_be_checked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    window = _Window(monkeypatch, DARK, {"08:00": (name,)})
    plan = (outcome := window.planned(tmp_path)).plan
    assert plan is not None and plan.start_choice is not None
    assert plan.etas[0].hour == plan.start_choice.start.hour == 7
    # And not a second time before the last round.
    assert window.asked == ["05:00", "08:00", "07:00"]
    assert plan.start_choice.reason.startswith("the best but for 08:00, which could not be checked")
    assert plan.start_choice.considered == 4
    assert "every start" not in plan.start_choice.reason
    [said] = _said(outcome)
    assert "A start at 08:00 was not taken, because it could not be checked: " in said
    assert f"{name} feed ({name.replace('_', ' ')}) had no answer for it" in said


@pytest.mark.parametrize("name", ["air_quality", "microclimate"])
def test_what_flags_nothing_gives_up_no_start_and_is_said(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    window = _Window(monkeypatch, DARK, {"08:00": (name,)})
    plan = (outcome := window.planned(tmp_path)).plan
    assert plan is not None and plan.etas[0].hour == 8
    [said] = _said(outcome)
    assert f"A start at 08:00 was taken, and less is known of it: {name} feed" in said


def test_what_is_less_known_is_said_of_the_start_the_plan_has(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """07:00 was taken, then 08:00 before the last round, and the note was still of 07:00."""

    class Moves(_Window):
        def score(self, *args: Any, **kw: Any) -> ScoredRoute:
            if f"{kw['start_at']:%H:%M}" == "07:00":
                self.dark = {**self.dark, "08:00": 0.0}
            return super().score(*args, **kw)

    gone = {"07:00": ("air_quality",), "08:00": ("air_quality",)}
    window = Moves(monkeypatch, DARK | {"08:00": 95.0}, gone)
    plan = (outcome := window.planned(tmp_path)).plan
    assert plan is not None and plan.etas[0].hour == 8
    [said] = _said(outcome)
    assert "A start at 08:00 was taken, and less is known of it: air_quality feed" in said


def test_a_source_that_is_gone_for_every_start_is_not_asked_at_every_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dark = {f"{h:02d}:{m}": 90.0 - 30 * h - int(m) for h in range(5, 8) for m in ("00", "30")}
    window = _Window(monkeypatch, dark, {at: ("closures",) for at in dark if at != "05:00"})
    outcome = window.planned(tmp_path)
    assert outcome.plan is not None and outcome.plan.etas[0].hour == 5
    assert outcome.plan.start_choice is None
    assert len(window.asked) == 1 + loop.MAX_UNREAD_STARTS
    assert len(_said(outcome)) == loop.MAX_UNREAD_STARTS


@pytest.mark.parametrize(
    ("rows", "warned", "limits", "why"),
    [
        ({}, None, {"earliest_start": FIRST.replace(hour=7)}, "breaks a time limit"),
        (
            {},
            None,
            {"earliest_start": FIRST.replace(hour=9)},
            "breaks a time limit more than it does",
        ),
        (
            {},
            (FIRST - timedelta(hours=2), FIRST + timedelta(minutes=30)),
            {},
            "is out in a weather warning",
        ),
        ({"closed_roads": {"05:00": 1}}, None, {}, "runs along a closed road"),
        ({"tidal_severity": {"05:00": 0.8}}, None, {}, "runs along tidal ground near high water"),
    ],
)
def test_a_start_that_is_safer_is_taken_whoever_was_silent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    rows: Mapping[str, Any],
    warned: Any,
    limits: Mapping[str, Any],
    why: str,
) -> None:
    window = _Window(monkeypatch, DARK, {"08:00": ("closures", "air_quality")}, **rows)
    window.warned = warned
    plan = (outcome := window.planned(tmp_path, **limits)).plan
    assert plan is not None and plan.etas[0].hour == 8
    [said] = _said(outcome)
    assert f"A start at 08:00 was taken over one at 05:00, which {why}, and less is known" in said
    assert "closures feed (closures), air_quality feed (air quality) had no answer" in said


def test_calls_that_ran_out_put_nobody_back_to_a_start_that_breaks_a_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from longrun.core.models.context import Budget

    window = _Window(monkeypatch, DARK, {"08:00": ("heat_stress",)})
    spent = Budget(api_calls_max=0)
    late = window.planned(tmp_path, spent, earliest_start=FIRST.replace(hour=7)).plan
    assert late is not None and late.etas[0].hour == 8
    # Where the standing start is as good, what there were no calls for is as unknown as ever.
    kept = window.planned(tmp_path, Budget(api_calls_max=0)).plan
    assert kept is not None and kept.etas[0].hour == 5


# --- ways round ------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(MEASURED_ONLY))
def test_a_way_the_air_is_not_known_for_is_weighed_like_any_other(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """A new sampling place after the calls had gone, and the safer way was refused for it."""
    _shut_and_bad(monkeypatch, shut=[], bad=[(10_000, 11_000)], timetable=name, until=1_500)

    class Both(_TwoWays):
        def alternatives(self, gpx: Route, *args: Any, **kw: Any) -> list[Route]:
            out: list[Route] = []
            for extra in (900, 2_000) if gpx.length_m > 1_000 else ():
                self.ways["closed"] = extra
                out += super().alternatives(gpx, *args, **kw)
            return out

    outcome = _repaired(tmp_path, Both(far=0, near=None))
    assert outcome.plan is not None and outcome.scratchpad.round == 1
    # The other is longer by a kilometre, and has its air.
    assert outcome.plan.route.length_m - _route().length_m < 1_500
    [said] = [w for w in outcome.plan.warnings if "less is known of it" in w]
    assert f"{name} had an answer for the line before and none for this one" in said


def test_who_was_silent_is_named_and_not_the_scorer() -> None:
    line = _route()
    segments = segment_route(line, max_len_m=1000.0)
    rows = [SegmentMeasurement(segment_id=s.id, values={"seen": 1}) for s in segments]
    etas = [FIRST] * len(line.points)

    def scored(*entries: CoverageEntry) -> ScoredRoute:
        result = ScorerResult(name="closures", measurements=rows, coverage=list(entries))
        return ScoredRoute(line, segments, [result], etas, coverage=CoverageManifest())

    def feeds(*answered: str) -> CoverageEntry:
        silent = {"closures@state", "closures@city"} - set(answered)
        return CoverageEntry(
            source="closures",
            kind="closures",
            jurisdiction="Mesa",
            checked=bool(answered),
            answered=answered,
            silent=tuple(sorted(silent)),
        )

    was = scored(feeds("closures@state", "closures@city"))
    one_gone = scored(feeds("closures@state"))
    assert hiding(was, one_gone) == ["closures"]
    assert silent_sources(was, one_gone, ["closures"]) == ["city for Mesa (closures)"]
    assert silent_sources(was, one_gone, []) == []
    nobody = ScoredRoute(line, segments, [], etas, coverage=CoverageManifest())
    assert silent_sources(was, nobody, ["closures"]) == ["closures"]


def test_a_reason_with_a_list_in_brackets_is_left_whole() -> None:
    """At the edge of the forecast half of the reason went and a bracket was left open."""
    whole = "no forecast (the first does not reach it; the second is not asked before the 9th)"

    def heat(kept: str | None) -> ScorerResult:
        reason = "no key; the first does not reach it"
        silent = CoverageEntry(source="heat", kind="heat", checked=False, reason=reason)
        return ScorerResult(name="heat_stress", coverage=[silent], not_renewed=kept)

    assert _why_not(heat(None), heat(f"no key; {whole}")) == whole


def test_a_warning_at_every_start_is_still_said_of_the_one_that_was_taken() -> None:
    reason = "darkness, and a weather warning is in force at every start in the window"
    shut = ", and every start in the window meets something shut or high water, this one: a gate"
    choice = StartChoice(start=FIRST, reason=reason + shut, considered=3)
    said = loop._after(choice, [FIRST.replace(hour=8)]).reason
    assert "warning is in force at every start in the window" in said
    assert "every other start that could be checked meets something shut" in said
