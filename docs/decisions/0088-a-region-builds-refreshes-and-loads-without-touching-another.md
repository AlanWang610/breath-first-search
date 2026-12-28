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

## Addendum, 2026-12-25: a build that dies

A review killed builds part way and found good things replaced by nothing. An interrupted import
left half a graph in the good one's place, and the next forced one deleted the good one. A refresh
that failed after loading new streets left the graph of the old ones, under a manifest that called
the build complete. `region-status` said "current" of things it had not found.

**Nothing that works is replaced until its replacement is whole.** An import goes into a folder of
its own beside the graph, through a copy of the config that names it. It takes the graph's place
when the importer exited 0, wrote `properties` last, and stored a level and, over ground, a slope
on some edge. Terrain is staged into `<region>/incoming` and moved in when all of it is there, its
index last. A half-finished swap of either is finished or undone by the next command that looks.

**A graph with no slopes was not a guess.** A wrapper jar built before ADR 0089 ignores the ground
it is handed, imports flat and exits 0. It is refused by name, with the command that builds it.

**What is built says what it was built from**, and `regions/state.py` holds that against what is
here now: streets against the extract, levels against the streets, surveys and volumes, a graph
against the levels and the ground, terrain against its own index. A build runs again whatever has
fallen behind, whatever its manifest says. A refresh also marks the steps it will re-run before the
first one starts. A failed import is `failed` and tried again; it had been `blocked`, which counts
as complete. A step that raises is rolled back.

**A source that answers nothing is a read that failed.** Places, buildings, parks and streams, and
an extract with no street in it, raise before they touch the rows or the date.

**An older extract does not speak for ground a newer one covers.** `osm.loads` records each
region's box and day. A region loaded before this has no row until it is loaded again.

**`region-status` has four words**: current, STALE, missing and unknown. It lists every source the
spec asks for and the graph, and exits 1 unless all are current. `--refresh stale` renews all that
are not. A feed the spec no longer names is removed with its date.

**`region-init` refuses a polygon mostly outside the United States**, where no source here answers.

## Addendum, 2026-12-25: what a source is dated by

A review killed a refresh before its first download. The next plain build loaded last year's files
again and `region-status` called them new.

**A source is dated by a load that finished, and by when its data was fetched.** `loaded_at` in
`meta.layer_vintage` is now the day the file was downloaded, or the oldest of them where there are
several, and is written with the last of the rows. Loading the same file again renews nothing. So a
plain build after a refresh that was killed or failed leaves the old date, `region-status` says
STALE and exits 1, and `--refresh stale` fetches what the first did not get. TIGER has one row for all
its levels, written after the last. In the terrain index each layer has its own date, and the
region has the oldest.

**A basin that a spec gained is missing until it is loaded**, as a feed is.

**What a killed import left goes at the next build.** The folder it was writing is as big as the graph
and stayed for a day, and the config beside it stayed for ever. The config now says which process on
which machine it is for. When that process has gone, both are removed. Where nothing says, or another
machine made them, a day is still the limit. Killing only the Python process leaves the importer
running until it is done; what it writes goes at the build after that.

A region loaded before this keeps the date it had, which is the day it was loaded.

## Addendum, 2026-12-25: a posted speed that can be believed

The first load of Kansas City's posted speeds scored Sunset Drive, a residential street, as a road
of 70 mph. The loader had read the field rightly: Missouri's own record says 65 or 70 for city
streets signed at 35.

**A state's posted speeds are held against the signs OSM has, at every load, per state and off the
interstates** (`hpms.believed_speeds`). More than 20% of the ways that have both 15 mph or more
apart, and none of that state's speeds off the interstates is taken. No state is named in the code.
All six regions, 25 December 2026:

| state (region) | ways with a posted speed | with a sign too | 15 mph or more apart |
|---|---|---|---|
| Missouri (kcmetro) | 1,262 | 928 | **62.0%** |
| Oregon (pdxvan) | 3,475 | 3,370 | 2.8% |
| California (bayarea) | 24,389 | 16,253 | 2.7% |
| Massachusetts (boston) | 4,149 | 3,335 | 1.7% |
| Arizona (phoenix) | 16,353 | 11,162 | 1.0% |
| Washington (pdxvan) | 798 | 784 | 0.3% |
| Kansas (kcmetro) | 783 | 670 | 0.1% |
| Missouri (ozarks) | 9 | 0 | nothing to compare |

The line can be drawn anywhere between 3% and 62%. Fewer than 50 ways with a sign settle nothing,
and speeds that nothing can be held against are not taken either: the Ozarks' nine come from the
record that failed in Kansas City. The cost is a region with few signs mapped, which loses speeds
that may be right and says so. Volumes are another field and are not touched. The refusal is printed
by the build, kept in the manifest (`StepRecord.warnings`) and shown by `region-status`. It changes
the graph's identity, since the speeds are hashed into it.

**A crossing quotes HPMS's speed and is never made hard by it.** "Read by the build and the scorer"
was true of a way's level and not of a crossing, which read OSM's `maxspeed` alone. It now says
"56 kph by the state's record (HPMS), no sign in OSM", under the code and the severity of an unknown
speed. Scope 8.3's hard crossing needs a sign. On 118 router lines, 1,000 km in the Bay Area, Phoenix
and Boston, 11 crossings would have become hard, at ten places. Looked at one by one:

* **Five were another road's speed.** All were slip roads: a turning lane off Bell Road with Bell
  Road's 45 mph, a ramp with I-280's 65. Where a slip road has a sign, 13% to 36% of the speeds HPMS
  gives it are 15 mph or more out. A crossing of one quotes no speed at all.
* **Four were the right street, in Boston and Cambridge, at 30 or 35.** Where two of those streets do
  have a sign, further along, it says 25. The state's record is behind the cities' limits: of 198
  primary ways there signed at 40 km/h or less, HPMS has 188 above it.
  A sign of 25 mph is 40.2 km/h, just over scope 8.3's 40, so with the signs mapped these would be
  hard crossings all the same. The flag would be right and the speed on it wrong.
* One looked right.

Matching by name would not sort them: neither California nor Arizona names its sections usably.
A level does not read HPMS's speed on a slip road either. It moved 55 of 1,595 without a sign, on
a number that is often the next road's.

**A calendar row that names no day is no pattern.** C-TRAN's services all have one and run by
`calendar_dates.txt`, so the feed loaded 182,040 departures and no stops. A feed with departures and
no stop, or the reverse, is now a warning of the coverage report and of `region-status`
(`gtfs.feed_gaps`).

**And a date or two is no day type.** New Year's Eve has a service of its own that runs into the
small hours, and Sunday's runs on Christmas. Read as weekday service, they had 205 of C-TRAN's stops
and 138 of TriMet's served at 01:30 on any weekday. A service run by date speaks for weekdays,
Saturdays or Sundays when it is on a tenth of them (`gtfs.ORDINARY_SHARE`), or when no other does.
Over the 33 loaded feeds the holidays are on 1 to 5 in a hundred, and the least regular service, one
for each day of the week, on 20. (Since ADR 0113 a `calendar.txt` row is counted the same way, and a
stop that only such days serve is kept.)

**The routers' start script is in the repository**, `deploy/graphhopper/start.sh`, and runs from a
copy in `data/routers/`. It says "up" only of a router that answered `/health`.
