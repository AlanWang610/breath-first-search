"""The MCP server: one layer serving the CLI, a chat client, the loop and the web UI.

Scope 3.9 is the reason this exists before any UI does - "any capability exists as a tool
and a CLI path before it gets a UI control" - and scope 4.1 is the reason it is thin: the
tools wrap functions that already exist, and a wrapper that did anything else would be a
second implementation for the golden suite not to watch.

**Sync tools, deliberately.** `mcp` 2.x runs a synchronous tool through
`anyio.to_thread.run_sync`, so `core/` stays synchronous and the pool does the threading
(ADR 0016). This also avoids a failure that only appears with a real model in place: a
tier-4 extraction calls pydantic-ai's `run_sync`, which raises inside a running event
loop - so a tool that reached a scorer *on* the loop thread would work in every test and
break in production. The tools that take minutes say how far they are from that thread
(`base.reporting`).
"""

from __future__ import annotations

from difflib import get_close_matches
from pathlib import Path
from typing import TYPE_CHECKING, Any

from longrun.tools import (
    access,
    conversation,
    editing,
    environment,
    io,
    logistics,
    planning,
    profile,
    resupply,
    routing,
    runnability,
)
from longrun.tools.base import CALL, ToolSettings, unavailable

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Collection, Sequence

#: The planner itself, then scope 7's groups in the order the scope lists them, scope 10.2's
#: conversation, and the scope 6.3 profile.
GROUPS = (
    planning,
    routing,
    runnability,
    environment,
    resupply,
    access,
    logistics,
    editing,
    conversation,
    io,
    profile,
)

SERVER_NAME = "longrun"

#: What another tool here, or the command line, calls the same thing. Asked before the spelling
#: is, and in place of it: `start_time` is spelled most like `start_m`, which is a distance.
OTHER_NAMES = {
    "start_time": ("start", "time"),
    "start": ("start_time", "time"),
    "from": ("start",),
    "to": ("end",),
    "out": ("out_dir", "destination"),
    "scratchpad_path": ("plan_path",),
}

#: These two called their `plan_path` a `scratchpad_path` until ADR 0149, and still take it.
#: Given a scratchpad they change the plan beside it, where every other tool names that plan.
ON_THE_PLAN_BESIDE = ("lock_segment", "pin_waypoint")

#: How alike two names are before one is offered for the other, of 1.
ALIKE = 0.7


def unknown_arguments(tool: str, given: Collection[str], known: Collection[str]) -> str | None:
    """What to say of arguments `tool` does not take, or `None` where it takes them all.

    `mcp` drops them, and with them whatever they asked for: a plan with `arive_by` was made
    with no time limit, and nobody was told (ADR 0138).
    """
    said = []
    for name in sorted(set(given) - set(known)):
        if name in OTHER_NAMES:
            near = [other for other in OTHER_NAMES[name] if other in known][:1]
        else:
            near = get_close_matches(name, known, n=1, cutoff=ALIKE)
        said.append(f"{name!r}" + (f" (did you mean {near[0]}?)" if near else ""))
    if not said:
        return None
    takes = ", ".join(known) or "no arguments"
    return f"{tool} does not know {', '.join(said)}, and nothing was done. It takes {takes}."


def scratchpads(given: Collection[Any]) -> str | None:
    """What to say of a scratchpad among the files a tool was given, or `None` with none there.

    `plan` hands back its path beside the plan's. No tool reads one, and each said so in its
    own way: a missing field `id`, a stack of validation errors, a list of its versions.
    """
    from longrun.core.plan.scratchpad import plan_beside

    for each in given:
        if isinstance(each, str) and each.lower().endswith(".json"):
            if found := plan_beside(Path(each)):
                return found[1]
    return None


def build_server(settings: ToolSettings | None = None, modules: Sequence[Any] | None = None) -> Any:
    """Assemble the server without running it, so a test can list its tools.

    Imported lazily: `mcp` is the `tools` extra, and `longrun --version` must not pay for
    it - the same argument `repair` makes about the adapter registry.
    """
    from mcp.server.mcpserver import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError

    from longrun import __version__

    class Server(MCPServer):
        """Refuses what a tool does not take, for every tool, and says so in each schema."""

        async def list_tools(self) -> Any:
            listed = await super().list_tools()
            for tool in listed:
                tool.input_schema = {**tool.input_schema, "additionalProperties": False}
            return listed

        async def call_tool(self, name: str, arguments: dict[str, Any], context: Any = None) -> Any:
            if name in ON_THE_PLAN_BESIDE and "plan_path" not in arguments:
                arguments = {
                    "plan_path" if key == "scratchpad_path" else key: value
                    for key, value in arguments.items()
                }
            tool = self._tool_manager.get_tool(name)
            if tool is not None:
                known = tool.parameters.get("properties", {})
                if refusal := unknown_arguments(name, arguments, known):
                    raise ToolError(refusal)
                if name not in ON_THE_PLAN_BESIDE and (said := scratchpads(arguments.values())):
                    return tool.fn_metadata.convert_result(unavailable(name, said))
            # A client that fills in every argument sends null for "not given".
            given = {key: value for key, value in arguments.items() if value is not None}
            CALL.set(context)
            try:
                return await super().call_tool(name, given, context)
            except UnexpectedToolError as exc:
                # `mcp` keeps the reason to itself. Ours are written for the runner to read: a
                # profile that could not be read, a day that is none.
                if isinstance(exc.__cause__, ValueError | OSError):
                    raise ToolError(f"{exc}: {exc.__cause__}") from exc
                raise

    settings = settings or ToolSettings.from_env()
    server = Server(
        name=SERVER_NAME,
        version=__version__,
        instructions=(
            "Route planning for 20-100 km runs. Tools measure; they do not decide. "
            "A tool that cannot answer returns `checked: false` and a reason rather "
            "than failing - an absent data source is not an empty result."
        ),
    )
    for module in modules or GROUPS:
        module.register(server, settings)
    return server


def serve(settings: ToolSettings | None = None) -> None:  # pragma: no cover - a blocking loop
    """Run over stdio, which is what a local chat client speaks."""
    build_server(settings).run("stdio")


__all__ = ["GROUPS", "SERVER_NAME", "build_server", "serve", "unknown_arguments"]
