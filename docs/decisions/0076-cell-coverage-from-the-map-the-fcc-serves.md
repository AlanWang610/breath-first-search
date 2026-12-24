# 0076 - Cell coverage from the map the FCC serves to anyone

Status: accepted, 2026-12-24.

## Context

Scope 7.7 wants carrier coverage gaps from the FCC's Broadband Data Collection. A loader has
existed since M13.4 and no file ever has, because the download is a browser errand. Asked again
on 2026-12-24:

| source | answer |
|---|---|
| `broadbandmap.fcc.gov` (the state files) | 403 to a client that says what it is |
| `bdc.fcc.gov` (the API) | 401 without an account and token |
| `opendata.fcc.gov` | no usable mobile coverage dataset found in its catalogue |
| `fcc.maps.arcgis.com`, the FCC's own ArcGIS Online organisation | **200**, no account: *LTE Coverage as of May 15, 2021* as map tiles, per carrier |

Passing for a browser would get the first. That is getting round a refusal, and is not done.
Esri republishes a newer collection as its own layer, under its licence rather than the FCC's,
and is not used either.

## Decision

**A loaded file is preferred, and otherwise the FCC's 2021 map answers.** `core/data/fcc_lte.py`
reads the *LTE voice* tiles of AT&T, T-Mobile, UScellular and Verizon at zoom 10, where a pixel is
about 120 m, and takes a pixel at least half opaque as filed coverage. Voice, because the question
is whether a runner who falls can call. It costs one to a few requests per carrier, kept for good
since the map does not change - as one bit a pixel, because a raw tile of rural edges is 60 KB.

**An edge is good to one pixel.** The map is drawn over land only, and San Francisco's waterfront
first read as a quarter dark. A point one pixel outside coverage now counts as inside. A long
bridge still reads as a gap, and the coverage line says so.

**It says how old it is.** Confidence is 0.5 against a current file's 0.6, the vintage is
`fcc-lte-voice-2021-05-15`, and the coverage line says a gap may have closed since. Networks have
mostly grown, so the error is a gap reported that is no longer there: the safe way round.

**Unknown stays unknown.** A point is dark only when all four carriers were read and none covers
it. A place where the map draws nothing for anybody is off the map, not without signal. A carrier
with no tile where others have one has filed nothing there.

**Two faults went with it.** A database whose coverage table was loaded for *another* region gave
an empty answer, and every route here read as dark from end to end; an empty answer with nothing
recorded as loaded now falls to the map. (`LayerStore.is_loaded`; a file with
features anywhere counts as loaded, so one that shows nothing on this road is the answer.) And the route summary gives the longest gap per carrier,
because a runner carries one phone, not four.

## What would make us revisit

The FCC serving the current collection to a client that names itself. Until then the errand in
`deploy/README.md` is what buys a current answer.
