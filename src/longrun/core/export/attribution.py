"""Per-source attribution, rendered into every plan sheet (scope 14).

The project is open source and some outputs are derivative databases, so attribution is a
licence obligation rather than a courtesy. Building it here — keyed by the same source
names the coverage manifest uses — means a sheet cannot render a source's data without
also rendering its attribution, and adding a new source without a licence entry shows up
immediately as an unattributed line.

ODbL is the one that bites: the offline LTS table and any published graph are derivative
databases of OSM, so distributing them carries share-alike obligations.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.models.plan import Plan


class SourceLicence(BaseModel):
    """One data source's licence and the attribution it requires."""

    model_config = ConfigDict(frozen=True)

    source: str
    licence: str
    attribution: str | None = None
    share_alike: bool = False

    def line(self) -> str:
        text = self.attribution or self.source
        return f"{text} ({self.licence})"


#: Scope 14's table. Keyed by the source names scorers put in the coverage manifest.
LICENCES: dict[str, SourceLicence] = {
    "osm": SourceLicence(
        source="osm",
        licence="ODbL 1.0",
        attribution="Map data © OpenStreetMap contributors",
        share_alike=True,
    ),
    "overture": SourceLicence(
        source="overture",
        # The buildings theme, which is the one read under this name. Overture is mixed by
        # theme (scope 14), and each record's own licence is tallied when a region loads it.
        # The names are the ones Overture's attribution page gives for that theme. In the US its
        # CC BY rows are Esri's: one building in six of Kansas City's (results/83).
        licence="ODbL 1.0 (buildings theme), CC BY 4.0 (Esri rows)",
        attribution="Overture Maps Foundation, Esri Community Maps contributors",
        share_alike=True,
    ),
    # The places theme carries no ODbL data (ADR 0078): each row names its own source, and the
    # three licences in it are permissive, so a plan that read only places owes no share-alike.
    "places": SourceLicence(
        source="places",
        licence="CDLA-Permissive 2.0, Apache 2.0 (Foursquare), CC0 (AllThePlaces)",
        attribution="Places: Overture Maps Foundation",
    ),
    "hpms": SourceLicence(source="hpms", licence="US public domain"),
    # M4's adapter sources. Scope 14's table has no row for WZDx, any 511 system or any
    # open-data portal, which ADR 0006 established is an omission in the scope rather than a
    # statement that nothing is owed - the sheet renders `LICENCE NOT RECORDED` otherwise.
    #
    # `licence_for` resolves by prefix, so this one entry answers for `wzdx_modot`,
    # `wzdx_kdot` and `wzdx_maricopa`. The licence is per publisher and several are CC0,
    # which matters beyond attribution: a non-redistributable feed cannot be committed as a
    # cassette, so a golden route could never replay it.
    "wzdx": SourceLicence(
        source="wzdx",
        licence="per publishing agency (CC0 or US public domain for the feeds loaded)",
        attribution="Work zone data via the USDOT WZDx feed registry",
    ),
    "wzdx_sfbay": SourceLicence(
        source="wzdx_sfbay",
        licence="511.org terms of use; attribution required",
        attribution="Traffic data courtesy of 511 SF Bay / MTC",
    ),
    "wzdx_azdot": SourceLicence(
        source="wzdx_azdot",
        licence="AZ511 terms of use",
        attribution="Work zone data: Arizona Department of Transportation",
    ),
    "wzdx_modot": SourceLicence(
        source="wzdx_modot",
        licence="CC0 1.0",
        attribution="Work zone data: Missouri Department of Transportation",
    ),
    "wzdx_kdot": SourceLicence(
        source="wzdx_kdot",
        licence="CC0 1.0",
        attribution="Work zone data: Kansas Department of Transportation",
    ),
    "wzdx_maricopa": SourceLicence(
        source="wzdx_maricopa",
        licence="CC0 1.0",
        attribution="Work zone data: Maricopa County DOT",
    ),
    # M14's feeds. Every row's licence is what the feed itself declares in
    # `feed_info.license`, read on 2026-09-23 - which ADR 0038 makes the only thing this
    # project will act on. The generic `wzdx` row above would already answer for all of
    # them by prefix, so these exist for the attribution line rather than for the licence:
    # a sheet that says "Work zone data via the USDOT WZDx feed registry" for a Wisconsin
    # route names a registry that publishes nothing and not the agency that published the
    # data.
    #
    # The ten that declare CC0 1.0. CC0 asks for no attribution; the agency is named
    # anyway, because a reader of a plan is owed the chance to check a closure at source.
    "wzdx_nddot": SourceLicence(
        source="wzdx_nddot",
        licence="CC0 1.0",
        attribution="Work zone data: North Dakota DOT",
    ),
    "wzdx_deldot": SourceLicence(
        source="wzdx_deldot",
        licence="CC0 1.0",
        attribution="Work zone data: Delaware DOT, published by HaulHub Technologies",
    ),
    "wzdx_indot": SourceLicence(
        source="wzdx_indot",
        licence="CC0 1.0",
        attribution="Work zone data: Indiana DOT",
    ),
    "wzdx_kytc": SourceLicence(
        source="wzdx_kytc",
        licence="CC0 1.0",
        attribution="Work zone data: Kentucky Transportation Cabinet",
    ),
    "wzdx_ladotd": SourceLicence(
        source="wzdx_ladotd",
        licence="CC0 1.0",
        attribution=(
            "Work zone data: Louisiana Department of Transportation and Development, "
            "published by HaulHub Technologies"
        ),
    ),
    "wzdx_mdotsha": SourceLicence(
        source="wzdx_mdotsha",
        licence="CC0 1.0",
        attribution="Work zone data: Maryland DOT State Highway Administration, via RITIS",
    ),
    "wzdx_msdot": SourceLicence(
        source="wzdx_msdot",
        licence="CC0 1.0",
        attribution="Work zone data: Mississippi Department of Transportation",
    ),
    "wzdx_njdot": SourceLicence(
        source="wzdx_njdot",
        licence="CC0 1.0",
        attribution="Work zone data: New Jersey Institute of Technology / TRANSCOM",
    ),
    "wzdx_wisdot": SourceLicence(
        source="wzdx_wisdot",
        licence="CC0 1.0",
        attribution="Work zone data: Wisconsin DOT",
    ),
    "wzdx_austin": SourceLicence(
        source="wzdx_austin",
        licence="CC0 1.0",
        attribution="Work zone data: City of Austin",
    ),
    # The six that declare nothing. The licence text says so rather than guessing, and it
    # is the same wording `wzdx_azdot` uses - a terms-of-use page is a permission to read,
    # which is not a permission to redistribute, which is why none of these has a cassette.
    "wzdx_necdot": SourceLicence(
        source="wzdx_necdot",
        licence="no licence declared by the feed; New England Compass terms of use",
        attribution="Work zone data: Maine DOT, NHDOT and VTrans via New England Compass",
    ),
    "wzdx_iddot": SourceLicence(
        source="wzdx_iddot",
        licence="no licence declared by the feed; 511 Idaho terms of use",
        attribution="Work zone data: Idaho Transportation Department",
    ),
    "wzdx_iowadot": SourceLicence(
        source="wzdx_iowadot",
        licence="no licence declared by the feed; Iowa DOT terms of use",
        attribution="Work zone data: Iowa DOT",
    ),
    # The one feed whose terms prohibit redistribution outright rather than being silent.
    # Stated here and not only in the adapter, because this is the line a sheet prints.
    "wzdx_nysdot": SourceLicence(
        source="wzdx_nysdot",
        licence="511NY terms of use; redistribution prohibited without NYSDOT consent",
        attribution="Work zone data: New York State DOT / 511NY",
    ),
    "wzdx_ncdot": SourceLicence(
        source="wzdx_ncdot",
        licence="no licence declared by the feed; DriveNC terms of use",
        attribution="Work zone data: North Carolina DOT",
    ),
    "wzdx_wsdot": SourceLicence(
        source="wzdx_wsdot",
        licence="no licence declared by the feed; WSDOT terms of use",
        attribution="Work zone data: Washington State DOT",
    ),
    # M19's keyed feeds. A key decides who can fetch a feed and the envelope decides who may
    # republish it: these need a key and declare CC0 1.0, read on 2026-10-28.
    # MassDOT predates M19 and answered through the generic `wzdx` row by prefix. Its own row
    # now that a payload has been read: CWZ 1.0, CC0 in the envelope.
    "wzdx_massdot": SourceLicence(
        source="wzdx_massdot",
        licence="CC0 1.0",
        attribution="Work zone data: Massachusetts Department of Transportation",
    ),
    "wzdx_ordot": SourceLicence(
        source="wzdx_ordot",
        licence="CC0 1.0",
        attribution="Work zone data: Oregon Department of Transportation",
    ),
    "wzdx_ildot": SourceLicence(
        source="wzdx_ildot",
        licence="CC0 1.0",
        attribution="Work zone data: Illinois Department of Transportation and Illinois Tollway",
    ),
    # Its own row, ahead of the `nps` one by prefix: the alerts API is US public domain by
    # statute, and this feed declares CC0 in its envelope, which is what ADR 0038 reads.
    "wzdx_nps": SourceLicence(
        source="wzdx_nps",
        licence="CC0 1.0",
        attribution="Road events: National Park Service",
    ),
    # Keyless, refused by M14 for timing out, adopted by M19's re-survey.
    "wzdx_mndot": SourceLicence(
        source="wzdx_mndot",
        licence="CC0 1.0",
        attribution="Work zone data: Minnesota Department of Transportation",
    ),
    "state511": SourceLicence(
        source="state511",
        licence="per state DOT terms of use",
        attribution="State 511 traveler information",
    ),
    # M20. The payload carries no licence; Caltrans' conditions of use call the site's
    # information public domain "in general ... unless otherwise indicated". Read as a
    # grant - the user's call, 2026-10-29, the one exception to ADR 0038 (ADR 0059).
    "state511_caltrans": SourceLicence(
        source="state511_caltrans",
        licence="public domain, per the Caltrans conditions of use",
        attribution="Lane closures: California Department of Transportation (Caltrans) LCS",
    ),
    # Read live and never recorded: neither service publishes terms (looked for 2026-12-24).
    "state511_midrive": SourceLicence(
        source="state511_midrive",
        licence="no licence or terms published with the service",
        attribution="Road closures: Michigan Department of Transportation, Mi Drive",
    ),
    "state511_nmroads": SourceLicence(
        source="state511_nmroads",
        licence="no licence or terms published with the service",
        attribution="Road closures: New Mexico Department of Transportation, NMRoads",
    ),
    "portal_okdot": SourceLicence(
        source="portal_okdot",
        licence="no licence declared by the layer",
        attribution="Road closures: Oklahoma Department of Transportation",
    ),
    "portal_sf_facilities": SourceLicence(
        source="portal_sf_facilities",
        licence="ODC Public Domain Dedication and License (declared by the dataset)",
        attribution="Public bathrooms and water fountains: City and County of San Francisco, "
        "via DataSF",
    ),
    "portal_nyc_restrooms": SourceLicence(
        source="portal_nyc_restrooms",
        licence="NYC Open Data terms of use; no licence declared by the dataset",
        attribution="Public restrooms: NYC Parks and partners, via NYC Open Data",
    ),
    "portal_tempe": SourceLicence(
        source="portal_tempe",
        licence="CC BY 4.0",
        attribution="Park drinking fountains: City of Tempe",
    ),
    "portal_seattle_parks": SourceLicence(
        source="portal_seattle_parks",
        licence="no licence declared by the layer; the City of Seattle disclaims accuracy",
        attribution="Park drinking fountains: Seattle Parks and Recreation",
    ),
    "portal": SourceLicence(
        source="portal",
        licence="per publishing jurisdiction",
        attribution="Local open-data portal",
    ),
    # M21's catalog publishers, one row each. The licence is what the dataset's own metadata
    # declared when it was adopted (`catalog.yaml` records the id verbatim); "terms of use"
    # rows are a permission to read, which is why none of those has a committed payload.
    "portal_nyc": SourceLicence(
        source="portal_nyc",
        licence="NYC Open Data terms of use; no licence declared by the dataset",
        attribution="Street closures: NYC Department of Transportation, via NYC Open Data",
    ),
    "portal_chicago": SourceLicence(
        source="portal_chicago",
        licence="City of Chicago data portal terms of use",
        attribution="Permits: Chicago Department of Transportation, via the City of Chicago",
    ),
    "portal_dallas": SourceLicence(
        source="portal_dallas",
        licence="Dallas OpenData terms of use; no licence declared by the dataset",
        attribution="Right-of-way permits: City of Dallas, via Dallas OpenData",
    ),
    "portal_seattle": SourceLicence(
        source="portal_seattle",
        licence="Public domain (declared by the dataset)",
        attribution="Street closures: Seattle Department of Transportation",
    ),
    "portal_sf": SourceLicence(
        source="portal_sf",
        licence="ODC Public Domain Dedication and License (declared by the dataset)",
        attribution="Temporary street closures: SFMTA, via DataSF",
    ),
    # The ArcGIS publishers. A layer declares no licence id; where the city's catalog says
    # something, it is quoted, and otherwise the row says what the layer said - nothing.
    "portal_phoenix": SourceLicence(
        source="portal_phoenix",
        licence="CC-BY (the city's open-data catalog); the layer declares none",
        attribution="Traffic restrictions: City of Phoenix Street Transportation Department",
    ),
    "portal_nashville": SourceLicence(
        source="portal_nashville",
        licence="no licence declared by the layer; Metro Nashville terms of use",
        attribution="Road closures: Metropolitan Government of Nashville and Davidson County",
    ),
    "portal_raleigh": SourceLicence(
        source="portal_raleigh",
        licence="no licence declared by the layer; City of Raleigh terms of use",
        attribution="Road closures: City of Raleigh",
    ),
    "portal_virginia_beach": SourceLicence(
        source="portal_virginia_beach",
        licence="no licence declared by the layer; City of Virginia Beach terms of use",
        attribution="Road closures: City of Virginia Beach",
    ),
    "portal_wyandotte": SourceLicence(
        source="portal_wyandotte",
        licence="none declared for the data; the layer's template is Esri's, Apache 2.0",
        attribution="Road closures: Unified Government of Wyandotte County and Kansas City, Kansas",
    ),
    "portal_atlanta": SourceLicence(
        source="portal_atlanta",
        licence="no licence declared by the layer; City of Atlanta terms of use",
        attribution="Road closures: City of Atlanta Department of Public Works",
    ),
    "portal_oakland": SourceLicence(
        source="portal_oakland",
        licence="no licence declared by the layer; City of Oakland terms of use",
        attribution="Speed counts: City of Oakland Department of Transportation",
    ),
    "portal_louisville": SourceLicence(
        source="portal_louisville",
        licence="no licence declared by the layer; Louisville Metro terms of use",
        attribution="Right-of-way permits: Louisville Metro Public Works",
    ),
    # Park and forest agencies (ADR 0077), read from each layer's own item page 2026-12-24.
    "portal_usfs": SourceLicence(
        source="portal_usfs",
        licence="US Government work; the Forest Service disclaims warranty and legal standing",
        attribution="Forest closure orders: USDA Forest Service",
    ),
    "portal_blm_co": SourceLicence(
        source="portal_blm_co",
        licence="US Government work; provided as is, with no warranty",
        attribution="Seasonal closures: Bureau of Land Management, Colorado",
    ),
    "portal_tn_state_parks": SourceLicence(
        source="portal_tn_state_parks",
        licence="no licence declared by the layer",
        attribution="Trail closures: Tennessee Department of Environment and Conservation",
    ),
    "portal_ny_state_parks": SourceLicence(
        source="portal_ny_state_parks",
        licence="no licence declared by the layer",
        attribution="Trail closures: New York State Office of Parks, Recreation and Historic "
        "Preservation",
    ),
    "portal_raleigh_parks": SourceLicence(
        source="portal_raleigh_parks",
        licence="no licence declared by the layer; City of Raleigh terms of use",
        attribution="Greenway closures: City of Raleigh Parks, Recreation and Cultural Resources",
    ),
    "portal_denver_parks": SourceLicence(
        source="portal_denver_parks",
        licence="no licence declared by the layer",
        attribution="Trail closures: Denver Parks and Recreation",
    ),
    "portal_king_county_parks": SourceLicence(
        source="portal_king_county_parks",
        licence="King County GIS terms of use",
        attribution="Park alerts: King County Parks and Recreation",
    ),
    "nps": SourceLicence(
        source="nps",
        licence="US public domain",
        attribution="National Park Service",
    ),
    # The three adapter-fed scorers report coverage under their own names when they could
    # not reach a registry at all, so those names need to resolve too - otherwise a plan
    # with no adapters prints three `LICENCE NOT RECORDED` lines for data it never used.
    "closures": SourceLicence(source="closures", licence="per jurisdiction adapter"),
    "trail_status": SourceLicence(source="trail_status", licence="per jurisdiction adapter"),
    "access_hours": SourceLicence(source="access_hours", licence="per jurisdiction adapter"),
    "3dep": SourceLicence(source="3dep", licence="US public domain"),
    #: The default tile provider (ADR 0023). Public domain, so nothing is owed - the
    #: attribution is USGS's own credit line, shown as a courtesy and so a reader of a map
    #: knows whose imagery they are looking at.
    "usgs_national_map": SourceLicence(
        source="usgs_national_map",
        licence="US public domain",
        attribution="USDA, USGS The National Map",
    ),
    "nhd": SourceLicence(source="nhd", licence="US public domain"),
    "padus": SourceLicence(source="padus", licence="US public domain"),
    "tiger": SourceLicence(source="tiger", licence="US public domain"),
    "nws": SourceLicence(source="nws", licence="US public domain"),
    # Scope 14's table has no Open-Meteo row, although scope 7.4 names it as the
    # microclimate fallback and a cloud-cover source. The omission is the scope's, not a
    # statement that nothing is owed: Open-Meteo is CC-BY 4.0 and attribution is required.
    "open_meteo": SourceLicence(
        source="open_meteo",
        licence="CC-BY 4.0",
        attribution="Weather and air quality: Open-Meteo.com",
    ),
    # Nominatim serves OSM, so ODbL flows through and the share-alike trailer applies
    # (ADR 0018). Scope 14 has no geocoder row at all - again the scope's omission, and
    # again not a statement that nothing is owed.
    "nominatim": SourceLicence(
        source="nominatim",
        licence="ODbL 1.0",
        attribution="Geocoding: Nominatim / OpenStreetMap contributors",
        share_alike=True,
    ),
    # `forecast.py` records its *unanswered* sites under this name, and it resolved to no
    # licence at all - so a plan on which every forecast site failed printed
    # `LICENCE NOT RECORDED` and would have failed `test_every_recorded_source_has_a_licence`.
    # A latent bug since M2, found while checking what a new source owes.
    "forecast": SourceLicence(
        source="forecast",
        licence="see nws and open_meteo",
        attribution="Forecast: NWS and Open-Meteo.com",
    ),
    # Pre-registered in M2 with no consumer, which is what let `core/data/tides.py` arrive
    # in M16 without tripping `test_every_recorded_source_has_a_licence`. That safety net
    # not firing is the reason to check the row by hand rather than to trust it, and the
    # check found one thing missing: with no `attribution`, `line()` falls back to the
    # source name and a sheet that used tide data would have printed `noaa_coops (US public
    # domain)`. The licence is right - CO-OPS is a work of the US government - so nothing is
    # owed; the credit line is here because a reader should know whose tide table they read.
    "noaa_coops": SourceLicence(
        source="noaa_coops",
        licence="US public domain",
        attribution="Tide predictions: NOAA CO-OPS",
    ),
    "fcc_bdc": SourceLicence(source="fcc_bdc", licence="US public domain"),
    "fcc_lte": SourceLicence(
        source="fcc_lte",
        licence="US public domain",
        attribution="LTE coverage as of 15 May 2021: Federal Communications Commission",
    ),
    "canopy": SourceLicence(
        source="canopy",
        licence="CC-BY 4.0",
        attribution="Canopy height: Meta / World Resources Institute",
    ),
    "airnow": SourceLicence(
        source="airnow",
        licence="public, attribution requested",
        attribution="Preliminary air quality data: EPA AirNow and the agencies that report to it",
    ),
    "purpleair": SourceLicence(
        source="purpleair",
        licence="PurpleAir API terms; not redistributed",
        attribution="Sensor data: PurpleAir",
    ),
    "gtfs": SourceLicence(source="gtfs", licence="per agency"),
    # Not a data source: solar position and clear-sky irradiance are computed, not
    # fetched. It appears in coverage because a plan must be able to say the UTC
    # offset was guessed, and every coverage source needs a licence line.
    "pvlib": SourceLicence(source="pvlib", licence="BSD-3 (computation, not data)"),
    # The same: whether the run keeps its time limits is read off its own arrival times.
    "pacing_model": SourceLicence(
        source="pacing_model",
        licence="computation, not data",
        attribution="Arrival times: this planner's pacing model",
    ),
    # What the runner wrote down themselves (ADR 0071). Nobody is owed anything for it, and a
    # sheet that used it says so like any other source.
    "place_notes.yaml": SourceLicence(
        source="place_notes.yaml",
        licence="the runner's own",
        attribution="Your notes on places",
    ),
}


def _layer_sources() -> dict[str, str]:
    """Layer name -> source, derived from the store's own table map rather than restated.

    A scorer records the *layer* it read — `ways`, `nodes`, `parks` — because that is what
    it asked the store for. Attribution is owed by *source*, and the mapping between them
    is already written down exactly once, as the schema half of `DEFAULT_LAYER_TABLES`:
    `ways` lives in `osm.ways`, `parks` in `padus.units`. Deriving it here means a layer
    added to the store cannot arrive unattributed because someone forgot a second table.

    It also means **the schema name has to be the source name**, which is a constraint on
    `DEFAULT_LAYER_TABLES` rather than an accident of it: `fcc.cell_coverage` would
    resolve to a source called `fcc` that no licence table knows, so the schema is
    `fcc_bdc`, matching the row scope 14 actually has.

    This became load-bearing the moment the OSM loader landed. Before it, no real plan had
    an OSM layer in its coverage, so every sheet's attribution block was accidentally
    complete; the first corridor with ways in it printed three `LICENCE NOT RECORDED`
    lines for data that is ODbL and share-alike.
    """
    from longrun.core.data.postgis import DEFAULT_LAYER_TABLES

    return {layer: table.partition(".")[0] for layer, table in DEFAULT_LAYER_TABLES.items()}


#: Coverage sources that are neither a layer nor a source: derivations that read one.
#: `way_matching` snaps route points onto OSM ways, so what it reports is OSM's.
#:
#: `dem` and `canopy_raster` are *raster* layers, and `_layer_sources()` derives only from
#: `DEFAULT_LAYER_TABLES`, which is vector. So every sheet since M2 has printed
#: `dem (LICENCE NOT RECORDED)` for USGS 3DEP - the same class of bug M3 fixed for OSM, on
#: the other half of the store seam. `test_every_recorded_source_has_a_licence` is what
#: stops it coming back a third time.
DERIVED_SOURCES: dict[str, str] = {
    "way_matching": "osm",
    "tidal_areas": "osm",
    "water_areas": "osm",
    "dem": "3dep",
    "elevation": "3dep",
    "canopy_raster": "canopy",
    # M26.9: departure boards are read from the agency's GTFS, under the agency's terms.
    "transit_timetable": "gtfs",
    # A drive time is an answer from the routing graph, which is OpenStreetMap's (ADR 0091:
    # the first golden long enough to have crew points a drive apart found this missing).
    "router": "osm",
}


def licence_for(source: str) -> SourceLicence | None:
    """Look up a source's licence, resolving layer names and `osm_ways`-style prefixes."""
    key = source.lower()
    if key in LICENCES:
        return LICENCES[key]
    resolved = DERIVED_SOURCES.get(key) or _layer_sources().get(key)
    if resolved is not None and resolved in LICENCES:
        return LICENCES[resolved]
    return next((v for k, v in LICENCES.items() if key.startswith(k)), None)


def attributions_for(sources: list[str]) -> list[SourceLicence]:
    """Deduplicated licences for the sources a plan actually used."""
    seen: dict[str, SourceLicence] = {}
    for source in sources:
        licence = licence_for(source)
        if licence and licence.source not in seen:
            seen[licence.source] = licence
    return list(seen.values())


def unattributed(sources: list[str]) -> list[str]:
    """Sources with no licence entry.

    Surfaced rather than ignored: an unattributed source is a licence bug, and it should
    be visible on the sheet the moment someone adds a scorer without adding its source.
    """
    return sorted({s for s in sources if licence_for(s) is None})


def sources_of(plan: Plan) -> list[str]:
    """Every source a plan owes a line for: what its scorers read, and the map it was drawn on.

    What was read and not what was asked for, and the photos a model was shown. OpenStreetMap is
    there whenever the line came off a routing graph, whatever the last scoring could reach: the
    line is still OSM's when a refresh finds no layer to read (scope 14).
    """
    sources = [s for entry in plan.coverage.checked() for s in entry.providers or (entry.source,)]
    if plan.observations:
        sources.append("usgs_national_map")
    if plan.route.source != "imported":
        sources.append("osm")
    return sources


def credits(plan: Plan) -> str:
    """Who the map data in an exported course belongs to, on one line (scope 14).

    OpenStreetMap whenever the line came off a routing graph or was matched to one, which is
    every drawn plan and every repaired one that had a ways layer. A runner's own GPX that
    nothing was matched to owes nothing, and this is then empty.
    """
    owed = [each for each in attributions_for(sources_of(plan)) if each.share_alike]
    return "; ".join(each.line() for each in owed)


def render(sources: list[str]) -> str:
    """The attribution block for a plan sheet (scope 14)."""
    lines = [f"- {lic.line()}" for lic in attributions_for(sources)]
    for source in unattributed(sources):
        lines.append(f"- {source} (LICENCE NOT RECORDED)")
    if any(lic.share_alike for lic in attributions_for(sources)):
        lines.append(
            "- Derived databases (offline LTS table, routing graph) are ODbL-encumbered "
            "if distributed."
        )
    return "\n".join(lines) if lines else "- No external sources used."
