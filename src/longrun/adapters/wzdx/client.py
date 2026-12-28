"""Fetching a WZDx feed through the cache (scope 4.4, 7.10).

One function, shared by every WZDx adapter, so that the rules `forecast.py` set as "the
pattern the M4 adapters will copy" are obeyed in one place rather than three:

*Everything goes through the cache.* `core.data.cache.fetch` is the only door, and
`LONGRUN_OFFLINE=1` turns a miss into an error - which is what makes a golden route
hermetic and doubles as the cassette mechanism. There is no second recording system.

*Keys are provider-scoped.* `adapter.wzdx.modot` and `adapter.wzdx.kdot` are separate keys,
never one `wzdx` key. Keying on the kind would bake whichever publisher answered first into
a key claiming to be publisher-neutral.

*The budget is spent inside the producer*, so a cassette replay costs nothing.

**The cache holds the raw payload, not parsed features.** `forecast.py` caches raw NWS JSON
and parses outside it, and the reason applies here with more force: WZDx has three live spec
versions and the parser will change. Caching parsed output would invalidate every recorded
cassette the first time `_detail` learned a new field, and a WZDx feed for a past date can
no more be re-fetched than a forecast can.

**The whole feed is fetched, not a bbox query.** These are statewide files of a few hundred
kilobytes and none of them accepts a spatial filter; the corridor is applied client-side.
That is also what makes one fetch answer for every county and place in a state, which is the
registry's entire budget story.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal

from longrun.adapters.base import AdapterResult, describe
from longrun.adapters.wzdx.feed import (
    ENVELOPE_KEYS,
    feed_publisher,
    feed_version,
    parse_timestamp,
    parse_wzdx,
)

#: Which specification a feed publishes. CWZ 1.0 reads through the same parser (ADR 0058);
#: what differs is the vintage it is reported under, so `cwz-1.0` is never mistaken for
#: the WZDx 1.0 of 2019.
Spec = Literal["wzdx", "cwz"]

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Mapping
    from datetime import date

    from longrun.adapters.base import AdapterContext
    from longrun.adapters.keys import ApiKey
    from longrun.core.models.features import FeatureKind

#: Long enough for a state DOT's whole feed on a slow morning, short enough that a hung
#: endpoint does not eat the plan's three-minute budget (scope 6.4).
HTTP_TIMEOUT_S = 20.0

#: How many bytes of a WZDx feed are read before it is refused (M18, `adapters.http`).
MAX_FEED_BYTES = 32 * 1024 * 1024

#: How long ago a feed may last have been updated, by its own `update_date`, and its silence still
#: be news. The same for each publisher of a shared feed, by the feed's date for it, where a
#: town's own streets are that publisher's word.
#:
#: Maricopa County's feed has ten. On 2026-12-25 eight had been updated within three days, over
#: Christmas; Peoria's date was a year old and Tempe's two, and neither had a record in force. A
#: fortnight is several times the longest quiet spell of one that is alive, and a city with
#: street works and none begun, changed or ended in it is rare. Too short costs a skipped check
#: and too long a check passed over streets nobody has reported on, so it errs short. All 19 feeds
#: that need no key were dated that day or the one before, as whole feeds.
#:
#: Not for the dates a state's feed gives its own sources: Washington's are of 2022 and 2025 and
#: Illinois's of a midnight in January, over records changed this month.
SOURCE_LAPSES_AFTER = timedelta(days=14)

#: How far ahead of the clock here a feed's date may be: a date with no zone can be a day out.
AHEAD_AT_MOST = timedelta(days=1)


def wzdx_args(adapter: str, day: date | str) -> dict[str, Any]:
    """The cache key's arguments, as a named function so a hash-stability test can pin it.

    No coordinates: the fetch is the whole statewide feed, so a key carrying a bbox would
    make two routes in the same state miss each other's cassette for no reason.
    """
    return {"adapter": adapter, "day": str(day)}


def fetch_feed(
    url: str,
    adapter: str,
    day: date,
    ctx: AdapterContext,
    *,
    kind: FeatureKind = "closures",
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout_s: float = HTTP_TIMEOUT_S,
    max_bytes: int = MAX_FEED_BYTES,
    spec: Spec = "wzdx",
    sources: Mapping[str, tuple[str, ...]] | None = None,
) -> AdapterResult:
    """One WZDx feed, cached, parsed, and never raised out of.

    `sources` are the places whose own records it carries, as `Covers.sources` has them.

    Read through `adapters.http.get_json` (M18): streamed, refused past `max_bytes` rather
    than truncated, and on the plan's clock.
    """
    from longrun.adapters.http import get_json
    from longrun.core.data.cache import fetch

    def produce() -> Any:
        ctx.budget.spend_api_call()
        # `headers` carries a credential for the feeds that need one in a header rather
        # than a query parameter. Deliberately kept out of `wzdx_args`, which is the cache
        # key: a recorded cassette must not depend on whose key fetched it, and a key in a
        # cache key would also put a secret in a committed fixture's filename.
        payload = get_json(
            url, ctx, params=params, headers=headers, timeout_s=timeout_s, max_bytes=max_bytes
        )
        # `cache.fetch` raises on a producer returning None, deliberately: "no data here"
        # has to be a structured empty payload so the absence stays reportable.
        return payload if isinstance(payload, dict) else {"type": "FeatureCollection"}

    try:
        payload = fetch(ctx.cache, f"adapter.{adapter}", wzdx_args(adapter, day), day, produce)
    except Exception as exc:  # noqa: BLE001 - a feed that is down is a reason, not a crash
        return AdapterResult(reason=describe(exc), source_url=url)
    dated = _dated(payload, sources, _read_at(ctx.cache, adapter, day))
    return replace(_result(payload, url, kind, spec), **dated)


def _read_at(cache: Any, adapter: str, day: date) -> datetime | None:
    """When the feed being read was fetched, which is not now for one replayed or kept."""
    from longrun.core.data.cache import args_hash

    stored_at = getattr(cache, "stored_at", None)
    if stored_at is None:
        return None
    return parse_timestamp(
        stored_at(f"adapter.{adapter}", args_hash(wzdx_args(adapter, day)), str(day))
    )


def _dated(
    payload: Any, sources: Mapping[str, tuple[str, ...]] | None, read_at: datetime | None
) -> dict[str, Any]:
    """What a feed's own dates say of it, as the fields of an `AdapterResult`."""
    info: dict[str, Any] = next(
        (payload[k] for k in ENVELOPE_KEYS if isinstance(payload.get(k), dict)), {}
    )
    # Against when it was read and not against today, for one replayed or kept.
    asked = (read_at or datetime.now(UTC)).replace(tzinfo=None)
    return {
        "stopped": _not_recent(info.get("update_date"), asked, "it was last updated"),
        "lapsed": lapsed(info, sources or {}, asked),
    }


def lapsed(
    info: dict[str, Any], sources: Mapping[str, tuple[str, ...]], asked: datetime
) -> dict[str, str]:
    """The places whose own source in a shared feed has stopped sending, and since when."""
    listed = info.get("data_sources")
    named = {
        str(each.get("data_source_id")): each.get("update_date")
        for each in (listed if isinstance(listed, list) else [])
        if isinstance(each, dict)
    }
    out: dict[str, str] = {}
    for place, wanted in sources.items():
        if missing := [name for name in wanted if name not in named]:
            out[place] = f"they are no longer sent to this feed as {', '.join(missing)}"
            continue
        for name in wanted:
            if why := _not_recent(named[name], asked, "they were last sent"):
                out[place] = why
    return out


def _not_recent(value: Any, asked: datetime, last: str) -> str | None:
    """Why a feed's date is not a recent one, or `None` for one that is.

    One it does not give, or gives in a way nobody can read, says nothing of when. Nor does one
    in the future, past what two clocks can differ by.
    """
    when = parse_timestamp(value)
    if when is None:
        given = f"in a way nobody can read ({str(value)[:20]})" if value else "nowhere"
        return f"the feed says {given} when {last}"
    if when - asked > AHEAD_AT_MOST or asked - when > SOURCE_LAPSES_AFTER:
        return f"{last} on {when:%Y-%m-%d}"
    return None


def replay_or_refuse(
    url: str,
    adapter: str,
    day: date,
    ctx: AdapterContext,
    key: ApiKey,
    *,
    kind: FeatureKind = "closures",
    spec: Spec = "wzdx",
) -> AdapterResult:
    """A keyed feed whose key is not set: what was recorded, or the key's own reason (M17).

    Peeks under the same cache key `fetch_feed` writes, so a cassette recorded by somebody
    with the key replays for everybody without it - which is every CI run. A miss is
    `key_missing`, and the registry treats that as a rung nobody tried: no slot spent, and
    the next tier asked.
    """
    from longrun.core.data.cache import peek

    try:
        payload = peek(ctx.cache, f"adapter.{adapter}", wzdx_args(adapter, day), day, any_age=False)
    except Exception as exc:  # noqa: BLE001 - an unreadable cassette is a reason
        return AdapterResult(reason=describe(exc), source_url=url)
    if payload is None:
        return AdapterResult(reason=key.missing_reason(), source_url=url, key_missing=True)
    dated = _dated(payload, None, _read_at(ctx.cache, adapter, day))
    return replace(_result(payload, url, kind, spec), **dated)


def _result(payload: Any, url: str, kind: FeatureKind, spec: Spec = "wzdx") -> AdapterResult:
    """A payload, fetched or replayed, as one adapter's answer."""
    version = feed_version(payload)
    features = parse_wzdx(payload, kind=kind, source_url=url)
    published = payload.get("features") if isinstance(payload, dict) else None
    # "No envelope AND no features" is a feed that did not answer - a 200 carrying an error
    # page, most likely. An envelope-less feed that parsed 480 work zones answered fine, and
    # calling it unavailable would discard a whole state's closures over a metadata key.
    name = "CWZ" if spec == "cwz" else "WZDx"
    reason = (
        None
        if (features or version or feed_publisher(payload))
        else f"the feed returned no {name} envelope and no features"
    )
    if reason is None and not isinstance(published, list):
        # An envelope around nothing. A feed with no work zones sends an empty list.
        reason = f"the feed returned a {name} envelope with no list of work zones in it"
    if not features and isinstance(published, list) and published:
        # Records that all failed to parse are not an empty feed (M18): it is the hole ADR
        # 0039 feared, a feed answering "checked, nothing here" while carrying every work
        # zone in the state.
        reason = f"the feed carried {len(published)} record(s) and none read as {name}"
    return AdapterResult(
        features=features,
        vintage=f"{spec}-{version}" if version else f"{spec}-unversioned",
        source_url=url,
        reason=reason,
    )


__all__ = [
    "HTTP_TIMEOUT_S",
    "SOURCE_LAPSES_AFTER",
    "Spec",
    "fetch_feed",
    "lapsed",
    "replay_or_refuse",
    "wzdx_args",
]
