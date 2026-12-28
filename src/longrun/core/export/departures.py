"""Getting out: the departure boards a plan read, shaped for a sheet (scope 9, ADR 0065).

Scope 9 asks for "bailout and crew points with times", and until M26 the sheet listed the
segments with *no* exit and never the exits themselves. The markdown and the HTML sheets
render the same content from here, so the two cannot disagree about when a train leaves.

Nothing here names an agency. A feed's credit and terms come from the board, which carries
them from the region spec through the slice (ADR 0060: jurisdiction-specific words live in
data and adapters, never in `core/`).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Iterable

    from longrun.core.models.plan import Plan
    from longrun.core.models.transit import DepartureBoard


@dataclass(frozen=True)
class BailoutRow:
    """One bailout stop: where along the route, when the runner reaches it, and what leaves."""

    km: float
    reached: datetime | None
    station: str
    walk_m: float | None
    departures: str


def finish_board(plan: Plan) -> DepartureBoard | None:
    """The board `transit` read at the finish's nearest stop, if it read one."""
    result = plan.result("transit")
    return result.departures[0] if result is not None and result.departures else None


def bailout_rows(plan: Plan) -> list[BailoutRow]:
    """Every bailout waypoint, with the time the runner reaches its stop.

    The departures column is the waypoint's `detail`, which `bailouts` wrote from the board,
    so this cannot word a board differently from the course file the runner carries.
    """
    from longrun.core.scorers.transit import WALK_TO_STOP_M_PER_S

    rows: list[BailoutRow] = []
    for waypoint in plan.waypoints:
        if waypoint.kind != "bailout":
            continue
        reached = waypoint.eta
        if reached is not None and waypoint.offset_m is not None:
            reached = reached + timedelta(seconds=waypoint.offset_m / WALK_TO_STOP_M_PER_S)
        rows.append(
            BailoutRow(
                km=waypoint.cum_dist_m / 1000.0,
                reached=reached,
                station=waypoint.label,
                walk_m=waypoint.offset_m,
                departures=waypoint.detail or "not read",
            )
        )
    return rows


#: What a runner calls the board a coverage entry is about.
_BOARDS = {
    "transit_departures": "Departures at the finish",
    "bailout_transit": "Departures from the stops on the way",
}


def unread(plan: Plan) -> list[str]:
    """Why a board could not be read, one line per kind that could not, for the sheet.

    A stop passed over because nobody knows whether anything leaves it that day has no board to
    say so, and the runner standing beside it should be told. The finish's own reason stands
    where its times would have, and is not given again here.
    """
    from longrun.core.scorers._common import ROUTE_SUMMARY_ID

    bailouts = plan.result("bailouts")
    looked = bailouts is not None and any(
        m.segment_id == ROUTE_SUMMARY_ID and m.values.get("transit_checked")
        for m in bailouts.measurements
    )
    finish = finish_board(plan)
    said = finish.reason if finish is not None and not finish.checked else None
    return [
        f"{_BOARDS.get(entry.kind, entry.kind.replace('_', ' '))} were not read: {entry.reason}"
        for entry in plan.coverage.entries
        if not entry.checked
        and not (entry.kind == "transit_departures" and said and said in (entry.reason or ""))
        and (entry.source == "transit_timetable" or (looked and entry.kind == "bailout_transit"))
    ]


def feed_credits(plan: Plan) -> list[str]:
    """One credit per feed a board was read from: what its licence requires, and the terms.

    Separate from the scope 14 table's `gtfs` row, which can only say "per agency": the
    terms are per feed, and MassDOT's require the credit to be printed. A feed whose agency
    publishes none says so in its `licence`; only one nobody has looked for is "not recorded"
    (ADR 0135).
    """
    return credits_of(board for result in plan.results for board in result.departures)


def credits_of(boards: Iterable[DepartureBoard]) -> list[str]:
    """The same for boards that are on no plan, once for each feed."""
    seen: dict[str, DepartureBoard] = {}
    for board in boards:
        if board.vintage:
            seen.setdefault(board.vintage, board)
    lines: list[str] = []
    for vintage in sorted(seen):
        board = seen[vintage]
        credit = board.attribution or ""
        if credit:  # a notice of whole sentences has its own full stop
            credit += " " if credit.endswith(".") else "; "
        link = f"terms at {board.licence_url}" if board.licence_url else "terms not recorded"
        lines.append(f"Transit schedule {vintage}: {credit}{board.licence or link}")
    return lines


__all__ = ["BailoutRow", "bailout_rows", "credits_of", "feed_credits", "finish_board", "unread"]
