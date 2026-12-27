"""New Mexico's road events, from NMDOT's own NMRoads service (ADR 0059, 2026-12-24 addendum).

New Mexico's WZDx feed has answered HTTP 503 at every survey (`wzdx/__init__.py`).
`nmroads.com` is a map over one JSON service, which answers without a key: every live event of
the types asked for, statewide, in one document.

**Measured on 2026-12-24.** Event types 5 (closure, 2 records), 8 (lane closure, 14) and 9
(roadwork, 43) are read. Left out: 6 crash, 7 alert, 16 and 17 driving conditions, 18 special
event - none of them says a road is shut on the day of a run.

* `latitude` and `longitude` are Web Mercator northing and easting, in metres - except on 6
  of the 59, which carry degrees, no route number and a title naming no road.
* One point per event, even where `geometryType` is `polyline` and the title names a range of
  mile markers. So every record is undrawn and below the hard-flag line (ADR 0059), and a
  closure is found where it begins and not where it ends.
* `expirationDate` is not when the work ends: it is 2099, or ninety days after the record was
  last entered. An event is live because the service still lists it, so it carries no end.
* Times are Mountain wall clock, with unpadded minutes and seconds and noon written `0:28:52 PM`.

No terms of use are published with the service, so it is read live and nothing is recorded, in a
cassette or in the runner's own cache (ADR 0145).
"""

from __future__ import annotations

import html
import re
from datetime import date, datetime
from typing import TYPE_CHECKING, Any

from longrun.adapters.base import POINTS_NOTE, AdapterResult, Covers, describe, local_to_utc

if TYPE_CHECKING:  # pragma: no cover
    from longrun.adapters.base import AdapterContext
    from longrun.core.models.coverage import Tier
    from longrun.core.models.features import Feature

URL = "https://servicev4.nmroads.com/RealMapWAR/GetEventsJSON"

#: The map a reader is sent to.
SITE = "https://nmroads.com/"

ZONE = "America/Denver"

NMROADS_TIER: Tier = 2

#: Placed by one point, never drawn. Below `HARD_FLAG_CONFIDENCE` (ADR 0059).
NMROADS_CONFIDENCE = 0.75

#: `eventType` onto the vocabulary `closures.blocks_pedestrians` reads.
CATEGORIES = {5: "road-closure", 8: "some-lanes-closed", 9: "roadwork"}

#: Longest description carried. They run to a page, with a contractor's phone numbers.
DETAIL_CHARS = 240

_STAMP = re.compile(r"^(\d+)/(\d+)/(\d{4}) (\d+):(\d+):(\d+) ([AP])M$")


def _entered(value: Any) -> datetime | None:
    """`12/22/2026 11:23:10 AM`, Mountain, as naive UTC."""
    found = _STAMP.match(str(value or "").strip())
    if found is None:
        return None
    month, day, year, hour, minute, second = (int(g) for g in found.groups()[:6])
    hour = hour % 12 + (12 if found.group(7) == "P" else 0)
    try:
        return local_to_utc(datetime(year, month, day, hour, minute, second), ZONE)
    except ValueError:
        return None


def _lonlat(event: dict[str, Any]) -> list[float] | None:
    from pyproj import Transformer

    try:
        x, y = float(event["longitude"]), float(event["latitude"])
    except (KeyError, TypeError, ValueError):
        return None
    lon, lat = x, y
    if abs(x) > 180.0 or abs(y) > 90.0:
        lon, lat = Transformer.from_crs(3857, 4326, always_xy=True).transform(x, y)
    if not (31.2 <= lat <= 37.2 and -109.2 <= lon <= -102.8):
        return None  # outside New Mexico: a typo, not a closure
    return [round(lon, 6), round(lat, 6)]


def _detail(event: dict[str, Any], category: str) -> str | None:
    """The title, and the description for a closure or where the title names no road: the
    publisher's own words, without its markup."""
    title = str(event.get("title") or "").strip()
    why = ""
    if category == "road-closure" or not str(event.get("routeNumber") or "").strip():
        why = html.unescape(re.sub(r"<[^>]+>", " ", str(event.get("description") or "")))
        why = re.sub(r"\s+", " ", why).strip()
        if len(why) > DETAIL_CHARS:
            why = why[: DETAIL_CHARS - 3].rstrip() + "..."
    return " ".join(p for p in (title, why) if p) or None


def parse_events(payload: Any, *, source_url: str | None = None) -> list[Feature]:
    """Every placeable closure, lane closure and roadwork. Never raises."""
    from longrun.core.models.features import Feature

    events = payload.get("events") if isinstance(payload, dict) else None
    out: list[Feature] = []
    for event in events if isinstance(events, list) else []:
        if not isinstance(event, dict):
            continue
        category = CATEGORIES.get(event.get("eventType"))  # type: ignore[arg-type]
        position = _lonlat(event)
        if category is None or position is None:
            continue
        out.append(
            Feature(
                kind="closures",
                category=category,
                geometry={"type": "Point", "coordinates": position},
                tier=NMROADS_TIER,
                confidence=NMROADS_CONFIDENCE,
                start=_entered(event.get("enteredDate")),
                source_url=source_url,
                detail=_detail(event, category),
                ref=str(event.get("GUID") or "") or None,
            )
        )
    return out


class NmRoads:
    """NMRoads, statewide, at tier 2: one document for every New Mexico route that day."""

    name = "state511.nmroads"
    kind = "closures"
    tier: Tier = NMROADS_TIER
    scope = "feed"
    jurisdictions = ("tiger:state:35",)
    covers = Covers(
        roads="state",
        said=(
            "the event service behind NMDOT's own road map, which names no other source of "
            "its records"
        ),
        at=SITE,
        read_on=date(2026, 12, 25),
    )
    source = "state511_nmroads"
    vintage: str | None = None

    def fetch(self, polygon: Any, day: date, ctx: AdapterContext) -> AdapterResult:
        from longrun.adapters.state511.client import cached_json, events_args

        types = ",".join(str(t) for t in sorted(CATEGORIES))
        try:
            payload = cached_json(
                URL,
                self.name,
                events_args(self.name, day),
                day,
                ctx,
                params={"eventType": types},
                kept=False,
            )
        except Exception as exc:  # noqa: BLE001 - a service that is down is a reason
            return AdapterResult(reason=describe(exc), source_url=SITE)
        if not isinstance(payload, dict) or not isinstance(payload.get("events"), list):
            return AdapterResult(reason="the service carried no `events` list", source_url=SITE)
        return AdapterResult(
            features=parse_events(payload, source_url=SITE),
            vintage="nmroads",
            source_url=SITE,
            note=POINTS_NOTE,
        )


CLOSURES = NmRoads()

__all__ = [
    "CATEGORIES",
    "CLOSURES",
    "NMROADS_CONFIDENCE",
    "NMROADS_TIER",
    "SITE",
    "URL",
    "NmRoads",
    "parse_events",
]
