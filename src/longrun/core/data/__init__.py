"""Store clients (scope 5). All base layers have national coverage.

Planned modules:
    postgis.py       OSM ways+tags, HPMS, Overture buildings/places, PAD-US, NHD, TIGER, GTFS
    rasters.py       COG store with windowed reads; DEM, canopy, cached SVF tiles
    cache.py         external API results keyed by (tool, args hash, date)
    overture.py      GeoParquet on S3 via DuckDB spatial with a bbox filter
    gtfs.py          named feeds from a region spec: per-stop summaries, and the timetable by
                     service (M26.5); no discovery registry, and no GTFS-RT (ADR 0065)
    timetable.py     a frozen slice of that timetable, and the departure board read from it
"""
