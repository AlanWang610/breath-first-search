"""Michigan's construction closures, from MDOT's own Mi Drive (ADR 0059, 2026-12-24 addendum).

Michigan's WZDx feed answers HTTP 403 without a key (`wzdx.AWAITING_KEY`). Mi Drive is MDOT's
traveller map, and its construction page fills itself from one JSON list that needs none:
every active and planned closure on the trunkline system, and those Detroit reports through it.

**Measured on 2026-12-24.** 103 records, all with both dates and a position.

* A record is a table row, not a feature: the dates are `<span>20261116</span>11/16/2026` and
  the position is the `lat` and `lon` of the row's "Go to" link.
* `type` is WZDx's vehicle impact, `unknown` on 34. Most of those say "total closure" in the
  description, which is read; the rest pass through as unknown.
* One point, so every record is undrawn and below the hard-flag line (ADR 0059).
* Dates are whole Michigan days, so a closure holds until the end of its last one. A nightly
  or weekday schedule is prose in the description and is shown rather than read.

No terms of use are published with the list, so it is read live and nothing is recorded, in a
cassette or in the runner's own cache (ADR 0145).
"""

from __future__ import annotations

import html
import re
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any

from longrun.adapters.base import POINTS_NOTE, AdapterResult, Covers, describe, local_to_utc

if TYPE_CHECKING:  # pragma: no cover
    from longrun.adapters.base import AdapterContext
    from longrun.core.models.coverage import Tier
    from longrun.core.models.features import Feature

URL = "https://mdotjboss.state.mi.us/MiDrive/construction/list/loadConstruction"

#: The page a reader is sent to.
SITE = "https://mdotjboss.state.mi.us/MiDrive/construction"

#: Four counties on the Wisconsin line keep Central time. At whole days the hour is noise.
ZONE = "America/Detroit"

MIDRIVE_TIER: Tier = 2

#: Placed by one point, never drawn. Below `HARD_FLAG_CONFIDENCE` (ADR 0059).
MIDRIVE_CONFIDENCE = 0.75

_LINK = re.compile(r"[?&]lat=(-?[\d.]+)&lon=(-?[\d.]+)[^\"]*?&id=([\w-]+)")
_ANCHOR = re.compile(r"<a\b.*?</a>", re.S)


def _day(value: Any) -> datetime | None:
    found = re.search(r"(\d{8})", str(value or ""))
    try:
        return datetime.strptime(found.group(1), "%Y%m%d") if found else None
    except ValueError:
        return None


def _category(kind: Any, detail: str) -> str:
    """WZDx's word, except that `unknown` beside "total closure" is known."""
    value = str(kind or "").strip().lower()
    if value in ("", "unknown") and "total closure" in detail.lower():
        return "road-closure"
    return value or "unknown"


def parse_construction(payload: Any, *, source_url: str | None = None) -> list[Feature]:
    """Every placeable row. Never raises; a bad row costs itself."""
    from longrun.core.models.features import Feature

    out: list[Feature] = []
    for row in payload if isinstance(payload, list) else []:
        if not isinstance(row, dict):
            continue
        text = html.unescape(str(row.get("description") or ""))
        link = _LINK.search(text)
        if link is None:
            continue
        try:
            lat, lon = float(link.group(1)), float(link.group(2))
        except ValueError:
            continue
        if not (41.6 <= lat <= 48.4 and -90.5 <= lon <= -82.1):
            continue  # outside Michigan: a typo, not a closure
        detail = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", _ANCHOR.sub(" ", text))).strip()
        start, last = _day(row.get("startDate")), _day(row.get("endDate"))
        try:
            out.append(
                Feature(
                    kind="closures",
                    category=_category(row.get("type"), detail),
                    geometry={"type": "Point", "coordinates": [lon, lat]},
                    tier=MIDRIVE_TIER,
                    confidence=MIDRIVE_CONFIDENCE,
                    start=None if start is None else local_to_utc(start, ZONE),
                    end=None if last is None else local_to_utc(last + timedelta(days=1), ZONE),
                    source_url=source_url,
                    detail=detail or None,
                    ref=link.group(3),
                )
            )
        except ValueError:
            continue  # an end before its start
    return out


class MiDrive:
    """Mi Drive's construction list, statewide, at tier 2."""

    name = "state511.midrive"
    kind = "closures"
    tier: Tier = MIDRIVE_TIER
    scope = "feed"
    jurisdictions = ("tiger:state:26",)
    covers = Covers(
        roads="state",
        said=(
            "the construction list of MDOT's own traveller map, which names no other source"
            " of its records"
        ),
        at=SITE,
        read_on=date(2026, 12, 25),
    )
    source = "state511_midrive"
    vintage: str | None = None

    def fetch(self, polygon: Any, day: date, ctx: AdapterContext) -> AdapterResult:
        from longrun.adapters.state511.client import cached_json, events_args

        try:
            payload = cached_json(URL, self.name, events_args(self.name, day), day, ctx, kept=False)
        except Exception as exc:  # noqa: BLE001 - a service that is down is a reason
            return AdapterResult(reason=describe(exc), source_url=SITE)
        if not isinstance(payload, list):
            return AdapterResult(reason="the page's list was not a list", source_url=SITE)
        features = parse_construction(payload, source_url=SITE)
        if payload and not features:
            return AdapterResult(
                reason=f"none of {len(payload)} rows could be placed; the page has changed",
                source_url=SITE,
            )
        return AdapterResult(
            features=features, vintage="midrive", source_url=SITE, note=POINTS_NOTE
        )


CLOSURES = MiDrive()

__all__ = [
    "CLOSURES",
    "MIDRIVE_CONFIDENCE",
    "MIDRIVE_TIER",
    "SITE",
    "URL",
    "MiDrive",
    "parse_construction",
]
