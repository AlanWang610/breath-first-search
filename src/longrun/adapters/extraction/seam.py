"""Tier 4's shape, without a model in it (scope 7.10).

§7.10 makes tier-4 extraction the fallback for a jurisdiction no adapter covers: *"Missing
adapter → generic tier-4 search-and-extract with confidence ≤0.5 and a manifest entry
marked unverified."* This module is that fallback's shape: what is asked
(`ExtractionRequest`), who answers (`Extractor`), and `NullExtractor` for a registry built
without one - a region build's, or a test's. Every plan is handed `model.ModelExtractor`.

What is real here is the bound. `Feature`'s validator rejects tier 4 above confidence 0.5,
so a tier-4 record **provably cannot** produce a hard flag under M4.5's `MIN_HARD_FLAG_TIER`
rule - a verification gate that could be tripped by a model reading a page is worse than no
gate.

**There is no crawler, by decision.** A page comes from `pages.yaml`, which a person grows
with `longrun pages discover` / `adopt` / `refuse` (ADR 0062, ADR 0064). Where nobody has
decided one, a plan with a key may make one small search and read what it finds, marked
unverified (ADR 0080). ADR 0035 named that shape before any of it was built; its argument - a
source is not worth building before the path that consumes it can be shown to carry what it
produces - is why M22 fixed the path first.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

if TYPE_CHECKING:  # pragma: no cover
    from datetime import date

    from longrun.adapters.base import AdapterContext, AdapterResult
    from longrun.core.models.features import FeatureKind
    from longrun.core.models.jurisdiction import Jurisdiction


@dataclass(frozen=True)
class ExtractionRequest:
    """What a model would be asked, stated as data so it can be tested without one."""

    jurisdiction: Jurisdiction
    kind: FeatureKind
    polygon: Any
    day: date


@runtime_checkable
class Extractor(Protocol):
    """Search-and-extract for a jurisdiction nobody has written an adapter for."""

    def extract(self, request: ExtractionRequest, ctx: AdapterContext) -> AdapterResult: ...


class NullExtractor:
    """No model wired up: every answer is an honest `checked=False` at tier 4.

    `live = False` tells the registry this reads nothing, so it spends no fetch slot: a
    sentence about an absent model is not a fetch (M17).

    Not a stub in the pejorative sense, by the same argument `unavailable()` carries. A
    jurisdiction with no adapter and no extraction has been checked by nobody, and the plan
    sheet saying so is the truthful form of that answer.
    """

    live = False

    #: Since M22.11 every plan and every cassette recording is handed the real extractor
    #: (`runtime.plan_extractor`), so this is said only by a registry built without one - a
    #: region build's, or a test's. It used to be the sentence every plan printed, and
    #: "nothing in this build fetches a page" stopped being true in M22.9.
    reason = (
        "tier-4 extraction is not asked by this registry: it was built without an extractor, "
        "which a region build or a test does and a plan never does"
    )

    def extract(self, request: ExtractionRequest, ctx: AdapterContext) -> AdapterResult:
        from longrun.adapters.base import AdapterResult

        return AdapterResult(reason=self.reason)


__all__ = ["ExtractionRequest", "Extractor", "NullExtractor"]
