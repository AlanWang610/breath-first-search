"""A column that is already there is not added again, because the asking stops every reader."""

from __future__ import annotations

from typing import Any

import pytest

from longrun.core.data.ddl import ensure


class _Cursor:
    def __init__(self, there: bool) -> None:
        self.there, self.ran = there, []

    def execute(self, sql: str, params: Any = None) -> None:
        self.ran.append((sql, params))

    def fetchone(self) -> tuple[int] | None:
        return (1,) if self.there else None


@pytest.mark.parametrize("there", [True, False])
def test_a_column_is_added_only_where_it_is_missing(there: bool) -> None:
    cursor = _Cursor(there)
    add = "ALTER TABLE osm_lts.way_lts ADD COLUMN IF NOT EXISTS tags_md5 text"
    ensure(cursor, add)
    assert cursor.ran[0][1] == ("osm_lts.way_lts", "tags_md5")
    assert ((add, None) in cursor.ran) is not there


def test_every_other_statement_runs_as_written() -> None:
    cursor = _Cursor(True)
    ensure(cursor, "CREATE TABLE IF NOT EXISTS a.b (c int)")
    assert cursor.ran == [("CREATE TABLE IF NOT EXISTS a.b (c int)", None)]
