"""A plan asked for over MCP says how far it is while it is made (scope 4.4, ADR 0151)."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from tests.unit.test_doors import DAY, ENDS, House, house, stored

from longrun.tools.base import ToolSettings
from longrun.tools.server import build_server

pytest.importorskip("mcp", reason="the tools extra is not installed")

__all__ = ["house", "stored"]

FROM, TO = (f"{end.lat},{end.lon}" for end in ENDS)


def _call(tool: str, heard: Any = None, **args: Any) -> dict[str, Any]:
    from mcp.client import Client

    async def ask() -> Any:
        async with Client(build_server(ToolSettings.from_env())) as client:
            return await client.call_tool(tool, args, progress_callback=heard)

    answer = asyncio.run(ask())
    assert not answer.is_error, answer.content[0].text
    return dict(json.loads(answer.content[0].text))


class Heard:
    """What a client was sent, and that it came before the answer."""

    def __init__(self) -> None:
        self.lines: list[str] = []
        self.counts: list[float] = []

    async def __call__(self, progress: float, total: float | None, message: str | None) -> None:
        self.counts.append(progress)
        self.lines.append(message or "")


def _plan(house: House, heard: Any = None, name: str = "new") -> dict[str, Any]:
    out = str(house.root / name)
    return _call("plan", heard, start=FROM, end=TO, date=DAY, out_dir=out, rounds=2)


def test_a_plan_sends_each_stage_and_each_try(house: House) -> None:
    heard = Heard()
    made = _plan(house, heard)
    assert made["checked"] and heard.lines == made["log"]
    assert heard.counts == sorted(set(heard.counts)), "progress only ever goes up"
    tries = [line for line in heard.lines if line.startswith("try ")]
    assert made["tries"] and len(tries) >= made["rounds"] and len(tries) >= 1
    assert heard.lines.index(tries[0]) > next(
        i for i, line in enumerate(heard.lines) if line.startswith("scoring ")
    )


def test_a_client_that_gave_no_token_gets_the_same_plan(house: House) -> None:
    told, silent = _plan(house, Heard(), "told"), _plan(house, None, "silent")
    for key in ("checked", "length_m", "tried", "flags", "log"):
        assert told[key] == silent[key], key


def test_a_repair_and_a_change_send_theirs(house: House) -> None:
    out = str(house.root / "new")
    heard = Heard()
    _call("repair", heard, gpx_path=str(house.path), date=DAY, out_dir=out, rounds=1)
    assert any(line.startswith("scoring ") for line in heard.lines)

    heard = Heard()
    changed = _call("edit_plan", heard, plan_path=str(house.path), operation="reroute")
    assert heard.lines == changed["events"] and "re-scoring the edited line" in heard.lines

    heard = Heard()
    _call("refresh_plan", heard, plan_path=str(house.path))
    assert len(heard.lines) == 1 and heard.lines[0].endswith(f"again for {DAY} 07:30")


@pytest.mark.parametrize("trouble", ["gone", "deaf"])
def test_a_client_that_is_gone_or_does_not_read_costs_one_line(
    house: House, monkeypatch: pytest.MonkeyPatch, trouble: str
) -> None:
    from mcp.server.mcpserver import Context

    asked: list[str | None] = []

    async def lost(self: Any, progress: float, total: Any = None, message: Any = None) -> None:
        asked.append(message)
        if trouble == "gone":
            raise RuntimeError("the connection is closed")
        await asyncio.sleep(3600)

    monkeypatch.setattr(Context, "report_progress", lost)
    monkeypatch.setattr("longrun.tools.base.TAKEN_WITHIN_S", 0.05)
    made = _plan(house, Heard())
    assert made["checked"] and len(made["log"]) > 2
    assert asked == made["log"][:1], "it is not asked again, or each line would cost a wait"


def test_the_shell_and_the_page_say_the_same_tries(house: House) -> None:
    fixed = ("--from", FROM, "--to", TO, "--date", DAY, "--rounds", "2")
    shell = house.shell("plan", *fixed, "--out", str(house.root / "shell"))
    said = [line for line in shell.splitlines() if line.startswith("try ")]

    body = {"start": FROM, "end": TO, "date": DAY, "rounds": 2}
    house.post("/api/plans", body)
    [job] = house.jobs.ids()
    page = [e.message for e in house.jobs.events(job) if e.message.startswith("try ")]
    assert said and page == said
