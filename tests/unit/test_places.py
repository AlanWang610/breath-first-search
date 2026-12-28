"""Overture Places into `overture.places` (ADR 0078): what is kept, and which release."""

from __future__ import annotations

from typing import Any

import pytest

from longrun.core.data import overture
from longrun.core.data.places import KIND_OF, places_query, to_rows
from longrun.core.models.geometry import BBox
from longrun.core.scorers.services import SERVICE_CATEGORIES, category_of

BOX = BBox(min_lon=-94.7, min_lat=38.9, max_lon=-94.5, max_lat=39.1)


def _record(**overrides: Any) -> tuple[Any, ...]:
    values: dict[str, Any] = {
        "id": "p1",
        "category": "convenience_store",
        "name": "Example Mart",
        "confidence": 0.9,
        "status": "open",
        "lon": -94.6,
        "lat": 39.0,
        "datasets": ["Overture", "AllThePlaces"],
    }
    values.update(overrides)
    return tuple(values.values())


def test_a_place_arrives_in_the_vocabulary_the_scorers_read() -> None:
    (row,) = to_rows([_record()])
    assert (row.place_id, row.kind, row.lon, row.lat) == ("p1", "convenience", -94.6, 39.0)
    assert row.tags["name"] == "Example Mart"
    assert row.tags["datasets"] == "AllThePlaces;Overture"


@pytest.mark.parametrize(
    "overrides",
    [
        {"status": "permanently_closed"},
        {"status": "temporarily_closed"},
        {"confidence": 0.4},
        {"confidence": None},
        {"category": "public_fountain"},
        {"category": "emergency_or_urgent_care_facility"},
        {"category": None},
        {"lon": None},
    ],
)
def test_a_closed_doubtful_or_unusable_place_is_left_out(overrides: dict[str, Any]) -> None:
    assert to_rows([_record(**overrides)]) == []


def test_a_place_that_does_not_say_whether_it_is_open_is_kept() -> None:
    """A quarter of Overture's rows carry no status; unknown is not closed (scope 12)."""
    assert len(to_rows([_record(status=None)])) == 1


def test_every_kind_the_loader_writes_is_a_service_a_scorer_reads() -> None:
    known = {kind for kinds in SERVICE_CATEGORIES.values() for kind in kinds}
    assert set(KIND_OF.values()) <= known
    assert all(category_of({"kind": kind}) for kind in KIND_OF.values())


def test_the_query_filters_on_the_bbox_struct_and_the_category() -> None:
    sql = places_query(BOX, "2026-12-16.0")
    assert "bbox.xmin BETWEEN -94.7 AND -94.5" in sql
    assert "release/2026-12-16.0/theme=places" in sql
    assert "'urgent_care_clinic'" in sql and "'public_fountain'" not in sql


def test_a_release_the_bucket_dropped_falls_forward_to_the_newest() -> None:
    """Overture keeps its last two releases. The one this project pinned from September
    was gone by December, and every fetch of it failed."""
    held = ["2026-11-18.0", "2026-12-16.0"]
    assert overture.resolve_release("2026-11-18.0", held) == "2026-11-18.0"
    assert overture.resolve_release("2026-08-19.0", held) == "2026-12-16.0"
    with pytest.raises(RuntimeError, match="lists no releases"):
        overture.resolve_release("2026-08-19.0", [])


def test_a_plan_that_read_places_credits_them_without_the_buildings_share_alike() -> None:
    from longrun.core.export.attribution import licence_for

    licence = licence_for("places")
    assert licence is not None and licence.share_alike is False
    assert "CDLA-Permissive" in licence.line() and "Overture" in licence.line()


@pytest.mark.parametrize(
    ("name", "kept"),
    [
        ("Via Lago (Closed)", False),
        ("Stockholders (Temporarily Closed)", False),
        ("7-Eleven - Closed", False),
        ("Savenor's Boston Is Closed, Visit Savenor's Cambridge", False),
        ("The Closed Door", True),
        ("Closed Loop Coffee", True),
    ],
)
def test_a_place_whose_name_says_it_is_closed_is_no_place_to_eat(name: str, kept: bool) -> None:
    assert (category_of({"kind": "cafe", "name": name}) == "food") is kept


def test_urgent_care_that_takes_no_walk_ins_is_none_for_a_runner() -> None:
    assert category_of({"kind": "urgent_care", "name": "Jettison.md Boston, No Walk Ins"}) is None
