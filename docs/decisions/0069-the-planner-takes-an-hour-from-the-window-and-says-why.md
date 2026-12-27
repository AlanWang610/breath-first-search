# 0069 — The planner takes an hour from the window, and says why

Status: **accepted**, M34, 2026-12-24. Answers what ADR 0033 left open.

## Context

`start_time_optimizer` sweeps a window and returns a table. ADR 0033 stopped there: a scorer
attaches no sign (scope §3.2), the coolest hour and the shadiest routinely disagree, and
"nobody has asked for it yet". So a plan with a window was scored at the window's *first* hour
whatever the table said, which is a choice too, and the worst-explained one available.

The full scope asks for it in §8.1 step 7, and §6.4 adds the reason it matters: arrive-by,
earliest start and a total time budget were fields on the request that no surface could set
and nothing but one verification check read.

## Decision

**Choosing is `core/plan`'s job**, where preferences already meet measurements
(`core/plan/start_time.py`). Candidates are ordered as §8.4 orders everything:

1. minutes past a time limit;
2. WBGT over the hard floor, then degrees over the soft one;
3. minutes in the dark, unless the profile accepts it;
4. a finish with no transit, then water and food open on arrival;
5. sun, with the runner's own sign at that hour's temperature;
6. the earlier hour.

An axis with no data ties, so an unread forecast cannot decide.

**The plan is re-scored at the chosen hour**, once after the first pass so the rounds fix what
is wrong at the hour the run will happen, and once more before the last round, where the scope
puts it, because the line has moved. Each costs a pass, and neither starts without time for it.

**It is not a question.** ADR 0067 settled that the planner never asks. `Plan.start_choice`
holds the hour, the reason and how many were considered, and the sheet prints it under the
table it came from, so a runner who disagrees gives `--start`.

**A time limit is a hard safety flag** (`core/plan/constraints.py`), so two lines can be told
apart by it. It is not a scorer: a scorer is never handed the request. The row is there only
when a limit was given.

**A limit with no start time makes a window.** "Finish by noon" with no hour is swept over the
hours that could meet it.

**A window may run past midnight.** `22:00-02:00` is how a runner leaves the heat behind, and
it was refused as ending before it began. It is swept through the night, on each hour's own
day's forecast. The plan's date is the evening the window opens, and every clock time read back
against such a plan goes through `TimeWindow.at`, because its 00:30 is the next day: taken from
the start instead, each re-score moved the plan a day on. A night longer than twelve hours is
still refused, since `09:00-06:00` is nearly always two hours the wrong way round.

**An arrive-by time is what the clock on the wall will say.** A finish is the start plus the
time taken, so on a night the clocks change the two were an hour apart and the sheet could only
warn of it. `overruns_min` now compares them as moments where the run starts, for the flag, the
choice of start and check 9 alike.

## Consequences

The window's table still ranks nothing. No golden moves for this, because none sets a window.

## Revisit when

A runner's feedback says the order is wrong for them. The order is a policy and is one tuple.

## Addendum, 2026-12-25: past the end of the forecast the sun decides

An axis with no data still ties, but where no hour has a temperature the sun now stands in for heat,
ahead of the open shops, and the reason says so
([ADR 0115](0115-with-no-forecast-the-hour-is-chosen-by-the-sun.md)).

## Addendum, 2026-12-27: what is shut on arrival is in the order

Closures that fail the plan and tidal ground come after the time limits, a hard dry gap counts beside hard heat, and a
gate or a park that is shut comes before soft heat ([ADR 0152](0152-a-start-is-judged-by-what-is-shut-when-the-runner-gets-there.md)).
Two things of the safety tier were not in the order at all.
