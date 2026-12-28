"""Open what `core.plan.alternatives` needs - a router, a cache, a context - and ask it.

One function for `longrun edit alternatives`, the `plan_alternatives` tool and the map's
endpoint, beside `runtime.py` for the reason that file gives: it may see `regions/` and
`core/` both, and three surfaces each wiring a router would be three routers.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from longrun.core.data.where import data_dir

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.data.base import Cache
    from longrun.core.models.context import Budget, ScorerContext
    from longrun.core.models.geometry import Route
    from longrun.core.models.plan import Plan
    from longrun.core.plan.alternatives import StretchAlternatives, StretchLine
    from longrun.core.routing.base import Router
    from longrun.core.routing.cached import CachedRouter


def alternatives_for(
    stored: Plan,
    start_m: float,
    end_m: float,
    *,
    root: Path,
    k: int = 3,
    cache_path: Path | str | None = None,
    offline: bool = False,
    router_url: str | None = None,
    region: str | None = None,
    report: Callable[[str], None] = lambda _message: None,
) -> StretchAlternatives:
    """Other ways past `start_m`-`end_m` of a stored plan, each scored against the line.

    Raises a `RoutingError` when nothing answers for this ground. `Router.alternatives` turns
    an outage into the same empty list a stretch with no detour gives, which is right inside
    the loop and wrong here: "there is no other way" is a claim about the city.
    """
    from longrun.core.models.context import Budget
    from longrun.core.models.geometry import LatLon
    from longrun.core.plan.alternatives import score_alternatives
    from longrun.core.plan.edits import scored_at
    from longrun.core.routing.base import RoutingError
    from longrun.core.routing.cached import CachedRouter
    from longrun.core.routing.graphhopper import GraphHopperRouter
    from longrun.regions.routers import explain, resolve
    from longrun.runtime import RESCORE_LATENCY_BUDGET_S, open_context, runners_cache

    ends = [LatLon(lat=p.lat, lon=p.lon) for p in (stored.route.points[0], stored.route.points[-1])]
    chosen = resolve(ends, region=region, explicit=router_url)
    with runners_cache(cache_path, offline=offline, root=root) as cache:
        budget = Budget(latency_budget_s=RESCORE_LATENCY_BUDGET_S)
        router = CachedRouter(
            GraphHopperRouter(chosen.url),
            cache,
            budget,
            graph=stored.manifest.snapshot.graph_identity,
        )
        report(f"asking {chosen.note} for other ways past {start_m:.0f}-{end_m:.0f} m")
        notes: list[str] = []
        try:
            lines = lines_past(
                stored,
                start_m,
                end_m,
                router,
                k=k,
                root=root,
                cache=cache,
                budget=budget,
                offline=offline,
                report=notes.append,
            )
        except RoutingError as exc:
            explain(exc, chosen)
            raise

        # One context, because these lines pass the same stops and the same ground: with one
        # each, Portland's timetable was read again for every line, most of its twelve seconds.
        with open_context(
            route=stored.route,
            root=root,
            snapshot=stored.manifest.snapshot,
            start_at=scored_at(stored),
            profile=stored.profile,
            offline=offline,
            utc_offset=stored.request.utc_offset_hours,
            start_window=stored.request.start_window,
            cache=cache,
            budget=Budget(latency_budget_s=RESCORE_LATENCY_BUDGET_S),
        ) as ctx:

            @contextmanager
            def context(_line: Route) -> Iterator[ScorerContext]:
                ctx.budget.restart()
                yield ctx

            found = score_alternatives(
                stored, start_m, end_m, lines, context, router=router, report=report
            )
        found.notes[:0] = notes
        return found


def lines_past(
    stored: Plan,
    start_m: float,
    end_m: float,
    router: CachedRouter,
    *,
    k: int = 3,
    root: Path | None = None,
    cache: Cache | None = None,
    budget: Budget | None = None,
    offline: bool = False,
    report: Callable[[str], object] = lambda _message: None,
) -> list[StretchLine]:
    """The router's other lines past a stretch, unscored. Raises when it did not answer.

    `Router.alternatives` gives an empty list for an outage and for a stretch with no way
    round alike, so an empty one is checked by asking for something the router must know. It
    must: the stored line already runs between these two points. A router that has no route
    there is on another city's graph, and its `NoRouteError` says so rather than "no other way".

    On a plan that routes hills these are asked for as a redraw asks: tried on hills again, and
    checked against the same lines without them (ADR 0072). What the runner picks from must not
    hold busier roads than the redraw would have accepted. And they stay off what a redraw
    stays off, the streets the plan names looked up again on its own map under `root`.
    """
    from longrun.core.models.geometry import Pin
    from longrun.core.plan.alternatives import propose, stretch_of
    from longrun.core.routing.custom_model import drawn_again
    from longrun.core.routing.hills import CheckedHills
    from longrun.planning import map_for_names

    asked = stored
    asker: Router = router
    if (last := stored.manifest.drawn_with) is not None:
        drawn = drawn_again(last, stored.profile)
        manifest = stored.manifest.model_copy(update={"drawn_with": drawn})
        asked = stored.model_copy(update={"manifest": manifest})
        asker = CheckedHills(router, drawn, stored.profile)
    with map_for_names(
        asked, root=data_dir(root), cache=cache, budget=budget, offline=offline
    ) as ctx:
        lines = propose(asked, start_m, end_m, asker, k=k, ctx=ctx, report=report)
    if not lines:
        cut, _ = stretch_of(stored.route, start_m, end_m)
        router.route([Pin(lat=p.lat, lon=p.lon) for p in (cut.points[0], cut.points[-1])])
    return lines


__all__ = ["alternatives_for", "lines_past"]
