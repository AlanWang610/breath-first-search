"""New York State DOT's 511NY WZDx feed (scope 7.6, 7.10).

**It moved, and wants a key now.** Read on 2026-12-25 the address below answers with the 511NY web
page, for this path and any other. The registry has had the feed at
https://nysdot.carsprogram.org/carsapi_v1/api/wzdx since 2026-11-19, keyed, the key asked for by a
form. Nobody here holds one, so a plan in New York says the feed was not read and that its closures
are not checked. What follows is what it was while it was open. With a key: that address, an
`ApiKey` and `replay_or_refuse`, as in `ildot.py`.

Tier 1, WZDx 4.1. **No cassette, and this one is not a gap in the evidence - it is
the evidence.** 511NY's terms page, read 2026-09-23, says:

    Redistribution or republication of any part of 511NY or its content is prohibited,
    including by such methods as framing, other similar methods or by any other means,
    without the prior express written consent of NYSDOT.

That is an explicit prohibition, not an absent grant, and ADR 0006's rule applies at its
strongest: a committed cassette would be redistribution, so this feed can never back a
golden route or a CI-tested parse path. The adapter reads the feed at plan time, which is
use rather than republication; nothing it reads is committed.

This is the finding that made ADR 0038 worth writing. `azdot.py` records "AZ511 terms of
use" as a reason not to commit a cassette, which reads like caution; New York shows it is
not caution. Every feed M14 adopted with no `feed_info.license` sits somewhere on the range
between AZ511's silence and this, and the project cannot tell which without reading each
publisher's terms - so the licence in the payload is the only thing it will act on.

Called 2026-09-23: **HTTP 200, 7,841,257 bytes, 6,330 features, 6,330 parsed**, publisher
`Arcadis`, data source TRANSCOM, envelope seconds old, `feed_info.license` absent. **All
6,330 categorise as `work-zone`**: the impact field says nothing on any record, so New York
is in Maricopa County's position at fifty times the size - reported, never gate-1 on
impact alone.
"""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING, Any

from longrun.adapters.base import Covers
from longrun.adapters.wzdx.client import fetch_feed

if TYPE_CHECKING:  # pragma: no cover
    from longrun.adapters.base import AdapterContext, AdapterResult

#: Live and keyless on 2026-09-23 (WZDx 4.1, 6,330 features); a web page on 2026-12-25.
URL = "https://511ny.org/api/wzdx"

#: Where the prohibition quoted in the module docstring is published.
TERMS = "https://511ny.org/terms"


class NysDotClosures:
    name = "wzdx.nysdot"
    kind = "closures"
    tier = 1
    scope = "feed"
    jurisdictions = ("tiger:state:36",)
    covers = Covers(
        roads="state",
        said=(
            "the feed names one source of its records, TRANSCOM, the region's transport agencies"
        ),
        at=URL,
        read_on=date(2026, 12, 25),
    )
    source = "wzdx_nysdot"
    vintage: str | None = None

    def fetch(self, polygon: Any, day: date, ctx: AdapterContext) -> AdapterResult:
        return fetch_feed(URL, self.name, day, ctx)


CLOSURES = NysDotClosures()

__all__ = ["CLOSURES", "TERMS", "URL", "NysDotClosures"]
