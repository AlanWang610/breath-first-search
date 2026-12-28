"""Fetch what a region is built from, when it is absent or when a refresh asks (ADR 0088).

Until ADR 0088 only `region-init --fetch` could download an extract or a feed, once, for a
region that did not exist yet. A committed spec could not be built on a fresh checkout without
running the clip by hand, and nothing could renew a region's weekly sources (scope 5) at all.
The spec already says where a feed comes from; `osm_sources` says it for the extract.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover
    from longrun.regions.build import RegionSpec

Log = Callable[[str], None]


def fetch(url: str, target: Path, *, md5_url: str | None = None) -> bool:
    """Stream `url` to `target` through a `.part` file; False when the copy here is current.

    With an md5 published beside it, a file already here with that digest is not fetched again,
    and a download that does not match is thrown away.
    """
    import hashlib

    import httpx

    target.parent.mkdir(parents=True, exist_ok=True)
    want = None
    if md5_url:
        published = httpx.get(md5_url, timeout=60, follow_redirects=True)
        published.raise_for_status()
        want = published.text.split()[0].strip().lower()
        if target.exists() and _md5(target) == want:
            return False
    partial = target.with_name(target.name + ".part")
    digest = hashlib.md5()  # noqa: S324 - the publisher's checksum, not security
    with httpx.stream("GET", url, timeout=600, follow_redirects=True) as response:
        response.raise_for_status()
        with partial.open("wb") as out:
            for chunk in response.iter_bytes():
                digest.update(chunk)
                out.write(chunk)
    if want is not None and digest.hexdigest() != want:
        partial.unlink(missing_ok=True)
        raise ValueError(f"{url}: md5 {digest.hexdigest()} does not match the published {want}")
    partial.replace(target)
    return True


def _md5(path: Path) -> str:
    import hashlib

    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "md5").hexdigest()


def fetch_extract(
    spec: RegionSpec,
    *,
    refresh: bool = False,
    log: Log = print,
    get: Callable[..., bool] = fetch,
) -> bool:
    """Make `spec.osm_extract` from `spec.osm_sources`; True when it was written.

    Nothing to do when it is there and no refresh was asked, or when the spec names no source.
    A refresh whose sources have not changed since the clip leaves the clip alone.
    """
    target = spec.osm_extract
    if target is None or not spec.osm_sources or (target.exists() and not refresh):
        return False
    sources: list[Path] = []
    changed = False
    for url in spec.osm_sources:
        source = target.parent / url.rsplit("/", 1)[-1]
        if refresh or not source.exists():
            log(f"  osm: checking {url}")
            changed = get(url, source, md5_url=f"{url}.md5") or changed
        sources.append(source)
    if target.exists() and not changed and _newer(target, sources):
        log("  osm: the extract is already the newest published")
        return False

    from longrun.regions.clip import clip_extracts

    # Beside the target and renamed, so a clip that dies leaves the old extract in place. The
    # prefix rather than a suffix because osmium picks its format from the extension.
    partial = target.with_name(f"~{target.name}")
    clip_extracts(
        sources, partial, spec.osm_bbox or spec.bounds(), log=lambda line: log(f"  {line}")
    )
    partial.replace(target)
    return True


def _newer(target: Path, sources: list[Path]) -> bool:
    return all(target.stat().st_mtime >= source.stat().st_mtime for source in sources)


def fetch_feed(
    name: str,
    urls: Sequence[str],
    path: Path,
    *,
    log: Log = print,
    get: Callable[..., bool] = fetch,
) -> str | None:
    """One feed from the first of `urls` that answers with a GTFS zip, or why none did.

    One line, whatever the server wrote: it goes into a build record and a spec's comments,
    where the second line of an HTTP error once became a YAML key.
    """
    import httpx

    from longrun.core.data.gtfs import FeedNotAZip, check_feed

    incoming = path.with_name(f"~{path.name}")
    refused: list[str] = []
    for url in urls:
        try:
            get(url, incoming)
            check_feed(incoming)
        except (httpx.HTTPError, OSError, ValueError, FeedNotAZip) as exc:
            incoming.unlink(missing_ok=True)
            refused.append(" ".join(str(exc).split()) or type(exc).__name__)
            continue
        incoming.replace(path)
        where = f" from the mirror, {url}" if refused else ""
        log(f"  gtfs {name}: fetched{where}, {path.stat().st_size / 1e6:.1f} MB")
        return None
    return "; ".join(refused)


def fetch_feeds(
    spec: RegionSpec,
    *,
    refresh: bool = False,
    log: Log = print,
    get: Callable[..., bool] = fetch,
) -> list[str]:
    """Download the GTFS feeds a spec gives a URL for; a line for each that would not come.

    A feed that fails keeps the zip it had. One publisher's outage is not a reason to lose the
    others, and the caller reports the line.
    """
    failed: list[str] = []
    for name, feed in sorted(spec.gtfs.items()):
        urls = [url for url in (feed.url, feed.mirror_url) if url]
        if not urls or (feed.path.exists() and not refresh):
            continue
        why = fetch_feed(name, urls, feed.path, log=log, get=get)
        if why is not None:
            kept = "the older copy stays" if feed.path.exists() else "it is not loaded"
            failed.append(f"gtfs {name} did not download ({why}); {kept}")
    return failed


__all__ = ["fetch", "fetch_extract", "fetch_feed", "fetch_feeds"]
