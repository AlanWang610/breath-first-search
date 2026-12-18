#!/usr/bin/env python3
"""Clip an OSM .pbf to a bounding box with complete-ways semantics.

A wrapper since M30: the method lives in `longrun.regions.clip`, where `region-init --fetch`
can call it, and its docstring says why complete ways matter.

Usage:
    uv run python deploy/graphhopper/scripts/clip_pbf.py \
        data/osm/norcal-latest.osm.pbf data/osm/bayarea.osm.pbf \
        --bbox -123.2,36.9,-121.5,38.5
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from longrun.regions.clip import clip_pbf


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("infile", type=Path)
    ap.add_argument("outfile", type=Path)
    ap.add_argument("--bbox", required=True, help="minlon,minlat,maxlon,maxlat in WGS84 degrees")
    ap.add_argument(
        "--relation-depth",
        type=int,
        default=0,
        help="how deep to complete nested relations (0 = no nesting)",
    )
    args = ap.parse_args()
    minlon, minlat, maxlon, maxlat = (float(v) for v in args.bbox.split(","))
    clip_pbf(
        args.infile,
        args.outfile,
        (minlon, minlat, maxlon, maxlat),
        relation_depth=args.relation_depth,
        log=lambda line: print(line, file=sys.stderr),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
