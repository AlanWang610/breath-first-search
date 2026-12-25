"""`longrun pages`: find, show, adopt and refuse the pages tier 4 reads (M22.13, M22.14).

`pages.yaml` is the only place a tier-4 page comes from at plan time (M22.8). These commands
are how it grows. `discover` asks a model to search for a jurisdiction's own page and writes
candidates to a file outside the tree; it never writes a row. A person reads a candidate
with `show` and decides with `adopt` or `refuse` (ADR 0064).

`discover` is billed - web searches and a model call per target - so it refuses to run
offline or without a key, and `--dry-run` lists the targets it would search without
searching any.
"""

from __future__ import annotations

import sys
from datetime import date, datetime, time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import typer

if TYPE_CHECKING:  # pragma: no cover
    from longrun.adapters.extraction.pages import PageBook
    from longrun.agent.discovery import Discovery, Target
    from longrun.core.models.geometry import Route
    from longrun.core.models.plan import SnapshotPins

pages = typer.Typer(
    name="pages",
    help="Tier-4 pages: discover candidates, show one, adopt or refuse it (M22.13).",
    no_args_is_help=True,
)

#: Where `discover` writes its candidates: under `data/`, which is gitignored. A candidate is
#: a proposal from a search, and nothing a search proposed belongs in the tree unreviewed.
DEFAULT_CANDIDATES = Path("data/pages/candidates.yaml")

#: The kinds tier 4 reads.
ALL_KINDS = "closures,trail_status,access_hours"

#: How far a target's box reaches past the corridor, in degrees (about 2 km): a page about a
#: city's parks answers for more than the strip the route ran along.
PAD_DEG = 0.02


@pages.command("discover")
def discover_command(
    golden: str | None = typer.Option(None, "--golden", help="A golden route by name."),
    route_path: Path | None = typer.Option(None, "--route", help="A route GPX."),
    fixtures: Path | None = typer.Option(None, "--fixtures", help="Layers for --route."),
    snapshot_path: Path | None = typer.Option(None, "--snapshot", help="Pins for --route."),
    jurisdiction: str | None = typer.Option(None, "--jurisdiction", help="One id to search."),
    bbox: str | None = typer.Option(None, "--bbox", help="W,S,E,N for --jurisdiction."),
    name: str | None = typer.Option(None, "--name", help="What --jurisdiction is called."),
    state: str | None = typer.Option(None, "--state", help="Its state, for --jurisdiction."),
    kinds: str = typer.Option(ALL_KINDS, "--kinds", help="Comma-separated kinds to look for."),
    max_targets: int = typer.Option(10, "--max-targets", min=1, help="Searches, at most."),
    out: Path = typer.Option(DEFAULT_CANDIDATES, "--out", help="Where candidates are written."),
    dry_run: bool = typer.Option(False, "--dry-run", help="List targets; search nothing."),
) -> None:
    """Search for the pages a route's tier-4 jurisdictions have none of, and write candidates.

    Targets come from a golden (`--golden`), a route (`--route --fixtures`), or one
    jurisdiction (`--jurisdiction --bbox`). A target is a jurisdiction the route sends to tier
    4 - no tier 1-3 adapter answers for it without a key - with no adopted or refused page
    where the route crosses it. Billed: refused offline, or with no model key.
    """
    from longrun.adapters.extraction.pages import default_book

    wanted = [k.strip() for k in kinds.split(",") if k.strip()]
    book = default_book()
    if jurisdiction:
        if not bbox:
            typer.echo("error: --jurisdiction needs --bbox W,S,E,N", err=True)
            raise typer.Exit(code=2)
        found = [_explicit_target(jurisdiction, bbox, name, wanted, state)]
    else:
        route, root, pins = _route_inputs(golden, route_path, fixtures, snapshot_path)
        found = route_targets(route, root, pins, wanted, book)

    if not found:
        typer.echo("no targets: every tier-4 jurisdiction on this route is decided or covered")
        return
    for index, target in enumerate(found):
        place = target.extent.get("nps_unit") or ",".join(f"{v:g}" for v in target.extent["bbox"])
        typer.echo(f"[{index}] {target.jurisdiction} ({target.name}) at {place}: {target.kinds}")
    from longrun.agent.discovery import worst_case
    from longrun.agent.model import BOUNDED_RETRIES, BOUNDED_TIMEOUT_S

    requests, searches = worst_case(len(found))
    typer.echo(
        f"worst case: {len(found)} target(s) x {requests // len(found)} request(s) "
        f"(SDK retries {BOUNDED_RETRIES}, {BOUNDED_TIMEOUT_S:.0f} s each), "
        f"at most {searches} web search(es) and {requests} model request(s)"
    )
    if dry_run:
        typer.echo(f"{len(found)} target(s); --dry-run searched none")
        return
    if len(found) > max_targets:
        # Refused, not truncated: which targets a capped run would drop is a decision about
        # spend, and it is the person's (M22 correction).
        typer.echo(
            f"error: {len(found)} targets, past --max-targets {max_targets}; name one with "
            "--jurisdiction, or raise --max-targets knowing the worst case above",
            err=True,
        )
        raise typer.Exit(code=2)

    searched = _search(found)
    write_candidates(out, searched)
    typer.echo(f"wrote {out}: review with `longrun pages show {out} --target N --candidate M`")


def _search(targets: list[Target]) -> list[Discovery]:
    """Search each target, through the user's cache, on a budget of its own."""
    from longrun.agent.discovery import cached_discover, search_agent
    from longrun.agent.model import settings_from_env
    from longrun.core.data.cache import SqliteCache, cache_path_from_env, offline_from_env
    from longrun.core.models.context import Budget

    if offline_from_env():
        typer.echo("error: discovery searches the web; it does not run offline", err=True)
        raise typer.Exit(code=2)
    settings = settings_from_env()
    if not settings.available:
        typer.echo(f"error: {settings.missing_reason}", err=True)
        raise typer.Exit(code=2)

    agent = search_agent(settings)
    budget = Budget(model_calls_max=len(targets))
    out: list[Discovery] = []
    with SqliteCache(cache_path_from_env()) as cache:
        for target in targets:
            found = cached_discover(
                target, agent, budget, cache, model=settings.name, today=date.today()
            )
            kept = ", ".join(c.url for c in found.candidates) or found.reason or "nothing"
            dropped = f"; dropped {len(found.composed)} composed URL(s)" if found.composed else ""
            typer.echo(
                f"{target.jurisdiction}: {kept}{dropped} ({found.requests} request(s), "
                f"{found.searches} search(es), {found.search_errors} refused past max_uses)"
            )
            out.append(found)
    typer.echo(
        f"{budget.model_calls_used} target(s) asked in "
        f"{sum(f.requests for f in out)} API request(s), "
        f"{sum(f.searches for f in out)} web search(es) returned results, "
        f"{sum(f.search_errors for f in out)} refused, {budget.model_tokens_used} token(s)"
    )
    return out


def route_targets(
    route: Route, root: Path, pins: SnapshotPins, kinds: list[str], book: PageBook
) -> list[Target]:
    """The jurisdictions a route sends to tier 4 with no page decided, one target each.

    What a plan would ask, found the way a plan finds it: the route's jurisdictions from its
    fixtures, the kinds each scorer asks, and the production registry's claimants. A
    park whose manager is not named is skipped - no page may answer for it - and so is anything a
    keyless tier 1-3 adapter covers, or `pages.yaml` already decides. The National Park
    Service is searched per park unit the corridor meets, because one page per park is how
    the parks publish.
    """
    from longrun.adapters.extraction.pages import Extent, _qualified
    from longrun.adapters.extraction.seam import ExtractionRequest
    from longrun.adapters.portals.nps_units import units_meeting
    from longrun.agent.discovery import Target
    from longrun.core.data.jurisdictions import jurisdictions_for, route_jurisdictions
    from longrun.core.geo.segments import corridor, corridor_polygon
    from longrun.core.preferences.store import load_defaults
    from longrun.runtime import open_context

    today = date.today()
    start = datetime.combine(today, time(8))
    with open_context(
        route=route, root=root, snapshot=pins, start_at=start, profile=load_defaults(), offline=True
    ) as ctx:
        scan = route_jurisdictions(route, ctx)
        registry = ctx.features
        polygon = corridor_polygon(corridor(route))
        west, south, east, north = polygon.bounds
        state = next((j.name for j in scan.jurisdictions if j.level == "state"), None)
        places = [j.name for j in scan.jurisdictions if j.level == "place" and j.name]
        box = (
            round(west - PAD_DEG, 2),
            round(south - PAD_DEG, 2),
            round(east + PAD_DEG, 2),
            round(north + PAD_DEG, 2),
        )

        targets: dict[tuple[str, str], Target] = {}
        for kind in kinds:
            for found in jurisdictions_for(kind, scan):  # type: ignore[arg-type]
                try:
                    _qualified(found.id)
                except ValueError:
                    continue
                if registry is not None and registry.keyless_claimants(kind, found):  # type: ignore[attr-defined]
                    continue
                if book.decided(ExtractionRequest(found, kind, polygon, today)):  # type: ignore[arg-type]
                    continue
                extents: list[dict[str, Any]]
                if found.id == "padus:NPS":
                    extents = [{"nps_unit": code} for code in units_meeting(polygon.bounds)]
                else:
                    extents = [{"bbox": list(box)}]
                for extent in extents:
                    Extent.model_validate(extent)
                    key = (found.id, str(extent))
                    if key in targets:
                        targets[key].kinds.append(kind)
                        continue
                    targets[key] = Target(
                        jurisdiction=found.id,
                        name=found.name,
                        kinds=[kind],
                        extent=extent,
                        state=state,
                        places=places,
                        parks=[extent["nps_unit"]]
                        if "nps_unit" in extent
                        else [*found.parks, *found.beside],
                    )
    return list(targets.values())


def _explicit_target(
    jurisdiction: str, bbox: str, name: str | None, kinds: list[str], state: str | None = None
) -> Target:
    from longrun.adapters.extraction.pages import Extent, _qualified
    from longrun.agent.discovery import Target

    try:
        _qualified(jurisdiction)
        box = [float(v) for v in bbox.split(",")]
        Extent(bbox=tuple(box))  # type: ignore[arg-type]
    except ValueError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    return Target(
        jurisdiction=jurisdiction, name=name, kinds=kinds, extent={"bbox": box}, state=state
    )


def _route_inputs(
    golden: str | None,
    route_path: Path | None,
    fixtures: Path | None,
    snapshot_path: Path | None,
) -> tuple[Route, Path, SnapshotPins]:
    from longrun.core.models.plan import SnapshotPins
    from longrun.goldens import DEFAULT_GOLDENS_DIR, find_golden, fixtures_of
    from longrun.tools.base import read_route

    if golden:
        directory = find_golden(DEFAULT_GOLDENS_DIR, golden)
        if directory is None or not (directory / "route.gpx").is_file():
            typer.echo(f"error: no golden {golden!r} with a route.gpx", err=True)
            raise typer.Exit(code=2)
        route_path, fixtures = directory / "route.gpx", fixtures_of(directory)
        snapshot_path = directory / "snapshot.json"
    if route_path is None or fixtures is None:
        typer.echo("error: give --golden, --route with --fixtures, or --jurisdiction", err=True)
        raise typer.Exit(code=2)
    pins = (
        SnapshotPins.model_validate_json(snapshot_path.read_text(encoding="utf-8"))
        if snapshot_path is not None and snapshot_path.is_file()
        else SnapshotPins()
    )
    return read_route(str(route_path)), fixtures, pins


def write_candidates(out: Path, searched: list[Discovery]) -> None:
    """The review file: every target, what its search proposed, and what it dropped.

    **Merged by target, never overwritten.** M31 ran `--golden kc-stateline` and then
    `--golden ozarks-thin`, and the second run's file replaced the first's: three
    candidates for the Shawnee Indian Mission, unreviewed, gone without a word. A run now
    replaces the entries for the jurisdictions it searched and keeps everyone else's.
    """
    import yaml

    fresh: list[dict[str, Any]] = [
        {
            "target": found.target.model_dump(mode="json"),
            "candidates": [c.model_dump(mode="json") for c in found.candidates],
            "composed": found.composed,
            "reason": found.reason,
            "spent": found.spent,
            "searched": found.searched,
            "searches": found.searches,
        }
        for found in searched
    ]
    asked = {found.target.jurisdiction for found in searched}
    kept = [
        entry
        for entry in _existing_targets(out)
        if (entry.get("target") or {}).get("jurisdiction") not in asked
    ]
    document: dict[str, Any] = {
        "written_on": date.today().isoformat(),
        "note": "candidates from `longrun pages discover`; none is a row until adopted",
        "targets": [*kept, *fresh],
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(yaml.safe_dump(document, sort_keys=False, allow_unicode=True), encoding="utf-8")


def _existing_targets(out: Path) -> list[dict[str, Any]]:
    """The entries a review file already holds, or none if there is no readable file."""
    import yaml

    if not out.is_file():
        return []
    try:
        document = yaml.safe_load(out.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError:
        return []
    targets = document.get("targets") if isinstance(document, dict) else None
    return [t for t in targets or [] if isinstance(t, dict)]


# --- review: show, adopt, refuse (M22.14) -------------------------------------------

#: Hosts whose pages are works of the US federal government, and so public domain (17
#: U.S.C. 105). A hint for the reviewer, never a decision: the row records what the site's
#: own disclaimer says, and the user decided a reading of any adopted page may be committed
#: (ADR 0063), so the basis is recorded rather than enforced.
FEDERAL_HOSTS = (
    "nps.gov",
    "fs.usda.gov",
    "usda.gov",
    "blm.gov",
    "fws.gov",
    "doi.gov",
    "usgs.gov",
    "noaa.gov",
    "usace.army.mil",
)


def licence_hint(url: str) -> tuple[str, str]:
    """A suggested licence basis for a page, and the sentence that says why."""
    host = url.split("://", 1)[-1].split("/", 1)[0].lower()
    if any(host == h or host.endswith("." + h) for h in FEDERAL_HOSTS):
        return (
            "public_domain",
            "a federal page: a work of the US federal government is public domain "
            "(17 U.S.C. 105) - cite the site's disclaimer as evidence",
        )
    return (
        "none",
        "a state, local or private page: not public domain by default (ADR 0038) - record "
        "what its terms say",
    )


def suggested_zone(extent: dict[str, Any]) -> str | None:
    """The IANA zone at an extent's centre, for a row's `zone`."""
    from longrun.adapters.extraction.pages import Extent

    try:
        boxes = Extent.model_validate(extent).boxes()
        import tzfpy

        west, south, east, north = boxes[0]
        return tzfpy.get_tz((west + east) / 2, (south + north) / 2) or None
    except Exception:  # noqa: BLE001 - a hint, not a decision
        return None


def _picked(
    candidates: Path | None, target: int, candidate: int | None
) -> tuple[dict[str, Any], dict[str, Any] | None, dict[str, Any]]:
    """One target from a candidates file, the candidate chosen, and the whole entry."""
    import yaml

    if candidates is None or not candidates.is_file():
        typer.echo(f"error: no candidates file at {candidates}", err=True)
        raise typer.Exit(code=2)
    entries = (yaml.safe_load(candidates.read_text(encoding="utf-8")) or {}).get("targets") or []
    if not 0 <= target < len(entries):
        typer.echo(
            f"error: --target {target} is not in {candidates} (0-{len(entries) - 1})", err=True
        )
        raise typer.Exit(code=2)
    entry = entries[target]
    entry["target"]["jurisdiction"] = _named(entry["target"])
    if candidate is None:
        return entry["target"], None, entry
    found = entry.get("candidates") or []
    if not 0 <= candidate < len(found):
        typer.echo(f"error: target {target} has no --candidate {candidate}", err=True)
        raise typer.Exit(code=2)
    return entry["target"], found[candidate], entry


def _named(target: dict[str, Any]) -> str:
    """A waiting target's id, with its manager's name in it where PAD-US has the one.

    A candidate waits for a person for as long as it takes, and those found before ADR 0121 are
    filed under every such manager in a state, which no page may be adopted for. Who runs the
    park is looked up and nothing else is changed: not the page, its ground, or the file. Where
    PAD-US has several managers there, or none, the id stays and why is said.
    """
    from longrun.core.data.padus import managers_of
    from longrun.core.data.postgis import dsn_from_env
    from longrun.core.models.jurisdiction import is_class

    was = str(target["jurisdiction"])
    box = (target.get("extent") or {}).get("bbox")
    if not is_class(was) or len(was.split(":")) != 3 or not box:
        return was
    try:
        import psycopg

        with psycopg.connect(dsn_from_env(), connect_timeout=10) as connection:
            found = managers_of(connection, was, tuple(box), target.get("name"))
    except Exception as exc:  # noqa: BLE001 - no database is a reason, and there is hand mode
        why = f"PAD-US could not be asked ({type(exc).__name__})"
    else:
        named = [each for each in found if not is_class(each)]
        if len(found) == 1 and named:
            typer.echo(f"{was} is {named[0]}: PAD-US names who runs {target.get('name')}")
            return named[0]
        why = (
            f"PAD-US has {len(found)} managers there: {', '.join(found)}"
            if named
            else "PAD-US names no manager for it, or its region was loaded before the name was read"
            if found
            else f"PAD-US has no park called {target.get('name')} there"
        )
    typer.echo(f"{was} names every such manager in the state, and {why}", err=True)
    return was


def _extent(bbox: str | None, nps_unit: str | None) -> dict[str, Any] | None:
    if nps_unit:
        return {"nps_unit": nps_unit}
    if bbox:
        return {"bbox": [float(v) for v in bbox.split(",")]}
    return None


@pages.command("show")
def show_command(
    candidates: Path | None = typer.Argument(None, help="A candidates file from `discover`."),
    target: int = typer.Option(0, "--target", help="Which target in the file."),
    candidate: int = typer.Option(0, "--candidate", help="Which of its candidates."),
    url: str | None = typer.Option(None, "--url", help="Show this page instead (hand mode)."),
    bbox: str | None = typer.Option(None, "--bbox", help="W,S,E,N, for --url's zone."),
    nps_unit: str | None = typer.Option(None, "--nps-unit", help="NPS unit, for --url's zone."),
) -> None:
    """Fetch one page and show what tier 4 would read: its text, a licence hint, a zone.

    A plain GET - no model, no search, nothing billed - through the same reader a plan uses
    (`http.get_public_bytes`, `text.page_text`), so a page it refuses here is one a plan would.
    """
    from longrun.adapters.base import AdapterContext
    from longrun.adapters.extraction.text import PageRefused, page_text
    from longrun.adapters.http import get_public_bytes
    from longrun.core.data.cache import SqliteCache
    from longrun.core.models.context import Budget

    extent = _extent(bbox, nps_unit)
    if url is None:
        found_target, picked, _ = _picked(candidates, target, candidate)
        assert picked is not None
        url, extent = str(picked["url"]), found_target["extent"]
        typer.echo(f"target:    {found_target['jurisdiction']} ({found_target.get('name')})")
        typer.echo(f"publisher: {picked.get('publisher')} - {picked.get('why', '')}")
    typer.echo(f"page:      {url}")
    try:
        body, content_type = get_public_bytes(
            url, AdapterContext(cache=SqliteCache(), budget=Budget())
        )
        text = page_text(body, content_type)
    except PageRefused as exc:
        typer.echo(f"refused:   {exc}")
        raise typer.Exit(code=1) from exc
    except Exception as exc:  # noqa: BLE001 - a fetch that failed is the answer here
        typer.echo(f"failed:    {type(exc).__name__}: {exc}")
        raise typer.Exit(code=1) from exc
    basis, why = licence_hint(url)
    typer.echo(f"type:      {content_type or 'not declared'}")
    typer.echo(f"text:      {len(text):,} characters")
    typer.echo(f"licence:   {basis} - {why}")
    typer.echo(f"zone:      {suggested_zone(extent) if extent else 'give --bbox or --nps-unit'}")
    typer.echo("")
    preview = text[:1200] + ("\n..." if len(text) > 1200 else "")
    # A page's text is anybody's characters, and a Windows console's code page is not
    # UTF-8: printing "\u25ba" there raised, and took the review down with it.
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    typer.echo(preview.encode(encoding, errors="replace").decode(encoding))


@pages.command("adopt")
def adopt_command(
    candidates: Path | None = typer.Argument(None, help="A candidates file from `discover`."),
    target: int = typer.Option(0, "--target", help="Which target in the file."),
    candidate: int = typer.Option(0, "--candidate", help="Which of its candidates."),
    kinds: str = typer.Option(..., "--kinds", help="What the page states, comma-separated."),
    licence: str | None = typer.Option(None, "--licence", help="public_domain or none."),
    evidence: str | None = typer.Option(None, "--evidence", help="Where the terms were read."),
    zone: str | None = typer.Option(None, "--zone", help="IANA zone; default from the extent."),
    note: str | None = typer.Option(None, "--note", help="Anything a later reader needs."),
    jurisdiction: str | None = typer.Option(None, "--jurisdiction", help="Hand mode: the id."),
    bbox: str | None = typer.Option(None, "--bbox", help="Hand mode: W,S,E,N."),
    nps_unit: str | None = typer.Option(None, "--nps-unit", help="Hand mode: an NPS unit."),
    publisher: str | None = typer.Option(None, "--publisher", help="Hand mode: who runs it."),
    url: str | None = typer.Option(None, "--url", help="Hand mode: the page."),
    pages_path: Path | None = typer.Option(None, "--pages", help="The list (default: packaged)."),
) -> None:
    """Adopt a page into `pages.yaml`: from a candidate, or by hand with --jurisdiction --url.

    Appended as text and the list re-read; a row that would not load is taken back out and
    named, and nothing is written.
    """
    from longrun.adapters.extraction.pages import PAGES, PageRow

    today = date.today().isoformat()
    if jurisdiction or url:
        if not (jurisdiction and url and publisher):
            typer.echo("error: hand mode needs --jurisdiction, --url and --publisher", err=True)
            raise typer.Exit(code=2)
        extent, found_by, checked = _extent(bbox, nps_unit), "hand", [url]
    else:
        found_target, picked, entry = _picked(candidates, target, candidate)
        assert picked is not None
        jurisdiction, url, publisher = (
            found_target["jurisdiction"],
            picked["url"],
            picked["publisher"],
        )
        extent, found_by = found_target["extent"], "discovery"
        checked = [c["url"] for c in entry.get("candidates") or []] + list(
            entry.get("composed") or []
        )
    assert jurisdiction is not None and url is not None
    basis, _ = licence_hint(url)
    row: dict[str, Any] = {
        "status": "adopted",
        "jurisdiction": jurisdiction,
        **({"extent": extent} if extent else {}),
        "publisher": publisher,
        "url": url,
        "kinds": [k.strip() for k in kinds.split(",") if k.strip()],
        "zone": zone or (suggested_zone(extent) if extent else None),
        "licence": {"basis": licence or basis, "evidence": evidence or url, "read_on": today},
        "read_on": today,
        "found_by": found_by,
        "checked": checked,
        **({"note": note} if note else {}),
    }
    _write(pages_path or PAGES, row, PageRow)


@pages.command("refuse")
def refuse_command(
    candidates: Path | None = typer.Argument(None, help="A candidates file from `discover`."),
    target: int = typer.Option(0, "--target", help="Which target in the file."),
    reason: str = typer.Option(..., "--reason", help="no_page, pdf_only, ... (closed set)."),
    note: str = typer.Option(..., "--note", help="What was found, in a sentence."),
    kinds: str | None = typer.Option(None, "--kinds", help="Default: the target's kinds."),
    adapter: str | None = typer.Option(None, "--adapter", help="For `covered`: who answers."),
    checked: list[str] = typer.Option([], "--checked", help="What was read; repeatable."),
    jurisdiction: str | None = typer.Option(None, "--jurisdiction", help="Hand mode: the id."),
    bbox: str | None = typer.Option(None, "--bbox", help="Hand mode: W,S,E,N."),
    nps_unit: str | None = typer.Option(None, "--nps-unit", help="Hand mode: an NPS unit."),
    pages_path: Path | None = typer.Option(None, "--pages", help="The list (default: packaged)."),
) -> None:
    """Refuse a jurisdiction's page in `pages.yaml`, one row per kind, saying why and what
    was checked - from a discovery's target, or by hand with --jurisdiction."""
    from longrun.adapters.extraction.pages import PAGES, PageRefusal

    if jurisdiction:
        extent, wanted, read = _extent(bbox, nps_unit), kinds, list(checked)
    else:
        found_target, _, entry = _picked(candidates, target, None)
        if entry.get("spent") and reason == "no_page" and not checked:
            # A search that ran out of requests found nothing because it stopped, which is
            # not evidence that there is nothing to find.
            typer.echo(
                "error: this target's search spent its allowance before it answered; that is "
                "not evidence of no page - read the manager's site and pass --checked",
                err=True,
            )
            raise typer.Exit(code=2)
        jurisdiction, extent = found_target["jurisdiction"], found_target["extent"]
        wanted = kinds or ",".join(found_target["kinds"])
        read = [c["url"] for c in entry.get("candidates") or []] + list(entry.get("composed") or [])
        if entry.get("reason"):
            read.append(f"longrun pages discover: {entry['reason']}")
        read += list(checked)
    if not wanted:
        typer.echo("error: hand mode needs --kinds", err=True)
        raise typer.Exit(code=2)
    for kind in (k.strip() for k in wanted.split(",") if k.strip()):
        row: dict[str, Any] = {
            "status": "refused",
            "jurisdiction": jurisdiction,
            **({"extent": extent} if extent else {}),
            "kind": kind,
            "reason": reason,
            **({"adapter": adapter} if adapter else {}),
            "checked": read,
            "read_on": date.today().isoformat(),
            "note": note,
        }
        _write(pages_path or PAGES, row, PageRefusal)


def _write(path: Path, row: dict[str, Any], model: Any) -> None:
    """Validate one row, append it, and say what happened - or why nothing was written."""
    from pydantic import ValidationError

    from longrun.adapters.extraction.pages import _first, append

    try:
        model.model_validate(row)
    except ValidationError as exc:
        typer.echo(f"error: {_first(exc)}; nothing written", err=True)
        raise typer.Exit(code=2) from exc
    failures = append(path, row)
    if failures:
        for failure in failures:
            typer.echo(f"error: {failure.name}: {failure.reason}; nothing written", err=True)
        raise typer.Exit(code=2)
    kind = row.get("kind") or ",".join(row.get("kinds", []))
    typer.echo(f"{row['status']} {row['jurisdiction']} for {kind} in {path}")


def register(app: typer.Typer) -> None:
    app.add_typer(pages)


__all__ = [
    "DEFAULT_CANDIDATES",
    "FEDERAL_HOSTS",
    "licence_hint",
    "pages",
    "register",
    "route_targets",
    "suggested_zone",
    "write_candidates",
]
