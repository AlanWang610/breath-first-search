"""Output formats (scope 7.8, 9).

Modules:
    course.py        what the two course writers share, and the rule that keeps them
                     honest: a course point sits at the ROUTE position for its
                     `cum_dist_m`, while the GPX keeps the thing's TRUE position. The
                     device cap and the short-name scheme live here too
    fit.py           FIT course file with course points for Garmin turn-by-turn, written
                     by hand against the profile `fitdecode` already ships (ADR 0028)
    tcx.py           TCX course. Where both degradation rules live, because its PointType
                     enumeration is closed and its name field caps at ten characters
    sheet_md.py      plan sheet as markdown
    sheet_html.py    self-contained HTML: the same sections, with an embedded MapLibre map
                     that asks no server for anything, and an SVG of the same map for paper
                     and for a browser that cannot draw the first (ADR 0082)
    assets/          MapLibre as text, its licence, and the script that drives it
    render.py        a static PNG of a route or of one segment (scope 7.9), on GDAL
    formats.py       `export_plan`: the one place a format is chosen, for every surface
    markers.py       distance markers, made on export and never stored
    departures.py    a finish's and a bailout's next departures, for both sheets
    attribution.py   per-source attribution required by scope 14, rendered into every sheet

There is no `gpx.py` here and there should not be: GPX reading and writing is
`core/geo/gpx.py`, because the same code parses the user's input route in repair mode. This
list named one from M0 until M10, which is how a planned-modules list turns into a claim that
work is outstanding when it is not.
"""
