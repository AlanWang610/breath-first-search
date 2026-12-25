"""A feed read over HTTP: streamed, with a ceiling, on the plan's clock (M18, ADR 0056)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import date
from typing import Any

import httpx
import pytest
import respx
from tests.conftest import PUBLIC_ADDRESS

from longrun.adapters.base import AdapterContext, describe
from longrun.adapters.http import (
    FeedRefused,
    FeedTooLarge,
    UnsafeAddress,
    get_json,
    get_public_bytes,
    is_public,
)
from longrun.core.data.cache import SqliteCache
from longrun.core.models.context import (
    DEADLINE_REASON,
    Budget,
    BudgetExceeded,
    DeadlineExceeded,
)

URL = "https://feed.example.invalid/wzdx"


def _ctx(cache: Any, budget: Budget | None = None) -> AdapterContext:
    return AdapterContext(cache=cache, budget=budget or Budget(), offline=False)


def _chunks(body: bytes, size: int = 1024) -> Iterator[bytes]:
    for start in range(0, len(body), size):
        yield body[start : start + size]


@respx.mock
def test_a_feed_is_read_whole_when_it_fits() -> None:
    respx.get(URL).mock(return_value=httpx.Response(200, json={"features": [1, 2]}))
    with SqliteCache() as cache:
        assert get_json(URL, _ctx(cache)) == {"features": [1, 2]}


@respx.mock
def test_a_feed_that_declares_too_much_is_refused_before_it_is_read() -> None:
    body = json.dumps({"features": ["x" * 4000]}).encode()
    respx.get(URL).mock(return_value=httpx.Response(200, content=body))
    with SqliteCache() as cache, pytest.raises(FeedTooLarge, match="declares"):
        get_json(URL, _ctx(cache), max_bytes=1000)


@respx.mock
def test_a_feed_that_runs_past_its_ceiling_is_refused_not_truncated() -> None:
    """No `Content-Length` (chunked), so the bytes are counted as they arrive. A feed cut off
    at the ceiling would read exactly like a state with fewer work zones."""
    body = json.dumps({"features": ["x" * 4000]}).encode()
    respx.get(URL).mock(return_value=httpx.Response(200, content=_chunks(body)))
    with SqliteCache() as cache, pytest.raises(FeedTooLarge, match="ran past"):
        get_json(URL, _ctx(cache), max_bytes=1000)


@respx.mock
def test_a_feed_that_outlasts_the_plan_is_cut_off_by_its_clock() -> None:
    body = json.dumps({"features": []}).encode()
    respx.get(URL).mock(return_value=httpx.Response(200, content=_chunks(body, 4)))
    spent = Budget(latency_budget_s=0.0)
    with SqliteCache() as cache, pytest.raises(DeadlineExceeded):
        get_json(URL, _ctx(cache, spent))


def test_a_deadline_is_said_as_a_deadline_and_still_is_a_budget() -> None:
    """It read "API call budget exhausted", which sent a reader looking for a call count
    nowhere near its limit."""
    exc = DeadlineExceeded(f"{DEADLINE_REASON} (180 s); 181 s elapsed")
    assert isinstance(exc, BudgetExceeded)
    assert describe(exc).startswith(DEADLINE_REASON)
    assert describe(BudgetExceeded("calls")) == "API call budget exhausted"


@respx.mock
def test_a_wzdx_feed_whose_records_all_fail_to_parse_is_a_reason_not_an_empty_answer() -> None:
    """ADR 0039's hole: a CWZ feed read as WZDx carried every work zone in the state and
    answered "checked, nothing here"."""
    from longrun.adapters.wzdx.client import fetch_feed

    cwz = {
        "feed_info": {"publisher": "somebody", "version": "1.0"},
        "type": "FeatureCollection",
        "features": [{"type": "Feature", "properties": {"core_details": {}}, "geometry": None}],
    }
    respx.get(URL).mock(return_value=httpx.Response(200, json=cwz))
    with SqliteCache() as cache:
        result = fetch_feed(URL, "wzdx.example", date(2026, 9, 15), _ctx(cache))
    assert not result.answered
    assert result.reason == "the feed carried 1 record(s) and none read as WZDx"


# --- a page from the open web: every hop is checked ---------------------------

PAGE = "https://parks.example.gov/alerts"


def _at(url: str, address: str = PUBLIC_ADDRESS) -> str:
    return str(httpx.URL(url).copy_with(host=address))


@respx.mock
def test_a_page_is_read_at_the_address_that_was_checked(public_dns: dict[str, str]) -> None:
    """The connection goes to the checked address under the host's own name: resolving the
    name a second time is how a public one is pointed at a private machine."""
    asked = respx.get(_at(PAGE)).mock(return_value=httpx.Response(200, html="open"))
    body, kind = get_public_bytes(PAGE, _ctx(SqliteCache()))
    request = asked.calls[0].request
    assert (body, kind.partition(";")[0]) == (b"open", "text/html")
    assert request.headers["host"] == "parks.example.gov"
    assert request.extensions["sni_hostname"] == "parks.example.gov"


@respx.mock
def test_a_redirect_to_another_public_https_page_is_followed(public_dns: dict[str, str]) -> None:
    public_dns["www.example.gov"] = "8.8.8.8"
    respx.get(_at(PAGE)).mock(
        return_value=httpx.Response(301, headers={"location": "https://www.example.gov/a"})
    )
    respx.get("https://8.8.8.8/a").mock(return_value=httpx.Response(302, headers={"location": "b"}))
    respx.get("https://8.8.8.8/b").mock(return_value=httpx.Response(200, html="moved"))
    assert get_public_bytes(PAGE, _ctx(SqliteCache()))[0] == b"moved"


@pytest.mark.parametrize(
    ("location", "why"),
    [
        ("http://parks.example.gov/alerts", "not served over https"),
        ("https://inside.example/admin", "not a public address"),
        ("https://mixed.example/", "not a public address"),
        ("https://169.254.169.254/latest/meta-data", "not a public address"),
        ("https://user:pw@parks.example.gov/", "credentials"),
        ("file:///etc/passwd", "not served over https"),
    ],
)
@respx.mock
def test_a_redirect_somewhere_unsafe_is_refused_before_it_is_asked(
    public_dns: dict[str, str], location: str, why: str
) -> None:
    public_dns.update(
        {
            "inside.example": "10.0.0.5",
            # One public address among private ones is still a way in.
            "mixed.example": f"{PUBLIC_ADDRESS} 127.0.0.1",
            "169.254.169.254": "169.254.169.254",
        }
    )
    respx.get(_at(PAGE)).mock(return_value=httpx.Response(302, headers={"location": location}))
    with pytest.raises(UnsafeAddress, match=why):
        get_public_bytes(PAGE, _ctx(SqliteCache()))
    assert len(respx.calls) == 1


@respx.mock
def test_a_page_that_redirects_for_ever_or_fails_is_a_reason(public_dns: dict[str, str]) -> None:
    respx.get(_at(PAGE)).mock(return_value=httpx.Response(302, headers={"location": PAGE}))
    with pytest.raises(UnsafeAddress, match="redirects"):
        get_public_bytes(PAGE, _ctx(SqliteCache()))
    respx.get(_at(PAGE)).mock(return_value=httpx.Response(404))
    with pytest.raises(FeedRefused, match=r"HTTP 404 from parks\.example\.gov/alerts"):
        get_public_bytes(PAGE, _ctx(SqliteCache()))


@pytest.mark.parametrize(
    "address",
    ["127.0.0.1", "10.1.1.1", "172.16.0.1", "192.168.1.1", "169.254.1.1", "100.64.0.1", "0.0.0.0"]
    + ["224.0.0.1", "240.0.0.1", "::1", "fe80::1", "fe80::1%eth0", "fd00::1", "::ffff:10.0.0.1"]
    + ["64:ff9b::a00:1", "2002:7f00:1::", "not an address"],
)
def test_an_address_that_is_not_on_the_internet_is_not_public(address: str) -> None:
    assert not is_public(address)
    assert is_public("8.8.8.8") and is_public("2606:4700::1111")
