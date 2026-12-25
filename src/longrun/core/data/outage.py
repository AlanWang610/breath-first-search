"""When to stop asking a service that has gone, for the rest of one plan (ADR 0075).

A failure is not cached, so everything that wanted the service would otherwise wait out its
timeout again: ten seconds each across a long route's sites and scorers is the whole latency
budget. Every live source asks through here, keyed by the service or by its host.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

from longrun.core.data.cache import CacheMiss
from longrun.core.models.context import BudgetExceeded

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Callable

    from longrun.core.models.context import Budget


class Charged(Protocol):
    """Whoever is asking: a `ScorerContext`, or the pair a place name is looked up with."""

    @property
    def budget(self) -> Budget: ...


#: Failures to answer at all, in one plan, after which a service with nothing standing behind
#: it is not asked again. One that has another source behind it is asked once (`ask`).
MAX_SILENCES = 2


def went_silent(exc: Exception) -> bool:
    """Whether a provider failed to answer, as opposed to answering that it has nothing."""
    import httpx

    status = getattr(getattr(exc, "response", None), "status_code", getattr(exc, "status", None))
    if isinstance(status, int):  # httpx's own error, or an adapter's `FeedRefused`
        return status == 429 or status >= 500
    return isinstance(exc, httpx.TransportError)


class ServiceDown(RuntimeError):
    """A service that already hung or broke during this plan, and was not asked again."""


def guarded[T](budget: Budget, service: str, call: Callable[[], T], *, patience: int = 1) -> T:
    """One external call, unless this service has already failed the plan.

    A timeout, a refused connection, a 5xx or a 429 is the service's state and not the
    question's, so the next question would meet it too. Any other 4xx is about the question
    and stops nothing.

    `patience` is how many such failures it takes: one where another source stands behind the
    service, `MAX_SILENCES` where nothing does. Called inside `fetch`'s producer, so what the
    cache holds is still served after the service has gone.
    """
    failures, why = budget.silences.get(service, (0, ""))
    if failures >= patience:
        raise ServiceDown(why)
    try:
        return call()
    except Exception as exc:
        if went_silent(exc):
            budget.silences[service] = (failures + 1, describe_failure(exc))
        raise


def ask[T](ctx: Charged, service: str, call: Callable[[], T], *, patience: int = 1) -> T:
    """`guarded`, charged to the plan as one API call when the service is asked."""

    def charged() -> T:
        ctx.budget.spend_api_call()
        return call()

    return guarded(ctx.budget, service, charged, patience=patience)


def describe_failure(exc: Exception) -> str:
    """A short cause, fit for a coverage line in a plan sheet.

    Deliberately without the cache key or the request URL: two sites missing from the same
    cassette, or refused by the same service, are one fact for a reader, and a string with
    each one's coordinates in it is two that cannot be deduplicated.
    """
    if isinstance(exc, CacheMiss):
        return "not in the cassette"
    if isinstance(exc, BudgetExceeded):
        return "external API budget exhausted"
    if isinstance(exc, ServiceDown):
        return str(exc)
    status = getattr(getattr(exc, "response", None), "status_code", None)
    if status is not None:
        return f"HTTP {status} from {exc.response.url.host}"  # type: ignore[attr-defined]
    return f"{type(exc).__name__}: {exc}"


__all__ = ["MAX_SILENCES", "ServiceDown", "ask", "describe_failure", "guarded", "went_silent"]
