#!/usr/bin/env python3
"""Prove that a graph's slopes are the region's ground, and that a hills term steers by them.

For each of the region's `verify_pairs`, walked both ways, this asks for the route with its
`average_slope` and `max_slope`, and then

* reads the staged 3DEP under both ends of every stretch and compares the slope between them with
  the `average_slope` the graph holds. Bridges and tunnels are left out: the graph stores 0 there
  on purpose (`GroundSlopeParser.java`);
* asks twice more, once avoiding streets with a slope of `--steep` percent or more, up or down,
  and once seeking them, and compares the share of the two routes that is on such streets. Shares
  rather than metres, because `max_slope` is of a whole street: a kilometre of Ozark highway with
  one hill in it is all counted.

A pair with one road between its ends has nothing to choose, which is said and is not a failure.
Requires a server on a graph built with elevation (`longrun router-import`).

Usage:
    uv run python deploy/graphhopper/scripts/verify_slopes.py --region kcmetro
"""

from __future__ import annotations

import argparse
import json
import urllib.request
from pathlib import Path
from typing import Any

from verify_lts_routing import haversine, pairs_for_region

#: A shorter stretch is a couple of raster cells, and its slope is mostly rounding.
MIN_STRETCH_M = 60.0
#: The encoded value holds whole percents, and the graph moves a point by up to a metre.
TOLERANCE_PCT = 1.5
#: What the encoded value can hold.
MAX_PCT = 31.0


def ask(url: str, start: Any, end: Any, test: str | None = None) -> dict[str, Any]:
    """One route on foot, with every street `test` is true of made ten times as costly."""
    body = {
        "points": [list(start), list(end)],
        "profile": "foot",
        "points_encoded": False,
        "instructions": False,
        "elevation": True,
        "details": ["average_slope", "max_slope", "edge_id", "road_environment"],
        "custom_model": {"priority": [{"if": test, "multiply_by": "0.1"}] if test else []},
        "ch.disable": True,
    }
    request = urllib.request.Request(
        f"{url}/route",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=120) as answer:
        return dict(json.load(answer)["paths"][0])


def lengths(path: dict[str, Any]) -> list[float]:
    points = path["points"]["coordinates"]
    return [haversine(a[:2], b[:2]) for a, b in zip(points, points[1:], strict=False)]


def steep_share(path: dict[str, Any], steep: float) -> float:
    """The percentage of a route on streets that are this steep somewhere."""
    along = lengths(path)
    found = sum(
        sum(along[lo:hi]) for lo, hi, pct in path["details"]["max_slope"] if abs(pct) >= steep
    )
    return 100 * found / sum(along)


def compare(path: dict[str, Any], dem: Any) -> tuple[int, int, float]:
    """(stretches compared, stretches that agree, the worst difference in points)."""
    points, along = path["points"]["coordinates"], lengths(path)
    slopes = {i: v for lo, hi, v in path["details"]["average_slope"] for i in range(lo, hi)}
    off_ground = {
        i
        for lo, hi, v in path["details"]["road_environment"]
        if str(v).lower() in ("bridge", "tunnel")
        for i in range(lo, hi)
    }
    compared = agree = 0
    worst = 0.0
    # The first and last edges are cut where the trip starts and ends; their slope is the whole's.
    for lo, hi, _edge in path["details"]["edge_id"][1:-1]:
        run = sum(along[lo:hi])
        if run < MIN_STRETCH_M or lo in off_ground:
            continue
        low, high = (float(v[0]) for v in dem.sample([points[lo][:2], points[hi][:2]]))
        truth = max(-MAX_PCT, min(MAX_PCT, 100 * (high - low) / run))
        off = abs(truth - slopes[lo])
        compared += 1
        # A sample is the cell under the point and the graph's is between cells, so a metre
        # between the two ends is allowed on top.
        agree += off <= TOLERANCE_PCT + 100 * 1.0 / run
        worst = max(worst, off)
    return compared, agree, worst


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--region", default="bayarea")
    parser.add_argument("--url", default=None, help="Default: the region's own port.")
    parser.add_argument("--steep", type=float, default=6.0, help="Percent.")
    parser.add_argument("--dem", type=Path, default=None, help="Default: the staged dem.tif.")
    args = parser.parse_args()

    import rasterio

    from longrun.core.data.rasters import terrain_root
    from longrun.regions.routers import router_url

    url = args.url or router_url(args.region)
    steep = args.steep
    models = {
        "avoid": f"max_slope >= {steep} || max_slope <= -{steep}",
        "seek": f"max_slope < {steep} && max_slope > -{steep}",
    }
    compared = agree = steered = backwards = 0
    with rasterio.open(args.dem or terrain_root() / args.region / "dem.tif") as dem:
        for label, start, end in pairs_for_region(args.region):
            for name, a, b in ((label, start, end), (f"{label}, back", end, start)):
                n, good, worst = compare(ask(url, a, b), dem)
                compared, agree = compared + n, agree + good
                share = {m: steep_share(ask(url, a, b, test), steep) for m, test in models.items()}
                steered += share["avoid"] < share["seek"] - 0.05
                backwards += share["avoid"] > share["seek"] + 0.05
                print(
                    f"{name}: {good} of {n} stretches match the ground (worst {worst:.1f} "
                    f"points); on streets of {steep:g}% or more: {share['avoid']:.0f}% when "
                    f"avoided, {share['seek']:.0f}% when sought"
                )
    if not compared or agree < 0.95 * compared:
        print(f"FAILURE: {agree} of {compared} stretches match the staged ground")
        return 1
    if backwards:
        print(f"FAILURE: {backwards} trip(s) were steeper avoiding hills than seeking them")
        return 1
    print(f"OK: {agree} of {compared} stretches match; a hills term steers {steered} trip(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
