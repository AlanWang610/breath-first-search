"""Plan state, arbitration, and plan sheet contents (scope 8.4, 9).

Planned modules:
    pipeline.py      one scoring pass over one route against an open context: scope 8.1
                     steps 4, 5 and 9. The loop runs it once per candidate per round
    scratchpad.py    current GPX, per-segment measurements, ETAs, locks, active profile;
                     read and written between tool calls; persisted as the stored plan
    manifest.py      data-snapshot pins (OSM extract date, HPMS vintage, DEM resolution,
                     canopy version, GTFS feed versions, adapter versions), budgets used
    weighting.py     position weight w(d): 1.0 through 40% of distance, linear to 2.0 at
                     100%; ceiling 1.5 for heat; never applied to legality
    arbitrate.py     lexicographic tiers safety -> physiological -> comfort; weighted sum
                     within a tier; close calls settled by the tier key and recorded
    turns.py         how often a line turns, for comparing it with another (ADR 0136)
    leaning.py       which of two lines as good as each other is nearer to what the runner said
                     after earlier runs (ADR 0095)
    coverage.py      which sources were checked and which were not, per jurisdiction
    diff.py          route_diff, where two lines part company; result_diff, what two
                     scorings of one line disagree about. The second half was described
                     here from M1 and written in M10, which is the milestone that needed
                     it: a refresh does not re-route, so a geometry diff of one is vacuous.
                     plan_diff puts the two together, per place the lines part (M34)
    cues.py          the turns of the line a plan ends up with, read by matching it (M34)
    attempts.py      what the loop tried on each flagged segment and the lines it passed
                     over, for the sheet and the map (M34)
    refresh.py       re-score the date-sensitive scorers against a new date and carry the
                     rest, reporting which was which (scope 7.8)
    versions.py      what a stored plan was before each edit replaced it (ADR 0087)
    explain.py       a plan's own facts in sentences, by segment id, with no model
    ways.py          which way a re-scored line is on: what the router matched when the line
                     was drawn, matched again where it has moved
    edits.py         the two scope 10.3 gestures that change the *line* rather than the
                     request - splice an alternative into a flagged stretch, redraw through
                     the request's current waypoints. Both mark the result `source="edited"`
"""
