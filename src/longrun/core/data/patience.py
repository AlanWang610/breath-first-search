"""How long one plan waits for hosts that take a request and never answer (ADR 0090).

A host that refuses costs nothing. One that hangs costs its whole timeout, every time it is
asked: with the FCC's map silent, four carriers' two tiles each were 160 s of a 180 s plan. So
a plan asks a hanging host twice at most, and once it has lost `ENOUGH_S` to hangs of any
kind it asks each other host once and briefly - what is down by then is usually the network.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.context import Budget

#: Times one host may hang before this plan stops asking it.
MAX_HANGS = 2

#: Seconds lost to hangs after which a plan's patience is short, and what is left of it then.
ENOUGH_S = 30.0
SHORT_S = 5.0


class HostSilent(RuntimeError):
    """A host not asked, because it had stopped answering. Its message is the reason."""


def allowed(budget: Budget) -> int:
    """How many times a host may hang from here on."""
    return MAX_HANGS if budget.hung_s < ENOUGH_S else 1


@contextmanager
def waiting(budget: Budget, url: str, usual_s: float) -> Iterator[float]:
    """The timeout to give a request, counting it against its host if nothing comes back."""
    import httpx

    host = urlsplit(url).hostname or url
    if budget.hangs.get(host, 0) >= allowed(budget):
        raise HostSilent(f"{host} stopped answering during this plan")
    limit_s = usual_s if budget.hung_s < ENOUGH_S else min(usual_s, SHORT_S)
    begun = time.monotonic()
    try:
        yield max(min(limit_s, budget.time_left_s), 1.0)
    except httpx.TimeoutException:
        budget.hangs[host] = budget.hangs.get(host, 0) + 1
        budget.hung_s += time.monotonic() - begun
        raise


__all__ = ["ENOUGH_S", "MAX_HANGS", "SHORT_S", "HostSilent", "allowed", "waiting"]
