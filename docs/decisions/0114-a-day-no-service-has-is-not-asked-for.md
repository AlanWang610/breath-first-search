# 0114 — A day no service has is not asked for, and the turns keep a call

Status: **accepted**, 2026-12-25. Amends [ADR 0045](0045-a-forecast-hour-is-utc-and-an-eta-is-local.md) and
[ADR 0075](0075-the-agencies-answer-first.md) (who is asked for a day), and
[ADR 0090](0090-a-long-plan-reads-the-map-it-is-on-and-stays-inside-its-clock.md) (what is kept back).

## Context

A forecast ends about two weeks out, and long runs are planned further ahead than that. Planned on
25 December for days in March and July, loops of 28, 48 and 94 km each spent all 200 of their calls,
93 to 156 of them on being refused the same day at another place. A refusal is not kept in the
cache and was charged like an answer. All three came back with no turns at all, and said so only in
the cue sheet's own section.

What each service held, asked on 2026-12-25:

| Service | From | To |
|---|---|---|
| Open-Meteo forecast | 93 days back | 15 days ahead |
| Open-Meteo archive | 1940 | today |
| Open-Meteo air quality | 2013 | 6 days ahead |
| NWS | today | 7 days ahead |

## Decision

**A day a service is known not to reach is not asked for** (`core/data/reach.py`). The table is in
the code with a day to spare at each end, since the services count in UTC.

**A refusal is remembered for the plan.** Open-Meteo gives the range it does hold in the refusal, and
that range is then used. Where it gives none, the day alone is remembered. A refusal of one
place, for a day inside the range, says nothing about the day. Questions already in flight when the
first refusal arrives are still refused, at most six for each service.

**The coverage line says why there is no weather, and from which day to refresh.**

**One call is kept back for the turns** until the looking for ways round is over, as 15 s are for the
write-up. It is not kept when only one call is left, which the line itself needs.

**A plan with no turns says so first**, as a warning: in the sheet, on the terminal, in the web page
and from the tools. So does a plan for a day that is over.

## What was measured

Same command, empty cache, 2026-12-25, on a shared machine at a load of 40 to 65:

| Run | | Calls | Of them weather and air | Turns | Stretches tried | Hard flags |
|---|---|---|---|---|---|---|
| Kansas City, 28.0 km, 6 March | before | 200 | 169 | none | 2 | 0 |
| | after | 41 | 0 | 165 | 6 | 0 |
| Portland, 48.4 km, 24 July | before | 200 | 125 | none | 0 | 53 |
| | after | 84 | 0 | 278 | 0 | 53 |
| Kansas City, 93.6 km, 17 July | before | 200 | 132 | none | 0 | 24 |
| | after | 81 | 0 | 346 | 0 | 24 |

The two longer loops still tried no way round. It is the clock that stops them now and not the
calls: at that load the first passes left no time to score another line (ADR 0090).

## Revisit when

A service changes how far it reaches. If it reaches less, its refusal is remembered and the cost is a
few calls. If it reaches further, those days are not asked for until the table is changed.

## Addendum, 2026-12-27

The call kept back for the turns is of the pool the router is charged to: this machine's router's own, or the
outside calls ([ADR 0154](0154-the-router-on-this-machine-is-no-outside-call.md)).
