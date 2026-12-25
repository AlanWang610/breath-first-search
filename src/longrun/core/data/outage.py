"""When to stop asking a service that has gone, for the rest of one plan (ADR 0075).

A failure is not cached, so everything that wanted the service would otherwise wait out its
timeout again: ten seconds each across a long route's sites and scorers is the whole latency
budget. Every live source asks through here, keyed by the service or by its host.

One host down is that host's trouble. Several is usually the network's, so a plan that has lost
`ENOUGH_S` to requests that never came back asks everybody else once, and briefly (`within`).
"""

from __future__ import annotations

from contextvars import ContextVar
from threading import Lock
from typing import TYPE_CHECKING, Protocol

from longrun.core.data.cache import CacheMiss, said_of_miss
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

#: Seconds lost to requests that hung, after which a plan's patience is short, and how long it
#: then waits for an answer.
ENOUGH_S = 30.0
SHORT_S = 5.0

#: The plan whose request is being made, for `within`: a transport function is handed a URL and
#: its parameters, and has no other way to know how much time there is.
_ASKING: ContextVar[Budget | None] = ContextVar("asking", default=None)

#: Several requests to one service are in flight at once (`cache.fetch_ahead`), and each that
#: hangs adds itself to one count.
_COUNTING = Lock()


def within(usual_s: float) -> float:
    """The timeout to give a request: the usual one, or what the plan asking can still spare.

    Never under a second, which is less than an answer takes: the plan's own deadline is what
    stops it asking.
    """
    budget = _ASKING.get()
    if budget is None:
        return usual_s
    patience_s = SHORT_S if budget.hung_s >= ENOUGH_S else usual_s
    return max(min(usual_s, patience_s, budget.time_left_s), 1.0)


def went_silent(exc: Exception) -> bool:
    """Whether a provider failed to answer, as opposed to answering that it has nothing."""
    import httpx

    status = getattr(getattr(exc, "response", None), "status_code", getattr(exc, "status", None))
    if isinstance(status, int):  # httpx's own error, or an adapter's `FeedRefused`
        return status == 429 or status >= 500
    return isinstance(exc, httpx.TransportError)


class ServiceDown(RuntimeError):
    """A service that already hung or broke during this plan, and was not asked again."""


class OutOfReach(RuntimeError):
    """A service has nothing for this day, whichever place is asked about (`data.reach`)."""

    def __init__(self, why: str, *, later: bool = False) -> None:
        super().__init__(why)
        #: The day is past the end of what the service forecasts, rather than before its start.
        self.later = later


def guarded[T](budget: Budget, service: str, call: Callable[[], T], *, patience: int = 1) -> T:
    """One external call, unless this service has already failed the plan.

    A timeout, a refused connection, a 5xx or a 429 is the service's state and not the
    question's, so the next question would meet it too. Any other 4xx is about the question
    and stops nothing.

    `patience` is how many such failures it takes: one where another source stands behind the
    service, `MAX_SILENCES` where nothing does, and one for every service once the plan has
    lost `ENOUGH_S` to hangs. Called inside `fetch`'s producer, so what the
    cache holds is still served after the service has gone.
    """
    failures, why = budget.silences.get(service, (0, ""))
    if failures >= (1 if budget.hung_s >= ENOUGH_S else patience):
        raise ServiceDown(why)
    begun_s = budget.elapsed_s
    asking = _ASKING.set(budget)
    try:
        return call()
    except Exception as exc:
        if went_silent(exc):
            with _COUNTING:
                before = budget.silences.get(service, (0, ""))[0]
                budget.silences[service] = (before + 1, describe_failure(exc))
                _count_hang(budget, exc, begun_s)
        raise
    finally:
        _ASKING.reset(asking)


def _count_hang(budget: Budget, exc: Exception, begun_s: float) -> None:
    """Add the wait to what this plan has lost. Requests that hung side by side cost it once."""
    import httpx

    if isinstance(exc, httpx.TimeoutException):
        now_s = budget.elapsed_s
        budget.hung_s += max(0.0, now_s - max(begun_s, budget.hung_until_s))
        budget.hung_until_s = max(budget.hung_until_s, now_s)


def ask[T](ctx: Charged, service: str, call: Callable[[], T], *, patience: int = 1) -> T:
    """`guarded`, charged to the plan as one API call when the service is asked."""

    def charged() -> T:
        with _COUNTING:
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
        return said_of_miss(exc)
    if isinstance(exc, BudgetExceeded):
        return "external API budget exhausted"
    if isinstance(exc, ServiceDown | OutOfReach):
        return str(exc)
    status = getattr(getattr(exc, "response", None), "status_code", None)
    if status is not None:
        return f"HTTP {status} from {exc.response.url.host}"  # type: ignore[attr-defined]
    return f"{type(exc).__name__}: {exc}"


__all__ = [
    "ENOUGH_S",
    "MAX_SILENCES",
    "SHORT_S",
    "OutOfReach",
    "ServiceDown",
    "ask",
    "describe_failure",
    "guarded",
    "went_silent",
    "within",
]
