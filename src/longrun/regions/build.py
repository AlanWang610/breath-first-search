"""The five idempotent steps of scope 13, with a manifest a partial build resumes from.

A region is a polygon plus a build. What makes this a *build* rather than a script is that
every step is idempotent and every step is recorded: the loaders upsert on the source's own
id, the downloads are content-addressed on disk, and a run that dies in step 2 picks up in
step 2 rather than re-fetching a hundred megabytes of TIGER to get there.

**A step that cannot run is recorded, never skipped silently.** Of the seven sources scope 13
step 2 names, all load per region here — OSM, TIGER, NHD, PAD-US, GTFS, Overture
(buildings by ADR 0088, places by ADR 0078) and, since M31, **HPMS**, in its own step: ADR
0012 found no unauthenticated endpoint in September, and `geo.dot.gov` has since published
one per state (`regions/hpms.py`). And `cell_coverage`, which §13 does not list but §7.7
needs, is read at plan time from the FCC's public LTE map of May 2021 (ADR 0076); the current
file is a browser download, which a region spec may name and this build then loads.

A build that quietly produced a region missing layers would be a build whose output nobody
could reason about, so each absence is a named line with its own reason, and step 5's
coverage report is where they surface. That is scope 3.6 applied to a build instead of a
plan — and the reasons are kept distinct on purpose, because "nobody wrote a loader",
"nothing serves the data" and "somebody has not run an errand" are three different states
and only the third is one a reader can act on today.

**The graph is a step of its own, near the end** (ADR 0088). Scope 13 step 1 asks for it and the
build stopped short of it until then, printing two commands. It runs after `jurisdictions` so
that a machine with no JDK still has a whole region, and says what is missing in one line rather
than in a stack trace from a subprocess.

**But the score the graph is built from is computed here** (M9, ADR 0025). `way_lts` writes
`osm_lts.way_lts` with the same `lts_from_tags` the scorers call, so the level a plan reports
and the level the router steered on are the same number by construction rather than by review.
Until M9 they were not: the importer carried its own tag-only approximation, and on the Ozarks
the two disagreed about **469 of 1,600 ways**.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from longrun.core.data.ddl import EmptyAnswer
from longrun.core.data.gtfs import FeedSource, feed_gaps, read_feed_records
from longrun.core.data.jurisdictions import PLACE_COUNTY_SHARE, from_padus_row, from_tiger_row
from longrun.core.models.jurisdiction import Jurisdiction
from longrun.regions.freshness import BY_NAME, ages
from longrun.regions.state import graph_state, loaded_osm

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Callable

    from longrun.core.models.features import FeatureKind
    from longrun.core.models.geometry import BBox

WGS84 = 4326

#: Why a region has no cell-coverage layer, in the one place a build says so.
#:
#: **M13.4 corrected this text and gave it a test.** It read "bulk download needs an
#: account", which is false and was the last place in the tree still saying it after five
#: others were fixed. The page needs no credential; its CDN answers 403 to every non-browser
#: request. That makes the blocker an errand somebody can run rather than a gate they cannot
#: pass, which is a smaller claim and a more useful one - and since M13.4 the code the errand
#: feeds exists, so what is missing here is a file and nothing else.
#:
#: A constant rather than a literal because the wrong version of this sentence survived in
#: one place precisely by being a literal in a list.
FCC_ERRAND_REASON = (
    "fcc_bdc (no file named in the spec's `cell_coverage`, so plans read the FCC's public LTE "
    "map of May 2021 instead - ADR 0076; the current file is a browser download, see "
    "deploy/README.md)"
)

#: Step names, in the order scope 13 lists them — with one inversion, recorded in ADR 0025.
#:
#: §13 step 1 reads "fetch the extract; **compute the offline LTS score per way**; build the
#: graph", and step 2 is what loads OSM into PostGIS. Scoring per way in PostGIS therefore
#: depends on a step that comes after it, which the scope cannot have meant. `way_lts` runs
#: after `layers` because that is the only order in which it can run at all.
#:
#: `speed_surveys` (M18) sits between them: it needs `osm.ways` and the TIGER boundaries
#: that `layers` loads, and `way_lts` scores with what it writes (ADR 0053).
STEPS: tuple[str, ...] = (
    "osm_graph",
    "layers",
    "speed_surveys",
    "hpms",
    "way_lts",
    "terrain",
    "jurisdictions",
    "graph",
    "coverage_report",
)

#: What a step can end as. `blocked` is the one that earns its place: it means the step is
#: implemented and its input does not exist, which is a different thing from failing. `pending`
#: is a step that was done and is to run again: what a build that dies half way leaves.
STATUSES: tuple[str, ...] = ("done", "blocked", "failed", "skipped", "pending")


class RegionSpec(BaseModel):
    """What a region is, as a committed file rather than a set of command-line flags.

    Committed because scope 6.4 wants two plans comparable: a region built from a spec in
    version control can be rebuilt, and one built from whatever someone typed cannot.
    """

    name: str
    #: GeoJSON with the region's polygon. Everything spatial is derived from it.
    polygon: Path
    #: Pre-clipped OSM extract. Not derived, because clipping a state extract to a polygon
    #: is `deploy/graphhopper/scripts/clip_pbf.py`'s job and it is a separate 10-minute run.
    osm_extract: Path | None = None
    #: Where `osm_extract` is clipped from: one URL, or one a state for a region on a line.
    #: The build downloads and clips these when the extract is absent, or stale on a refresh.
    osm_sources: list[str] = Field(default_factory=list)
    #: West, south, east, north to clip to. The polygon's own box unless the spec says wider.
    osm_bbox: tuple[float, float, float, float] | None = None
    #: HUC4 watershed codes the region touches. Declared rather than derived: deriving them
    #: needs the Watershed Boundary Dataset, which is one more national download to answer
    #: a question a region author already knows the answer to.
    huc4: list[str] = Field(default_factory=list)
    #: Feed id -> local GTFS zip. Same reasoning: discovery needs a registry with a key.
    #: Each entry is a bare path or `{path, url, licence, licence_url, redistribution}`
    #: (M26.2): GTFS carries no licence of its own, so the terms are declared beside it.
    gtfs: dict[str, FeedSource] = Field(default_factory=dict)
    #: Two-digit state FIPS -> hand-downloaded FCC mobile coverage file (M13.4). Declared for
    #: a third reason, different from the two above: nothing can fetch it. The download page
    #: needs no credential and its CDN 403s every non-browser request, so the file arrives by
    #: hand and the spec is where a region records which hand-placed file it means. Empty is
    #: the normal state, and `cell_coverage` reports that absence rather than a zero.
    cell_coverage: dict[str, Path] = Field(default_factory=dict)
    #: The "Data as of" date the FCC download page prints beside the file. Recorded here
    #: because a manual download has nowhere else to put it: the file's own name and mtime
    #: say when somebody fetched it, and scope 6.4 wants the date the carriers filed.
    cell_coverage_vintage: str | None = None
    #: Endpoint pairs `verify_lts_routing.py` routes between, as `{name, from: [lat, lon],
    #: to: [lat, lon]}`. Committed with the region because the question "does the LTS term
    #: move a route *here*" is about the city, not about the script: the four pairs that script
    #: hard-coded are Bay Area streets, and asking them of the Ozarks would answer nothing.
    #: Empty is legitimate — a region nobody has chosen pairs for reports that rather than
    #: being verified against somewhere else.
    verify_pairs: list[dict[str, Any]] = Field(default_factory=list)
    #: Where national downloads are cached.
    downloads: Path = Path("data/national")

    @classmethod
    def load(cls, path: Path) -> RegionSpec:
        import yaml

        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        # Paths in a spec are relative to the spec, so a region file can be moved with its
        # data and a build run from any working directory.
        root = path.parent
        for key in ("polygon", "osm_extract", "downloads"):
            if raw.get(key):
                raw[key] = _resolve(root, raw[key])
        raw["gtfs"] = {k: _feed_source(root, v) for k, v in (raw.get("gtfs") or {}).items()}
        raw["cell_coverage"] = {
            str(k): _resolve(root, v) for k, v in (raw.get("cell_coverage") or {}).items()
        }
        return cls.model_validate(raw)

    def shape(self) -> Any:
        """The region polygon, in WGS84."""
        import geopandas as gpd

        frame = gpd.read_file(self.polygon)
        if frame.crs is not None and frame.crs.to_epsg() != 4326:
            frame = frame.to_crs(epsg=4326)
        return frame.union_all()

    def bounds(self) -> tuple[float, float, float, float]:
        """The polygon's west, south, east, north - what every bbox-sliced source is asked."""
        west, south, east, north = (float(v) for v in self.shape().bounds)
        return (west, south, east, north)


def _feed_source(root: Path, value: Any) -> dict[str, Any]:
    """A spec's GTFS entry as `FeedSource` fields: a bare path, or a mapping with one."""
    entry = {"path": value} if isinstance(value, str | Path) else dict(value)
    entry["path"] = _resolve(root, entry["path"])
    return entry


def _resolve(root: Path, value: str | Path) -> Path:
    """A spec path, relative to the spec, wherever the build is run from.

    One that existed from the current folder was taken from there: a build run from a copy of
    `deploy/` two folders below a checkout fetched its feeds over that checkout's (results/89).
    """
    return (root / value).resolve()


class StepRecord(BaseModel):
    """One step's outcome, as the manifest stores it."""

    status: str = "skipped"
    detail: str = ""
    elapsed_s: float = 0.0
    at: str = ""
    counts: dict[str, int] = Field(default_factory=dict)
    #: The extract whose streets this step read, for a step whose result does not say.
    built_from: str | None = None
    #: What a finished step did not take, or took and doubts. The build prints each, and
    #: `region-status` reads them back from here.
    warnings: list[str] = Field(default_factory=list)

    @property
    def complete(self) -> bool:
        """Whether a resumed build may pass over this step.

        `blocked` counts as complete on purpose: re-running a step whose input does not
        exist re-discovers that it does not exist, at the cost of the whole build's
        progress. `--force` is how you re-ask.
        """
        return self.status in ("done", "blocked")

    @property
    def done(self) -> bool:
        return self.status == "done"


class BuildManifest(BaseModel):
    """The record a partial build resumes from, and the region's own provenance."""

    region: str
    spec: str = ""
    started_at: str = ""
    updated_at: str = ""
    steps: dict[str, StepRecord] = Field(default_factory=dict)

    @classmethod
    def load_or_new(cls, path: Path, region: str, spec: Path) -> BuildManifest:
        if path.exists():
            try:
                return cls.model_validate_json(path.read_text(encoding="utf-8"))
            except ValueError:
                pass
        return cls(region=region, spec=str(spec), started_at=_now())

    def save(self, path: Path) -> None:
        self.updated_at = _now()
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_name(f"{path.name}.part")
        partial.write_text(self.model_dump_json(indent=2) + "\n", encoding="utf-8")
        partial.replace(path)

    def record(self, step: str, record: StepRecord) -> None:
        record.at = _now()
        self.steps[step] = record

    @property
    def complete(self) -> bool:
        return all(self.steps.get(step, StepRecord()).complete for step in STEPS)


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


@dataclass
class BuildContext:
    """Everything the steps share. Not a `ScorerContext`: a build writes, a plan reads."""

    spec: RegionSpec
    connection: Any
    manifest: BuildManifest
    manifest_path: Path
    force: bool = False
    log: Callable[[str], None] = print
    #: Sources being renewed (ADR 0088), as `regions.freshness` names them. Empty for a build,
    #: which loads every source from what is on disk.
    refresh: frozenset[str] = frozenset()
    #: States the region touches, filled by the layers step and read by jurisdictions.
    states: list[str] = field(default_factory=list)
    #: Whether every source was loaded when this build began. None asks the manifest.
    whole: bool | None = None

    def wants(self, source: str) -> bool:
        """Whether `step_layers` should load a source: all of them, unless this is a refresh
        of others over a layers step that already finished."""
        before = self.manifest.steps.get("layers")
        whole = before is not None and before.status == "done"
        whole = whole if self.whole is None else self.whole
        return not self.refresh or not whole or source in self.refresh


# --- the five steps ---------------------------------------------------------


#: Steps whose answer depends on the extract existing: `layers` loads `osm.ways` from it, and
#: the rest read `osm.ways`. Re-run when the extract arrives after a build that lacked it.
_READS_THE_EXTRACT = (
    "layers",
    "speed_surveys",
    "hpms",
    "way_lts",
    "graph",
    "coverage_report",
)


def step_osm_graph(ctx: BuildContext) -> StepRecord:
    """§13 step 1: the extract, fetched and clipped when it is not here (ADR 0088).

    The LTS score and the graph read it later, in `way_lts` and `graph`.
    """
    from longrun.regions.inputs import fetch_extract

    extract = ctx.spec.osm_extract
    fetch_extract(ctx.spec, refresh="osm" in ctx.refresh, log=ctx.log)
    if extract is None or not extract.exists():
        return StepRecord(
            status="blocked",
            detail=(
                f"no OSM extract at {extract or '(unset)'}; clip one with "
                f"deploy/graphhopper/scripts/clip_pbf.py"
            ),
        )
    size_mb = extract.stat().st_size / 1e6
    before = ctx.manifest.steps.get("osm_graph")
    if before is not None and before.status == "blocked":
        # The extract has arrived since a build that ran without it. Every step that reads
        # it, or the `osm.ways` loaded from it, finished on its absence - `layers` as done,
        # the rest as blocked - and a resumed build counts both as complete, so without this
        # it skips them and the region stays a region with no streets. Found building Kansas
        # City in M27, where the first build ran while the extract was downloading.
        stale = [step for step in _READS_THE_EXTRACT if ctx.manifest.steps.pop(step, None)]
        if stale:
            ctx.log(f"  the extract is new since the last build; re-running {', '.join(stale)}")
    return StepRecord(
        status="done",
        detail=f"{extract.name}, {size_mb:.0f} MB",
    )


def step_layers(ctx: BuildContext) -> StepRecord:
    """§13 step 2: every vector source, into PostGIS.

    Order matters once: TIGER's national state file has to land before the states the
    region touches can be derived, and the *places* file is published per state. So this
    step loads states, asks the question, then loads the rest.
    """
    from longrun.core.data.national import (
        TIGER,
        TIGER_LEVELS,
        TIGER_YEAR,
        load_nhd,
        load_tiger,
        newest_tiger_year,
    )
    from longrun.regions.inputs import fetch_feeds

    before = ctx.manifest.steps.get("layers")
    counts: dict[str, int] = dict(before.counts) if before and ctx.refresh else {}
    blocked: list[str] = []
    notes: list[str] = []

    if not ctx.wants("osm"):
        pass
    elif ctx.spec.osm_extract and ctx.spec.osm_extract.exists():
        from longrun.core.data.osm import load_extract

        report = load_extract(ctx.spec.osm_extract, ctx.connection, region=ctx.spec.name)
        counts.update(report.counts)
        ctx.log(f"  osm: {report.total:,} feature(s), vintage {report.vintage}")
    else:
        blocked.append("osm (no extract)")

    if (ctx.wants("osm") or ctx.wants("tidal_areas")) and (
        ctx.spec.osm_extract and ctx.spec.osm_extract.exists()
    ):
        from longrun.core.data.tidal_areas import load_tidal_areas

        tidal = load_tidal_areas(ctx.spec.osm_extract, ctx.connection, region=ctx.spec.name)
        counts["tidal_areas"] = tidal.total
        ctx.log(f"  tidal areas: {tidal.line()}")

    if (ctx.wants("osm") or ctx.wants("water_areas")) and (
        ctx.spec.osm_extract and ctx.spec.osm_extract.exists()
    ):
        from longrun.core.data.water_areas import load_water_areas

        water = load_water_areas(ctx.spec.osm_extract, ctx.connection, region=ctx.spec.name)
        counts["water_areas"] = water.total
        ctx.log(f"  open water: {water.line()}")

    year = newest_tiger_year(datetime.now(UTC).year) if "tiger" in ctx.refresh else str(TIGER_YEAR)

    def touched() -> list[str]:
        ctx.states = states_touching(ctx)
        ctx.log(f"  states touched: {', '.join(ctx.states) or 'none'}")
        return ctx.states

    if ctx.wants("tiger"):
        boundaries = load_tiger(
            ctx.connection,
            ctx.spec.name,
            touched,
            into=ctx.spec.downloads,
            year=year,
            refresh="tiger" in ctx.refresh,
        )
        for level in TIGER_LEVELS:
            loaded = [n for name, n in boundaries.items() if name.startswith(f"{level}:")]
            if loaded:
                counts[f"tiger_{level}"] = sum(loaded)
    else:
        touched()

    def load(count: str, loader: Callable[[], int]) -> None:
        """Count what a source loaded, or say it answered nothing and leave what it had."""
        try:
            counts[count] = loader()
        except EmptyAnswer as exc:
            ctx.connection.rollback()
            counts.pop(count, None)
            blocked.append(f"{count.replace('_', ' ')} ({exc}; what was loaded before stays)")

    if ctx.spec.huc4 and not ctx.wants("nhd"):
        pass
    elif ctx.spec.huc4:
        load(
            "nhd_flowlines",
            lambda: sum(
                load_nhd(
                    ctx.connection,
                    ctx.spec.name,
                    ctx.spec.huc4,
                    into=ctx.spec.downloads,
                    bounds=ctx.spec.bounds(),
                    refresh="nhd" in ctx.refresh,
                ).values()
            ),
        )
    else:
        blocked.append("nhd (no huc4 in the spec)")

    from longrun.core.data.gtfs import drop_feeds, load_gtfs, usable_feeds

    # A feed that is not a zip is named and skipped, and the rest still load (M26.1).
    feeds: dict[str, Path] = {}
    refused: list[str] = []
    if ctx.wants("gtfs"):
        blocked.extend(fetch_feeds(ctx.spec, refresh="gtfs" in ctx.refresh, log=ctx.log))
        feeds, refused = usable_feeds({name: feed.path for name, feed in ctx.spec.gtfs.items()})
        blocked.extend(refused)
        if dropped := drop_feeds(ctx.connection, ctx.spec.name, ctx.spec.gtfs):
            notes.append(f"gtfs {', '.join(dropped)}: not in the spec any more, removed")
    if feeds:
        counts["gtfs_stops"] = sum(
            load_gtfs(
                ctx.connection, ctx.spec.name, feeds, sources=ctx.spec.gtfs, log=ctx.log
            ).values()
        )
    elif not ctx.spec.gtfs:
        blocked.append("gtfs (no feeds in the spec)")

    from longrun.core.models.geometry import BBox

    west, south, east, north = ctx.spec.bounds()
    box = BBox(min_lon=west, min_lat=south, max_lon=east, max_lat=north)
    if ctx.wants("padus"):
        load("padus_units", lambda: _load_parks(ctx, box))

    # `duckdb` is in the `ingest` extra, and Overture is the one source only it can read.
    try:
        from longrun.core.data.overture import load_buildings

        if ctx.wants("buildings"):

            def footprints() -> int:
                buildings = load_buildings(ctx.connection, ctx.spec.name, box)
                ctx.log(f"  overture: {buildings.count:,} building(s)")
                notes.append(buildings.licence_line())
                return buildings.count

            load("buildings", footprints)
    except ImportError as exc:
        blocked.append(f"overture ({exc}; `uv sync --extra ingest`)")

    if ctx.spec.cell_coverage:
        from longrun.core.data.national import load_fcc_bdc

        counts["fcc_cell_coverage"] = sum(
            load_fcc_bdc(
                ctx.connection,
                ctx.spec.name,
                ctx.spec.cell_coverage,
                vintage=ctx.spec.cell_coverage_vintage,
            ).values()
        )
    else:
        blocked.append(FCC_ERRAND_REASON)

    from longrun.core.data.places import load_places

    # Overture's shops, cafes and clinics, one bounding-box read over S3 (ADR 0078). A
    # refusal is a named line like the rest: services still answer from OSM without it.
    if ctx.wants("places"):
        try:
            load("overture_places", lambda: load_places(ctx.connection, ctx.spec.name, box))
        except Exception as exc:  # noqa: BLE001 - S3 down is one layer short, not no region
            ctx.connection.rollback()
            blocked.append(f"overture places ({type(exc).__name__}: could not be read)")

    # Named individually rather than as "some layers missing": a region missing buildings and
    # a region missing cell coverage support different plans, and the coverage report has to
    # say which. HPMS is not here: it is conflated in the `hpms` step, which reports itself.
    assert TIGER  # the spec is what the loaders write against; keep the import honest
    return StepRecord(
        status="done" if counts else "blocked",
        detail="; ".join(
            ["not loaded: " + "; ".join(blocked) if blocked else "all sources loaded", *notes]
        ),
        counts=counts,
    )


def _load_parks(ctx: BuildContext, box: BBox) -> int:
    """PAD-US over a region, or the parks it has where the service is down.

    A region with no parks yet has nothing to keep, and is not built without them: nothing would
    say so of a run through one.
    """
    from longrun.core.data.padus import load_padus

    try:
        return load_padus(ctx.connection, ctx.spec.name, box)
    except EmptyAnswer:
        raise
    except (RuntimeError, ValueError) as exc:
        ctx.connection.rollback()
        with ctx.connection.cursor() as cursor:
            cursor.execute("SELECT to_regclass('padus.units') IS NOT NULL")
            held = cursor.fetchone()[0]
            if held:
                cursor.execute(
                    "SELECT EXISTS (SELECT 1 FROM padus.units"
                    " WHERE geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326))",
                    (box.min_lon, box.min_lat, box.max_lon, box.max_lat),
                )
                held = cursor.fetchone()[0]
        if not held:
            raise
        raise EmptyAnswer(str(exc)) from exc


def step_speed_surveys(ctx: BuildContext) -> StepRecord:
    """M18: speed surveys merged onto the ways they measured, before `way_lts` scores them.

    At build and never at plan time, because LTS is computed once and the router's graph is
    built from it (ADR 0025, 0053): a survey read at plan time would move the scorer's level
    and not the graph's. The jurisdictions asked are `jurisdictions_for("speed_survey")`'s,
    the same rule a plan would use, narrowed to those an adapter claims - so a region with
    no survey adapter asks nobody and spends nothing.

    `blocked` until something claims one, which is every region until M21. A merge that
    changed anything clears `way_lts`'s record, so the same build rescores with it.
    """
    from datetime import UTC
    from datetime import datetime as clock

    from longrun.adapters.registry import build_registry
    from longrun.core.data.cache import SqliteCache
    from longrun.core.data.jurisdictions import JurisdictionScan, jurisdictions_for
    from longrun.core.models.context import Budget
    from longrun.regions import speed_surveys

    asked = jurisdictions_for("speed_survey", JurisdictionScan(jurisdictions=jurisdictions_in(ctx)))
    with SqliteCache() as cache:
        registry = build_registry(
            cache, Budget(), offline=False, max_jurisdictions=None, max_fetches=None
        )
        claimed = [j for j in asked if registry.adapters_for("speed_survey", j)]
        if not claimed:
            return StepRecord(
                status="blocked",
                detail=(
                    f"no speed-survey adapter claims any of {len(asked)} jurisdiction(s); "
                    "nothing to merge"
                ),
                counts={"asked": len(asked)},
            )
        found = registry.fetch("speed_survey", claimed, ctx.spec.shape(), clock.now(UTC).date())

    report = speed_surveys.compute(
        ctx.connection, region=ctx.spec.name, surveys=found.features, log=ctx.log
    )
    if report.changed and ctx.manifest.steps.pop("way_lts", None) is not None:
        ctx.log("  way_lts will rescore: the surveys it was scored with have changed")
    unanswered = sum(1 for answer in found.answers if not answer.checked)
    silent = f"; {unanswered} claimed jurisdiction(s) did not answer" if unanswered else ""
    return StepRecord(
        status="done",
        detail=report.summary() + silent,
        counts={
            "asked": len(asked),
            "claimed": len(claimed),
            "unanswered": unanswered,
            "surveys": report.surveys,
            "usable": report.usable,
            "merged": report.merged,
        },
    )


def step_hpms(ctx: BuildContext) -> StepRecord:
    """M31: HPMS volumes conflated onto ways, before `way_lts` scores them (ADR 0012, amended).

    At build for the reason speed surveys are (ADR 0025, 0053): a volume moves a way's level,
    and the graph is built from the level. Each state the region touches is asked for its
    newest `HPMS_FULL_<ST>_<year>` service that answers without a token; sections are cached
    under `data/national/hpms`, so a rebuild reads disk. A conflation that changed anything
    clears `way_lts`'s record, so the same build rescores with it.
    """
    import httpx

    from longrun.regions import hpms

    if not _table_exists(ctx, "osm", "ways"):
        return StepRecord(status="blocked", detail="no osm.ways to conflate volumes onto")
    states = states_touching(ctx)
    if not states:
        return StepRecord(status="blocked", detail="no TIGER state loaded to ask HPMS by")

    def probe(url: str) -> dict[str, Any]:
        response = httpx.get(url, timeout=60)
        if response.status_code >= 500:
            response.raise_for_status()
        return dict(response.json())

    def get(url: str, params: dict[str, str]) -> dict[str, Any]:
        from longrun.core.data.national import get_json

        return dict(get_json(url, params, timeout_s=180))

    west, south, east, north = (float(v) for v in ctx.spec.shape().bounds)
    bounds = (west, south, east, north)
    sections: dict[str, tuple[int, list[hpms.Section]]] = {}
    unanswered: list[str] = []
    try:
        for fips in states:
            usps = hpms.USPS.get(fips)
            year = hpms.newest_year(usps, probe) if usps else None
            if usps is None or year is None:
                unanswered.append(usps or fips)
                continue
            found = hpms.cached_sections(
                usps,
                year,
                bounds,
                root=ctx.spec.downloads / "hpms",
                get=get,
                refresh="hpms" in ctx.refresh,
            )
            ctx.log(f"  hpms {usps} {year}: {len(found):,} section(s) with a volume")
            sections[usps] = (year, found)
    except (httpx.HTTPError, RuntimeError, ValueError) as exc:
        # `RuntimeError` is `get_json`'s, once it has asked as often as it will.
        return StepRecord(status="failed", detail=f"HPMS did not answer: {exc}")
    if not sections:
        return StepRecord(
            status="blocked",
            detail=f"no HPMS service answered without a token for {', '.join(unanswered)}",
        )

    report, changed = hpms.compute(
        ctx.connection,
        region=ctx.spec.name,
        region_wkt=ctx.spec.shape().wkt,
        sections=sections,
        as_of=hpms.sections_fetched_at(
            {state: year for state, (year, _) in sections.items()},
            bounds,
            root=ctx.spec.downloads / "hpms",
        ),
        log=ctx.log,
    )
    if changed and ctx.manifest.steps.pop("way_lts", None) is not None:
        ctx.log("  way_lts will rescore: the volumes it was scored with have changed")
    silent = f"; no service for {', '.join(unanswered)}" if unanswered else ""
    rate = report.match_rate
    return StepRecord(
        status="done",
        detail=report.summary() + silent,
        counts={
            "sections": report.sections,
            "matched": report.matched,
            "measured": report.measured,
            "measured_matched": report.measured_matched,
            "match_rate_pct": round(rate * 100) if rate is not None else -1,
            "posted": report.posted,
        },
        warnings=report.warnings,
    )


def step_way_lts(ctx: BuildContext) -> StepRecord:
    """§13 step 1's middle clause: the offline LTS score per way, into `osm_lts.way_lts`.

    Split out as its own step rather than folded into `osm_graph` because the two have
    different inputs and different failure modes: `osm_graph` needs a `.pbf` on disk and
    `way_lts` needs `osm.ways` loaded, which is step 2. A build with no extract should report
    one blocked step, not two.
    """
    from longrun.core.data.osm import extract_vintage
    from longrun.regions import lts as lts_table

    extract = ctx.spec.osm_extract
    if extract is None or not extract.exists():
        return StepRecord(
            status="blocked",
            detail=f"no OSM extract at {extract or '(unset)'}; nothing to pin a vintage to",
        )

    report = lts_table.compute(
        ctx.connection,
        region=ctx.spec.name,
        extract_vintage=extract_vintage(extract),
        region_wkt=ctx.spec.shape().wkt,
        force=ctx.force,
        log=ctx.log,
    )
    return StepRecord(
        status="done",
        detail=report.summary(),
        counts={
            "covered": report.covered,
            "scored": report.scored,
            "not_highway": report.not_highway,
            "with_aadt": report.with_aadt,
            **{f"lts{level}": report.levels[level] for level in (1, 2, 3, 4)},
        },
    )


def step_terrain(ctx: BuildContext) -> StepRecord:
    """§13 step 3: terrain and canopy for the DSM, staged on this machine (ADR 0089).

    Until ADR 0089 this step named the 3DEP tiles a region needed, said they were read over
    `/vsicurl/` at plan time (ADR 0007), and checked nothing. Canopy was never read at all by a
    plan, and one-metre lidar had no reader. Now the region's piece of all three is fetched
    once, so a tile that does not resolve fails here rather than mid-plan.

    SVF is per corridor on first use, which §13 step 3 says in its own parenthesis.
    """
    from longrun.core.data.rasters import terrain_root
    from longrun.regions.terrain import stage_region

    index = stage_region(
        ctx.spec.name,
        ctx.spec.bounds(),
        root=terrain_root(),
        force=ctx.force or "terrain" in ctx.refresh,
        log=ctx.log,
    )
    layers = index["layers"]
    parts = [
        f"{name} {entry['size_mb']:,.0f} MB at {entry['resolution_m']:g} m ({entry['vintage']})"
        if entry["files"]
        else f"{name}: none published over this region"
        for name, entry in layers.items()
    ]
    return StepRecord(
        status="done",
        detail=f"staged in {terrain_root() / ctx.spec.name}: " + "; ".join(parts),
        counts={
            **{f"{name}_tiles": len(entry["tiles"]) for name, entry in layers.items()},
            **{f"{name}_mb": round(entry["size_mb"]) for name, entry in layers.items()},
        },
    )


def step_jurisdictions(ctx: BuildContext) -> StepRecord:
    """§13 step 4: which jurisdictions the region crosses, and which have an adapter.

    Both halves of the question are census boundaries *and park agencies* — §13 names both
    and this step only ever asked TIGER, so a region could cross Yosemite and report three
    counties. The PAD-US half arrived in M4 along with something to look the agencies up in.

    The coverage report names the ones without an adapter (`uncovered_lines`).
    """
    found = jurisdictions_in(ctx)
    by_level: dict[str, int] = {}
    for record in found:
        by_level[record.level] = by_level.get(record.level, 0) + 1
    names = ", ".join(f"{count} {level}" for level, count in sorted(by_level.items()))

    covered, by_tier = adapter_coverage(found)
    keyless = keyless_coverage(covered)
    counts = dict(by_level)
    counts["with_adapter"] = len(covered)
    counts["key_missing"] = len(keyless)
    counts["own_roads"] = own = own_roads_coverage(covered)
    for tier, n in sorted(by_tier.items()):
        counts[f"tier_{tier}"] = n
    # The other three kinds, prefixed so the closure counts every existing build manifest
    # carries keep their names. Each kind is asked of the jurisdictions its scorer asks.
    for kind in ("trail_status", "access_hours", "speed_survey"):
        asked = [j for j in found if (j.source == "tiger") == (kind == "speed_survey")]
        kind_covered, kind_tiers = adapter_coverage(asked, kind)
        counts[f"{kind}.with_adapter"] = len(kind_covered)
        for tier, n in sorted(kind_tiers.items()):
            counts[f"{kind}.tier_{tier}"] = n

    tiers = ", ".join(f"{n} at tier {tier}" for tier, n in sorted(by_tier.items()))
    waiting = f"; {len(keyless)} of those wait on a key that is not set" if keyless else ""
    adapters = (
        f"{len(covered)} of {len(found)} have a closure adapter ({tiers}){waiting}; "
        f"{own} of them for their own roads"
        if covered
        else f"no closure adapter for any of {len(found)}"
    )
    return StepRecord(
        status="done" if found else "blocked",
        detail=f"{names or 'nothing'} crossed; {adapters}",
        counts=counts,
    )


def adapter_coverage(
    jurisdictions: list[Jurisdiction],
    kind: FeatureKind = "closures",
) -> tuple[list[Jurisdiction], dict[int, int]]:
    """Which jurisdictions have an adapter for a kind, and at what tier (§13 step 4).

    Closures only until M17, which left a region build silent about trail status, access
    hours and speed surveys whatever was registered for them.

    The half of step 4 that has said "the registry is M4" since M3. It asks the registry
    through `adapters_for`, which performs no fetch and spends no budget - a region build has
    no corridor, no date and no `ScorerContext` to spend one from.

    Imported inside the function so `regions/` does not pay for entry-point scanning on a
    build that stops in step 1, and so a third-party adapter that will not import cannot
    break a region build that never asked for one. `discover()` reports rather than raises.
    """
    from longrun.adapters.registry import AdapterRegistry
    from longrun.core.data.cache import SqliteCache
    from longrun.core.models.context import Budget

    with SqliteCache() as cache:
        registry = AdapterRegistry(cache, Budget(), offline=True)
        covered: list[Jurisdiction] = []
        by_tier: dict[int, int] = {}
        for jurisdiction in jurisdictions:
            infos = registry.adapters_for(kind, jurisdiction)
            if not infos:
                continue
            covered.append(jurisdiction)
            best = min(int(i.tier) for i in infos)
            by_tier[best] = by_tier.get(best, 0) + 1
    return covered, by_tier


def keyless_coverage(
    covered: list[Jurisdiction], kind: FeatureKind = "closures"
) -> list[Jurisdiction]:
    """The covered jurisdictions whose every best-tier claimant needs a key that is not set.

    A Bay Area build covers 164 of 187 jurisdictions through 511 SF Bay's county claims,
    and none of them can be asked without `LONGRUN_511SF_API_KEY`. Reporting 164 without
    saying so is the inflation the WZDx survey refused ten keyed feeds to avoid.
    """
    from longrun.adapters.registry import AdapterRegistry
    from longrun.core.data.cache import SqliteCache
    from longrun.core.models.context import Budget

    out: list[Jurisdiction] = []
    with SqliteCache() as cache:
        registry = AdapterRegistry(cache, Budget(), offline=True)
        for jurisdiction in covered:
            infos = registry.adapters_for(kind, jurisdiction)
            best = min((int(i.tier) for i in infos), default=None)
            if best is not None and not any(i.key_present for i in infos if int(i.tier) == best):
                out.append(jurisdiction)
    return out


def own_roads_coverage(covered: list[Jurisdiction]) -> int:
    """How many have a source for the closures of their own roads that can be asked. A state's
    feed covers every town in it and holds the state's roads, so check 6 passes over none of the
    others, and one with no key set is read by nobody."""
    from longrun.adapters.registry import AdapterRegistry
    from longrun.core.data.cache import SqliteCache
    from longrun.core.models.context import Budget

    with SqliteCache() as cache:
        registry = AdapterRegistry(cache, Budget(), offline=True)
        return sum(
            any(i.own_roads and i.key_present for i in registry.adapters_for("closures", j))
            for j in covered
        )


def record_elevation(
    connection: Any, region: str, vintage: str | None, *, sidewalks: bool = False
) -> None:
    """The ground a region's graph has its slopes from, where `pin_region` finds it.

    A route drawn with a hills term depends on it, so it is part of what a recorded route is
    keyed on, and a graph rebuilt over newer ground does not answer with the old one's routes.
    So is whether it knows which roads have no sidewalk: what a graph holds is kept under its
    name, and one rebuilt from the same streets would be remembered as not knowing (ADR 0133).
    """
    from longrun.core.data.postgis import GRAPH_SCHEMA

    with connection.cursor() as cursor:
        cursor.execute(
            "DELETE FROM meta.layer_vintage WHERE layer_schema = %s AND region = %s",
            (GRAPH_SCHEMA, region),
        )
        if vintage is not None:
            cursor.execute(
                "INSERT INTO meta.layer_vintage (layer_schema, source, region, vintage) "
                "VALUES (%s, 'elevation', %s, %s)",
                (GRAPH_SCHEMA, region, vintage),
            )
        if sidewalks:
            cursor.execute(
                "INSERT INTO meta.layer_vintage (layer_schema, source, region, vintage) "
                "VALUES (%s, 'sidewalks', %s, 'sidewalks')",
                (GRAPH_SCHEMA, region),
            )
    connection.commit()


def step_graph(ctx: BuildContext) -> StepRecord:
    """§13 step 1's last clause: the routing graph, built from the levels `way_lts` wrote.

    `blocked`, with the one thing to supply, when there is no registry entry, JDK, jar or
    wrapper; `failed` when the importer ran and left no graph. A graph already built from the same
    extract, rules, surveys, volumes and ground is kept. One nothing recorded - built by hand,
    before ADR 0088 - is kept too unless the build is forced or refreshed: it may be serving, and
    what it is of cannot be told from here.
    """
    from longrun.core.data.rasters import terrain_root
    from longrun.regions import lts as lts_table
    from longrun.regions import routers
    from longrun.regions.graphhopper import (
        ImportFailed,
        LaunchError,
        build_graph,
        graph_elevation,
        graph_identity,
        graph_location,
        holds_sidewalks,
        is_finished,
        lacking,
        require_importer,
        settle,
        tagged_as,
        wants_ground,
    )
    from longrun.regions.state import levels_behind
    from longrun.regions.tags import tag_extract
    from longrun.regions.terrain import graph_ground

    entry = routers.load_registry(routers.REGISTRY_PATH).get(ctx.spec.name)
    if entry is None:
        return StepRecord(
            status="blocked", detail=f"{ctx.spec.name} has no entry in {routers.REGISTRY_PATH}"
        )
    extract = ctx.spec.osm_extract
    identity = lts_table.recorded_vintage(ctx.connection, ctx.spec.name)
    if extract is None or not extract.exists() or identity is None:
        return StepRecord(status="blocked", detail="no scored extract to build a graph from")
    if behind := levels_behind(ctx.spec, ctx.connection):
        # Streets of one day with another day's levels: a new street would have none.
        return StepRecord(status="failed", detail=f"{behind}; run the way_lts step first")
    if not entry.config_path.exists():
        return StepRecord(
            status="blocked",
            detail=f"no {entry.config_path}; run `longrun region-config` for this region",
        )
    graph = graph_location(entry.config_path)
    settle(graph)
    ground = None
    if wants_ground(entry.config_path):
        ground = graph_ground(
            ctx.spec.name,
            ctx.spec.osm_bbox or ctx.spec.bounds(),
            root=terrain_root(),
            force=ctx.force or "terrain" in ctx.refresh,
            log=ctx.log,
        )
    elevation = ground[1] if ground else None
    held = graph_identity(graph)
    # A refresh that got no further than asking for the graph is still asking.
    before = ctx.manifest.steps.get("graph")
    asked = ctx.refresh or (before is not None and before.status in ("pending", "failed"))
    if is_finished(graph) and not ctx.force:
        same = held == identity and graph_elevation(graph) == elevation
        if same and not lacking(graph, entry.config_path):
            # Again, because a build can die between the graph and this.
            walks = holds_sidewalks(graph)
            record_elevation(ctx.connection, ctx.spec.name, elevation, sidewalks=walks)
            return StepRecord(status="done", detail=f"{graph} is already built from {identity}")
        if held is None and not asked:
            return StepRecord(
                status="done",
                detail=f"{graph} exists and records no source, so it was left; --force rebuilds it",
            )
    try:
        java = require_importer()
        levels = lts_table.lookup(ctx.connection)
        # Nothing below reads the database for up to half an hour, and a transaction left open
        # that long keeps every other region's load waiting on the table it read.
        ctx.connection.rollback()
        named = tagged_as(Path(entry.pbf))
        named.unlink(missing_ok=True)
        tagged = tag_extract(extract, Path(entry.pbf), levels, log=ctx.log)
        named.write_text(identity + "\n", encoding="utf-8")
        build_graph(entry, identity, java=java, ground=ground)
    except ImportFailed as exc:
        return StepRecord(status="failed", detail=str(exc))
    except LaunchError as exc:
        return StepRecord(status="blocked", detail=str(exc))
    walks = holds_sidewalks(graph)
    record_elevation(ctx.connection, ctx.spec.name, elevation, sidewalks=walks)
    size_mb = sum(f.stat().st_size for f in graph.rglob("*") if f.is_file()) / 1e6
    return StepRecord(
        status="done",
        detail=(
            f"{graph}, {size_mb:.0f} MB, from {identity}"
            f"{f' over {elevation}' if elevation else ', without elevation'}. "
            f"Serve it, or restart its server to read it: `longrun router-serve {ctx.spec.name}`"
        ),
        counts={
            "graph_mb": round(size_mb),
            "roads": tagged.roads,
            "roads_unscored": tagged.missing,
            "roads_no_sidewalk": tagged.no_sidewalk,
        },
    )


def step_coverage_report(ctx: BuildContext) -> StepRecord:
    """§13 step 5: which layers loaded, at what vintage, and what is missing."""
    lines = coverage_report(ctx)
    for line in lines:
        ctx.log(f"  {line}")
    return StepRecord(status="done", detail="; ".join(lines))


STEP_FUNCTIONS: dict[str, Callable[[BuildContext], StepRecord]] = {
    "osm_graph": step_osm_graph,
    "layers": step_layers,
    "speed_surveys": step_speed_surveys,
    "hpms": step_hpms,
    "way_lts": step_way_lts,
    "terrain": step_terrain,
    "jurisdictions": step_jurisdictions,
    "graph": step_graph,
    "coverage_report": step_coverage_report,
}


# --- queries the steps share ------------------------------------------------


def states_touching(ctx: BuildContext) -> list[str]:
    """FIPS codes of the states the region polygon meets, from the loaded TIGER states."""
    with ctx.connection.cursor() as cursor:
        cursor.execute(
            "SELECT DISTINCT geoid FROM tiger.boundaries "
            "WHERE level = 'state' AND ST_Intersects(geom, ST_GeomFromText(%s, 4326)) "
            "ORDER BY geoid",
            (ctx.spec.shape().wkt,),
        )
        return [row[0] for row in cursor.fetchall()]


def jurisdictions_in(ctx: BuildContext) -> list[Jurisdiction]:
    """Every jurisdiction the region meets: census boundaries and park agencies.

    The SQL stays here rather than moving to `core/data/jurisdictions.py`, because a region
    polygon is not a route and cannot be asked with `lines_crossing`. What is shared is the
    *vocabulary*: both callers build their records through `from_tiger_row` and
    `from_padus_row`, so an id minted here and an id minted by a scorer are the same string
    for the same ground. That is the whole of what stops them drifting.
    """
    polygon = ctx.spec.shape().wkt
    found: dict[str, Jurisdiction] = {}

    # A place's counties, by the same area-share rule `core.data.jurisdictions` applies to a
    # route, so a county adapter covers the cities inside it in a region's coverage count
    # exactly as it does in a plan. `statefp` in the join is an index hint, not a rule: a
    # place never crosses a state line.
    counties: dict[str, list[str]] = {}
    with ctx.connection.cursor() as cursor:
        cursor.execute(
            "SELECT p.geoid, c.geoid FROM tiger.boundaries p "
            "JOIN tiger.boundaries c ON c.level = 'county' AND c.statefp = p.statefp "
            "AND ST_Intersects(p.geom, c.geom) "
            "WHERE p.level = 'place' AND ST_Intersects(p.geom, ST_GeomFromText(%s, 4326)) "
            "AND ST_Area(ST_Intersection(p.geom, c.geom)) >= %s * ST_Area(p.geom)",
            (polygon, PLACE_COUNTY_SHARE),
        )
        for place, county in cursor.fetchall():
            counties.setdefault(place, []).append(county)

    with ctx.connection.cursor() as cursor:
        cursor.execute(
            "SELECT level, geoid, name, statefp FROM tiger.boundaries "
            "WHERE ST_Intersects(geom, ST_GeomFromText(%s, 4326)) "
            "ORDER BY level, name",
            (polygon,),
        )
        for level, geoid, name, statefp in cursor.fetchall():
            inside = tuple(sorted(counties.get(geoid, []))) if level == "place" else ()
            record = from_tiger_row(level, geoid, name or geoid, statefp, inside)
            found.setdefault(record.id, record)

    states = sorted(j.id.rsplit(":", 1)[-1] for j in found.values() if j.level == "state")
    only_state = states[0] if len(states) == 1 else None

    if _table_exists(ctx, "padus", "units"):
        # A table no region has been loaded into since ADR 0121 has no managers' names, and its
        # city parks are a class: no adapter claims them, which is what a plan would find too.
        manager = "manager" if _has_column(ctx, "padus", "units", "manager") else "NULL::text"
        # The state a park is in, as `core.data.jurisdictions` finds it: from the ground, by the
        # counties it meets, and only where that is one state.
        state = (
            "COALESCE(%s, (SELECT CASE WHEN count(DISTINCT c.statefp) = 1 "
            "THEN min(c.statefp) END FROM tiger.boundaries c "
            "WHERE c.level = 'county' AND ST_Intersects(c.geom, u.geom)))"
        )
        with ctx.connection.cursor() as cursor:
            cursor.execute(
                f"SELECT DISTINCT agency, agency_type, {manager}, {state} FROM padus.units u "
                "WHERE ST_Intersects(geom, ST_GeomFromText(%s, 4326)) "
                "ORDER BY 1, 2, 3, 4",
                (only_state, polygon),
            )
            for agency, agency_type, name, statefp in cursor.fetchall():
                park = from_padus_row(agency, name, agency_type, statefp)
                if park is not None:
                    found.setdefault(park.id, park)

    return sorted(found.values(), key=lambda j: (j.level, j.id))


def _table_exists(ctx: BuildContext, schema: str, table: str) -> bool:
    """Whether a layer's table has been created. A region built before PAD-US loaded has
    no `padus.units`, and step 4 reporting only census boundaries is the honest answer."""
    with ctx.connection.cursor() as cursor:
        cursor.execute("SELECT to_regclass(%s)", (f"{schema}.{table}",))
        row = cursor.fetchone()
    return bool(row and row[0])


def _has_column(ctx: BuildContext, schema: str, table: str, column: str) -> bool:
    with ctx.connection.cursor() as cursor:
        cursor.execute(
            "SELECT 1 FROM information_schema.columns "
            "WHERE table_schema = %s AND table_name = %s AND column_name = %s",
            (schema, table, column),
        )
        return cursor.fetchone() is not None


def coverage_report(ctx: BuildContext) -> list[str]:
    """One line per layer: whether it exists, how many rows **in this region**, and its
    vintage.

    Counted inside the polygon rather than over the table, and the second region is what
    made that necessary. The layers are shared - OSM ids are global and the loaders upsert
    on them (ADR 0010) - so a whole-table count told Phoenix it had 1,566,342 ways, which
    is Phoenix's 634,170 plus the Bay Area's 932,172, and 103 BART stops. A coverage report
    for a region has to be about that region or it is not a coverage report.
    """
    from longrun.core.data.postgis import DEFAULT_LAYER_TABLES, PostGISLayerStore

    # Scoped, or a region with no feed of its own reports the vintage of whichever region
    # loaded one last: the Ozarks' zero stops were dated by a Portland shuttle.
    store = PostGISLayerStore(ctx.connection, region=ctx.spec.name)
    polygon = ctx.spec.shape().wkt
    lines: list[str] = []
    for layer, table in sorted(DEFAULT_LAYER_TABLES.items()):
        if not store.has_layer(layer):
            why = "plans read the FCC's 2021 LTE map" if layer == "cell_coverage" else "no table"
            lines.append(f"{layer}: ABSENT ({table}: {why})")
            continue
        with ctx.connection.cursor() as cursor:
            cursor.execute(
                f"SELECT count(*) FROM {table} "
                f"WHERE ST_Intersects(geom, ST_GeomFromText(%s, {WGS84}))",
                (polygon,),
            )
            count = cursor.fetchone()[0]
        state = f"{count:,} row(s)" if count else "0 rows IN THIS REGION"
        lines.append(f"{layer}: {state}, vintage {store.vintage(layer) or 'unrecorded'}")
    lines.extend(
        feed_lines(read_feed_records(ctx.connection, ctx.spec.name), datetime.now(UTC).date())
    )
    lines.extend(f"warning: {gap}" for gap in feed_gaps(ctx.connection, ctx.spec.name))
    lines.extend(terrain_lines(ctx.spec.name))
    lines.extend(f"age of {age.line()}" for age in ages(ctx.connection, ctx.spec))
    lines.append("routing graph: {}, {}".format(*graph_state(ctx.spec, ctx.connection)))
    found = jurisdictions_in(ctx) if _table_exists(ctx, "tiger", "boundaries") else []
    lines.extend(uncovered_lines(found))
    return lines


def terrain_lines(region: str) -> list[str]:
    """One line per raster, with its resolution: "3DEP 1 m where available" (scope 5) is a
    question about a region, and the ten-metre fallback is only visible if it is said."""
    from longrun.core.data.rasters import STAGED_INDEX, terrain_root

    index = terrain_root() / region / STAGED_INDEX
    if not index.exists():
        return ["terrain: not staged; plans read 3DEP 1/3 arc-second over the network (ADR 0089)"]
    layers = json.loads(index.read_text(encoding="utf-8"))["layers"]
    return [
        f"{name}: {len(entry['tiles'])} source tile(s) of "
        f"{entry.get('source_resolution_m', entry['resolution_m']):g} m read at "
        f"{entry['resolution_m']:g} m, vintage {entry['vintage']}"
        if entry["files"]
        else f"{name}: none published over this region"
        for name, entry in sorted(layers.items())
    ]


def uncovered_lines(found: list[Jurisdiction]) -> list[str]:
    """Which jurisdictions no closure adapter answers for, by name (scope 13 step 4: "list
    which adapters exist and which are missing"). A count cannot be acted on."""
    covered = {j.id for j in adapter_coverage(found)[0]}
    missing: dict[str, list[str]] = {}
    for record in found:
        if record.id not in covered:
            missing.setdefault(record.level, []).append(record.name)
    return [
        f"no closure adapter for {len(names)} {level}: {', '.join(sorted(names))}"
        for level, names in sorted(missing.items())
    ]


def feed_lines(records: list[Any], today: Any) -> list[str]:
    """One line per GTFS feed the region loaded, and one per thing to know about it (M26.2).

    The calendar window is the one ADR 0065 reads departures from, so it is the one shown;
    the declared window appears only when it disagrees, as a warning.
    """
    lines: list[str] = []
    for record in records:
        window = (
            f"{record.calendar_start} to {record.calendar_end}"
            if record.calendar_start and record.calendar_end
            else "no readable calendar"
        )
        lines.append(
            f"gtfs feed {record.feed}: version {record.version}, calendar {window}, "
            f"clock {record.timezone or 'unstated'}"
        )
        lines.extend(f"  warning: {record.feed} {text}" for text in record.warnings(today))
    return lines


# --- the build --------------------------------------------------------------


def _extract_arrived(step: str, previous: StepRecord, spec: RegionSpec) -> bool:
    """Whether `osm_graph` blocked on a missing extract that is now on disk.

    The one blocker a resumed build checks again, because it is the one a person clears by
    waiting: an extract is a download, and a build started while it ran is the ordinary
    case. `step_osm_graph` then re-opens the steps that read it.
    """
    return (
        step == "osm_graph"
        and previous.status == "blocked"
        and spec.osm_extract is not None
        and spec.osm_extract.exists()
    )


def _reopen(manifest: BuildManifest, step: str, why: str) -> bool:
    """Mark a finished step as one to run again, before anything it depends on is touched."""
    record = manifest.steps.get(step)
    if record is None or not record.done:
        return False
    record.status, record.detail = "pending", why
    return True


def behind(ctx: BuildContext, step: str, record: StepRecord) -> str | None:
    """Why a finished step has to run again, or None: what it was built from has moved on.

    `regions.state` says how each is told. The manifest alone cannot: a step's record is true of
    the day it ran, and the thing it read may have been renewed by a build that then died.
    """
    from longrun.core.data.rasters import terrain_root
    from longrun.regions import state

    if step == "graph":
        # Asked of a blocked one too: the graph there is may have fallen behind since.
        word, why = state.graph_state(ctx.spec, ctx.connection)
        return why if word == state.STALE or (word == state.MISSING and record.done) else None
    if not record.done:
        return None
    if step == "layers":
        return state.layers_behind(ctx.spec, ctx.connection)
    if step == "way_lts":
        return state.levels_behind(ctx.spec, ctx.connection)
    if step == "terrain":
        return state.terrain_missing(terrain_root() / ctx.spec.name)
    if step in _RECORDS_THE_EXTRACT and record.built_from:
        now = state.loaded_osm(ctx.connection, ctx.spec.name)
        if now != record.built_from:
            return f"it read the streets of {record.built_from} and those loaded are of {now}"
    return None


#: Steps that match something onto `osm.ways` and keep only the result.
_RECORDS_THE_EXTRACT = ("speed_surveys", "hpms")


def build_region(
    spec: RegionSpec,
    connection: Any,
    manifest_path: Path,
    *,
    force: bool = False,
    only: list[str] | None = None,
    skip: tuple[str, ...] = (),
    refresh: list[str] | None = None,
    log: Callable[[str], None] = print,
) -> BuildManifest:
    """Run the five steps, skipping what a previous run finished (scope 13).

    `refresh` names sources to renew (`freshness.SOURCES`): they are fetched again, the steps
    that read them run again whatever the manifest says, and so does any step not yet finished.
    The manifest says so before the first of them starts, so the steps a refresh did not finish
    are run by the next build. That build loads what is on disk: it does not fetch what the
    refresh had not, and the source keeps its old date until a refresh has (`freshness`). A
    finished step runs again too when what it read has changed (`behind`).

    A step that raises is recorded as `failed` and the build stops there rather than
    carrying on: steps 2 and 4 depend on step 2's TIGER load, and a coverage report written
    over a half-loaded database would be the one artefact of the build that lied.
    """
    manifest = BuildManifest.load_or_new(manifest_path, spec.name, manifest_path)
    ctx = BuildContext(
        spec=spec,
        connection=connection,
        manifest=manifest,
        manifest_path=manifest_path,
        force=force,
        log=log,
        refresh=frozenset(refresh or ()),
    )
    again = {"coverage_report"} if refresh else set()
    for name in refresh or ():
        again.update(BY_NAME[name].steps)

    def selected(step: str) -> bool:
        return (not only or step in only) and step not in skip

    before = manifest.steps.get("layers")
    ctx.whole = before is not None and before.status == "done"
    asked = "asked for by --force" if force else f"to renew {', '.join(refresh or ())}"
    for step in STEPS:
        if step in again or (force and selected(step)):
            _reopen(manifest, step, asked)
    if again or force:
        manifest.save(manifest_path)

    moved = False
    for step in STEPS:
        if not selected(step):
            continue
        previous = manifest.steps.get(step)
        if previous is not None and previous.complete and not force and step not in again:
            if _extract_arrived(step, previous, spec):
                log(f"{step}: was blocked on a missing extract, which now exists")
            elif why := behind(ctx, step, previous):
                log(f"{step}: {why}")
            elif not (step == "coverage_report" and moved):
                log(f"{step}: already {previous.status} at {previous.at}, skipping")
                continue

        log(f"{step}: running")
        moved = True
        if _reopen(manifest, step, "started and not finished"):
            manifest.save(manifest_path)
        started = time.perf_counter()
        try:
            record = STEP_FUNCTIONS[step](ctx)
        except Exception as exc:  # noqa: BLE001 - the manifest is the report
            if connection is not None:
                # The CLI commits what it is left with, and this is half of something.
                connection.rollback()
            record = StepRecord(status="failed", detail=f"{type(exc).__name__}: {exc}")
            record.elapsed_s = time.perf_counter() - started
            manifest.record(step, record)
            manifest.save(manifest_path)
            log(f"{step}: FAILED - {record.detail}")
            return manifest

        record.elapsed_s = time.perf_counter() - started
        if step in _RECORDS_THE_EXTRACT and connection is not None:
            record.built_from = loaded_osm(connection, spec.name)
        manifest.record(step, record)
        manifest.save(manifest_path)
        log(f"{step}: {record.status} in {record.elapsed_s:.0f}s - {record.detail}")
        for warning in record.warnings:
            log(f"  warning: {warning}")

    return manifest


__all__ = [
    "FCC_ERRAND_REASON",
    "STATUSES",
    "STEPS",
    "STEP_FUNCTIONS",
    "BuildContext",
    "BuildManifest",
    "RegionSpec",
    "StepRecord",
    "build_region",
    "coverage_report",
    "jurisdictions_in",
    "states_touching",
]
