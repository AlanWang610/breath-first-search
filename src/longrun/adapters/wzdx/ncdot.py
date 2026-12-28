"""North Carolina DOT's DriveNC WZDx feed (scope 7.6, 7.10).

**It wants a key now.** Read on 2026-12-25 it answers HTTP 400 `Invalid Key`, and the registry
lists it as keyed since 2026-05-27 (https://www.drivenc.gov/developers/doc). Nobody here holds one,
so a plan in North Carolina says the feed refused it and that its closures are not checked. What
follows is what the feed was while it was open. With a key: an `ApiKey` and `replay_or_refuse`, as
in `ildot.py`.

Tier 1, WZDx 4.1. **No cassette**: `feed_info.license` is absent and the DriveNC
terms page carries no redistribution grant this project could act on (read 2026-09-23).
ADR 0038 has the rule; `nysdot.py` has the case that shows why it is not over-caution.

Called 2026-09-23: **HTTP 200, 12,105,118 bytes, 6,458 features, 6,425 parsed**, publisher
`Arcadis`, data source `ATMSERS`, envelope seconds old. The 33 dropped records are ends
before starts, which `feed.parse_wzdx` discards one at a time rather than failing the
state. Impact is stated on 2,557 of them: 1,304 `all-lanes-open`, 430 `all-lanes-closed`,
414 `alternating-one-way`, 409 `some-lanes-closed`; the remaining 3,868 fall back to the
event type.

**The largest payload this project fetches, at 12 MB.** The registry lists North Carolina,
New York and Idaho under the same vendor, and all three answer keyless; they are also the
three biggest downloads in the adapter set. One fetch per region per day is the whole cost
(`registry._plan` fans out by adapter, not by jurisdiction), but it is the reason
`HTTP_TIMEOUT_S` at 20 s is a real constraint rather than a formality - this feed took
1.17 s on a good connection and Florida's, which M14 refused, is nine times larger again.

Also note the host: the registry publishes `drivenc.gov`, which 301s to `www.drivenc.gov`.
`fetch_feed` follows redirects, so this is recorded rather than worked around - the same
class of staleness `kdot.py` found in the registry's Kansas URL.
"""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING, Any

from longrun.adapters.base import Covers
from longrun.adapters.wzdx.client import fetch_feed

if TYPE_CHECKING:  # pragma: no cover
    from longrun.adapters.base import AdapterContext, AdapterResult

#: Live and keyless on 2026-09-23 (WZDx 4.1, 6,458 features); refuses without a key on 2026-12-25.
URL = "https://drivenc.gov/api/wzdx"


class NcDotClosures:
    name = "wzdx.ncdot"
    kind = "closures"
    tier = 1
    scope = "feed"
    jurisdictions = ("tiger:state:37",)
    covers = Covers(
        roads="state",
        said="the feed names one source of its records, ATMSERS, the state's own events",
        at=URL,
        read_on=date(2026, 12, 25),
    )
    source = "wzdx_ncdot"
    vintage: str | None = None

    def fetch(self, polygon: Any, day: date, ctx: AdapterContext) -> AdapterResult:
        return fetch_feed(URL, self.name, day, ctx)


CLOSURES = NcDotClosures()

__all__ = ["CLOSURES", "URL", "NcDotClosures"]
