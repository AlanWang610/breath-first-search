package com.longrun.graphhopper.lts;

import com.graphhopper.reader.ReaderWay;
import com.graphhopper.routing.ev.DecimalEncodedValue;
import com.graphhopper.routing.ev.EdgeIntAccess;
import com.graphhopper.routing.util.parsers.TagParser;
import com.graphhopper.storage.IntsRef;
import com.graphhopper.util.DistanceCalcEarth;
import com.graphhopper.util.PointList;

/**
 * Fills GraphHopper's own {@code average_slope} and {@code max_slope} (percent, positive uphill)
 * from the ground under the whole edge, not only under the points somebody drew.
 *
 * <p>GraphHopper's calculator reads the height at each mapped point. A straight road is mapped
 * with two, so one that goes over a hill between them is flat to it. Here the edge is sampled
 * every ten metres and the steepest slope is taken over {@link #RUN_M} of travel, the same
 * window {@code longrun.core.geo.dem} smooths a plan's grades over.
 *
 * <p>A bridge or a tunnel is 0: the ground model has neither, so what lies under or over one is
 * the river or the hill, and not the way.
 */
public final class GroundSlopeParser implements TagParser {

    static final double RUN_M = 50;
    static final double STEP_M = 10;
    /** GraphHopper's own floor: a shorter edge has no slope worth the name. */
    static final double MIN_LENGTH_M = 8;

    private final GroundGrid grid;
    private final DecimalEncodedValue maxSlope;
    private final DecimalEncodedValue averageSlope;

    /** Either encoded value may be null, when the config does not list it. */
    public GroundSlopeParser(GroundGrid grid, DecimalEncodedValue maxSlope, DecimalEncodedValue averageSlope) {
        this.grid = grid;
        this.maxSlope = maxSlope;
        this.averageSlope = averageSlope;
    }

    @Override
    public void handleWayTags(int edgeId, EdgeIntAccess access, ReaderWay way, IntsRef relationFlags) {
        PointList line = way.getTag("point_list", null);
        double[] slopes = line == null || line.size() < 2 || leavesTheGround(way)
                ? new double[] {0, 0}
                : slopes(line);
        set(averageSlope, edgeId, access, slopes[0]);
        set(maxSlope, edgeId, access, slopes[1]);
    }

    private static boolean leavesTheGround(ReaderWay way) {
        return !"no".equals(way.getTag("bridge", "no")) || !"no".equals(way.getTag("tunnel", "no"));
    }

    private static void set(DecimalEncodedValue value, int edgeId, EdgeIntAccess access, double slope) {
        if (value == null) return;
        double stored = Math.min(Math.abs(slope), value.getMaxStorableDecimal());
        value.setDecimal(slope < 0, edgeId, access, stored);
    }

    /** {average, steepest}, in percent. */
    private double[] slopes(PointList line) {
        int points = line.size();
        double[] along = new double[points];
        for (int i = 1; i < points; i++) {
            along[i] = along[i - 1] + DistanceCalcEarth.DIST_EARTH.calcDist(
                    line.getLat(i - 1), line.getLon(i - 1), line.getLat(i), line.getLon(i));
        }
        double length = along[points - 1];
        if (length < MIN_LENGTH_M) return new double[] {0, 0};

        int steps = Math.max(1, (int) Math.round(length / STEP_M));
        double step = length / steps;
        double[] ground = new double[steps + 1];
        for (int i = 0, at = 0; i <= steps; i++) {
            double d = Math.min(i * step, length);
            while (at < points - 2 && along[at + 1] < d) at++;
            double span = along[at + 1] - along[at];
            double t = span <= 0 ? 0 : Math.min((d - along[at]) / span, 1);
            ground[i] = grid.ground(
                    line.getLat(at) + t * (line.getLat(at + 1) - line.getLat(at)),
                    line.getLon(at) + t * (line.getLon(at + 1) - line.getLon(at)));
        }
        double average = percent(ground[steps] - ground[0], length);
        int run = Math.min(steps, Math.max(1, (int) Math.round(RUN_M / step)));
        double steepest = average;
        for (int i = 0; i + run <= steps; i++) {
            double here = percent(ground[i + run] - ground[i], run * step);
            if (Math.abs(here) > Math.abs(steepest)) steepest = here;
        }
        return new double[] {average, steepest};
    }

    private static double percent(double rise, double run) {
        double slope = 100 * rise / run;
        return Double.isNaN(slope) ? 0 : slope;
    }
}
