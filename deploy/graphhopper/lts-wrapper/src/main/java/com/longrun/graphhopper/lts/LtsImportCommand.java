package com.longrun.graphhopper.lts;

import com.graphhopper.GraphHopper;
import com.graphhopper.GraphHopperConfig;
import com.graphhopper.application.GraphHopperServerConfiguration;
import io.dropwizard.core.cli.ConfiguredCommand;
import io.dropwizard.core.setup.Bootstrap;
import java.io.IOException;
import java.nio.file.Path;
import net.sourceforge.argparse4j.inf.Namespace;

/**
 * Drop-in replacement for GraphHopper's own {@code import} command, differing in two things:
 * {@link GraphHopper#setImportRegistry} is called before {@code init}, so {@code lts} is a name
 * the importer recognises, and a config that asks for elevation gets the region's own ground
 * ({@link GroundGrid}) in place of the provider it names.
 *
 * <p>Reads the identical Dropwizard YAML the server reads, which matters: {@code
 * GraphHopper.load()} refuses a graph whose stored {@code profiles} string differs from the
 * configured one, so import and serve must be driven from the same file.
 */
public final class LtsImportCommand extends ConfiguredCommand<GraphHopperServerConfiguration> {

    /** Where the ground is. {@code longrun router-import} writes the file and sets this. */
    static final String GROUND_PROPERTY = "longrun.ground";

    public LtsImportCommand() {
        super("import", "builds the graphhopper graph, with the custom `lts` encoded value");
    }

    @Override
    protected void run(Bootstrap<GraphHopperServerConfiguration> bootstrap,
                       Namespace namespace,
                       GraphHopperServerConfiguration configuration) throws IOException {
        GraphHopperConfig config = configuration.getGraphHopperConfiguration();
        GroundGrid ground = ground(config);
        GraphHopper graphHopper = new GraphHopper();
        graphHopper.setImportRegistry(new LtsImportRegistry(ground));
        graphHopper.init(config);
        if (ground != null) graphHopper.setElevationProvider(ground);
        graphHopper.importAndClose();
        if (ground != null) {
            System.out.println("ground: " + ground.unknown() + " point(s) with no elevation, stored as 0");
        }
    }

    /** Refuses rather than falling back to the provider the config names, which would download. */
    private static GroundGrid ground(GraphHopperConfig config) throws IOException {
        if ("noop".equals(config.getString("graph.elevation.provider", "noop"))) return null;
        String file = System.getProperty(GROUND_PROPERTY);
        if (file == null) {
            throw new IllegalArgumentException("this config wants elevation and -D" + GROUND_PROPERTY
                    + " names no ground; import it with `longrun router-import`");
        }
        return new GroundGrid(Path.of(file));
    }
}
