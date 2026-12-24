"""Clip an OSM `.pbf` to a box with complete-ways semantics (M30).

Moved here from `deploy/graphhopper/scripts/clip_pbf.py`, which is now a wrapper, so that
`region-init --fetch` can clip the extract it downloaded rather than printing a command for a
person to run. The method is unchanged:

A naive per-node bbox filter shreds way geometry: a way with one node outside the box loses
that node and the segment silently shortens. This reproduces `osmium extract
--strategy=complete_ways`:

  1. mark every node inside the box
  2. mark every way with at least one marked node
  3. mark every relation with at least one marked member
  4. back-complete: pull in *all* nodes referenced by marked ways (including the ones
     outside the box) and all ways/nodes referenced by marked relations
  5. copy the marked object ids through to the output

Uses pyosmium's native `IdTracker` (a dense id set, so step 4 costs bits per id, not a
Python set of sixty million ints). Needs the `ingest` extra.

A region across a state line is read from two state extracts rather than the multi-state one
holding both (`regions.init.choose_extracts`), so each is clipped on its own and the parts
merged with `merge_pbf`. Clipping first keeps the merge small: osmium's merge reader holds its
inputs in memory, and a clipped part is tens of megabytes where a state is hundreds. A way
that crosses the line is in both states' extracts, complete, so it is in both parts; the
merge keeps one copy, and writes nodes, then ways, then relations, each in id order, which is
the order GraphHopper's reader expects.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Clipped:
    nodes: int
    ways: int
    relations: int
    size_mb: float
    seconds: float


def clip_pbf(
    infile: Path,
    outfile: Path,
    bbox: tuple[float, float, float, float],
    *,
    relation_depth: int = 0,
    log: Callable[[str], None] = print,
) -> Clipped:
    """Write the part of `infile` inside `bbox` (minlon, minlat, maxlon, maxlat) to `outfile`."""
    import osmium

    started = time.monotonic()
    minlon, minlat, maxlon, maxlat = bbox
    # pyosmium stores coordinates as int32 in 1e-7 degrees; compare in that space so the
    # hot loop does integer, not float, comparisons.
    x0, y0 = int(minlon * 1e7), int(minlat * 1e7)
    x1, y1 = int(maxlon * 1e7), int(maxlat * 1e7)

    if outfile.exists():
        outfile.unlink()
    outfile.parent.mkdir(parents=True, exist_ok=True)

    tracker = osmium.IdTracker()
    t0 = time.monotonic()
    marked = {"n": 0, "w": 0, "r": 0}
    for obj in osmium.FileProcessor(str(infile)):
        if isinstance(obj, osmium.osm.Node):
            loc = obj.location
            if loc.valid() and x0 <= loc.x <= x1 and y0 <= loc.y <= y1:
                tracker.add_node(obj.id)
                marked["n"] += 1
        elif isinstance(obj, osmium.osm.Way):
            if tracker.contains_any_references(obj):
                tracker.add_way(obj.id)
                marked["w"] += 1
        elif isinstance(obj, osmium.osm.Relation) and tracker.contains_any_references(obj):
            tracker.add_relation(obj.id)
            marked["r"] += 1
    log(
        f"[1/3] marked {marked['n']:,} nodes in the box, {marked['w']:,} ways, "
        f"{marked['r']:,} relations ({time.monotonic() - t0:.1f}s)"
    )

    t0 = time.monotonic()
    tracker.complete_backward_references(str(infile), relation_depth=relation_depth)
    log(f"[2/3] back-completed references ({time.monotonic() - t0:.1f}s)")

    header = osmium.io.Header()
    header.add_box(osmium.osm.Box(minlon, minlat, maxlon, maxlat))
    header.set("generator", "longrun regions.clip (pyosmium)")
    _stamp(header, [infile])

    t0 = time.monotonic()
    counts = {"n": 0, "w": 0, "r": 0}
    writer = osmium.SimpleWriter(str(outfile), header=header, overwrite=True)
    try:
        for obj in osmium.FileProcessor(str(infile)).with_filter(tracker.id_filter()):
            if isinstance(obj, osmium.osm.Node):
                counts["n"] += 1
            elif isinstance(obj, osmium.osm.Way):
                counts["w"] += 1
            elif isinstance(obj, osmium.osm.Relation):
                counts["r"] += 1
            else:
                continue
            writer.add(obj)
    finally:
        writer.close()

    size_mb = outfile.stat().st_size / 1e6
    log(
        f"[3/3] wrote {counts['n']:,} nodes, {counts['w']:,} ways, {counts['r']:,} relations "
        f"-> {outfile} ({size_mb:.1f} MB, {time.monotonic() - t0:.1f}s)"
    )
    return Clipped(
        nodes=counts["n"],
        ways=counts["w"],
        relations=counts["r"],
        size_mb=size_mb,
        seconds=time.monotonic() - started,
    )


def merge_pbf(
    parts: Sequence[Path],
    outfile: Path,
    bbox: tuple[float, float, float, float],
    *,
    log: Callable[[str], None] = print,
) -> Clipped:
    """Merge clipped parts into one sorted, de-duplicated file - one copy of a shared way."""
    import osmium

    started = time.monotonic()
    reader = osmium.MergeInputReader()
    for part in parts:
        reader.add_file(str(part))

    header = osmium.io.Header()
    header.add_box(osmium.osm.Box(*bbox))
    header.set("generator", "longrun regions.clip (pyosmium, merged)")
    _stamp(header, parts)
    if outfile.exists():
        outfile.unlink()
    writer = osmium.SimpleWriter(str(outfile), header=header, overwrite=True)
    copy = _Copy(writer)
    try:
        reader.apply(copy, simplify=True)
    finally:
        writer.close()

    size_mb = outfile.stat().st_size / 1e6
    log(
        f"merged {len(parts)} parts: {copy.counts['n']:,} nodes, {copy.counts['w']:,} ways, "
        f"{copy.counts['r']:,} relations -> {outfile} ({size_mb:.1f} MB)"
    )
    return Clipped(
        nodes=copy.counts["n"],
        ways=copy.counts["w"],
        relations=copy.counts["r"],
        size_mb=size_mb,
        seconds=time.monotonic() - started,
    )


def clip_extracts(
    sources: Sequence[Path],
    outfile: Path,
    bbox: tuple[float, float, float, float],
    *,
    relation_depth: int = 0,
    log: Callable[[str], None] = print,
) -> Clipped:
    """Clip one extract to `outfile`, or several to parts that are then merged into it.

    What `region-init --fetch` and `clip_pbf.py` both call, so a region read from two
    states is built the same way from either.
    """
    if len(sources) == 1:
        return clip_pbf(sources[0], outfile, bbox, relation_depth=relation_depth, log=log)
    parts = [outfile.with_suffix(f".part{number}.pbf") for number in range(len(sources))]
    try:
        for source, part in zip(sources, parts, strict=True):
            log(f"clipping {source.name}")
            clip_pbf(source, part, bbox, relation_depth=relation_depth, log=log)
        return merge_pbf(parts, outfile, bbox, log=log)
    finally:
        for part in parts:
            part.unlink(missing_ok=True)


#: Where a planet extract says how current it is. `core.data.osm.extract_vintage` reads it.
TIMESTAMP = "osmosis_replication_timestamp"


def timestamp_of(path: Path) -> str:
    """The date the extract's own header carries, or an empty string."""
    import osmium

    reader = osmium.io.Reader(str(path))
    try:
        return str(reader.header().get(TIMESTAMP, "") or "")
    finally:
        reader.close()


def _stamp(header: object, sources: Sequence[Path]) -> None:
    """Carry the extract's date into what is written from it (scope 6.4).

    A clip without one is dated by its file's mtime, which says when somebody ran the clip
    and not how old the map is. Several sources take the oldest: the merge is only as
    current as that. One with no date leaves the whole undated rather than guessed at.
    """
    stamps = [timestamp_of(source) for source in sources]
    if stamps and all(stamps):
        header.set(TIMESTAMP, min(stamps))  # type: ignore[attr-defined]


class _Copy:
    """An osmium handler that writes what it is handed, counting as it goes."""

    def __init__(self, writer: object) -> None:
        self.writer = writer
        self.counts = {"n": 0, "w": 0, "r": 0}

    def node(self, node: object) -> None:
        self.counts["n"] += 1
        self.writer.add_node(node)  # type: ignore[attr-defined]

    def way(self, way: object) -> None:
        self.counts["w"] += 1
        self.writer.add_way(way)  # type: ignore[attr-defined]

    def relation(self, relation: object) -> None:
        self.counts["r"] += 1
        self.writer.add_relation(relation)  # type: ignore[attr-defined]
