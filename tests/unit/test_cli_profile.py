"""`longrun profile`, `longrun notes`, the history that fills them, and the same in chat.

Driven through the commands and the MCP tools, because the parts under them existed for
milestones with nothing calling them. The model is a double; nothing here can reach one.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
from tests.unit.test_cli_edit import plan_file
from tests.unit.test_run_habits import _Graph, _run
from typer.testing import CliRunner

from longrun.agent import profile_updates
from longrun.agent.profile_updates import ProposedUpdate
from longrun.cli.main import app
from longrun.core.geo.gpx import gpx_write
from longrun.core.models.geometry import Route, RoutePoint
from longrun.core.models.plan import Plan
from longrun.core.models.profile import Provenance
from longrun.core.pacing.curves import PacingCurves, RunHabits, start_or_usual
from longrun.core.pacing.history import History
from longrun.core.preferences.inferred import inferred_entries
from longrun.core.preferences.standing import (
    Standing,
    add_note,
    load_notes,
    load_standing,
    raise_floor,
    standing_dir,
)
from longrun.core.preferences.store import load_defaults, load_profile, state_entry
from longrun.core.routing.base import NoRouteError
from longrun.core.routing.history_evidence import history_pairs
from longrun.goldens import DEFAULT_GOLDENS_DIR, golden_args

__all__ = ["plan_file"]

runner = CliRunner()


def _longrun(*args: str, code: int = 0, input: str | None = None) -> str:
    result = runner.invoke(app, list(args), input=input)
    assert result.exit_code == code, result.output
    return result.output


def _tool(name: str) -> Any:
    pytest.importorskip("mcp.server.mcpserver", reason="the `tools` extra is not installed")
    from longrun.tools.server import build_server

    return next(t for t in build_server()._tool_manager.list_tools() if t.name == name).fn


# --- show and set -----------------------------------------------------------------


def test_set_states_one_part_of_an_entry_and_show_says_who_said_it() -> None:
    _longrun("profile", "set", "sun.hot", "-1")
    _longrun("profile", "set", "scenery_vs_directness", "-0.5")
    out = _longrun("profile", "set", "surface", "dirt", "--weight", "0.8")
    assert "mixed, weight +0.1 (default)" in out and "dirt, weight +0.8 (stated" in out

    held = load_profile()
    assert (held.sun.value.hot, held.sun.value.cool) == (-1.0, 0.0)
    assert held.scenery_vs_directness.value == -0.5
    shown = _longrun("profile", "show")
    assert "hot -1" in shown and "(stated" in shown and "wbgt_hard_c: 30" in shown


@pytest.mark.parametrize(
    "args",
    [
        ("traffic_tolerance", "4"),
        ("water_gap_max_min", "200"),
        ("wbgt_hard_c", "35"),
        ("pacing.flat_speed_ms", "-3"),
        ("surface", "lava"),
    ],
)
def test_a_refused_value_is_a_reason_and_no_file(args: tuple[str, str]) -> None:
    assert "error:" in _longrun("profile", "set", *args, code=2)
    assert load_profile() == load_defaults()


def test_a_floor_the_runner_raised_is_not_loosened_either() -> None:
    _longrun("profile", "floor", "dry_gap_hard_min", "45")
    said = _longrun("profile", "floor", "dry_gap_hard_min", "100", code=2)
    assert "raised to 45" in said and "floors.yaml" in said
    assert load_standing().floors.dry_gap_hard_min == 45.0
    _longrun("profile", "floor", "dry_gap_hard_min", "45")
    _longrun("profile", "floor", "dry_gap_hard_min", "40")
    assert load_standing().floors.dry_gap_hard_min == 40.0


def test_saving_a_preference_a_floor_is_stricter_than_says_so() -> None:
    _longrun("profile", "set", "traffic_tolerance", "3")
    assert "although you accept 3" in _longrun("profile", "floor", "lts_hard", "3")
    _longrun("profile", "floor", "dry_gap_hard_min", "45")
    assert "plans use 45, not 90" in _longrun("profile", "set", "water_gap_max_min", "90")
    assert "stricter" not in _longrun("profile", "set", "water_gap_max_min", "45")
    asked = _tool("profile_set")(key="water_gap_max_min", value=60)
    assert "plans use 45, not 60" in asked["floor"] and asked["saved"] is False
    assert _tool("profile_set")(key="surface", value="dirt")["floor"] is None


def test_a_floor_can_be_raised_from_the_command_line_and_not_lowered() -> None:
    _longrun("profile", "floor", "dry_gap_hard_min", "90")
    assert load_standing().floors.dry_gap_hard_min == 90.0
    assert "relaxed" in _longrun("profile", "floor", "dry_gap_hard_min", "200", code=2)
    assert load_standing().floors.dry_gap_hard_min == 90.0


def test_a_weight_nothing_would_read_is_refused_and_show_says_what_the_others_do() -> None:
    """It was accepted for every entry and read for surface (scope 8.4, ADR 0132)."""
    said = _longrun("profile", "set", "stops_tolerance", "2", "--weight", "1")
    assert "2, weight +1" in said
    for entry, value in (("sun.hot", "-1"), ("scenery_vs_directness", "1")):
        refused = _longrun("profile", "set", entry, value, "--weight", "1", code=2)
        assert "how strongly already" in refused
    assert "no flag" in _longrun(
        "profile", "set", "detour_tolerance_pct", "5", "--weight", "1", code=2
    )
    # As `--set grade.weight=0.5` has it for one run. It was "should be 'paved', 'dirt' or 'mixed'".
    assert "2, weight +0.5" in _longrun("profile", "set", "stops_tolerance.weight", "0.5")
    assert "hills 0, weight +0.5" in _longrun("profile", "set", "grade.weight", "0.5")
    assert "no weight" in _longrun("profile", "set", "sun.weight", "0.5", code=2)
    assert "unknown preference" in _longrun("profile", "set", "version.weight", "1", code=2)
    refused = _longrun("profile", "set", "water_gap_max_min", "60", "--weight", "-0.5", code=2)
    assert "never for less" in refused
    _longrun("profile", "set", "water_gap_max_min", "60", "--weight", "0.5")
    assert _tool("profile_set")(key="sun", value={"hot": 1}, weight=1)["checked"] is False

    shown = _longrun("profile", "show")
    assert "once at 0, double at 1, not at all at -1" in shown
    assert "stops_tolerance: stretches with more stops" in shown and "never less than" in shown
    assert "Read for surface" not in _longrun("profile", "set", "--help")
    told = _tool("profile")()
    entries = told["entries"]
    assert "double at 1" in told["weights"]
    assert "more stops" in entries["stops_tolerance"]["weight_means"]
    assert entries["sun"]["weight_means"] is None


def test_a_floor_is_raised_by_a_tool_on_a_yes_and_never_loosened() -> None:
    raise_it = _tool("profile_floor")
    asked = raise_it("dry_gap_hard_min", 60)
    assert (asked["was"], asked["now"], asked["saved"]) == (150.0, 60.0, False)
    assert "plans use 60, not 90" in asked["preferences"][0]
    assert load_standing().floors.dry_gap_hard_min == 150.0, "shown, and not written"

    assert raise_it("dry_gap_hard_min", 60, confirmed=True)["saved"] is True
    assert load_standing().floors.dry_gap_hard_min == 60.0
    for value in (100, 200):
        refused = raise_it("dry_gap_hard_min", value, confirmed=True)
        assert refused["checked"] is False and "saved" not in refused
    assert "no floor called" in raise_it("traffic_tolerance", 1, confirmed=True)["reason"]
    assert load_standing().floors.dry_gap_hard_min == 60.0


# --- say --------------------------------------------------------------------------


@pytest.fixture
def proposes(monkeypatch: pytest.MonkeyPatch) -> Any:
    """A configured model that always reads the same change out of a sentence."""

    def use(update: ProposedUpdate | None) -> None:
        monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-key")
        monkeypatch.setattr(profile_updates, "propose", lambda *_, **__: update)

    return use


def test_a_sentence_is_shown_and_saved_only_on_a_yes(proposes: Any) -> None:
    proposes(ProposedUpdate(axis="sun", value={"cool": 0.4}, because="sun when it is cool"))
    said = "I like sun when it is cool"

    assert "nothing changed" in _longrun("profile", "say", said, input="n\n")
    assert load_profile().sun.provenance is Provenance.DEFAULT
    # No terminal to answer at is not a yes either.
    _longrun("profile", "say", said, input="", code=1)
    assert load_profile().sun.provenance is Provenance.DEFAULT

    _longrun("profile", "say", said, input="y\n")
    assert load_profile().sun.value.cool == 0.4
    assert load_profile().sun.provenance is Provenance.STATED


def test_a_proposal_past_a_floor_is_refused_even_with_yes(proposes: Any) -> None:
    proposes(ProposedUpdate(axis="traffic_tolerance", value=4, because="I don't mind cars"))
    assert "hard flag" in _longrun("profile", "say", "I don't mind cars", "--yes", code=2)
    assert load_profile() == load_defaults()


def test_with_no_model_a_sentence_names_the_command_that_needs_none() -> None:
    assert "profile set" in _longrun("profile", "say", "I like dirt", code=3)


# --- keep that --------------------------------------------------------------------


def test_keep_makes_one_plans_overrides_standing(plan_file: Path) -> None:
    assert "nothing to keep" in _longrun("profile", "keep", str(plan_file))

    plan = Plan.model_validate_json(plan_file.read_text())
    given = {"stops_tolerance": 6.0, "surface": {"value": "dirt", "weight": 0.7}}
    request = plan.request.model_copy(update={"overrides": given})
    plan_file.write_text(plan.model_copy(update={"request": request}).model_dump_json())
    _longrun("profile", "keep", str(plan_file))

    held = load_profile()
    assert (held.stops_tolerance.value, held.surface.value) == (6.0, "dirt")
    assert held.surface.weight == 0.7
    assert held.stops_tolerance.provenance is Provenance.STATED


# --- notes ------------------------------------------------------------------------


def test_notes_are_added_by_way_point_area_or_place_on_a_plan(plan_file: Path) -> None:
    _longrun("notes", "add", "overgrown in summer", "--way", "42")
    _longrun("notes", "add", "loose dog", "--at", "39.1,-94.5", "--radius", "80")
    _longrun("notes", "add", "calm", "--area", "39,-94 39,-93 40,-93", "--effect", "good")
    _longrun("notes", "add", "bad light", "--plan", str(plan_file), "--km", "1.0")

    listed = _longrun("notes", "list")
    assert "way 42" in listed and "within 80 m" in listed and "area of 3 points" in listed
    # The plan has no ways layer, so the note is about the spot.
    assert load_notes()[3].radius_m == 50.0
    _longrun("notes", "remove", "n2")
    assert [n.id for n in load_notes()] == ["n1", "n3", "n4"]


@pytest.mark.parametrize(
    "args",
    [
        (),
        ("--way", "1", "--at", "39,-94"),
        ("--km", "2"),
        ("--at", "here"),
        ("--way", "1", "--effect", "ban"),
    ],
)
def test_a_note_that_is_nowhere_is_refused(args: tuple[str, ...]) -> None:
    _longrun("notes", "add", "x", *args, code=2)
    assert load_notes() == []


# --- in chat ----------------------------------------------------------------------


def test_chat_writes_a_profile_entry_only_once_confirmed() -> None:
    profile_set = _tool("profile_set")
    asked = profile_set(key="surface", value="dirt")
    assert asked["saved"] is False and "dirt" in asked["now"]
    assert load_profile() == load_defaults()

    assert profile_set(key="surface", value="dirt", confirmed=True)["saved"] is True
    assert load_profile().surface.value == "dirt"
    refused = profile_set(key="traffic_tolerance", value=4, confirmed=True)
    assert refused["checked"] is False
    assert _tool("profile")()["entries"]["surface"]["provenance"] == "stated"


def test_chat_proposes_and_never_saves_what_it_was_told(proposes: Any) -> None:
    profile_say = _tool("profile_say")
    assert profile_say(statement="I like dirt")["checked"] is False
    proposes(ProposedUpdate(axis="surface", value="dirt", because="I like dirt"))
    answer = profile_say(statement="I like dirt")
    assert (answer["key"], answer["saved"]) == ("surface", False)
    assert load_profile() == load_defaults()


def test_place_notes_answers_in_chat() -> None:
    place_notes = _tool("place_notes")
    assert place_notes()["notes"] == []
    added = place_notes(note="gate shut on Sundays", area=[[39.0, -94.0]], radius_m=25)
    assert added["added"] == "n1"
    assert place_notes(note="nowhere")["checked"] is False
    assert _tool("remove_place_note")(note_id="n1")["removed"] == "gate shut on Sundays"


def test_chat_and_the_command_line_pace_with_the_same_curve(tmp_path: Path) -> None:
    """The tool passed no curve, so it gave the population's finish to every runner."""
    points = [RoutePoint(lat=39 + i * 1e-3, lon=-94.5, cum_dist_m=i * 111.2) for i in range(30)]
    gpx = gpx_write(Route(id="r", points=points), tmp_path / "r.gpx")
    pacing_model = _tool("pacing_model")
    before = pacing_model(gpx_path=str(gpx), date="2026-06-01")

    from longrun.core.models.profile import PreferenceEntry
    from longrun.core.preferences.store import save_entry

    curves = PacingCurves(flat_speed_ms=4.0, provenance="history", longest_effort_m=30_000.0)
    save_entry("pacing", PreferenceEntry(value=curves, provenance=Provenance.INFERRED))
    after = pacing_model(gpx_path=str(gpx), date="2026-06-01")
    assert after["moving_time_s"] == pytest.approx(before["moving_time_s"] * 2.7778 / 4, rel=0.01)


# --- history fills the profile ----------------------------------------------------


@pytest.fixture
def archive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Six runs on one way, half of each on dirt, behind a router double."""
    import longrun.cli.history as cli
    import longrun.core.routing.graphhopper as graphhopper

    runs = [
        _run(
            f"run{i}",
            metres=12_000.0,
            at=datetime(2026, 6, 1 + i, 11, 35, tzinfo=UTC),
        )
        for i in range(6)
    ]
    monkeypatch.setattr(cli, "read_source", lambda *_, **__: (runs, []))
    monkeypatch.setattr(graphhopper, "GraphHopperRouter", lambda _url: _Graph())
    return tmp_path


def test_ingesting_prints_and_saves_only_when_asked(archive: Path) -> None:
    out = _longrun("ingest-history", str(archive), "--router", "http://x")
    assert "usual start: 06:35" in out and "accepted roads: 1" in out
    assert "nothing written" in out
    assert load_profile() == load_defaults()

    _longrun("ingest-history", str(archive), "--router", "http://x", "--save")
    held = load_profile()
    assert held.pacing.provenance is Provenance.INFERRED
    assert held.pacing.value.habits.typical_start == "06:35"
    assert load_standing().accepted == {7: 6}


def test_a_history_is_matched_by_the_region_each_run_is_in(
    archive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Known roads (scope 6.2) needed a router's address typed in, and only one city's."""
    import longrun.regions.routers as routers

    asked: list[str] = []

    def in_region(points: Any, _specs: Any) -> Any:
        asked.append(points[0])
        if len(asked) > 4:
            return routers.RegionMatch(None, [], "no built region contains these waypoints")
        return routers.RegionMatch("kcmetro", ["kcmetro"], "inside")

    monkeypatch.setattr(routers, "region_for", in_region)
    out = _longrun("ingest-history", str(archive))

    assert "accepted roads: 1" in out
    assert "2 run(s) not matched to the map (run4, run5): no built region contains the run" in out


def test_ingesting_leaves_what_was_stated_alone(archive: Path) -> None:
    _longrun("profile", "set", "surface", "dirt")
    before = load_profile().surface
    _longrun("ingest-history", str(archive), "--router", "http://x", "--save")
    assert load_profile().surface == before


def test_an_unknown_race_id_is_an_error_and_not_a_shrug(archive: Path) -> None:
    assert "run9" in _longrun("ingest-history", str(archive), "--race", "run9", code=2)


def test_a_history_infers_only_what_it_shows() -> None:
    def infer(dirt: float, steep: tuple[float, float], **said: Any) -> dict[str, Any]:
        history = History(
            curves=PacingCurves(provenance="history"),
            surface_m={"paved": 100_000 * (1 - dirt), "unpaved": 100_000 * dirt},
            steepest_km_pct=steep,
        )
        profile = load_defaults()
        for key, value in said.items():
            profile = state_entry(profile, key, value)
        return inferred_entries(history, profile, on=date(2026, 12, 24))[0]

    trail = infer(0.8, (14.0, 8.0))
    assert (trail["surface"].value, trail["surface"].weight) == ("dirt", 0.2)
    assert trail["surface"].provenance is Provenance.INFERRED
    # Raised where it was run, and never lowered for want of a hill.
    grade = trail["grade"].value
    assert (grade.max_climb_pct, grade.max_descent_pct, grade.hills) == (14.0, 10.0, 0.0)
    assert infer(0.02, (3.0, 3.0))["surface"].value == "paved"
    assert set(infer(0.3, (3.0, 3.0))) == {"pacing"}
    assert set(infer(0.8, (14.0, 14.0), surface="paved", grade={"hills": 1})) == {"pacing"}


def test_a_plan_starts_when_the_runner_usually_does_unless_told() -> None:
    curves = PacingCurves(habits=RunHabits(typical_start="06:10"))
    assert start_or_usual("08:00", curves, "07:00") == ("08:00", "")
    usual, said = start_or_usual(None, curves, "07:00")
    assert usual == "06:10" and "history" in said
    assert start_or_usual(None, PacingCurves(), "07:00") == ("07:00", "")


# --- history as tuning evidence ---------------------------------------------------


class _Alternatives(_Graph):
    """The same, and between any two points it would rather use way 8, an arterial."""

    def paths(self, body: dict[str, Any], waypoints: Any) -> list[dict[str, Any]]:
        ends = [[p.lon, p.lat] for p in waypoints]
        return [
            {
                "points": {"coordinates": ends},
                "details": {
                    "osm_way_id": [[0, 1, 8]],
                    "lts": [[0, 1, 3]],
                    "surface": [[0, 1, "ASPHALT"]],
                    "road_class": [[0, 1, "SECONDARY"]],
                },
            }
        ]


def test_accepted_roads_are_evidence_and_never_an_answer(
    archive: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import longrun.core.routing.graphhopper as graphhopper

    monkeypatch.setattr(graphhopper, "GraphHopperRouter", lambda _url: _Alternatives())
    pairs = tmp_path / "pairs"
    args = ("tune", "--pairs", str(pairs), "--history", str(archive), "--router", "http://x")

    out = json.loads(_longrun(*args, "--json"))
    assert out["pairs_by_source"]["history"] >= 3
    assert not pairs.exists(), "evidence is never written as a pair"
    assert not (tmp_path / "labels").exists(), "nor to the ledger"
    # Six identical runs are one piece of evidence each stretch, not six.
    assert out["pairs_by_source"]["history"] <= 4

    refused = json.loads(_longrun(*args, "--json", "--save", "--labeler", "me", code=1))
    assert any(p.startswith("0 pair(s) from a person") for p in refused["not_saved_because"])
    assert load_profile() == load_defaults()


def test_history_evidence_needs_a_router_and_a_source(tmp_path: Path) -> None:
    assert "--router" in _longrun("tune", "--history", str(tmp_path), code=2)
    _longrun("tune", "--history", str(tmp_path / "no"), "--router", "http://x", code=2)


# --- what review #11 found ----------------------------------------------------------


def test_the_command_line_refuses_what_is_not_a_number() -> None:
    assert "finite" in _longrun("profile", "floor", "wbgt_hard_c", "nan", code=2)
    assert load_standing().floors.wbgt_hard_c == 30.0
    for value in (".inf", "-.inf", ".nan"):
        assert "sun.pivot_c" in _longrun("profile", "set", "sun.pivot_c", value, code=2)
    assert load_profile() == load_defaults()


def test_what_is_kept_beside_a_profile_follows_the_profile_named(
    archive: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import longrun.core.routing.graphhopper as graphhopper

    monkeypatch.setattr(graphhopper, "GraphHopperRouter", lambda _url: _Graph())
    other = tmp_path / "other"
    named = ("--profile", str(other / "profile.yaml"))
    _longrun("ingest-history", str(archive), "--router", "http://x", "--save", *named)
    _longrun("notes", "add", "loose dog", "--way", "7", *named)
    _longrun("profile", "floor", "dry_gap_hard_min", "90", *named)

    assert {p.name for p in other.iterdir()} >= {
        "accepted_roads.yaml",
        "place_notes.yaml",
        "floors.yaml",
    }
    assert load_standing() == Standing(), "nothing landed beside the runner's own profile"
    assert "loose dog" in _longrun("notes", "list", *named)
    assert "place notes: 1" in _longrun("profile", "show", *named)
    _longrun("notes", "remove", "n1", *named)
    assert "no notes" in _longrun("notes", "list", *named)


class _Opened(Exception):
    pass


@pytest.mark.parametrize("golden", ["synthetic-hazards", "kc-say"])
def test_a_golden_is_run_without_what_its_reader_has_standing(
    golden: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`label show` runs this argv on the machine of a person with a history and notes, and
    the plan they judge has to be the one `expected.json` was written from (ADR 0048)."""
    import longrun.runtime as runtime

    raise_floor("lts_hard", 2)
    add_note("mine", way_id=1)
    seen: list[Any] = []

    def opened(**given: Any) -> Any:
        seen.append(given["standing"])
        raise _Opened

    monkeypatch.setattr(runtime, "open_context", opened)
    args = golden_args(DEFAULT_GOLDENS_DIR / golden, tmp_path / "out")
    for argv in (args, [arg for arg in args if arg != "--no-standing"]):
        result = runner.invoke(app, argv, env={"LONGRUN_OFFLINE": "1"})
        assert isinstance(result.exception, _Opened), result.output
    as_golden, as_runner = seen
    assert as_golden == Standing()
    # Asked for with that profile and no flag: its notes, which are none, and their own floor.
    assert as_runner.notes == () and as_runner.floors.lts_hard == 2


def test_a_floors_file_that_will_not_do_is_one_line_naming_it() -> None:
    home = standing_dir()
    home.mkdir(parents=True)
    (home / "floors.yaml").write_text("lts_hard: 5\n")
    args = golden_args(DEFAULT_GOLDENS_DIR / "synthetic-hazards", home)
    out = _longrun(*(arg for arg in args if arg != "--no-standing"), code=2)
    assert out.startswith("error: ") and "floors.yaml" in out and "Traceback" not in out


def test_keep_takes_parts_of_an_entry_and_saves_all_or_none(plan_file: Path) -> None:
    plan = Plan.model_validate_json(plan_file.read_text(encoding="utf-8"))

    def ask(**overrides: Any) -> None:
        request = plan.request.model_copy(update={"overrides": overrides})
        text = plan.model_copy(update={"request": request}).model_dump_json()
        plan_file.write_text(text, encoding="utf-8")

    ask(**{"traffic_tolerance": 1, "sun.hot": -1, "sun.cool": 0.5, "sun.moon": 2})
    assert "moon" in _longrun("profile", "keep", str(plan_file), code=2)
    assert load_profile() == load_defaults()

    ask(**{"traffic_tolerance": 1, "sun.hot": -1, "sun.cool": 0.5})
    _longrun("profile", "keep", str(plan_file))
    held = load_profile()
    assert held.traffic_tolerance.value == 1
    assert (held.sun.value.hot, held.sun.value.cool) == (-1.0, 0.5)


def test_keep_by_a_tool_shows_the_change_and_writes_on_a_yes(plan_file: Path) -> None:
    keep = _tool("profile_keep")
    nothing = keep(str(plan_file), confirmed=True)
    assert (nothing["checked"], nothing["changes"], nothing["saved"]) == (True, [], False)

    plan = Plan.model_validate_json(plan_file.read_text(encoding="utf-8"))
    given = {"sun.hot": -1, "stops_tolerance": 6}
    request = plan.request.model_copy(update={"overrides": given})
    text = plan.model_copy(update={"request": request}).model_dump_json()
    plan_file.write_text(text, encoding="utf-8")

    asked = keep(str(plan_file))
    assert asked["saved"] is False and load_profile() == load_defaults()
    assert [change["key"] for change in asked["changes"]] == ["stops_tolerance", "sun"]
    assert "hot -1" in asked["changes"][1]["now"] and "hot 0" in asked["changes"][1]["was"]

    assert keep(str(plan_file), confirmed=True)["saved"] is True
    held = load_profile()
    assert (held.sun.value.hot, held.stops_tolerance.value) == (-1.0, 6.0)
    assert "nothing to keep" in _longrun("profile", "keep", str(plan_file)), "it is kept already"
    assert keep("no/such/plan.json")["checked"] is False


def test_a_model_that_did_not_answer_is_not_a_sentence_with_nothing_in_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Down:
        def run_sync(self, _prompt: str) -> Any:
            raise ConnectionError("no route to host")

    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-key")
    monkeypatch.setattr(profile_updates, "build_agent", lambda *_, **__: _Down())
    out = _longrun("profile", "say", "I like dirt", code=3)
    assert "did not answer (ConnectionError)" in out and "nothing in that" not in out
    assert "did not answer" in _tool("profile_say")("I like dirt")["reason"]


class _NoLts:
    """A graph built without `lts`, which refuses a request naming it as if there were no way."""

    def __init__(self) -> None:
        self.asked: list[bool] = []

    def paths(self, body: dict[str, Any], waypoints: Any) -> Any:
        self.asked.append("lts" in body["details"])
        if self.asked[-1]:
            raise NoRouteError(waypoints[0], waypoints[-1], detail="Cannot find the path details")
        return _Alternatives().paths(body, waypoints)


def test_history_evidence_works_on_a_graph_without_lts(archive: Path) -> None:
    from longrun.cli.history import read_source
    from longrun.core.pacing.history import match_runs, ways_run

    runs, _ = match_runs(read_source(archive, quiet=True)[0], _Graph())
    accepted = frozenset(ways_run(runs))
    router = _NoLts()
    pairs, notes = history_pairs(runs, accepted, router)
    assert pairs and not any("no route" in note for note in notes)
    assert router.asked.count(True) == 1, "a refusal is learned from once"


def test_a_floor_beside_another_profile_says_which_plans_it_is_for(tmp_path: Path) -> None:
    assert "is now 25 on every plan" in _longrun("profile", "floor", "wbgt_hard_c", "25")
    other = tmp_path / "other" / "profile.yaml"
    said = _longrun("profile", "floor", "wbgt_hard_c", "27", "--profile", str(other))
    assert "is now 27 on plans drawn with" in said and "every plan" not in said
    assert "your own floor of 25 is stricter" in said
