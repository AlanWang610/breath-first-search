"""Bringing a shared table up to date without stopping everybody who is reading it.

Every region shares one set of tables, and every loader restates the columns it needs, so that a
table made by an older version gains the new ones. `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`
says that well and costs too much: it takes an exclusive lock on the whole table **before** it
looks whether the column is there. A load that had nothing to add therefore waited for every open
read, and every plan started meanwhile waited behind it.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_ADD_COLUMN = re.compile(r"\s*ALTER TABLE (\S+) ADD COLUMN IF NOT EXISTS (\w+)", re.IGNORECASE)


def ensure(cursor: Any, statement: str) -> None:
    """Run one DDL statement, unless all it does is add a column that is already there."""
    adding = _ADD_COLUMN.match(statement)
    if adding is not None:
        cursor.execute(
            "SELECT 1 FROM pg_attribute WHERE attrelid = to_regclass(%s) AND attname = %s "
            "AND NOT attisdropped",
            adding.groups(),
        )
        if cursor.fetchone() is not None:
            return
    cursor.execute(statement)


class EmptyAnswer(RuntimeError):
    """A source answered with nothing where there is something, or always is.

    That is a read that failed, whatever the status code said. A loader raises it before it
    touches what it holds or its date, so an old layer stays, and stays known to be old.
    """


def fetched_at(*files: Path) -> datetime:
    """When the oldest of these downloads was made.

    What a layer loaded from them is as old as. Loading a file again makes nothing in it newer,
    and dated by the load a refresh that died before its download, followed by a plain build,
    made year-old data a day old (ADR 0088).
    """
    return datetime.fromtimestamp(min(path.stat().st_mtime for path in files), UTC)


def record_vintage(
    cursor: Any,
    schema: str,
    source: str,
    region: str,
    vintage: str,
    source_url: str | None,
    *,
    as_of: datetime | None = None,
) -> None:
    """Say what a region holds of a source. The last thing a load does, in the same commit.

    `as_of` is when the data was fetched, for a loader that reads a file kept from before.
    Without it the data came from its source just now.
    """
    cursor.execute(
        "INSERT INTO meta.layer_vintage "
        "(layer_schema, source, region, vintage, source_url, loaded_at) "
        "VALUES (%s, %s, %s, %s, %s, COALESCE(%s, now())) "
        "ON CONFLICT (layer_schema, source, region) DO UPDATE SET vintage = EXCLUDED.vintage, "
        "source_url = EXCLUDED.source_url, loaded_at = EXCLUDED.loaded_at",
        (schema, source, region, vintage, source_url, as_of),
    )


__all__ = ["EmptyAnswer", "ensure", "fetched_at", "record_vintage"]
