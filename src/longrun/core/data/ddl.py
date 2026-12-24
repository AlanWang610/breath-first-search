"""Bringing a shared table up to date without stopping everybody who is reading it.

Every region shares one set of tables, and every loader restates the columns it needs, so that a
table made by an older version gains the new ones. `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`
says that well and costs too much: it takes an exclusive lock on the whole table **before** it
looks whether the column is there. A load that had nothing to add therefore waited for every open
read, and every plan started meanwhile waited behind it.
"""

from __future__ import annotations

import re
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


__all__ = ["ensure"]
