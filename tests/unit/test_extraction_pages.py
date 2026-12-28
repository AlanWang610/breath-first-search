"""`pages.yaml`: which page tier 4 reads, and which it refuses (M22.8, ADR 0062).

The catalog's discipline (M21) applied to pages: a row that does not validate is one named
load failure, never an exception, and a refusal says why from a closed set and what was
checked. What is new here is the extent - a page answers for a jurisdiction only where the
route crosses it, because the jurisdictions tier 4 is asked about are mostly classes of
manager across a whole state.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

from shapely.geometry import Polygon

from longrun.adapters.extraction.pages import PAGES, default_book, read
from longrun.adapters.extraction.seam import ExtractionRequest
from longrun.core.models.jurisdiction import Jurisdiction

DAY = date(2026, 12, 5)
CORRIDOR = Polygon([(-91.45, 37.14), (-91.35, 37.14), (-91.35, 37.16), (-91.45, 37.16)])


def _row(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "status": "adopted",
        "jurisdiction": "padus:NPS",
        "extent": {"nps_unit": "ozar"},
        "publisher": "Ozark National Scenic Riverways",
        "url": "https://www.nps.gov/ozar/planyourvisit/conditions.htm",
        "kinds": ["trail_status"],
        "zone": "America/Chicago",
        "licence": {
            "basis": "public_domain",
            "evidence": "https://www.nps.gov/aboutus/disclaimer.htm",
            "read_on": "2026-12-02",
        },
        "read_on": "2026-12-02",
        "found_by": "hand",
    }
    row.update(overrides)
    return row


def _refusal(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "status": "refused",
        "jurisdiction": "padus:CITY:29:city-of-kansas-city",
        "extent": {"bbox": [-94.8, 38.8, -94.3, 39.4]},
        "kind": "closures",
        "reason": "no_page",
        "checked": ["https://kcparks.org/"],
        "read_on": "2026-12-02",
        "note": "parks publishes events, not closures",
    }
    row.update(overrides)
    return row


def _write(tmp_path: Path, *rows: dict[str, Any]) -> Path:
    import yaml

    path = tmp_path / "pages.yaml"
    path.write_text(yaml.safe_dump({"pages": list(rows)}), encoding="utf-8")
    return path


def test_the_committed_list_loads_with_no_failures() -> None:
    book = read(PAGES)
    assert book.failures == []
    assert default_book().failures == []


def test_an_adopted_row_becomes_a_page_and_a_refusal_a_refusal(tmp_path: Path) -> None:
    book = read(_write(tmp_path, _row(), _refusal()))

    assert [r.jurisdiction for r in book.adopted] == ["padus:NPS"]
    assert [r.reason for r in book.refused] == ["no_page"]
    assert book.failures == []


def test_a_bad_row_is_one_named_failure_and_the_rest_still_load(tmp_path: Path) -> None:
    book = read(_write(tmp_path, _row(url="http://insecure.example/"), _row(kinds=["closures"])))

    assert len(book.adopted) == 1
    assert [f.name for f in book.failures] == ["pages[0: padus:NPS]"]
    assert "https" in book.failures[0].reason


def test_a_stateless_park_code_can_have_no_page(tmp_path: Path) -> None:
    """`padus:CITY` with no state is every city park department in the country."""
    book = read(_write(tmp_path, _row(jurisdiction="padus:CITY", extent={"bbox": [0, 0, 1, 1]})))

    assert not book.adopted
    assert "names every such manager in the country" in book.failures[0].reason


def test_a_park_page_needs_an_extent_and_a_place_page_does_not(tmp_path: Path) -> None:
    book = read(
        _write(
            tmp_path,
            _row(extent=None),
            _row(jurisdiction="tiger:place:2938000", extent=None, kinds=["closures"]),
        )
    )

    assert [r.jurisdiction for r in book.adopted] == ["tiger:place:2938000"]
    assert "needs an extent" in book.failures[0].reason


def test_a_refusal_says_what_was_checked_and_a_covered_one_names_its_adapter(
    tmp_path: Path,
) -> None:
    book = read(
        _write(
            tmp_path,
            _refusal(checked=[]),
            _refusal(reason="covered"),
            _refusal(reason="covered", adapter="wzdx.modot"),
        )
    )

    assert [r.reason for r in book.refused] == ["covered"]
    assert len(book.failures) == 2


def test_an_unreadable_file_is_one_failure_naming_it(tmp_path: Path) -> None:
    path = tmp_path / "pages.yaml"
    path.write_text("pages: [unclosed", encoding="utf-8")

    book = read(path)

    assert [f.name for f in book.failures] == ["pages.yaml"]


def test_a_page_adopted_twice_is_a_failure(tmp_path: Path) -> None:
    book = read(_write(tmp_path, _row(), _row()))

    assert any("adopted twice" in f.reason for f in book.failures)


def test_a_refusal_is_the_reason_given_for_its_jurisdiction(tmp_path: Path) -> None:
    kansas_city_parks = Jurisdiction(
        id="padus:CITY:29:city-of-kansas-city", level="park", name="KC Parks"
    )
    downtown = Polygon([(-94.6, 39.0), (-94.5, 39.0), (-94.5, 39.1), (-94.6, 39.1)])
    book = read(_write(tmp_path, _refusal()))

    reason = book.reason(ExtractionRequest(kansas_city_parks, "closures", downtown, DAY))

    assert reason == (
        "pages.yaml refuses padus:CITY:29:city-of-kansas-city for closures: no page "
        "(parks publishes events, not closures)"
    )


def test_an_nps_unit_extent_is_the_units_own_boxes() -> None:
    """The Riverways' boxes, from the file `portal.nps` already uses to choose its parks."""
    book = read(Path(__file__).parent / "nonexistent.yaml")
    assert book.failures  # a missing file is one failure, not an exception

    from longrun.adapters.extraction.pages import Extent

    riverways = Extent(nps_unit="ozar")
    assert riverways.boxes()
    assert riverways.meets(CORRIDOR.bounds)
    assert not riverways.meets((-122.5, 37.7, -122.3, 37.8))


def test_a_site_that_refuses_every_automated_reader_is_its_own_reason(tmp_path: Path) -> None:
    """kcparks.org answers a plain GET with a 403. No plan could read it either."""
    book = read(_write(tmp_path, _refusal(reason="blocks_readers")))

    assert [r.reason for r in book.refused] == ["blocks_readers"]
