"""Scope 8.1 step 8: a capped look at the ground, on a stand-in model (ADR 0083).

What is tested is what the arithmetic owns: which segments are worth a photo, how many are
paid for, what a run says about the ones it did not look at, and that an answer can never be
more than advice. What a model makes of a photo is not testable here.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

import numpy as np
import pytest

pytest.importorskip("pydantic_ai", reason="the `agent` extra is not installed")

from pydantic_ai import Agent, BinaryContent, models  # noqa: E402
from pydantic_ai.messages import ModelResponse, ToolCallPart  # noqa: E402
from pydantic_ai.models.function import AgentInfo, FunctionModel  # noqa: E402

from longrun.agent.loop import call_sites_from_env  # noqa: E402
from longrun.agent.model import ModelSettings  # noqa: E402
from longrun.agent.spot_check import (  # noqa: E402
    SIDEWALK,
    SURFACE,
    Look,
    ambiguities,
    spot_checker,
)
from longrun.core.data.cache import SqliteCache  # noqa: E402
from longrun.core.data.file_store import FileLayerStore, FileRasterStore  # noqa: E402
from longrun.core.export.render import _png, pixels_of  # noqa: E402
from longrun.core.export.sheet_md import render_markdown  # noqa: E402
from longrun.core.models.context import Budget, FrozenClock, ScorerContext  # noqa: E402
from longrun.core.models.coverage import CoverageManifest  # noqa: E402
from longrun.core.models.geometry import Route, RoutePoint, Segment  # noqa: E402
from longrun.core.models.measurement import ScorerResult, SegmentMeasurement  # noqa: E402
from longrun.core.models.plan import Plan  # noqa: E402
from longrun.core.models.profile import PreferenceProfile  # noqa: E402
from longrun.core.models.request import PlanRequest  # noqa: E402

COUNT = 14


def _route() -> Route:
    return Route(
        id="r",
        points=[
            RoutePoint(lat=39.04, lon=-94.6 + i * 0.001, cum_dist_m=i * 86.4)
            for i in range(COUNT + 1)
        ],
    )


def _segments() -> list[Segment]:
    return [
        Segment(
            id=f"s{i:05d}", index=i, start_idx=i, end_idx=i + 1, cum_start_m=i * 86.4, length_m=86.4
        )
        for i in range(COUNT)
    ]


def _surface(**by_id: dict[str, Any]) -> list[ScorerResult]:
    """Every segment untagged, except where `by_id` says otherwise."""
    unknown: dict[str, Any] = {"sidewalk": None, "on_shoulder": None, "surface_class": "paved"}
    return [
        ScorerResult(
            name="surface_profile",
            measurements=[
                SegmentMeasurement(segment_id=s.id, values={**unknown, **by_id.get(s.id, {})})
                for s in _segments()
            ],
        )
    ]


@pytest.fixture
def photos(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    import httpx

    asked: list[str] = []
    ground = np.empty((512, 512, 3), dtype=np.float32)
    ground[:] = (90, 140, 80)

    class Response:
        status_code = 200
        content = _png(ground)
        headers = {"content-type": "image/png"}

        def raise_for_status(self) -> None: ...

    def fake_get(url: str, **kwargs: Any) -> Response:
        asked.append(url)
        return Response()

    monkeypatch.setattr(httpx, "get", fake_get)
    return asked


class _Model:
    """Answers every photo the same way, and keeps what it was shown."""

    def __init__(self, **answer: Any) -> None:
        self.answer = {"seen": "a pale strip north of the kerb", "confidence": 0.9, **answer}
        self.shown: list[tuple[str, bytes]] = []

    def __call__(self, messages: Any, info: AgentInfo) -> ModelResponse:
        text, photo = messages[-1].parts[-1].content
        assert isinstance(photo, BinaryContent)
        self.shown.append((text, photo.data))
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, self.answer)])


def _check(
    model: _Model,
    results: list[ScorerResult],
    *,
    budget: Budget | None = None,
    cache: SqliteCache | None = None,
    tmp_path: Any = ".",
) -> tuple[Any, ScorerContext]:
    ctx = ScorerContext(
        layers=FileLayerStore(tmp_path),
        rasters=FileRasterStore(tmp_path),
        cache=cache or SqliteCache(":memory:"),
        clock=FrozenClock(datetime(2026, 9, 12, 7, 0)),
        coverage=CoverageManifest(),
        profile=PreferenceProfile(),
        budget=budget or Budget(),
    )
    check = spot_checker(agent=Agent(FunctionModel(model), output_type=Look))
    assert check is not None
    with models.override_allow_model_requests(True):
        return check(_route(), _segments(), results, ctx), ctx


# --- which segments, and what is asked --------------------------------------


def test_only_what_the_map_leaves_open_is_worth_a_photo() -> None:
    results = _surface(
        s00000={"sidewalk": "both", "on_shoulder": False},
        s00001={"on_shoulder": False, "surface_class": None},  # an untagged footpath
        s00002={"surface_class": None},
    )
    asked = {s.id: questions for s, questions in ambiguities(_segments(), results)}
    assert "s00000" not in asked
    assert asked["s00001"] == [SURFACE], "a separated path needs no sidewalk"
    assert asked["s00002"] == [SIDEWALK, SURFACE]
    assert asked["s00003"] == [SIDEWALK]


def test_nothing_is_ambiguous_where_no_surface_was_read() -> None:
    assert ambiguities(_segments(), []) == []


# --- the cap ----------------------------------------------------------------


def test_ten_photos_is_the_most_a_plan_pays_for(photos: list[str]) -> None:
    model = _Model(sidewalk="yes")
    seen, ctx = _check(model, _surface())
    assert len(model.shown) == ctx.budget.spot_checks_used == 10
    assert ctx.budget.imagery_tiles_used <= 10
    assert [o.segment_id for o in seen] == [s.id for s in _segments()[:10]], "worst first"
    assert ctx.budget.model_calls_used == 0, "the trade-off sentences keep their pool"


def test_a_tile_cap_reached_first_stops_and_says_after_how_many(photos: list[str]) -> None:
    seen, ctx = _check(_Model(sidewalk="no"), _surface(), budget=Budget(imagery_tiles_max=2))
    assert seen
    assert any(
        note.startswith("step 8 stopped after ") and "imagery budget exhausted (2 tiles)" in note
        for note in ctx.budget.degradation
    )


def test_a_late_plan_is_not_made_later(photos: list[str]) -> None:
    seen, ctx = _check(_Model(sidewalk="no"), _surface(), budget=Budget(latency_budget_s=0.0))
    assert seen == [] and photos == []
    assert "step 8 stopped after 0 of 14 segments" in ctx.budget.degradation[0]


# --- what an answer may be --------------------------------------------------


def test_an_answer_is_advice_at_half_confidence_at_most(photos: list[str]) -> None:
    model = _Model(sidewalk="yes", paved="cannot_tell")
    seen, _ = _check(model, _surface(s00000={"surface_class": None}))
    sidewalk, surface = seen[:2]
    assert (sidewalk.answer, sidewalk.confidence) == ("Yes. a pale strip north of the kerb", 0.5)
    assert (surface.answer, surface.confidence) == ("The photo does not settle it.", 0.0)


def test_a_question_left_blank_is_not_a_no(photos: list[str]) -> None:
    seen, _ = _check(_Model(), _surface())
    assert {o.answer for o in seen} == {"The photo does not settle it."}


def test_the_photo_has_the_line_marked_and_the_ground_left_visible(photos: list[str]) -> None:
    model = _Model(sidewalk="yes")
    _check(model, _surface())
    text, photo = model.shown[0]
    assert text == SIDEWALK
    pixels = pixels_of(photo)
    changed = (np.abs(pixels - np.array((90, 140, 80))).max(axis=-1) > 2).mean()
    assert 0.001 < changed < 0.1
    assert all("USGSNAIPImagery" in url for url in photos)


# --- recorded, off, and absent ----------------------------------------------


def test_a_second_run_replays_the_reading_and_pays_for_nothing(photos: list[str]) -> None:
    cache = SqliteCache(":memory:")
    first, _ = _check(_Model(sidewalk="yes"), _surface(), cache=cache)
    asked = len(photos)
    silent = _Model(sidewalk="no")
    second, ctx = _check(silent, _surface(), cache=cache)
    assert second == first
    assert silent.shown == [] and len(photos) == asked
    assert ctx.budget.spot_checks_used == 0


def test_tiles_switched_off_switches_this_off_and_says_so(
    photos: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LONGRUN_TILE_PROVIDER", "none")
    seen, ctx = _check(_Model(sidewalk="yes"), _surface())
    assert seen == [] and photos == []
    assert "LONGRUN_TILE_PROVIDER=none" in ctx.budget.degradation[0]


def test_a_photo_that_will_not_come_costs_one_look(monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    def refuse(url: str, **kwargs: Any) -> None:
        raise httpx.ReadTimeout("slow")

    monkeypatch.setattr(httpx, "get", refuse)
    seen, ctx = _check(_Model(), _surface(), budget=Budget(imagery_tiles_max=100))
    assert seen == []
    assert "step 8: 14 segment(s) not looked at (ReadTimeout: slow)" in ctx.budget.degradation


def test_the_call_site_exists_exactly_when_a_model_does(monkeypatch: pytest.MonkeyPatch) -> None:
    assert spot_checker(ModelSettings(key=None)) is None
    assert call_sites_from_env().spot_check is None
    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-key")
    assert call_sites_from_env().spot_check is not None


def test_the_sheet_credits_the_photo_it_quotes(photos: list[str]) -> None:
    seen, _ = _check(_Model(sidewalk="yes"), _surface())
    plan = Plan(
        id="p",
        request=PlanRequest(mode="repair", date=date(2026, 9, 12)),
        route=_route(),
        segments=_segments(),
        observations=seen,
    )
    sheet = render_markdown(plan)
    assert "Is there a sidewalk or a path beside the road here? Yes." in sheet
    assert "USGS The National Map (US public domain)" in sheet
