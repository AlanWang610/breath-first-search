"""How a golden route directory is run: one argv, for every reader that needs one.

`tests/golden/harness.py` runs goldens to pin what the scorers say, and `longrun label show`
runs one so a person can judge it (ADR 0048). A verdict is re-checked against the golden's
`expected.json` on every run of `tests/eval`, so the plan the person judged has to be the
plan that file was written from - produced by the same command with the same pinned inputs.
Two copies of this argv would be two chances for that to stop being true, and the copy that
drifted would be the one with no test over it. (`ui/gestures/seed.ts` keeps a third, in
TypeScript, and cites this file.)

Everything is pinned in the route directory. The caller runs the command with
`LONGRUN_OFFLINE=1`, and a loop golden's router is a port nothing listens on, so a request
that was not recorded fails as a loud `CacheMiss` rather than quietly reaching a GraphHopper
somebody happens to be running.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

#: Where the goldens live, relative to the repository root, which is where every command
#: that reads them runs from - the same convention as `tune`'s `tests/eval/pairs`.
DEFAULT_GOLDENS_DIR = Path("tests/golden/routes")

#: A port nothing listens on. A loop golden must replay its router answers, and pointing at
#: the default would let it succeed against whatever a developer happens to have running.
UNREACHABLE_ROUTER = "http://127.0.0.1:9"


def load_request(directory: Path) -> dict[str, Any]:
    return dict(yaml.safe_load((directory / "request.yaml").read_text(encoding="utf-8")) or {})


def is_golden(directory: Path) -> bool:
    """Keyed on `request.yaml`, not `route.gpx`: a generate-mode golden has no GPX."""
    return (directory / "request.yaml").is_file()


def golden_names(goldens: Path) -> list[str]:
    """Every golden under `goldens`, in a stable order."""
    if not goldens.is_dir():
        return []
    return sorted(d.name for d in goldens.iterdir() if is_golden(d))


def find_golden(goldens: Path, name: str) -> Path | None:
    """A golden by name, never by path, or `None`.

    A name arrives from a command line or a request body, and one that reaches outside the
    directory is refused for the reason ADR 0036 gives for plan ids: the read is a
    disclosure today and would be a write the day somebody adds one.
    """
    if not name or name != Path(name).name or name.startswith(".") or ":" in name:
        return None
    directory = goldens / name
    return directory if is_golden(directory) else None


def fixtures_of(directory: Path) -> Path:
    """A golden's layers: its own `fixtures/`, or a sibling's named by `fixtures_from:`.

    For a golden that asks a different question of the same ground (M22): a second date on
    kc-stateline's route needs kc-stateline's layers, and a copy would be 9.7 MB against
    ADR 0031's 64 MB cap for nothing. Named by golden, never by path, for `find_golden`'s
    reason. `ui/gestures/seed.ts` reads only its own seeds' `fixtures/`, none of which share.
    """
    shared = load_request(directory).get("fixtures_from")
    if not shared:
        return directory / "fixtures"
    sibling = find_golden(directory.parent, str(shared))
    if sibling is None:
        raise ValueError(f"{directory.name}: fixtures_from names no golden {shared!r}")
    return sibling / "fixtures"


def golden_args(directory: Path, out_dir: Path) -> list[str]:
    """The `longrun` argv that runs one golden into `out_dir`.

    `repair` for a directory that supplies its own geometry, and `plan` - the scope 8.1
    loop - for one whose `request.yaml` carries `from`, or `say`: a sentence, read
    by the recording in its cassette (M28), with `today` pinned because "tomorrow" is only a
    date once something says what today is.
    """
    request = load_request(directory)
    pinned = [
        arg
        for key in ("date", "start")
        if request.get(key) is not None
        for arg in (f"--{key}", str(request[key]))
    ]
    if request.get("say"):
        args = [
            "plan",
            "--say",
            str(request["say"]),
            "--today",
            str(request["today"]),
            *pinned,
            "--rounds",
            str(request.get("rounds", 5)),
        ]
    elif request.get("from"):
        args = [
            "plan",
            "--from",
            str(request["from"]),
            *(("--to", str(request["to"])) if request.get("to") else ()),
            *(arg for point in request.get("via") or () for arg in ("--via", str(point))),
            *(("--loop",) if request.get("loop") else ()),
            *pinned,
            "--rounds",
            str(request.get("rounds", 5)),
        ]
    else:
        # A golden pins what the scorers say about one line, so the line must not move.
        args = ["repair", str(directory / "route.gpx"), "--score-only", *pinned]
    args += [
        "--fixtures",
        str(fixtures_of(directory)),
        "--profile",
        str(directory / "profile.yaml"),
        "--snapshot",
        str(directory / "snapshot.json"),
        "--cache",
        str(directory / "cache.sqlite"),
        # The person running this may have a history and notes of their own, and a plan
        # judged against `expected.json` may not hold them (ADR 0071).
        "--no-standing",
    ]
    routed = bool(request.get("from") or request.get("say"))
    if routed:
        args += ["--router", UNREACHABLE_ROUTER]
    args += ["--out", str(out_dir)]
    if request.get("target_km") is not None:
        args += ["--target-km", str(request["target_km"])]
    if request.get("utc_offset_hours") is not None:
        args += ["--utc-offset", str(request["utc_offset_hours"])]
    return args


__all__ = [
    "DEFAULT_GOLDENS_DIR",
    "UNREACHABLE_ROUTER",
    "find_golden",
    "fixtures_of",
    "golden_args",
    "golden_names",
    "is_golden",
    "load_request",
]
