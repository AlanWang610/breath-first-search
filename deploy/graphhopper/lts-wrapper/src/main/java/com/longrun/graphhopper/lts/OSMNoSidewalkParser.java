package com.longrun.graphhopper.lts;

import com.graphhopper.reader.ReaderWay;
import com.graphhopper.routing.ev.BooleanEncodedValue;
import com.graphhopper.routing.ev.EdgeIntAccess;
import com.graphhopper.routing.util.parsers.TagParser;
import com.graphhopper.storage.IntsRef;

/**
 * Reads the synthetic OSM tag {@code no_sidewalk=yes} off a way into the {@code no_sidewalk}
 * encoded value (ADR 0133).
 *
 * <p>Like {@code lts}, the tag is not real OSM. {@code longrun.regions.tags} writes it from the
 * way's own {@code sidewalk=*} tags, so that the one reading of those the scorers use is the one
 * the graph holds, and there is no second one here.
 */
public final class OSMNoSidewalkParser implements TagParser {

    private final BooleanEncodedValue noSidewalkEnc;

    public OSMNoSidewalkParser(BooleanEncodedValue noSidewalkEnc) {
        this.noSidewalkEnc = noSidewalkEnc;
    }

    @Override
    public void handleWayTags(int edgeId, EdgeIntAccess edgeIntAccess, ReaderWay way, IntsRef relationFlags) {
        if (way.hasTag(LtsImportRegistry.NO_SIDEWALK, "yes")) {
            noSidewalkEnc.setBool(false, edgeId, edgeIntAccess, true);
        }
    }
}
