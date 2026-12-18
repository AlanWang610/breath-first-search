#!/usr/bin/env python3
"""Clip one or more OSM .pbf extracts to a bounding box with complete-ways semantics.

A wrapper since M30: the method lives in `longrun.regions.clip`, where `region-init --fetch`
can call it, and its docstring says why complete ways matter. Every path but the last is an
input; several inputs - two states either side of a line - are clipped each and merged.

Usage:
    uv run python deploy/graphhopper/scripts/clip_pbf.py \
        data/osm/norcal-latest.osm.pbf data/osm/bayarea.osm.pbf \
        --bbox -123.2,36.9,-121.5,38.5
    uv run python deploy/graphhopper/scripts/clip_pbf.py \
        data/osm/kansas-latest.osm.pbf data/osm/missouri-latest.osm.pbf \
        data/osm/kcmetro.osm.pbf --bbox -94.80,38.94,-94.40,39.22
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from longrun.regions.clip import clip_extracts


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("paths", type=Path, nargs="+", help="input .pbf(s), then the output")
    ap.add_argument("--bbox", required=True, help="minlon,minlat,maxlon,maxlat in WGS84 degrees")
    ap.add_argument(
        "--relation-depth",
        type=int,
        default=0,
        help="how deep to complete nested relations (0 = no nesting)",
    )
    # A western or southern box starts with a minus sign, and argparse reads `-94.80,...`
    # after `--bbox` as a flag of its own - so the usage above failed as written, everywhere
    # west of Greenwich. Joined into `--bbox=...` before argparse sees it.
    argv = sys.argv[1:]
    for index, arg in enumerate(argv[:-1]):
        if arg == "--bbox":
            argv[index : index + 2] = [f"--bbox={argv[index + 1]}"]
            break
    args = ap.parse_args(argv)
    if len(args.paths) < 2:
        ap.error("give at least one input and the output")
    minlon, minlat, maxlon, maxlat = (float(v) for v in args.bbox.split(","))
    clip_extracts(
        args.paths[:-1],
        args.paths[-1],
        (minlon, minlat, maxlon, maxlat),
        relation_depth=args.relation_depth,
        log=lambda line: print(line, file=sys.stderr),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
