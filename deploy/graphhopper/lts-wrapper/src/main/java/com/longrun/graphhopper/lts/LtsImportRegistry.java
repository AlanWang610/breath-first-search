package com.longrun.graphhopper.lts;

import com.graphhopper.routing.ev.AverageSlope;
import com.graphhopper.routing.ev.DecimalEncodedValue;
import com.graphhopper.routing.ev.DefaultImportRegistry;
import com.graphhopper.routing.ev.EncodedValueLookup;
import com.graphhopper.routing.ev.ImportRegistry;
import com.graphhopper.routing.ev.ImportUnit;
import com.graphhopper.routing.ev.IntEncodedValueImpl;
import com.graphhopper.routing.ev.MaxSlope;

/**
 * An {@link ImportRegistry} that knows one extra encoded value, {@code lts}, and delegates
 * every other name to {@link DefaultImportRegistry}. Given the region's ground it also fills
 * GraphHopper's own slope encoded values from it ({@link GroundSlopeParser}).
 *
 * <p>Two things make this work without forking GraphHopper:
 *
 * <ol>
 *   <li>{@code ImportRegistry} is a single-method interface and
 *       {@code GraphHopper.setImportRegistry} is public, so the registry is replaceable from
 *       outside. It is consulted only by {@code GraphHopper.prepareImport()}, i.e. only on the
 *       import path.
 *   <li>The encoded value is a stock {@link IntEncodedValueImpl}, not a custom subclass. The
 *       built graph serialises it into {@code properties} and
 *       {@code EncodingManager.fromProperties} reconstructs it on load with no registry
 *       involved -- so an unmodified {@code graphhopper-web} jar can serve a graph that
 *       contains {@code lts}.
 * </ol>
 *
 * <p>3 bits store 0..7. 0 means "no lts tag on this way"; 1..4 are the Furth levels.
 */
public final class LtsImportRegistry implements ImportRegistry {

    public static final String KEY = "lts";
    public static final int MIN_LTS = 1;
    public static final int MAX_LTS = 4;
    private static final int BITS = 3;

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
