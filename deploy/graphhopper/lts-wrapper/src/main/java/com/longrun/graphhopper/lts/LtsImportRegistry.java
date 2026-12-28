package com.longrun.graphhopper.lts;

import com.graphhopper.routing.ev.AverageSlope;
import com.graphhopper.routing.ev.DecimalEncodedValue;
import com.graphhopper.routing.ev.DefaultImportRegistry;
import com.graphhopper.routing.ev.EncodedValueLookup;
import com.graphhopper.routing.ev.ImportRegistry;
import com.graphhopper.routing.ev.ImportUnit;
import com.graphhopper.routing.ev.IntEncodedValueImpl;
import com.graphhopper.routing.ev.MaxSlope;
import com.graphhopper.routing.ev.SimpleBooleanEncodedValue;

/**
 * An {@link ImportRegistry} that knows two extra encoded values, {@code lts} and
 * {@code no_sidewalk}, and delegates every other name to {@link DefaultImportRegistry}. Given the region's ground it also fills
 * GraphHopper's own slope encoded values from it ({@link GroundSlopeParser}).
 *
 * <p>Two things make this work without forking GraphHopper:
 *
 * <ol>
 *   <li>{@code ImportRegistry} is a single-method interface and
 *       {@code GraphHopper.setImportRegistry} is public, so the registry is replaceable from
 *       outside. It is consulted only by {@code GraphHopper.prepareImport()}, i.e. only on the
 *       import path.
 *   <li>Each encoded value is a stock class ({@link IntEncodedValueImpl},
 *       {@link SimpleBooleanEncodedValue}), not a custom subclass. The
 *       built graph serialises it into {@code properties} and
 *       {@code EncodingManager.fromProperties} reconstructs it on load with no registry
 *       involved -- so an unmodified {@code graphhopper-web} jar can serve a graph that
 *       contains them.
 * </ol>
 *
 * <p>3 bits store 0..7. 0 means "no lts tag on this way"; 1..4 are the Furth levels.
 * {@code no_sidewalk} is false on a road nobody has tagged: unknown is not missing.
 */
public final class LtsImportRegistry implements ImportRegistry {

    public static final String KEY = "lts";
    public static final int MIN_LTS = 1;
    public static final int MAX_LTS = 4;
    private static final int BITS = 3;

    public static final String NO_SIDEWALK = "no_sidewalk";

    /** The unit GraphHopper's slope encoded values name as the parser that fills them. */
    private static final String SLOPES = "slope_calculator";

    private final ImportRegistry delegate = new DefaultImportRegistry();
    private final GroundGrid ground;

    /** {@code ground} is null for a config without elevation. */
    public LtsImportRegistry(GroundGrid ground) {
        this.ground = ground;
    }

    @Override
    public ImportUnit createImportUnit(String name) {
        if (KEY.equals(name)) {
            return ImportUnit.create(
                    KEY,
                    props -> new IntEncodedValueImpl(KEY, BITS, false),
                    (lookup, props) -> new OSMLtsParser(lookup.getIntEncodedValue(KEY)));
        }
        if (NO_SIDEWALK.equals(name)) {
            return ImportUnit.create(
                    NO_SIDEWALK,
                    props -> new SimpleBooleanEncodedValue(NO_SIDEWALK),
                    (lookup, props) -> new OSMNoSidewalkParser(lookup.getBooleanEncodedValue(NO_SIDEWALK)));
        }
        if (SLOPES.equals(name) && ground != null) {
            return ImportUnit.create(
                    SLOPES,
                    null,
                    (lookup, props) -> new GroundSlopeParser(
                            ground, slope(lookup, MaxSlope.KEY), slope(lookup, AverageSlope.KEY)));
        }
        return delegate.createImportUnit(name);
    }

    private static DecimalEncodedValue slope(EncodedValueLookup lookup, String key) {
        return lookup.hasEncodedValue(key) ? lookup.getDecimalEncodedValue(key) : null;
    }
}
