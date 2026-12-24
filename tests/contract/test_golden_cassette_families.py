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
    "airnow.",  # the agencies' public AQI rows near the route, credited as preliminary (ADR 0075)
    "fcc_lte.",  # tiles of the FCC's own 2021 LTE map: US federal, public domain (ADR 0076)
    "graphhopper.",  # routes this project's own router drew from ODbL data
    "adapter.wzdx.",  # CC0 feeds, checked by `test_payload_licences` (ADR 0038)
    "adapter.state511.caltrans",  # the user's named exception (ADR 0059)
    "adapter.portal.",  # public-domain datasets only, `test_portal_licences` (ADR 0061)
    READ_TOOL,  # a reading's facts, never its page (ADR 0063)
    # M28's kc-say, the first golden that starts from a sentence:
    "intent.",  # what a model read off the runner's own sentence - names, a date, a time
    "nominatim.",  # OSM's geocoder: ODbL, like the ways the router draws on, attributed
)

#: Never committed, whatever else changes.
FORBIDDEN = (
    PAGE_TOOL,  # a page's text carries its publisher's terms
    "discovery.",  # search results are somebody else's index
    "purpleair.",  # its terms forbid passing the data on (ADR 0075)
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


def test_a_recorded_intent_holds_the_reading_and_its_provenance_only() -> None:
    """The reading of a sentence - names, a day, a time - with the model and prompt that
    read it. The sentence is in `request.yaml`, which a person wrote for the golden; the
    cassette keys on its hash and has no reason to hold anything else."""
    from longrun.agent.sentence import INTENT_TOOL

    for route, tool, raw in _rows():
        if tool != INTENT_TOOL:
            continue
        value = json.loads(raw)
        assert set(value) <= {"intent", "model", "prompt_version", "read_on"}, route


def test_a_recorded_geocode_is_openstreetmaps_and_says_so() -> None:
    """Nominatim answers out of OSM, ODbL - the licence of the ways the router draws on -
    and every row carries that licence line. A geocoder whose answers came under other
    terms would be a new family, and would fail the allow-list above first."""
    for route, tool, raw in _rows():
        if not tool.startswith("nominatim."):
            continue
        for place in json.loads(raw):
            assert "ODbL" in str(place.get("licence", "")), f"{route}: {place.get('licence')}"
