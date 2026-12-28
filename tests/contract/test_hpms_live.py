"""HPMS's per-state services, asked what they hold (M31, ADR 0012 amended).

`network`-marked. The unit tests feed `regions.hpms` payloads in the shape this module asks
for, so a field the service does not have passes them: M31.1 asked for `routename`, the
services call it `route_name`, and the first live build got a 500 for every page. What only
the service can say is whether every field `query_params` names exists, and whether a box
the project has built answers with sections.

    uv run pytest tests/contract/test_hpms_live.py -m network
"""

from __future__ import annotations

import pytest

from longrun.regions import hpms

pytestmark = pytest.mark.network

#: Kansas City's box: two states, both of which answered on 2026-12-18.
KC = (-94.80, 38.94, -94.40, 39.22)


def _get(url: str, params: dict[str, str] | None = None) -> dict[str, object]:
    import httpx

    try:
        answer = httpx.get(url, params=params, timeout=60)
        answer.raise_for_status()
    except httpx.HTTPError as exc:
        pytest.skip(f"HPMS did not answer: {exc}")
    payload = dict(answer.json())
    error = payload.get("error")
    if isinstance(error, dict) and error.get("code") == 500:
        pytest.skip(f"HPMS is down: {error.get('message')}")
    return payload


@pytest.mark.parametrize("state", ["KS", "MO"])
def test_every_field_asked_for_is_one_the_service_has(state: str) -> None:
    year = hpms.newest_year(state, _get)
    assert year is not None, f"no token-free HPMS service answers for {state}"
    layer = _get(hpms.SERVICE.format(state=state, year=year), {"f": "json"})
    fields = {str(field["name"]) for field in layer["fields"]}  # type: ignore[index, union-attr]
    asked = set(hpms.query_params(KC, 0)["outFields"].split(","))
    assert asked <= fields, f"{state} {year} has no {sorted(asked - fields)}"


def test_a_built_box_answers_with_named_sections() -> None:
    year = hpms.newest_year("MO", _get)
    assert year is not None
    payload = _get(hpms.SERVICE.format(state="MO", year=year) + "/query", hpms.query_params(KC, 0))
    sections = hpms.sections_from_geojson(payload, year=year)
    assert sections, "Kansas City's box returned no Missouri section with a volume"
    assert any(section.name for section in sections), "no section carried a route name"
