"""Maricopa County's WZDx feed (scope 7.6, 7.10, 11 region 2).

Tier 1, no key, WZDx 4.2 - the newest of the three. Registered against the **county**
rather than the state, because this is MCDOT's feed and not Arizona's: AZ511 publishes a
statewide one and it needs a key nobody here has.

This is the feed every one of `closures`' five gates was calibrated against. It carries 115
work zones, most of them lane closures on highways no pedestrian is on, and one running
2024-10-22 to 2028-06-16 - which is what `STANDING_CONDITION_DAYS` exists to catch.

**It is ten publishers' records in one feed, and they stop one at a time.** On 2026-12-25 Tempe
had last sent anything on 2024-09-18 and Peoria on 2025-12-23, and no record of either was in
force. Both were declared covered at first (results/108). So neither is, and the other seven cities
and the county are only while the feed's own date for each is recent (`client.lapsed`).
"""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING, Any

from longrun.adapters.base import Covers
from longrun.adapters.wzdx.client import fetch_feed

if TYPE_CHECKING:  # pragma: no cover
    from longrun.adapters.base import AdapterContext, AdapterResult

#: Confirmed live and keyless on 2026-09-10: WZDx 4.2, publisher "MCDOT", 115 features.
URL = "https://wzdxapi.aztech.org/construction"

#: Maricopa County, which contains Phoenix. `Jurisdiction.within` is what lets this answer
#: for the city without the adapter having to name every place in the county.
MARICOPA_COUNTY = "tiger:county:04013"


class MaricopaClosures:
    name = "wzdx.maricopa"
    kind = "closures"
    tier = 1
    scope = "feed"
    jurisdictions = (MARICOPA_COUNTY,)
    covers = Covers(
        roads="both",
        said=(
            "the feed names ten sources of its records: ADOT, the county (MCDOT), and the "
            "cities of Buckeye, Chandler, Goodyear, Mesa, Peoria, Phoenix, Scottsdale and "
            "Tempe, of which Peoria's was last updated in 2025 and Tempe's in 2024"
        ),
        at=URL,
        read_on=date(2026, 12, 25),
        sources={
            "tiger:county:04013": ("MCDOT",),
            "tiger:place:0407940": ("Buckeye",),
            "tiger:place:0412000": ("Chandler",),
            "tiger:place:0428380": ("Goodyear",),
            "tiger:place:0446000": ("Mesa",),
            "tiger:place:0455000": ("Phoenix",),
            "tiger:place:0465000": ("Scottsdale",),
        },
    )
    source = "wzdx_maricopa"
    vintage: str | None = None

    def fetch(self, polygon: Any, day: date, ctx: AdapterContext) -> AdapterResult:
        return fetch_feed(URL, self.name, day, ctx, sources=self.covers.sources)


CLOSURES = MaricopaClosures()

__all__ = ["CLOSURES", "MARICOPA_COUNTY", "URL", "MaricopaClosures"]
