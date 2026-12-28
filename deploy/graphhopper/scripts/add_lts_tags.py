#!/usr/bin/env python3
"""Write the offline ``lts=1..4`` score onto every road in an OSM .pbf, from PostGIS.

A wrapper since ADR 0088: the method lives in `longrun.regions.tags`, where `build-region`'s
graph step calls it, and its docstring says why there is no fallback scoring path. Run by hand
for a graph `build-region` did not build, or for ADR 0001's `--also-tracktype` fallback.

Usage:
    uv run longrun build-region deploy/regions/ozarks.yaml      # fills osm_lts.way_lts
    uv run python deploy/graphhopper/scripts/add_lts_tags.py \\
        data/osm/ozarks.osm.pbf data/osm/ozarks-lts.osm.pbf
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from longrun.regions.tags import MIN_HIT_RATE, TooFewScored, tag_extract


def load_lookup(dsn: str | None) -> dict[int, int]:
    """`way_id -> lts` for every scored way, through the one implementation.

    Not scoped to a region polygon: this file is a **bbox** clip and `osm.ways` holds all of
    it, so a polygon-scoped lookup would leave every way between the polygon and the bbox edge
    untagged - reaching GraphHopper as the encoded value's 0, which reads as "unknown" rather
    than as "missing" to every custom model.
    """
    import psycopg

    from longrun.core.data.postgis import dsn_from_env
    from longrun.regions.lts import lookup

    with psycopg.connect(dsn or dsn_from_env(), connect_timeout=10) as connection:
        return lookup(connection)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("infile", type=Path)
    ap.add_argument("outfile", type=Path)
    ap.add_argument("--dsn", default=None, help="PostGIS DSN; defaults to LONGRUN_POSTGIS_DSN.")
    ap.add_argument(
        "--min-hit-rate",
        type=float,
        default=MIN_HIT_RATE,
        help=f"Refuse to write below this share of roads scored (default {MIN_HIT_RATE}).",
    )
    ap.add_argument(
        "--also-tracktype",
        action="store_true",
        help=(
            "additionally write tracktype=grade<lts>, so a stock GraphHopper can carry LTS "
            "in its existing `track_type` encoded value with no custom Java. This is the "
            "fallback of decision 0001 and it destroys the real meaning of track_type -- "
            "only use it if the import wrapper is unavailable."
        ),
    )
    args = ap.parse_args()

    def log(line: str) -> None:
        print(line, file=sys.stderr)

    table = load_lookup(args.dsn)
    log(f"{len(table):,} way(s) scored in osm_lts.way_lts")
    if not table:
        log(
            "nothing to look up: run `longrun build-region <spec>` first, which fills "
            "osm_lts.way_lts from the loaded OSM extract"
        )
        return 2
    try:
        done = tag_extract(
            args.infile,
            args.outfile,
            table,
            min_hit_rate=args.min_hit_rate,
            also_tracktype=args.also_tracktype,
            log=log,
        )
    except TooFewScored as exc:
        log(f"REFUSED: {exc}")
        return 1
    log(f"-> {args.outfile} ({done.size_mb:.1f} MB, {done.seconds:.0f}s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
