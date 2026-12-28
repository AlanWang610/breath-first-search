"""Shared fixtures.

Golden and contract tests must not touch the network: adapters are served from recorded
cassettes, and the router is either a local GraphHopper instance or a recorded response.
Anything that genuinely needs a live service is marked `network` and skipped by default.

That claim is enforced here rather than merely stated: `_block_network` fails any test not
marked `network` that opens an off-host socket, so "a test reached the internet" is a loud,
specific failure instead of a slow, flaky one.

`_clear_longrun_env` does the same job for configuration: the suite must not pass or fail
because of what someone happens to have exported.
"""

from __future__ import annotations

import os
import socket
from collections.abc import Iterator
from pathlib import Path

import pytest

from longrun.goldens import UNREACHABLE_ROUTER
from longrun.regions.routers import ENV_PREFIX, load_registry

_ALLOWED_HOSTS = {"127.0.0.1", "::1", "localhost"}

#: What names a router: the one for everywhere, and one for each region in the registry.
_ROUTER_ENV = (
    "LONGRUN_GRAPHHOPPER_URL",
    *(f"{ENV_PREFIX}{region.upper()}" for region in load_registry()),
)


class NetworkAccessError(RuntimeError):
    """A test that is not marked `network` attempted an off-host connection."""


@pytest.fixture(autouse=True)
def _block_network(request: pytest.FixtureRequest) -> Iterator[None]:
    """Fail non-`network` tests that open an off-host socket.

    Refused by name before DNS is asked, as well as by address: one host has several addresses
    and hands them out in turn, so a sheet that quotes the refusal would differ between runs.
    """
    if request.node.get_closest_marker("network"):
        yield
        return

    real_connect = socket.socket.connect
    real_getaddrinfo = socket.getaddrinfo

    def refuse(host: object) -> NetworkAccessError:
        return NetworkAccessError(
            f"blocked connection to {host!r}: mark the test `network`, or serve it "
            f"from the cache in offline mode"
        )

    def guarded(self: socket.socket, address, *args, **kwargs):  # type: ignore[no-untyped-def]
        host = address[0] if isinstance(address, tuple) else address
        if str(host) not in _ALLOWED_HOSTS:
            raise refuse(host)
        return real_connect(self, address, *args, **kwargs)

    def guarded_getaddrinfo(host, *args, **kwargs):  # type: ignore[no-untyped-def]
        name = host.decode() if isinstance(host, bytes) else host
        if name and name not in _ALLOWED_HOSTS:
            raise refuse(name)
        return real_getaddrinfo(host, *args, **kwargs)

    socket.socket.connect = guarded  # type: ignore[method-assign]
    socket.getaddrinfo = guarded_getaddrinfo
    try:
        yield
    finally:
        socket.socket.connect = real_connect  # type: ignore[method-assign]
        socket.getaddrinfo = real_getaddrinfo


#: The address `public_dns` gives every name: public, and nothing connects to it.
PUBLIC_ADDRESS = "93.184.215.14"


@pytest.fixture
def public_dns(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """A resolver a test controls: names it adds, and `PUBLIC_ADDRESS` for every other.

    A page from the open web is fetched at the address its host resolved to
    (`http.get_public_bytes`), so a mocked response is registered under the address.
    """
    names: dict[str, str] = {}

    def resolve(host: str, port: int, *args: object, **kwargs: object) -> list[tuple]:
        address = names.get(host, PUBLIC_ADDRESS)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, port)) for a in address.split()]

    monkeypatch.setattr("longrun.adapters.http.socket.getaddrinfo", resolve)
    return names


@pytest.fixture(autouse=True)
def _block_model(request: pytest.FixtureRequest) -> Iterator[None]:
    """Fail non-`network` tests that reach a language model (ADR 0015).

    The socket block above would catch it too, eventually and obscurely. This makes it a
    loud, specific failure at the layer that caused it - `RuntimeError: Model requests are
    not allowed` - which is what `_block_network` does for sockets and for the same reason.

    It also matters that the *loop* never needs one: every call site has a deterministic
    path, so a suite that silently acquired a model dependency would still pass on a
    developer's machine and fail in CI. This makes it fail on both.
    """
    if request.node.get_closest_marker("network"):
        yield
        return
    try:
        from pydantic_ai import models
    except ImportError:  # pragma: no cover - the `agent` extra is not installed
        yield
        return

    previous = models.ALLOW_MODEL_REQUESTS
    models.ALLOW_MODEL_REQUESTS = False
    try:
        yield
    finally:
        models.ALLOW_MODEL_REQUESTS = previous


@pytest.fixture(autouse=True)
def _clear_longrun_env(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> None:
    """Run every test against a clean `LONGRUN_*` environment.

    Ambient configuration is exactly the kind of thing that makes a suite pass on one
    machine and fail on another: a developer with `LONGRUN_OFFLINE=1` exported would see
    different behaviour from CI, and the difference would look like a flaky test rather
    than a stale shell. A test that wants one of these sets it explicitly.
    """
    live = request.node.get_closest_marker("network") is not None
    # The database too: a live test that is told to use another must not read the default one.
    kept = live_test_credentials() | {"LONGRUN_POSTGIS_DSN"} if live else frozenset()
    for name in [key for key in os.environ if key.startswith("LONGRUN_") and key not in kept]:
        monkeypatch.delenv(name, raising=False)
    # `ANTHROPIC_API_KEY` does not start with `LONGRUN_`, so the loop above never saw it -
    # and a developer with a real key exported would have had tests reaching a model that
    # pass in CI, which is the exact difference this fixture exists to prevent.
    #
    # Kept for `network` tests, which are the ones allowed to use it: a live test that
    # cleared the credential it needs would skip forever and look like it was passing.
    if not live:
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        # A plan with no fixture reads the region database (ADR 0090), and localhost is not
        # blocked: without this a developer with a built region would test against their map.
        monkeypatch.setenv("LONGRUN_POSTGIS_DSN", "none")
        # The same for the routers: with none named, a plan asks the port the registry gives its
        # region, and a router listening there changes the sheet - or, when it is busy, costs
        # every test thirty seconds of waiting and then changes it.
        for name in _ROUTER_ENV:
            monkeypatch.setenv(name, UNREACHABLE_ROUTER)


@pytest.fixture(autouse=True)
def _no_local_routers(
    _clear_longrun_env: None, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    """Point every region's router at a closed port, so a unit test never asks this machine's.

    Localhost is not blocked, and a repair looks for the router of the region its line is in:
    the day a Bay Area graph was first served here, forty tests of the command each waited half
    a minute for it to match a line that runs into the bay. A contract test is the one that
    means to ask, and skips where nothing answers.
    """
    if "contract" in request.path.parts or request.node.get_closest_marker("network"):
        return
    from longrun.regions.routers import ENV_PREFIX, load_registry

    for region in load_registry():
        monkeypatch.setenv(f"{ENV_PREFIX}{region.upper()}", "http://127.0.0.1:1")


def live_test_credentials() -> frozenset[str]:
    """Every key a `network` test may keep: the env var of each `keys.ALL_KEYS` entry (M18).

    The reasoning that spared `ANTHROPIC_API_KEY`, applied to the rest. Until M18 every
    `LONGRUN_*` key was cleared for live tests too, so the keyed live check in
    `test_keyed_adapters` skipped on every machine, a key exported or not - "verified live
    with the key" was a claim no test could make. A non-`network` test still sees none of
    them, so CI and a developer with keys exported run the same offline suite.
    """
    from longrun.adapters.keys import ALL_KEYS

    return frozenset(key.env_var for key in ALL_KEYS)


@pytest.fixture(autouse=True)
def _labels_stay_out_of_home(
    _clear_longrun_env: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Point the label ledger at this test's own directory (ADR 0048).

    Clearing `LONGRUN_*` alone is not enough here: with nothing set, the ledger falls back
    to `~/.longrun/labels`, which is where a runner's real labels are. A test that recorded
    a verdict would add a label nobody gave to the ledger `longrun tune` fits on - the exact
    failure the ledger exists to prevent, caused by the suite that is meant to catch it.
    Depends on `_clear_longrun_env` so it runs after it rather than being cleared by it.
    """
    monkeypatch.setenv("LONGRUN_LABELS_DIR", str(tmp_path / "labels"))


@pytest.fixture(autouse=True)
def _no_staged_terrain(
    _clear_longrun_env: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Hide the regions this machine has built (ADR 0089), so a test's ground is its own."""
    monkeypatch.setenv("LONGRUN_TERRAIN_DIR", str(tmp_path / "no-terrain"))


@pytest.fixture(autouse=True)
def _nothing_from_the_checkout(monkeypatch: pytest.MonkeyPatch) -> None:
    """Leave an empty folder empty: a test that moves to one means to have no region and no data,
    and the checkout this suite is run from has both (ADR 0148)."""
    monkeypatch.setattr("longrun.core.data.where.checkout", lambda: None)


@pytest.fixture(autouse=True)
def _profile_stays_out_of_home(
    _clear_longrun_env: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Point the default preference profile at a file this test does not have.

    The same hole as the ledger's, one directory over: with nothing set, `load_profile()`
    reads `~/.longrun/profile.yaml`, and since M24 that can hold a vector fitted to a runner's
    own answers. A test that planned a route would draw it with that vector - a request no
    cassette recorded - and pass in CI while failing on the one machine that has labels.
    A subdirectory, so a test that writes its own `tmp_path / "profile.yaml"` and passes it
    explicitly is not also reading it by default.
    """
    monkeypatch.setenv("LONGRUN_PROFILE_PATH", str(tmp_path / "home" / "profile.yaml"))


#: Where a test that asks for the default place finds nothing, and where nothing can be made.
NOBODYS_CACHE = Path(os.devnull) / "longrun-cache"


@pytest.fixture(autouse=True, scope="session")
def _no_cache_in_home() -> Iterator[None]:
    """For a fixture of a whole module, which runs before the one below and may plan a route."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("LONGRUN_CACHE_DIR", "none")
        patch.setattr("longrun.core.data.cache.USER_CACHE_DIR", NOBODYS_CACHE)
        yield


@pytest.fixture(autouse=True)
def _cache_stays_out_of_home(_clear_longrun_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep nothing between tests, and nothing in `~/.longrun/cache` (ADR 0145).

    With nothing set a command answers from the runner's own cache: a test would pass on what a
    person's last plan was told, and leave its made-up answers there for their next one.
    """
    monkeypatch.setenv("LONGRUN_CACHE_DIR", "none")


@pytest.fixture(scope="session")
def repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


@pytest.fixture(scope="session")
def fixtures_dir(repo_root: Path) -> Path:
    return repo_root / "tests" / "fixtures"


def pytest_addoption(parser: pytest.Parser) -> None:
    """`--update-golden` rewrites golden expectations instead of asserting against them.

    Declared here because pytest only reads `pytest_addoption` from the root conftest.
    """
    parser.addoption(
        "--update-golden",
        action="store_true",
        default=False,
        help="Rewrite tests/golden/routes/*/expected.json from this run, then review the diff.",
    )


@pytest.fixture
def update_golden(request: pytest.FixtureRequest) -> bool:
    return bool(request.config.getoption("--update-golden"))
