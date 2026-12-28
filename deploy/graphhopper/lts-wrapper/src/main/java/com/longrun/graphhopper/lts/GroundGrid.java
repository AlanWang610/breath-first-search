package com.longrun.graphhopper.lts;

import com.graphhopper.reader.dem.ElevationProvider;
import java.io.IOException;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.FloatBuffer;
import java.nio.channels.FileChannel;
import java.nio.charset.StandardCharsets;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;

/**
 * The region's own staged 3DEP ground, as GraphHopper's elevation source.
 *
 * <p>GraphHopper's providers each download a global product at 30 to 90 m, in whole metres. The
 * region build already holds the ten-metre ground every other elevation figure in a plan comes
 * from, so the graph reads that one: a hill the router avoids is then the hill the sheet shows.
 *
 * <p>The file is written by {@code longrun.regions.terrain.write_grid}: a 48-byte little-endian
 * header (magic, width, height, west, north, cell width, cell height) and then the cells as
 * float32, north row first. It is memory-mapped, so the size of a region costs no heap.
 */
public final class GroundGrid implements ElevationProvider {

    static final String MAGIC = "LRGRID01";
    static final int HEADER_BYTES = 48;
    /** A mapping is limited to 2 GB, and the Bay Area's extract is most of that. */
    private static final long CHUNK_BYTES = 1L << 30;

    private final int width;
    private final int height;
    private final double west;
    private final double north;
    private final double cellLon;
    private final double cellLat;
    private final int rowsPerChunk;
    private final FloatBuffer[] chunks;
    private long unknown;

    public GroundGrid(Path file) throws IOException {
        try (FileChannel channel = FileChannel.open(file, StandardOpenOption.READ)) {
            ByteBuffer header = ByteBuffer.allocate(HEADER_BYTES).order(ByteOrder.LITTLE_ENDIAN);
            while (header.hasRemaining() && channel.read(header) >= 0) { }
            header.flip();
            byte[] magic = new byte[MAGIC.length()];
            if (header.remaining() < HEADER_BYTES) throw new IOException(file + " is not a ground grid");
            header.get(magic);
            if (!MAGIC.equals(new String(magic, StandardCharsets.US_ASCII))) {
                throw new IOException(file + " is not a ground grid");
            }
            width = header.getInt();
            height = header.getInt();
            west = header.getDouble();
            north = header.getDouble();
            cellLon = header.getDouble();
            cellLat = header.getDouble();
            long rowBytes = 4L * width;
            if (width < 2 || height < 2 || channel.size() != HEADER_BYTES + rowBytes * height) {
                throw new IOException(file + " is cut short: " + width + " by " + height
                        + " cells do not make " + channel.size() + " bytes");
            }
            rowsPerChunk = (int) (CHUNK_BYTES / rowBytes);
            chunks = new FloatBuffer[(height + rowsPerChunk - 1) / rowsPerChunk];
            for (int i = 0; i < chunks.length; i++) {
                long first = (long) i * rowsPerChunk;
                long rows = Math.min(rowsPerChunk, height - first);
                chunks[i] = channel
                        .map(FileChannel.MapMode.READ_ONLY, HEADER_BYTES + first * rowBytes, rows * rowBytes)
                        .order(ByteOrder.LITTLE_ENDIAN)
                        .asFloatBuffer();
            }
        }
    }

    /**
     * The ground here, bilinear between cell centres; NaN where the source has none. A point
     * outside the grid reads its nearest edge cell: an extract keeps whole ways, so some leave
     * the box, and a zero there would be a cliff on the edge that crosses it.
     */
    double ground(double lat, double lon) {
        double x = Math.min(Math.max((lon - west) / cellLon - 0.5, 0), width - 1.0);
        double y = Math.min(Math.max((north - lat) / cellLat - 0.5, 0), height - 1.0);
        int col = Math.min((int) x, width - 2);
        int row = Math.min((int) y, height - 2);
        double fx = x - col;
        double fy = y - row;
        double top = cell(row, col) * (1 - fx) + cell(row, col + 1) * fx;
        double bottom = cell(row + 1, col) * (1 - fx) + cell(row + 1, col + 1) * fx;
        return top * (1 - fy) + bottom * fy;
    }

    private double cell(int row, int col) {
        return chunks[row / rowsPerChunk].get((row % rowsPerChunk) * width + col);
    }

    /** GraphHopper has no word for unknown, so open water and holes are sea level, and counted. */
    @Override
    public double getEle(double lat, double lon) {
        double here = ground(lat, lon);
        if (!Double.isNaN(here)) return here;
        unknown++;
        return 0;
    }

    long unknown() {
        return unknown;
    }

    @Override
    public boolean canInterpolate() {
        return false;
    }

    @Override
    public void release() { }
}
