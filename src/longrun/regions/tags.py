"""Write the offline `lts=1..4` score onto every road in an OSM `.pbf`, from PostGIS.

And `no_sidewalk=yes` onto every road whose own tags say it has none (ADR 0133), for the router's
missing-sidewalk term. `core/routing/lts.py::has_sidewalk` reads the tags, as it does for the level
and for the hostility scorer, so the three cannot take one road three ways. A road nobody has tagged
gets nothing: that is unknown, and on most US collectors it is what there is.

This is the transport for scope 7.1's claim that LTS is "computed offline per way in PostGIS and
written as an encoded value at import". GraphHopper's tag parsers read OSM tags, so the way to
get an externally computed number into an encoded value is to put it on the way as a tag before
import. GraphHopper never learns where the number came from.

**The score comes from `osm_lts.way_lts`, keyed on OSM way id** (M9, ADR 0025). Until then the
script carried its own `lts_for_way`, a crude tag-only approximation whose docstring asked to be
replaced with exactly this lookup. On the Ozarks it and `core/routing/lts.py::lts_from_tags`
disagreed about 469 of 1,600 ways, so the level a plan *reported* was never the level its route
had been drawn to *avoid*.

There is deliberately **no fallback scoring path**. A graph silently built on the wrong numbers is
the failure M9 exists to remove, and a fallback is how it would come back.

Moved here from `deploy/graphhopper/scripts/add_lts_tags.py`, now a wrapper, so that
`build-region`'s graph step can call it (ADR 0088). It also carries the extract's own date and box
through, which the script's fresh header dropped: the server's `/info` answered with no
`data_date`, so nothing could say how old the streets a route was drawn on were.
"""

from __future__ import annotations

import collections
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from longrun.core.routing.custom_model import SIDEWALK_VALUE
from longrun.core.routing.lts import has_sidewalk

LTS_KEY = "lts"

#: The tag is named as the encoded value it becomes, as `lts` is.
SIDEWALK_KEY = SIDEWALK_VALUE

#: The share of the `.pbf`'s roads that must carry a level before the output is kept.
#:
#: The floor exists because the two ways this can fail are indistinguishable in a finished
#: graph. A lookup returning nothing and a lookup returning the right answer both produce a
#: `.pbf` that imports cleanly and serves routes; the difference only shows up as routes that
#: are subtly worse, months later, with no error anywhere. `osm.ways` is loaded from this same
#: file, so anything much below 1.0 means the table was built from a different extract - which
#: is a thing to stop for, not to warn about.
MIN_HIT_RATE = 0.95


class TooFewScored(RuntimeError):
    """The table was built from another extract. Nothing was written."""


@dataclass
class Tagged:
    """What one rewrite did."""

    roads: int = 0
    missing: int = 0
    #: Roads known to have no sidewalk.
    no_sidewalk: int = 0
    size_mb: float = 0.0
    seconds: float = 0.0
    levels: collections.Counter[int] = field(default_factory=collections.Counter)

    @property
    def hit_rate(self) -> float:
        return (self.roads - self.missing) / self.roads if self.roads else 0.0


def tag_extract(
    infile: Path,
    outfile: Path,
    table: Mapping[int, int],
    *,
    min_hit_rate: float = MIN_HIT_RATE,
    also_tracktype: bool = False,
    log: Callable[[str], None] = print,
) -> Tagged:
    """Copy `infile` to `outfile` with a level on every road `table` scores.

    `also_tracktype` additionally writes `tracktype=grade<lts>`, ADR 0001's fallback for a stock
    GraphHopper with no import wrapper. It destroys the real meaning of the tag.
    """
    import osmium

    from longrun.regions.clip import TIMESTAMP, timestamp_of

    # Written beside the target and renamed on success, so a refused run leaves whatever was
    # there. The `~` prefix rather than a `.partial` suffix because pyosmium picks its writer
    # from the file extension and refuses a name it cannot classify.
    staging = outfile.with_name(f"~{outfile.name}")
    staging.unlink(missing_ok=True)
    outfile.parent.mkdir(parents=True, exist_ok=True)

    header = osmium.io.Header()
    header.set("generator", "longrun regions.tags (pyosmium, osm_lts.way_lts)")
    stamp = timestamp_of(infile)
    if stamp:
        header.set(TIMESTAMP, stamp)
    reader = osmium.io.Reader(str(infile))
    try:
        box = reader.header().box()
        if box.valid():
            header.add_box(box)
    finally:
        reader.close()

    done = Tagged()
    started = time.monotonic()
    writer = osmium.SimpleWriter(str(staging), header=header, overwrite=True)
    try:
        for obj in osmium.FileProcessor(str(infile)):
            if not isinstance(obj, osmium.osm.Way):
                writer.add(obj)
                continue
            level = table.get(obj.id)
            # The denominator is roads, not ways: a `.pbf` is mostly building outlines and
            # landuse, and counting those as misses would hide a real gap under a big number.
            # `highway` is the same test `regions.lts.score_way` uses to decide whether a way
            # gets a row at all.
            added: dict[str, str] = {}
            if obj.tags.get("highway"):
                done.roads += 1
                done.missing += level is None
                if has_sidewalk(dict(obj.tags)) is False:
                    done.no_sidewalk += 1
                    added[SIDEWALK_KEY] = "yes"
            if level is not None:
                done.levels[level] += 1
                added[LTS_KEY] = str(level)
                if also_tracktype:
                    added["tracktype"] = f"grade{level}"
            if not added:
                writer.add_way(obj)
                continue
            tags = {**dict(obj.tags), **added}
            writer.add_way(obj.replace(tags=tags, nodes=list(obj.nodes)))
    finally:
        writer.close()

    # The two numbers the old histogram alone could not separate: "no rows came back" and
    # "every row came back saying the same thing" look identical once the graph is built.
    log(
        f"  roads in this extract: {done.roads:,}; scored {done.roads - done.missing:,} "
        f"({100 * done.hit_rate:.2f}%); no row for {done.missing:,}"
    )
    tagged = sum(done.levels.values())
    for level in (1, 2, 3, 4):
        share = 100 * done.levels[level] / tagged if tagged else 0
        log(f"  lts={level}: {done.levels[level]:>9,}  ({share:5.1f}%)")

    log(f"  mapped as having no sidewalk: {done.no_sidewalk:,}")

    if done.hit_rate < min_hit_rate:
        staging.unlink(missing_ok=True)
        raise TooFewScored(
            f"{100 * done.hit_rate:.2f}% of roads scored, below the {100 * min_hit_rate:.0f}% "
            f"floor. The table was most likely built from a different extract than "
            f"{infile.name}; re-run build-region for this region. No .pbf written."
        )
    staging.replace(outfile)
    done.size_mb = outfile.stat().st_size / 1e6
    done.seconds = time.monotonic() - started
    return done


__all__ = ["LTS_KEY", "MIN_HIT_RATE", "SIDEWALK_KEY", "Tagged", "TooFewScored", "tag_extract"]
