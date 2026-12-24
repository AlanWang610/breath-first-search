# 0088 — A region builds, refreshes and loads without touching another

Status: accepted, 2026-12-24. Amends 0009 (Overture buildings) and 0025 (when a way is rescored).

## Context

Scope 13 asks for a region from one input, a polygon, in five idempotent steps, rebuilt weekly
for OSM and GTFS and quarterly for the rest. Every region shares one set of PostGIS tables. When
all four remaining test regions were rebuilt on one machine beside two that were in use, these
did not hold:

* **A park's key was its position in the answer.** PAD-US has no id per unit, and the loader
  numbered them, so two regions with the same agency, name and position were one row.
* **Nothing was ever removed.** Loads upsert. A street OSM deleted, or a park withdrawn, stayed.
* **NHD loaded whole basins.** Portland's two are 513,548 flowlines, 1,442 of them in the region.
* **Overture buildings had no region loader**, and a pinned release that Overture had deleted.
* **A refreshed street kept its old stress level.** `way_lts` skipped any way already scored at
  the current rules version, whatever its tags now said, and the graph is built from it.
* **The build stopped before the graph**, needed the extract clipped by hand, took only a YAML
  file where scope 10.1 writes `poly.geojson`, and could not say what was out of date.
* **An empty layer was dated by another region.** The Ozarks have no transit; the coverage report
  gave their zero stops the vintage of a Portland shuttle feed.
* **`region-init` left out a city's own transit.** A feed was "intercity" when its box was 25
  times the region's, and the MBTA's is 163 times Boston's 0.012 square degrees.

## Decision

**Rows are keyed on what they are, and a load prunes only inside its own box.** A PAD-US unit is
its agency, name and geometry. A source that answers for a box deletes the rows meeting that box
that it no longer carries, and an answer of nothing deletes nothing. OSM prunes inside the box in
the extract's header, and only ways with a vertex inside it. NHD reads the region's box. Overture
buildings load per region into `overture.buildings` from the newest release in the bucket, and
the release is recorded rather than pinned, because Overture keeps about two.

**A GTFS id belongs to one feed.** Loading another region's id from another URL is refused, since
the id keys every GTFS table and the last to load would answer in both cities.

**A level records the tags it was scored from** (`tags_md5`), and is stale when they differ.

**HPMS's posted speed is stored beside its volume** and read where OSM has no `maxspeed`, by the
build and the scorer from one column (`hpms_speed_limit_kph`). Scope 5 asks for it "where
populated": of the sections with a volume, 45% in Arizona, 66% in the Bay Area, 93% around Boston.
OSM's own sign wins, because the section was matched to the way by geometry.

**What a layer is published under is checked as it loads.** Every Overture building names its
licence; the build tallies them, writes the tally into its manifest, and says so when one is not
the ODbL the plan sheet credits. A GTFS feed's licence is in the region spec.

**The coverage report names what is missing**: each raster's resolution, and every jurisdiction
no closure adapter answers for.

**The graph is a step**, after `jurisdictions` so that a machine with no JDK still gets everything
else and a `blocked` line saying what to supply. The old graph is moved aside until the new one
imports. A graph nothing recorded, as every graph built before this was, is left alone unless
forced: it may be serving. The tagged extract carries the source's date, so a router's `/info`
says how old its streets are.

**Inputs are fetched.** `osm_sources` names the Geofabrik files a spec is clipped from and
`osm_bbox` a clip wider than the polygon. The build downloads and clips when the extract is
absent, and downloads feeds that have a URL. When an agency's own address does not answer, the
feed comes from the Mobility Database's copy (`mirror_url`); it may be old, and its calendar is
what says so.

**`build-region poly.geojson` works**: `region-init --fetch`, then the build. The same polygon
again resumes; another polygon under a taken name is refused.

**A router can run in a container** (`router-serve --docker`, one Compose project per region,
scope 4.4). It serves the graph the host built with the same jar and config; the import stays on
the host, which has the wrapper.

**Freshness is scope 5's table in code** (`regions/freshness.py`). A source's age counts from the
date its data carries, not from when it was loaded: a month-old extract loaded today is a month
old. The coverage report prints it, `longrun region-status` asks without building and exits 1
when something is stale, and `build-region --refresh stale|all|<names>` renews those sources and
re-runs the steps that read them.

## Consequences

* Specs changed. Basins come from the Watershed Boundary Dataset rather than from memory:
  Phoenix and the Bay Area were missing most of theirs, Boston and the Ozarks each named one that
  is not in the box. Phoenix has Valley Metro; the Bay Area has twenty feeds, not two. AC Transit,
  SamTrans, SMART and ACE publish only behind a key and are named as missing.
* Boundaries, streets and parks two regions share are still one row. Refreshing one region moves
  it for both, and the other's pin names the older vintage until it is refreshed too.
* Nothing schedules a refresh. `region-status`'s exit code is what a cron line would act on.
* Kansas City and Portland-Vancouver kept the rows and graphs they had. The rows were digested
  before the first load and after it; `.team/results/8.md` has the comparison.

## What would make us revisit

Regions that overlap. Two builds of one city would prune each other's edges only where both
answer for the same ground, but which one's pin is right would need a row per region.
