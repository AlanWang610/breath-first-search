"""`deploy/graphhopper/start.sh` against stubs: no router, no systemd and no port is touched.

`systemctl`, `systemd-run`, `curl` and `sleep` are scripts in a folder of the test's own, first on
the path. What each region's port answers and what each unit does is a file beside them.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from longrun.regions.routers import load_registry

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("bash") is None, reason="a bash script for systemd"
)

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "deploy/graphhopper/start.sh"
PORTS = {"bayarea": 8989, "phoenix": 8991, "kcmetro": 8993, "boston": 8995}
PORTS |= {"ozarks": 8997, "pdxvan": 8999}

#: `port.<n>` holds a status and a body. `unit.<name>` is there while the unit is active.
STUBS = {
    "curl": """
for a in "$@"; do case "$a" in localhost:*) url="$a";; -*f*) fails=1;; esac; done
port="${url#localhost:}"; path="/${port#*/}"; port="${port%%/*}"
if [ -f "$S/hangs" ] && [ "$path" = /health ]; then
  echo "poll $port" >> "$S/calls"; /bin/sleep 2; exit 28
fi
[ -f "$S/port.$port" ] || exit 7
read -r status body < "$S/port.$port"
[ "$path" = /health ] || status=404
[ -n "${fails:-}" ] && [ "$status" -ge 400 ] && exit 22
echo "$body"
""",
    "systemctl": """
echo "systemctl $*" >> "$S/calls"
name="${!#}"; name="${name#longrun-router-}"
case "$2" in
  is-active) [ -f "$S/unit.$name" ];;
  stop) [ -f "$S/sticks" ] && exit 1
        [ -f "$S/unit.$name" ] && rm -f "$S/unit.$name" "$S/port.$(cat "$S/ports/$name")"; true;;
esac
""",
    "systemd-run": """
echo "systemd-run $*" >> "$S/calls"
for a in "$@"; do case "$a" in --unit=*) name="${a#--unit=longrun-router-}";; esac; done
[ -f "$S/unit.$name" ] && exit 1
touch "$S/unit.$name"
if [ -f "$S/dies" ]; then rm "$S/unit.$name"
elif [ ! -f "$S/slow" ]; then echo "200 OK" > "$S/port.$(cat "$S/ports/$name")"; fi
""",
    # A slow router has its graph loaded once somebody has waited for it.
    "sleep": """
[ -f "$S/slow" ] && [ "$(cat "$S/slow")" = loads ] || exit 0
for u in "$S"/unit.*; do n="${u##*/unit.}"; echo "200 OK" > "$S/port.$(cat "$S/ports/$n")"; done
""",
}


class Machine:
    def __init__(self, root: Path) -> None:
        self.state = root / "state"
        self.bin = root / "bin"
        self.data = root / "checkout/data/routers"
        for folder in (self.state / "ports", self.bin, self.data, root / "jdk/bin"):
            folder.mkdir(parents=True)
        for name, port in PORTS.items():
            (self.state / "ports" / name).write_text(str(port), encoding="utf-8")
        for name, body in STUBS.items():
            self._script(self.bin / name, body)
        self._script(root / "jdk/bin/java", "exit 9")
        shutil.copy(SCRIPT, self.data / "start.sh")
        self.root = root

    @staticmethod
    def _script(path: Path, body: str) -> None:
        path.write_text(f"#!/bin/bash\n{body}\n", encoding="utf-8")
        path.chmod(0o755)

    def answers(self, region: str, status: int = 200, body: str = "OK") -> None:
        (self.state / f"port.{PORTS[region]}").write_text(f"{status} {body}\n", encoding="utf-8")

    def runs(self, region: str) -> None:
        (self.state / f"unit.{region}").touch()

    def set(self, name: str, value: str = "") -> None:
        (self.state / name).write_text(value, encoding="utf-8")

    def start(self, *args: str) -> tuple[int, str, str]:
        env = {
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "S": str(self.state),
            "HOME": str(self.root),
            "JAVA_HOME": str(self.root / "jdk"),
            "LONGRUN_ROUTER_WAIT": "3",
        }
        done = subprocess.run(
            ["bash", str(self.data / "start.sh"), *args],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        return done.returncode, done.stdout, done.stderr

    def calls(self, word: str) -> list[str]:
        log = self.state / "calls"
        lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        return [line for line in lines if line.startswith(word)]


@pytest.fixture
def machine(tmp_path: Path) -> Machine:
    return Machine(tmp_path)


def test_what_answers_is_left_alone_and_the_rest_are_started(machine: Machine) -> None:
    machine.answers("bayarea")
    code, out, err = machine.start()
    assert (code, err) == (0, "")
    assert "bayarea 8989 already up" in out and out.count(" up") == 6
    started = machine.calls("systemd-run")
    assert len(started) == 5 and not any("bayarea" in line for line in started)
    [kcmetro] = [line for line in started if "kcmetro" in line]
    checkout = machine.root / "checkout"
    assert f"--working-directory={checkout} " in kcmetro and "-Xmx2g" in kcmetro
    assert kcmetro.endswith(f"server {checkout}/data/routers/config-kcmetro-lts.yml")


def test_the_regions_are_the_registrys() -> None:
    """The script cannot read YAML, so its table is a copy, and this is what keeps it one."""
    table = re.findall(r"^(\w+) (\d{4}) (\w+)$", SCRIPT.read_text(encoding="utf-8"), re.M)
    registry = load_registry(REPO / "deploy/regions/routers.yaml")
    assert {(n, int(p), x) for n, p, x in table} == {
        (name, entry.port, entry.xmx) for name, entry in registry.items()
    }
    assert {name: int(port) for name, port, _ in table} == PORTS


@pytest.mark.parametrize(
    ("args", "why"),
    [
        (("restart", "kcmetroo"), "no such region: kcmetroo"),
        (("restart", "kcmetro boston"), "no such region: kcmetro boston"),
        (("restart",), "restart takes one region"),
        (("restart", "kcmetro", "boston"), "restart takes one region"),
        (("kcmetro",), "no such command: kcmetro"),
    ],
)
def test_what_it_does_not_know_is_an_error_and_nothing_is_touched(
    machine: Machine, args: tuple[str, ...], why: str
) -> None:
    """`restart kcmetroo` printed nothing, restarted nothing and exited 0."""
    code, out, err = machine.start(*args)
    assert code == 2 and out == ""
    assert why in err and "bayarea phoenix kcmetro boston ozarks pdxvan" in err
    assert machine.calls("system") == []


def test_one_region_is_restarted_and_the_others_are_not(machine: Machine) -> None:
    for region in PORTS:
        machine.runs(region)
        machine.answers(region)
    code, out, err = machine.start("restart", "kcmetro")
    assert (code, out, err) == (0, "kcmetro 8993 up\n", "")
    assert len(machine.calls("systemctl --user stop")) == len(machine.calls("systemd-run")) == 1


@pytest.mark.parametrize(("status", "body"), [(500, "UNHEALTHY"), (404, "gone"), (200, "<html>")])
def test_another_server_on_the_port_is_not_a_router(
    machine: Machine, status: int, body: str
) -> None:
    """Any answer at all read as "already up", so a restart that did nothing said it had."""
    machine.answers("kcmetro", status, body)
    for args in ((), ("restart", "kcmetro")):
        code, out, err = machine.start(*args)
        assert code == 1 and "kcmetro" not in out
        assert "kcmetro 8993 NOT up: something that is not longrun-router-kcmetro" in err
    assert not any("kcmetro" in line for line in machine.calls("systemd-run"))


def test_one_that_is_loading_is_waited_for(machine: Machine) -> None:
    """systemd refuses a unit that is already there, which was reported as a router not started."""
    for region in PORTS:
        machine.answers(region)
    (machine.state / "port.8993").unlink()
    machine.runs("kcmetro")
    machine.set("slow", "loads")
    code, out, err = machine.start()
    assert (code, err) == (0, "") and "kcmetro 8993 up" in out
    assert machine.calls("systemd-run") == []


@pytest.mark.parametrize(
    ("how", "why"), [("slow", "it runs and does not answer"), ("dies", "it started and stopped")]
)
def test_up_is_said_only_of_a_router_that_answered(machine: Machine, how: str, why: str) -> None:
    """ "started" meant that systemd had taken the command, and java could have died of it."""
    machine.set(how)
    code, out, err = machine.start("restart", "boston")
    assert code == 1 and out == ""
    assert f"boston 8995 NOT up: {why}" in err and "journalctl --user -u" in err


def test_the_wait_is_in_seconds_however_long_a_router_takes_to_say_nothing(
    machine: Machine,
) -> None:
    """Counted in turns, a wait of 3 took 15 s with one that hung, and 120 took eight minutes."""
    machine.set("hangs")
    code, _, err = machine.start("restart", "boston")
    assert code == 1 and "boston 8995 NOT up: it runs and does not answer" in err
    assert 1 <= len(machine.calls("poll 8995")) <= 2


def test_a_unit_that_does_not_stop_is_not_called_restarted(machine: Machine) -> None:
    machine.runs("boston")
    machine.answers("boston")
    machine.set("sticks")
    code, out, err = machine.start("restart", "boston")
    assert code == 1 and out == "" and "did not stop" in err
