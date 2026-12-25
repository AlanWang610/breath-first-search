"""Reading a feed over HTTP: streamed, with a ceiling, and on the plan's clock (M18, ADR 0056).

Every adapter read its feed with `httpx.get(...).json()`: the whole body into memory, then
parsed, under a 20-second timeout that httpx applies per *phase* - a feed trickling a byte
every nineteen seconds never times out at all. Two things follow, and both get worse as
M19-M21 add feeds by the dozen:

* **A big feed is a big plan.** Florida's statewide WZDx feed is 109 MB. Read whole, it is a
  plan that holds a tenth of a gigabyte to answer whether one road in Gainesville is open,
  and a cassette that breaches ADR 0031's cap the day somebody records it.
* **A slow feed is a slow plan.** Scope 6.4 gives a plan three minutes, and nothing in the
  adapter layer ever asked the clock.

So a feed is streamed: `Content-Length` refused up front when it says too much, the bytes
counted as they arrive and refused past `MAX_FEED_BYTES`, and the plan's deadline checked
after every chunk - so a feed that would outlast the plan ends as a ceiling (ADR 0047 §3)
rather than taking the plan with it. A refusal is a reason, never a truncated answer: a
feed cut off at 32 MB reads exactly like a state with fewer work zones.
"""

from __future__ import annotations

import ipaddress
import json
import socket
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover
    import httpx

    from longrun.adapters.base import AdapterContext

#: Long enough for a state DOT's whole feed on a slow morning, short enough that a hung
#: endpoint does not eat the plan's three-minute budget (scope 6.4).
HTTP_TIMEOUT_S = 20.0

#: The largest feed read whole. Every feed adopted by M18 is under 12 MB; Florida's 109 MB is
#: the reason for the number, and ADR 0056 records how a feed that size would be read.
MAX_FEED_BYTES = 32 * 1024 * 1024

#: How much arrives between two looks at the plan's clock.
CHUNK_BYTES = 1024 * 1024

#: Redirects followed for a page from the open web. A moved page is one or two away.
MAX_REDIRECTS = 5


class FeedTooLarge(RuntimeError):
    """A feed larger than its ceiling, refused rather than truncated."""


class UnsafeAddress(RuntimeError):
    """A page's URL, or one it redirected to, that is not a public https address."""


class FeedRefused(RuntimeError):
    """A feed that answered with an error status (M20).

    Raised in place of httpx's `HTTPStatusError`, whose message is the whole request URL -
    query string included - and so carried `api_key=...` into every coverage reason a keyed
    feed's refusal produced, and from there onto the plan sheet. This one names the host and
    path and nothing a caller put in `params`.
    """

    def __init__(self, status: int, where: str) -> None:
        super().__init__(f"HTTP {status} from {where}")
        self.status = status
        self.where = where


def get_json(
    url: str,
    ctx: AdapterContext,
    *,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout_s: float = HTTP_TIMEOUT_S,
    max_bytes: int = MAX_FEED_BYTES,
) -> Any:
    """GET a JSON document, streamed. Raises `FeedTooLarge`, `FeedRefused`, `BudgetExceeded`
    (the plan's deadline) or httpx's transport errors; never returns a partial document.

    Spends nothing - the caller's producer spends the API call, as it always has, so a
    cassette replay costs nothing.
    """
    body, _ = get_bytes(
        url, ctx, params=params, headers=headers, timeout_s=timeout_s, max_bytes=max_bytes
    )
    return json.loads(body)


def get_bytes(
    url: str,
    ctx: AdapterContext,
    *,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout_s: float = HTTP_TIMEOUT_S,
    max_bytes: int = MAX_FEED_BYTES,
) -> tuple[bytes, str]:
    """GET a body and its declared content type, streamed under the same rules as a feed.

    Split out of `get_json` for tier 4's pages (M22.9), which are HTML: the same ceiling,
    the same deadline per chunk, the same refusal that names a host and never a query
    string. A page needs its content type besides, to be refused when it is a PDF.
    """
    import httpx

    from longrun.core.data.patience import waiting

    with (
        waiting(ctx.budget, url, timeout_s) as patience_s,
        httpx.stream(
            "GET", url, params=params, headers=headers, timeout=patience_s, follow_redirects=True
        ) as response,
    ):
        return _body(response, ctx, max_bytes)


def _body(response: httpx.Response, ctx: AdapterContext, max_bytes: int) -> tuple[bytes, str]:
    """A response's whole body, within the ceiling and the plan's clock, or a refusal."""
    if response.is_error:
        raise FeedRefused(
            response.status_code, f"{response.request.url.host}{response.request.url.path}"
        )
    declared = response.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > max_bytes:
        raise FeedTooLarge(f"the feed declares {int(declared):,} bytes, over {max_bytes:,}")
    body = bytearray()
    for chunk in response.iter_bytes(CHUNK_BYTES):
        body += chunk
        if len(body) > max_bytes:
            raise FeedTooLarge(f"the feed ran past {max_bytes:,} bytes")
        ctx.budget.check_deadline()
    return bytes(body), response.headers.get("content-type", "")


def get_public_bytes(
    url: str,
    ctx: AdapterContext,
    *,
    timeout_s: float = HTTP_TIMEOUT_S,
    max_bytes: int = MAX_FEED_BYTES,
) -> tuple[bytes, str]:
    """`get_bytes` for a page from the open web, whose server chooses where it redirects.

    Every hop is checked, not only the first: https, no credentials, and a host whose every
    address is public. **The connection then goes to an address that was checked**, with the
    host's name kept for the certificate, because a name resolved a second time by the client
    may answer differently - which is how a public name is pointed at a private machine.
    """
    import httpx

    from longrun.core.data.patience import waiting

    # `trust_env=False`: a proxy from the environment would connect to somewhere unchecked.
    with (
        waiting(ctx.budget, url, timeout_s) as patience_s,
        httpx.Client(timeout=patience_s, follow_redirects=False, trust_env=False) as client,
    ):
        for _ in range(MAX_REDIRECTS + 1):
            here = httpx.URL(url)
            address = public_address(here)
            with client.stream(
                "GET",
                here.copy_with(host=address),
                headers={"Host": here.netloc.decode("ascii")},
                extensions={"sni_hostname": here.raw_host.decode("ascii")},
            ) as response:
                if not response.has_redirect_location:
                    if response.is_error:
                        # Named by its host: the request's own URL holds the address.
                        raise FeedRefused(response.status_code, f"{here.host}{here.path}")
                    return _body(response, ctx, max_bytes)
                url = str(here.join(response.headers["location"]))
            # Cookies would be kept by address, not by name, and none is wanted.
            client.cookies.clear()
            ctx.budget.check_deadline()
    raise UnsafeAddress(f"more than {MAX_REDIRECTS} redirects")


def public_address(url: httpx.URL) -> str:
    """An address to reach this URL at, or `UnsafeAddress` naming what is wrong with it.

    One private address among several refuses the host: which one a client picks is chance.
    """
    if url.scheme != "https":
        raise UnsafeAddress(f"{url.host or 'the page'} is not served over https")
    if url.userinfo:
        raise UnsafeAddress(f"the address of {url.host} carries credentials")
    try:
        found = socket.getaddrinfo(url.host, url.port or 443, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as exc:
        raise UnsafeAddress(f"{url.host} could not be resolved") from exc
    addresses = [str(entry[4][0]) for entry in found]
    if not addresses or not all(is_public(address) for address in addresses):
        raise UnsafeAddress(f"{url.host} is not a public address")
    return addresses[0]


#: IPv6 ranges that carry an IPv4 address inside them, and how far down it sits.
_CARRIERS = (
    (ipaddress.ip_network("::ffff:0:0/96"), 0),
    (ipaddress.ip_network("64:ff9b::/96"), 0),
    (ipaddress.ip_network("2002::/16"), 80),
)


def is_public(address: str) -> bool:
    """Whether an address is on the public internet: not private, loopback, link-local,
    shared, multicast or reserved, nor an IPv6 wrapping of one that is."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:  # a scoped address, `fe80::1%eth0`, is link-local by definition
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        for network, shift in _CARRIERS:
            if ip in network:
                return is_public(str(ipaddress.IPv4Address((int(ip) >> shift) & 0xFFFFFFFF)))
    return ip.is_global and not ip.is_multicast and not ip.is_reserved


__all__ = [
    "CHUNK_BYTES",
    "HTTP_TIMEOUT_S",
    "MAX_FEED_BYTES",
    "MAX_REDIRECTS",
    "FeedRefused",
    "FeedTooLarge",
    "UnsafeAddress",
    "get_bytes",
    "get_json",
    "get_public_bytes",
    "is_public",
    "public_address",
]
