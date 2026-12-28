"""Scope 8.1 step 8: a look at the ground where the map does not say (ADR 0083).

A flagged segment whose sidewalk or surface OpenStreetMap leaves untagged is one a person
would look up on an aerial photo. This does that, for at most `Budget.spot_checks_max` of
them, and writes down what the photo appeared to show.

**The choice is arithmetic and the answer is advice.** `ambiguities` says which segments are
worth a look and what to ask, from the measurements alone. What comes back is an
`Observation`: at most half confidence, printed on the sheet as something a model saw, and
never a reason to drop a flag or change a line (scope 11, scope 12).

**It has its own pool of calls** (ADR 0037's second argument): ten looks cannot take the
calls the trade-off sentences need. And it stops at the plan's deadline, because the
imagery service takes seconds an image and an optional step may not make a plan late.

A look is recorded like every other model reading (ADR 0063's rule): keyed by the tile, the
line on it and the questions, holding the answer, the model and the wording. It is never the
photo that is kept as evidence, but the tile is in the same cache under its own key.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field

from longrun.agent import prompts
from longrun.agent.model import ModelSettings, ModelUnavailable, ask, build_agent, settings_from_env

if TYPE_CHECKING:  # pragma: no cover
    from longrun.agent.loop import SpotCheck
    from longrun.core.data.tiles import Tile
    from longrun.core.models.context import ScorerContext
    from longrun.core.models.geometry import Route, Segment
    from longrun.core.models.measurement import ScorerResult
    from longrun.core.models.plan import Observation

#: The cache tool a look is recorded under.
LOOK_TOOL = "imagery.look"

#: Scope 11: a model's reading of a photo is never more than half believed.
MAX_CONFIDENCE = 0.5

SIDEWALK = "Is there a sidewalk or a path beside the road here?"
SURFACE = "Is the marked line paved?"

_SAID = {
    "yes": "Yes.",
    "no": "No.",
    "cannot_tell": "The photo does not settle it.",
}


class Look(BaseModel):
    """What one photo appeared to show. Only what was asked is filled in."""

    sidewalk: Literal["yes", "no", "cannot_tell"] | None = Field(
        default=None, description="Whether a sidewalk or path runs beside the marked line."
    )
    paved: Literal["yes", "no", "cannot_tell"] | None = Field(
        default=None, description="Whether the marked line is on asphalt or concrete."
    )
    seen: str = Field(default="", description="What in the photo says so, in at most 15 words.")
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)


def ambiguities(
    segments: list[Segment], results: list[ScorerResult]
) -> list[tuple[Segment, list[str]]]:
    """The segments a photo could settle something about, in the order given, and what.

    Deterministic, and only about things half a metre a pixel can show. A crossing whose
    signal is unknown is ambiguous too and is not here: a signal head is not visible from
    above, and asking would buy a guess.
    """
    surface = next((r for r in results if r.name == "surface_profile"), None)
    if surface is None:
        return []
    read = {m.segment_id: m.values for m in surface.measurements}
    out = []
    for segment in segments:
        values = read.get(segment.id)
        if values is None:
            continue
        questions = []
        # `on_shoulder` is `None` only where the tags do not settle it; a separated path is
        # `False` and needs no sidewalk. The same reading `plan/warnings.py` makes.
        if values.get("sidewalk") is None and values.get("on_shoulder") is None:
            questions.append(SIDEWALK)
        if values.get("surface_class") is None:
            questions.append(SURFACE)
        if questions:
            out.append((segment, questions))
    return out


def spot_checker(settings: ModelSettings | None = None, *, agent: Any = None) -> SpotCheck | None:
    """The loop's step 8, or `None` when no model is configured.

    `agent` is for a test handing in a `TestModel` or `FunctionModel` agent.
    """
    settings = settings or settings_from_env()
    if agent is None:
        if not settings.available:
            return None
        try:
            # Bounded for the reason tier 4 is: ten looks are stated as ten calls, and an
            # SDK retry would be an eleventh nothing counted.
            agent = build_agent(Look, prompts.SPOT_CHECK, settings, bounded=True)
        except ModelUnavailable:
            return None

    def check(
        route: Route, segments: list[Segment], results: list[ScorerResult], ctx: ScorerContext
    ) -> list[Observation]:
        return _check(route, segments, results, ctx, agent=agent, model=settings.name)

    return check


def _check(
    route: Route,
    segments: list[Segment],
    results: list[ScorerResult],
    ctx: ScorerContext,
    *,
    agent: Any,
    model: str,
) -> list[Observation]:
    from longrun.core.data.tiles import USGS_NAIP, TileConfigError, fetch_tile, provider_from_env
    from longrun.core.models.context import BudgetExceeded

    said = ctx.budget.degradation
    try:
        if provider_from_env() is None:
            said.append("step 8 skipped: tiles are switched off (LONGRUN_TILE_PROVIDER=none)")
            return []
    except TileConfigError:
        pass  # A mistyped basemap is the map's problem; this always looks at NAIP.

    wanted = ambiguities(segments, results)
    out: list[Observation] = []
    looked = 0
    failures: list[str] = []
    for segment, questions in wanted:
        if looked >= ctx.budget.spot_checks_max:
            break
        try:
            ctx.budget.check_deadline("photo")
            lat, lon = _viewpoint(route, segment)
            tile = fetch_tile(
                USGS_NAIP, lat, lon, USGS_NAIP.maxzoom, cache=ctx.cache, budget=ctx.budget
            )
        except BudgetExceeded as exc:
            said.append(f"step 8 stopped after {looked} of {len(wanted)} segments: {exc}")
            break
        except Exception as exc:  # noqa: BLE001 - one photo that will not come is one less look
            failures.append(f"{type(exc).__name__}: {exc}")
            continue
        if not tile.found:
            failures.append(str(tile.reason))
            continue
        looked += 1
        look = _look(tile, route, segment, questions, ctx, agent=agent, model=model)
        if look is None:
            failures.append("the model gave no reading")
            continue
        out.extend(_observations(segment, questions, look))
    if failures:
        said.append(f"step 8: {len(failures)} segment(s) not looked at ({failures[0]})")
    return out


def _viewpoint(route: Route, segment: Segment) -> tuple[float, float]:
    """Where on the segment to stand: the point nearest the middle of a tile.

    One tile is one call and about 120 m across, so a point beside its edge would show half
    of what surrounds it. Moving along the segment costs nothing and finds a better one.
    """
    from longrun.core.data.tiles import USGS_NAIP, pixel_of

    line = route.points[segment.start_idx : segment.end_idx + 1]
    best = (line[0].lat, line[0].lon)
    nearest = float("inf")
    for a, b in zip(line, line[1:], strict=False):
        for step in range(5):
            lat = a.lat + (b.lat - a.lat) * step / 4
            lon = a.lon + (b.lon - a.lon) * step / 4
            x, y = pixel_of(lat, lon, USGS_NAIP.maxzoom)
            off = max(abs(x % 256 - 128), abs(y % 256 - 128))
            if off < nearest:
                nearest, best = off, (lat, lon)
    return best


def _look(
    tile: Tile,
    route: Route,
    segment: Segment,
    questions: list[str],
    ctx: ScorerContext,
    *,
    agent: Any,
    model: str,
) -> Look | None:
    from longrun.core.data.cache import STATIC_DAY, args_hash, peek
    from longrun.core.export.render import mark_tile

    line = [(p.lat, p.lon) for p in route.points[segment.start_idx : segment.end_idx + 1]]
    args = {
        "provider": tile.provider,
        "tile": [tile.z, tile.x, tile.y],
        "line": [[round(lat, 6), round(lon, 6)] for lat, lon in line],
        "questions": questions,
    }
    recorded = peek(ctx.cache, LOOK_TOOL, args, STATIC_DAY)
    if recorded is not None:
        return Look.model_validate(recorded["look"])
    if ctx.cache.offline:
        return None

    from pydantic_ai import BinaryContent

    picture = mark_tile(tile.data or b"", (tile.z, tile.x, tile.y), line)
    look = ask(
        agent,
        ["\n".join(questions), BinaryContent(data=picture, media_type="image/png")],
        budget=ctx.budget,
        site="spot_check",
    )
    if not isinstance(look, Look):
        return None
    ctx.cache.put(
        LOOK_TOOL,
        args_hash(args),
        STATIC_DAY,
        {
            "look": look.model_dump(mode="json"),
            "model": model,
            "prompt_version": prompts.VERSION,
        },
    )
    return look


def _observations(segment: Segment, questions: list[str], look: Look) -> list[Observation]:
    from longrun.core.data.tiles import USGS_NAIP
    from longrun.core.models.plan import Observation

    out = []
    for question in questions:
        answer = look.sidewalk if question == SIDEWALK else look.paved
        # Asked and left blank is not a "no".
        words = _SAID[answer or "cannot_tell"]
        settled = answer in ("yes", "no")
        out.append(
            Observation(
                segment_id=segment.id,
                question=question,
                answer=f"{words} {look.seen}".strip() if settled else words,
                confidence=min(look.confidence, MAX_CONFIDENCE) if settled else 0.0,
                provider=USGS_NAIP.id,
                reason="sidewalk not tagged" if question == SIDEWALK else "surface not tagged",
            )
        )
    return out


__all__ = [
    "LOOK_TOOL",
    "MAX_CONFIDENCE",
    "SIDEWALK",
    "SURFACE",
    "Look",
    "ambiguities",
    "spot_checker",
]
