"""Every tool a golden cassette records belongs to a family somebody decided may be committed.

A golden's `cache.sqlite` is a committed copy of whatever its recording read. ADR 0038 and
0061 govern adapter payloads by family, and `test_portal_licences` scans the cassettes for
`adapter.portal.%` - but a tool name nobody had thought of had no guard at all. M22 adds two:
`extraction.page`, a county's page text, which may never be committed, and
`extraction.read`, a model's reading of one, which may (ADR 0063 - the user's call: the
facts read, never the page). This test is the allow-list, so the next new tool fails here
until someone decides what it is.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from longrun.adapters.extraction.model import READ_TOOL, READING_FIELDS, READING_TEXT_LIMIT
from longrun.adapters.extraction.text import PAGE_TOOL

GOLDENS = Path(__file__).resolve().parents[1] / "golden" / "routes"

#: Tool-name prefixes a golden may record, and why each may.
ALLOWED = (
    "open_meteo.",  # forecasts and air quality, CC-BY 4.0 (ADR 0006)
    "nws.",  # the National Weather Service's forecast: US federal, public domain
    "graphhopper.",  # routes this project's own router drew from ODbL data
    "adapter.wzdx.",  # CC0 feeds, checked by `test_payload_licences` (ADR 0038)
    "adapter.state511.caltrans",  # the user's named exception (ADR 0059)
    "adapter.portal.",  # public-domain datasets only, `test_portal_licences` (ADR 0061)
    READ_TOOL,  # a reading's facts, never its page (ADR 0063)
)

#: Never committed, whatever else changes.
FORBIDDEN = (
    PAGE_TOOL,  # a page's text carries its publisher's terms
    "discovery.",  # search results are somebody else's index
)


def _rows() -> list[tuple[str, str, Any]]:
    found: list[tuple[str, str, Any]] = []
    for cassette in sorted(GOLDENS.glob("*/cache.sqlite")):
        with sqlite3.connect(cassette) as db:
            for tool, value in db.execute("SELECT tool, value FROM cache"):
                found.append((cassette.parent.name, tool, value))
    return found


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return []


def test_there_are_golden_cassettes_to_check() -> None:
    assert _rows(), "no golden cassette found; this test would pass by having nothing to read"


@pytest.mark.parametrize("route,tool", sorted({(r, t) for r, t, _ in _rows()}))
def test_a_golden_records_only_a_tool_somebody_decided_may_be_committed(
    route: str, tool: str
) -> None:
    assert not tool.startswith(FORBIDDEN), f"{route} commits {tool}, which may never be"
    assert tool.startswith(ALLOWED), (
        f"{route} records {tool}, which no family allows; decide whether it may be "
        f"committed and add it to ALLOWED with the reason"
    )


def test_a_recorded_reading_holds_facts_and_never_the_page() -> None:
    """ADR 0063: whitelisted fields only, and no string long enough to be the page."""
    for route, tool, raw in _rows():
        if tool != READ_TOOL:
            continue
        value = json.loads(raw)
        assert set(value) <= READING_FIELDS, f"{route}: {sorted(set(value) - READING_FIELDS)}"
        long = [s for s in _strings(value) if len(s) > READING_TEXT_LIMIT]
        assert not long, f"{route} records a reading string of {len(long[0])} characters"
