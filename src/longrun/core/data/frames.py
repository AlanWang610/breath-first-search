"""Reading a layer's rows as OSM tags, whichever store the layer came from.

Two shapes reach a scorer. A frozen GeoPackage has one column per tag, because that is the
only thing a GeoPackage can hold. A live region has one `tags` column holding each row's own
dict, because that is what PostGIS holds - and spreading it out into columns first is what an
OSM layer cannot afford: 60,000 ways within reach of an 88 km loop use 272 different tags and
fill one cell in thirty, and building that table took fifteen seconds of a three-minute plan
(ADR 0090). Everything that wants tags asks here, so neither shape reaches past this module.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

#: The column a live store leaves each row's OSM tags in, as a dict.
TAGS_COLUMN = "tags"


def frame_tags(frame: Any, only: Collection[str] | None = None) -> list[dict[str, Any]]:
    """Each row's tags as a dict, in row order, with geometry and nulls dropped.

    A null in a wide OSM layer means "this way does not carry that tag" and nothing else, so
    dropping them is the honest representation. A real column wins over a tag of the same
    name: `way_id` is the join key and a stray tag must not be able to displace it.

    Built a column at a time rather than a row at a time. Walking the rows made a pandas
    Series per way and tested every null, once per scorer, and was seventy percent of a 23 km
    plan; by column only the values that exist are touched.

    `only` names the tags a caller will read. Asking of 60,000 ways which of them a car can
    use needs four tags of the 272, and copying the rest was most of the asking.
    """
    import pandas as pd

    rows: list[dict[str, Any]]
    if TAGS_COLUMN in frame.columns:
        held = [tags if isinstance(tags, dict) else {} for tags in frame[TAGS_COLUMN]]
        rows = (
            [dict(tags) for tags in held]
            if only is None
            else [{key: tags[key] for key in only if key in tags} for tags in held]
        )
    else:
        rows = [{} for _ in range(len(frame))]
    for column in frame.columns:
        if column in ("geometry", TAGS_COLUMN) or (only is not None and column not in only):
            continue
        values = frame[column]
        present = pd.notna(values).to_numpy()
        at = present.nonzero()[0].tolist()
        # `tolist`, so a numeric column gives Python numbers rather than numpy scalars, which
        # a JSON dump would refuse.
        for index, value in zip(at, values[present].tolist(), strict=True):
            rows[index][column] = value
    return rows


def tagged_rows(frame: Any) -> list[tuple[dict[str, Any], Any]]:
    """Each row's tags with its geometry - what a scorer walking a layer wants."""
    return list(zip(frame_tags(frame), frame.geometry, strict=True)) if len(frame) else []


__all__ = ["TAGS_COLUMN", "frame_tags", "tagged_rows"]
