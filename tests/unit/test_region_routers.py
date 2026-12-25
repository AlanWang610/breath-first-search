"""One router per region: the registry, the generated configs, and region resolution.

The load-bearing test here is `test_the_committed_configs_are_what_the_generator_produces`.
`config-phoenix-lts.yml` was a hand-copy of the Bay Area's with two lines changed, and it
carried the Bay Area's extract command and bbox in its header for two milestones — wrong from
the moment it was written and invisible because nobody re-reads a config they did not change.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from longrun.core.models.geometry import LatLon
from longrun.regions.routers import (
    DEFAULT_URL,
    REGISTRY_PATH,
    RouterEntry,
    load_registry,
    region_for,
    render_config,
    resolve,
    router_url,
)

pytestmark = pytest.mark.skipif(
    not REGISTRY_PATH.exists(), reason="no deploy tree in this checkout"
)


@pytest.fixture(scope="module")
def registry() -> dict[str, RouterEntry]:
    return load_registry()


class TestRegistry:
    def test_every_built_region_has_an_entry(self, registry: dict[str, RouterEntry]) -> None:
        """A region with no entry cannot be served, and nothing else would say so."""
        specs = {p.stem for p in Path("deploy/regions").glob("*.yaml")} - {REGISTRY_PATH.stem}
        assert specs, "no region specs found"
        assert specs <= set(registry), f"no router entry for {specs - set(registry)}"

    def test_no_two_regions_share_a_port(self, registry: dict[str, RouterEntry]) -> None:
        """Including admin ports, which is why the gap between regions is two and not one.

        GraphHopper's admin connector is always `port + 1`. With consecutive ports the second
        region's HTTP port is the first region's admin port, and the collision surfaces at bind
        time as a message naming the wrong region.
        """
        used: dict[int, str] = {}
        for entry in registry.values():
            for port, role in ((entry.port, "http"), (entry.admin_port, "admin")):
                assert port not in used, (
                    f"{entry.region} {role} port {port} collides with {used[port]}"
                )
                used[port] = f"{entry.region} {role}"

    def test_the_bay_area_keeps_the_historical_default(
        self, registry: dict[str, RouterEntry]
    ) -> None:
        """`DEFAULT_URL` and `.env.example` both say 8989, so moving it breaks every old setup."""
        assert registry["bayarea"].url == DEFAULT_URL

    def test_a_missing_registry_is_not_an_error(self, tmp_path: Path) -> None:
        """A checkout with no deploy tree still plans against LONGRUN_GRAPHHOPPER_URL."""
        assert load_registry(tmp_path / "absent.yaml") == {}


class TestGeneratedConfigs:
    def test_the_committed_configs_are_what_the_generator_produces(
        self, registry: dict[str, RouterEntry]
    ) -> None:
        """`longrun region-config --check`, as a test. A hand-edit is reverted, not kept."""
        stale = []
        for name, entry in sorted(registry.items()):
            spec = Path(f"deploy/regions/{name}.yaml")
            if not spec.exists() or not entry.config_path.exists():
                continue
            current = entry.config_path.read_text(encoding="utf-8")
            if current != render_config(entry, spec):
                stale.append(entry.config_path.as_posix())
        assert not stale, f"run `uv run longrun region-config`: {', '.join(stale)} differ"

    def test_each_config_names_its_own_region_everywhere(
        self, registry: dict[str, RouterEntry]
    ) -> None:
        """The copy-paste failure, caught directly: Phoenix's header described the Bay Area."""
        for name, entry in sorted(registry.items()):
            if not entry.config_path.exists():
                continue
            text = entry.config_path.read_text(encoding="utf-8")
            others = [r for r in registry if r != name]
            assert not [r for r in others if r in text], (
                f"{entry.config_path} mentions another region"
            )

    def test_a_config_carries_the_lts_encoded_value(self, registry: dict[str, RouterEntry]) -> None:
        """Without it the import fails with `Unknown encoded value: lts` (ADR 0001)."""
        rendered = render_config(registry["ozarks"])
        assert "\n    lts\n" in rendered

    def test_ch_stays_off_so_the_custom_model_is_a_query_parameter(
        self, registry: dict[str, RouterEntry]
    ) -> None:
        """Scope 4.3. A contraction hierarchy bakes the custom model into the preparation."""
        rendered = render_config(registry["ozarks"])
        assert "profiles_ch: []" in rendered
        assert "profiles_lm:" in rendered

    def test_the_ports_come_from_the_registry(self, registry: dict[str, RouterEntry]) -> None:
        rendered = render_config(registry["boston"])
        assert f"port: {registry['boston'].port}" in rendered
        assert f"port: {registry['boston'].admin_port}" in rendered


class TestRouterUrl:
    """Most specific answer first, and the last two rungs keep every old setup working."""

    def test_an_explicit_url_wins(self, registry: dict[str, RouterEntry]) -> None:
        assert (
            router_url("ozarks", explicit="http://elsewhere:1/", env={}, registry=registry)
            == "http://elsewhere:1"
        )

    def test_a_per_region_variable_beats_the_registry(
        self, registry: dict[str, RouterEntry]
    ) -> None:
        env = {"LONGRUN_GRAPHHOPPER_URL_OZARKS": "http://box:9000"}
        assert router_url("ozarks", env=env, registry=registry) == "http://box:9000"

    def test_the_registry_answers_for_a_known_region(
        self, registry: dict[str, RouterEntry]
    ) -> None:
        assert router_url("ozarks", env={}, registry=registry).endswith(":8997")

    def test_the_single_region_variable_still_works(self, registry: dict[str, RouterEntry]) -> None:
        """The setup that predates this file: one region, one env var, no region named."""
        env = {"LONGRUN_GRAPHHOPPER_URL": "http://legacy:8989"}
        assert router_url(None, env=env, registry=registry) == "http://legacy:8989"

    def test_an_unknown_region_falls_back_rather_than_raising(
        self, registry: dict[str, RouterEntry]
    ) -> None:
        env = {"LONGRUN_GRAPHHOPPER_URL": "http://legacy:8989"}
        assert router_url("atlantis", env=env, registry=registry) == "http://legacy:8989"

    def test_with_nothing_set_it_is_the_default(self, registry: dict[str, RouterEntry]) -> None:
        assert router_url(None, env={}, registry=registry) == DEFAULT_URL


class _Box:
    """A region spec's worth of shape(), over a rectangle whose answer is known by eye."""

    def __init__(self, west: float, south: float, east: float, north: float) -> None:
        self._bounds = (west, south, east, north)

    def shape(self) -> object:
        from shapely.geometry import box

        return box(*self._bounds)


class TestRegionResolution:
    """A route drawn on the wrong region's graph is plausible and wrong, so it refuses."""

    SPECS = {
        "west": _Box(-123.0, 37.0, -122.0, 38.0),
        "east": _Box(-92.0, 37.0, -91.0, 38.0),
        "overlapping": _Box(-123.5, 36.5, -121.5, 38.5),
    }

    def test_a_route_inside_one_region_resolves(self) -> None:
        specs = {k: v for k, v in self.SPECS.items() if k != "overlapping"}
        match = region_for([LatLon(lat=37.5, lon=-122.5), LatLon(lat=37.6, lon=-122.4)], specs)
        assert match.region == "west"

    def test_a_route_straddling_two_regions_refuses_and_names_them(self) -> None:
        """Picking the start's region would give a NoRouteError naming the wrong cause."""
        specs = {k: v for k, v in self.SPECS.items() if k != "overlapping"}
        match = region_for([LatLon(lat=37.5, lon=-122.5), LatLon(lat=37.5, lon=-91.5)], specs)
        assert match.region is None
        assert match.candidates == ["east", "west"]
        assert "straddle" in match.reason

    def test_a_route_in_no_region_says_so(self) -> None:
        specs = {k: v for k, v in self.SPECS.items() if k != "overlapping"}
        match = region_for([LatLon(lat=10.0, lon=10.0)], specs)
        assert match.region is None
        assert match.candidates == []
        assert "no built region" in match.reason

    def test_two_regions_containing_the_route_is_ambiguous_not_arbitrary(self) -> None:
        match = region_for([LatLon(lat=37.5, lon=-122.5)], self.SPECS)
        assert match.region is None
        assert match.ambiguous
        assert set(match.candidates) == {"west", "overlapping"}
        assert "--region" in match.reason

    def test_no_waypoints_is_answered_rather_than_crashing(self) -> None:
        assert region_for([], self.SPECS).region is None


class TestResolve:
    """What `longrun plan` calls. Never raises, never guesses, always says which it used."""

    BAY = [LatLon(lat=37.7955, lon=-122.3937), LatLon(lat=37.7715, lon=-122.4686)]

    def test_the_waypoints_pick_the_region(self) -> None:
        chosen = resolve(self.BAY, env={})
        assert chosen.region == "bayarea"
        assert chosen.url.endswith(":8989")

    def test_an_explicit_router_skips_resolution_entirely(self) -> None:
        chosen = resolve(self.BAY, explicit="http://box:1/", env={})
        assert chosen.url == "http://box:1"

    def test_a_named_region_is_not_second_guessed(self) -> None:
        """`--region` is the answer to an ambiguous route, so it must not be re-derived."""
        chosen = resolve(self.BAY, region="ozarks", env={})
        assert chosen.region == "ozarks"
        assert chosen.url.endswith(":8997")

    def test_a_straddling_route_falls_back_and_says_why(self) -> None:
        """Refusing outright would break every one-region setup; guessing is worse."""
        chosen = resolve(
            [LatLon(lat=37.7955, lon=-122.3937), LatLon(lat=42.3550, lon=-71.0656)], env={}
        )
        assert chosen.region is None
        assert "straddle" in chosen.note
        assert "bayarea" in chosen.note and "boston" in chosen.note

    def test_a_route_nowhere_near_a_built_region_still_gets_a_router(self) -> None:
        chosen = resolve([LatLon(lat=51.5, lon=-0.12)], env={})
        assert chosen.region is None
        assert chosen.url == DEFAULT_URL


class TestGraphIdentity:
    """What the route cache keys on, and why every pre-M9 cassette still replays."""

    def test_a_snapshot_with_no_graph_pin_keys_on_the_extract_date(self) -> None:
        """Every golden's `snapshot.json` is in this state, so all five must be unaffected."""
        from longrun.core.models.plan import SnapshotPins

        assert SnapshotPins(osm_extract_date="2026-09-04").graph_identity == "2026-09-04"

    def test_the_composite_pin_wins_when_present(self) -> None:
        from longrun.core.models.plan import SnapshotPins

        pins = SnapshotPins(osm_extract_date="2026-09-04", graph="2026-09-04+lts1")
        assert pins.graph_identity == "2026-09-04+lts1"

    def test_a_rules_change_re_keys_without_the_extract_moving(self) -> None:
        """The staleness the extract date alone cannot express: same input, different rules."""
        from longrun.core.models.plan import SnapshotPins

        one = SnapshotPins(osm_extract_date="2026-09-04", graph="2026-09-04+lts1")
        two = SnapshotPins(osm_extract_date="2026-09-04", graph="2026-09-04+lts2")
        assert one.graph_identity != two.graph_identity

    def test_an_empty_snapshot_pins_nothing_rather_than_inventing_a_value(self) -> None:
        from longrun.core.models.plan import SnapshotPins

        assert SnapshotPins().graph_identity is None


class TestWhatWouldGetItARegion:
    """The hint is shown to somebody who was refused, so it has to be about what stopped them."""

    DENVER = LatLon(lat=39.7392, lon=-104.9903)
    FERRY = LatLon(lat=37.7955, lon=-122.3937)
    #: Boston's polygon ends south of here.
    BESIDE = LatLon(lat=42.9, lon=-71.06)
    BOSTON = LatLon(lat=42.36, lon=-71.06)

    def test_a_place_in_no_region_may_have_one_built(self) -> None:
        found = resolve([self.DENVER, self.DENVER], env={})
        assert found.outside and "longrun build-region" in (found.hint or "")

    def test_away_from_the_repository_it_says_where_regions_are_read_from(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Every region is missing there, and building another is not what would help."""
        monkeypatch.chdir(tmp_path)
        found = resolve([self.FERRY, self.FERRY], env={})
        assert str(tmp_path) in (found.hint or "")
        assert "build-region" not in (found.hint or "")
        assert found.outside == (), "nothing is known of where the point is"

    def test_a_point_just_outside_a_region_is_named_with_the_region(self) -> None:
        found = resolve([self.BOSTON, self.BESIDE], env={})
        assert found.outside == (self.BESIDE,)
        assert "42.9000,-71.0600 is outside boston" in (found.hint or "")
        assert "build-region" not in (found.hint or "")

    def test_two_cities_are_not_one_place_without_a_region(self) -> None:
        found = resolve([self.BOSTON, self.FERRY], env={})
        assert found.region is None and found.outside == () and found.hint is None


class TestTheBuiltRegionsHoldTheScopesDistances:
    """Scope 1 promises 20 to 100 km. Portland's box was 24 km corner to corner and refused
    Gresham, Kansas City's refused Olathe, and Boston's was 15 km (ADR 0122)."""

    @pytest.mark.parametrize(
        ("region", "start", "finish"),
        [
            ("pdxvan", (45.5290, -122.6768), (45.4979, -122.4330)),  # Union Station to Gresham
            ("pdxvan", (45.5221, -122.9898), (45.4979, -122.4330)),  # Hillsboro to Gresham
            ("pdxvan", (45.3573, -122.6068), (45.7810, -122.5330)),  # Oregon City, Battle Ground
            ("kcmetro", (39.0849, -94.5842), (38.8839, -94.8189)),  # Union Station to Olathe
            ("kcmetro", (38.8108, -94.9272), (39.2461, -94.4191)),  # Gardner to Liberty
            ("kcmetro", (38.9145, -94.3760), (39.0911, -94.4155)),  # Lee's Summit, Independence
            ("boston", (42.2297, -71.5178), (42.3499, -71.0790)),  # the marathon's line
            ("boston", (42.2297, -71.5178), (42.5224, -70.8955)),  # Hopkinton to Salem
            ("boston", (42.4849, -71.2770), (42.2085, -71.0965)),  # Bedford to the Blue Hills
            ("boston", (42.4600, -71.0930), (42.5000, -70.8578)),  # the Fells to Marblehead
        ],
    )
    def test_both_ends_are_in_one_region(
        self, region: str, start: tuple[float, float], finish: tuple[float, float]
    ) -> None:
        ends = [LatLon(lat=lat, lon=lon) for lat, lon in (start, finish)]
        assert resolve(ends, env={}).region == region
