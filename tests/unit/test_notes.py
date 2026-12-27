"""Every note the code can write about how a plan was made, and which side it falls on (ADR 0117).

A note is text, on plans stored years apart, so `runner_must_know` knows a warning by how it reads.
Nothing would have told whoever writes a new one to think about it: it would have been a note, on a
line at the end of the sheet. So the notes are read out of the source here, each with its words, and
one that is not in `SIDES` fails with what to do.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path

import pytest

import longrun
from longrun.core.plan.warnings import runner_must_know, told_apart

ROOT = Path(longrun.__file__).parent

WARNING, NOTE = "warning", "note"

#: What is written in the source, `{}` for what is filled in, against one as a plan has it.
SIDES: dict[str, tuple[str, str]] = {
    # --- what was asked for and not had
    # `REFUSED_SAID`, then this.
    "{}{} = {}. {}. This plan was made as if you had not set it": (
        WARNING,
        "a preference for this run was refused: sun.hot = 5. Input should be at most 1. This plan "
        "was made as if you had not set it",
    ),
    "your floor dry_gap_hard_min is {} min, which is stricter: plans use {}, not {}": (
        WARNING,
        "your floor dry_gap_hard_min is 60 min, which is stricter: plans use 60, not 90",
    ),
    "your floor lts_hard is {}, which is stricter: a road at level {} is flagged although you "
    "accept {}": (
        WARNING,
        "your floor lts_hard is 3, which is stricter: a road at level 3 is flagged although you "
        "accept 4",
    ),
    "only the first {} avoid-by-name lookups were made; {} not looked up": (
        WARNING,
        "only the first 8 avoid-by-name lookups were made; 2 not looked up",
    ),
    "the shortest line found through these points is {} km, longer than the {} km asked for": (
        WARNING,
        "the shortest line found through these points is 12.0 km, longer than the 10.0 km asked "
        "for",
    ),
    "nothing longer than {} km could be drawn towards the {} km asked for{}": (
        WARNING,
        "nothing longer than 9.1 km could be drawn towards the 20.0 km asked for",
    ),
    "the closest line found is {} km against the {} km asked for{}": (
        WARNING,
        "the closest line found is 17.0 km against the 20.0 km asked for",
    ),
    "{} km of this line is run twice: no loop of that length that does not repeat itself was "
    "found here{}": (
        WARNING,
        "3.2 km of this line is run twice: no loop of that length that does not repeat itself was "
        "found here",
    ),
    "scored as given, not improved: {}": (
        WARNING,
        "scored as given, not improved: no router is running",
    ),
    "a start at {} scores better, but there was no time left to score the line at it": (
        WARNING,
        "a start at 07:00 scores better, but there was no time left to score the line at it",
    ),
    "a start at {} was not taken, because it could not be checked: {} had no answer for it": (
        WARNING,
        "a start at 07:00 was not taken, because it could not be checked: closures had no answer "
        "for it",
    ),
    "a start at {} was taken{}, and less is known of it: {} had no answer for it": (
        WARNING,
        "a start at 06:00 was taken over one at 23:00, which breaks a time limit, and less is "
        "known of it: airnow (aqi forecast) had no answer for it",
    ),
    "a way round km {} was drawn without your hills preference: {}": (
        WARNING,
        "a way round km 3.0 was drawn without your hills preference: the router has no elevation",
    ),
    # --- something the runner relies on was not read
    "no map: the database holds no ways for {}, so nothing that reads OSM was scored": (
        WARNING,
        "no map: the database holds no ways for kcmetro, so nothing that reads OSM was scored",
    ),
    "no map layers: {}, so nothing that reads OSM, parks, transit or water was scored": (
        WARNING,
        "no map layers: no built region contains this route, so nothing that reads OSM, parks, "
        "transit or water was scored",
    ),
    "no terrain: {}. Climbs and the shade of hills were not worked out": (
        WARNING,
        "no terrain: no region's terrain is in /data/terrain; LONGRUN_TERRAIN_DIR names another "
        "folder, or LONGRUN_DATA_DIR the one it is in. Climbs and the shade of hills were not "
        "worked out",
    ),
    "{}, so whatever had not been read by then of OSM, parks, transit or water was not scored": (
        WARNING,
        "the region database for kcmetro stopped answering, so whatever had not been read by then "
        "of OSM, parks, transit or water was not scored",
    ),
    "stopped scoring after {} of {}: {}; not looked at this time: {}": (
        WARNING,
        "stopped scoring after 9 of 23: plan latency budget of 90 s spent; not looked at "
        "this time: lighting",
    ),
    "{} did not answer this time; used what it said on {} UTC": (
        WARNING,
        "nws did not answer this time; used what it said on 2026-12-24 06:00 UTC",
    ),
    "the router did not answer, so what one drew for this request before was used; which map that "
    "was drawn on is not recorded": (
        WARNING,
        "the router did not answer, so what one drew for this request before was used; which map "
        "that was drawn on is not recorded",
    ),
    "the way round km {} to {} was taken for the ground it leaves, and less is known of it: {} had "
    "an answer for the line before and none for this one": (
        WARNING,
        "the way round km 1.0 to 2.0 was taken for the ground it leaves, and less is known of it: "
        "closures had an answer for the line before and none for this one",
    ),
    "the way at km {} to {} was taken to keep off ground you asked to avoid, and it is less "
    "safe: {}": (
        WARNING,
        "the way at km 0.1 to 0.8 was taken to keep off ground you asked to avoid, and it is "
        "less safe: 1 more hard safety flag",
    ),
    "the way {} was taken to go by {}: {} m, and {} ({})": (
        WARNING,
        "the way at km 2.9 to 4.1 was taken to go by via point 1 (42.36010, -71.09420): +768 m, "
        "and 1 new hard flag (1 dangerous crossing)",
    ),
    "what you said after earlier runs could not be read and is not counted: {} is where it was "
    "put. Mend it and name it {}, or delete it": (
        WARNING,
        "what you said after earlier runs could not be read and is not counted: a.damaged is where "
        "it was put. Mend it and name it a, or delete it",
    ),
    "what you said after earlier runs is not counted: {}": (
        WARNING,
        "what you said after earlier runs is not counted: it was written by a later version",
    ),
    # --- how the plan came about
    "per-run overrides applied to this plan only: {}": (
        NOTE,
        "per-run overrides applied to this plan only: sun.hot",
    ),
    "a way round km {} to {} was found and not taken, because it could not be checked: {} had an "
    "answer for this line and none for that one": (
        NOTE,
        "a way round km 1.0 to 2.0 was found and not taken, because it could not be checked: "
        "closures had an answer for this line and none for that one",
    ),
    # No plan is made, and the command fails with it.
    "as asked, the line goes by {} {}: {} m, and no new hard flag": (
        NOTE,
        "as asked, the line goes by via point 1 (42.36010, -71.09420) at km 2.9 to 4.1: +768 m, "
        "and no new hard flag",
    ),
    "no route: {}": (NOTE, "no route: the router has no way between these points"),
    # `attempts.tries`, then why.
    "stopped improving after {}: {}": (
        NOTE,
        "stopped improving after 2 stretch(es) tried, 1 rerouted: external API budget exhausted "
        "(200 calls)",
    ),
    "step 8 skipped: no model is available to look at imagery": (
        NOTE,
        "step 8 skipped: no model is available to look at imagery",
    ),
    "step 8 skipped: tiles are switched off (LONGRUN_TILE_PROVIDER=none)": (
        NOTE,
        "step 8 skipped: tiles are switched off (LONGRUN_TILE_PROVIDER=none)",
    ),
    "step 8: {} segment(s) not looked at ({})": (
        NOTE,
        "step 8: 2 segment(s) not looked at (no tile there)",
    ),
    "step 8 stopped after {} of {} segments: {}": (
        NOTE,
        "step 8 stopped after 1 of 4 segments: model budget exhausted (20 calls)",
    ),
    "step 8 stopped: {}": (NOTE, "step 8 stopped: model budget exhausted (20 calls)"),
    # What a jurisdiction was not asked is a warning of its own, by name (`_jurisdictions`).
    "tier-4 extraction ceiling ({} readings) reached": (
        NOTE,
        "tier-4 extraction ceiling (6 readings) reached",
    ),
    "adapter fetch ceiling ({} per kind) reached for {}": (
        NOTE,
        "adapter fetch ceiling (12 per kind) reached for closures",
    ),
    "shade ray-cast at {} resolution ({} azimuths, {} m): over half the plan's time was used": (
        NOTE,
        "shade ray-cast at coarse resolution (16 azimuths, 300 m): over half the plan's time was "
        "used",
    ),
    "shade worked out for {} of the route: the rest was left so that what can fail a route still "
    "ran": (
        NOTE,
        "shade worked out for 40% of the route: the rest was left so that what can fail a route "
        "still ran",
    ),
    "the router offered {} of {} alternatives": (NOTE, "the router offered 1 of 3 alternatives"),
}

#: One text with a side for each of its endings: a name that was closed, and one that was not.
AVOIDED = "avoid {}{}: {}"

#: Where a note comes from another list, and where that one's are written. Each function here is
#: read for its notes as if it wrote them on the plan itself.
WRITTEN_IN = {
    "ctx.standing.unread": "core/preferences/remarks.py:unread",
    "past_a_floor(axis, value, floors)": "core/preferences/floors.py:past_a_floor",
    "pad.policy.notes": "core/routing/avoid.py:polygons_for_names",
    "policy.notes": "core/routing/avoid.py:polygons_for_names",
    "apply_each_override(profile, request.overrides)": "agent/loop.py:apply_each_override",
    "_shaped(request, router, pad, waypoints, areas)": "core/routing/shape.py:shape_to_distance",
    "HELD": "core/routing/cached.py:HELD",
    "stopped_improving(pad.attempts, why)": "core/plan/attempts.py:stopped_improving",
    # `otherwise` is an argument, and what is given for it.
    "otherwise": "agent/loop.py:late",
    # Handed the list's own `append`, which it calls with a sentence.
    "RegionSource": "core/data/live.py:ask",
    # That a name was read as another is parted off, as a warning (`avoided._parted`), and the
    # nearest names are the end of a note there is.
    "_read_as(name, ctx, near, reach_m, id_, home)": "",
    # `Budget.note` itself, and what `planning` prints and writes nowhere.
    "line": "",
    "asked.notes": "",
    # `SqliteCache` says that its file could not be used. A note: the run is as it would have been.
    "cache.tell": "",
    # Notes a stored plan had already.
    "[n for n in stored.manifest.degradation if n.startswith(AVOID_SAID)]": "",
    "[n for n in notes if not runner_must_know(n)]": "",
}

#: The only two that write the list whole: what is on it was there, and `told_apart` has been by.
WHOLE = {"core/plan/pipeline.py", "core/plan/refresh.py"}


def _tree(module: str) -> ast.Module:
    return ast.parse((ROOT / module).read_text(encoding="utf-8"))


def _template(node: ast.expr) -> str:
    """A text as it is written, with `{}` for each thing that is filled in."""
    match node:
        case ast.Constant(value=str(text)):
            return text
        case ast.JoinedStr(values=values):
            return "".join(_template(each) for each in values)
        case ast.BinOp(op=ast.Add(), left=left, right=right):
            return _template(left) + _template(right)
    return "{}"


def _pairs(node: ast.Assign) -> Iterator[tuple[ast.expr, ast.expr]]:
    """Each target with what it is given: two of them for `a, b = 1, 2`."""
    for target in node.targets:
        if isinstance(target, ast.Tuple) and isinstance(node.value, ast.Tuple):
            yield from zip(target.elts, node.value.elts, strict=True)
        else:
            yield target, node.value


class _Notes:
    """What one module writes, as templates, or as an expression that comes from elsewhere."""

    def __init__(self, module: str) -> None:
        self.tree = _tree(module)
        self.within: dict[ast.AST, ast.AST] = {
            child: node for node in ast.walk(self.tree) for child in ast.iter_child_nodes(node)
        }
        self.functions = {
            node.name: node for node in ast.walk(self.tree) if isinstance(node, ast.FunctionDef)
        }

        self.given: dict[ast.AST, dict[str, list[ast.expr]]] = {}

    def scopes(self, node: ast.AST) -> Iterator[ast.AST]:
        while (node := self.within.get(node)) is not None:  # type: ignore[assignment]
            if isinstance(node, ast.FunctionDef):
                yield node

    def on_a_plan(self) -> Iterator[str]:
        """Every text this module puts on a plan's or a budget's list of notes."""
        for node in ast.walk(self.tree):
            match node:
                case ast.AugAssign(target=to, value=one) if self.is_the_list(to):
                    yield from self.said(one)
                case ast.Attribute(attr=how, value=to) if how in _PUTS and self.is_the_list(to):
                    yield from self.put(node)
                case ast.Attribute(attr="note", value=to) if self.is_a(to, "budget"):
                    yield from self.put(node)
                case ast.Assign(targets=targets, value=one) if any(map(self.is_whole, targets)):
                    yield from self.said(one)
                case ast.Call(func=func, args=args, keywords=keywords) if any(
                    self.is_the_list(each) for each in [*args, *(k.value for k in keywords)]
                ):
                    if ast.unparse(func) not in _ONLY_READ:
                        yield f"<{ast.unparse(func)}>"

    def put(self, method: ast.Attribute) -> Iterator[str]:
        """What a list's own method is called with, or whoever is handed the method to call."""
        match self.within[method]:
            case ast.Call(func=func, args=[*_, one]) if func is method:
                yield from self.said(one)
            case ast.Call(func=func):
                yield f"<{ast.unparse(func)}>"
            case other:
                yield f"<{ast.unparse(other)}>"

    def is_the_list(self, node: ast.expr) -> bool:
        return self.is_a(node, "degradation")

    def is_whole(self, target: ast.expr) -> bool:
        """Whether this is written over: the list on a plan, or a slice of it by any name."""
        if isinstance(target, ast.Subscript):
            return self.is_the_list(target.value)
        return isinstance(target, ast.Attribute) and self.is_the_list(target)

    def is_a(self, node: ast.expr, what: str, seen: frozenset[str] = frozenset()) -> bool:
        """Whether this is a plan's `what`, or a name that is given one: at once, by either end of
        an `if`, or as one of those a `for` goes through."""
        match node:
            case ast.Attribute(attr=name):
                return name == what
            case ast.IfExp(body=one, orelse=other):
                return self.is_a(one, what, seen) or self.is_a(other, what, seen)
            case ast.Name(id=name) if name not in seen:
                given = [
                    each
                    for value in self.values_of(node)
                    for each in (value.elts if isinstance(value, ast.Tuple) else [value])
                ]
                return name == what or any(self.is_a(g, what, seen | {name}) for g in given)
        return False

    def values_of(self, name: ast.Name) -> list[ast.expr]:
        """Whatever a name is given in the innermost function that gives it anything."""
        for scope in self.scopes(name):
            if scope not in self.given:
                self.given[scope] = self.gives(scope)
            if found := self.given[scope].get(name.id):
                return found
        return []

    def gives(self, scope: ast.AST) -> dict[str, list[ast.expr]]:
        out: dict[str, list[ast.expr]] = {}
        for node in ast.walk(scope):
            pairs: list[tuple[ast.expr, ast.expr]] = []
            match node:
                case ast.Assign():
                    pairs = list(_pairs(node))
                case ast.For(target=target, iter=value) | ast.NamedExpr(target=target, value=value):
                    pairs = [(target, value)]
            for target, value in pairs:
                for part in target.elts if isinstance(target, ast.Tuple) else [target]:
                    name = part.value if isinstance(part, ast.Subscript) else part
                    if isinstance(name, ast.Name):
                        out.setdefault(name.id, []).append(value)
        return out

    def said(self, node: ast.expr, seen: frozenset[str] = frozenset()) -> Iterator[str]:
        match node:
            case ast.BinOp(op=ast.Add(), left=one, right=other) if any(
                isinstance(each, ast.List) for each in (one, other)
            ):
                yield from self.said(one, seen)
                yield from self.said(other, seen)
            case ast.Constant(value=str()) | ast.JoinedStr() | ast.BinOp(op=ast.Add()):
                yield _template(node)
            case ast.Constant():
                return
            case ast.IfExp(body=one, orelse=other):
                yield from self.said(one, seen)
                yield from self.said(other, seen)
            case ast.List(elts=parts) | ast.Tuple(elts=parts):
                for each in parts:
                    yield from self.said(each, seen)
            case ast.Starred(value=value):
                yield from self.said(value, seen)
            case ast.Attribute(attr="degradation"):
                return  # already on the list
            case ast.ListComp(elt=one) if not isinstance(one, ast.Name):
                yield from self.said(one, seen)
            case ast.Call(func=ast.Name(id=name)) if (
                name in self.functions and f"<{ast.unparse(node)}>"[1:-1] not in WRITTEN_IN
            ):
                yield from self.returned(name)
            case ast.Name(id=name) if name not in seen and self.values_of(node):
                for value in self.values_of(node):
                    yield from self.said(value, seen | {name})
            case ast.Name(id=name) if name in seen:
                return
            case _:
                yield f"<{ast.unparse(node)}>"

    def returned(self, function: str) -> Iterator[str]:
        for node in ast.walk(self.functions[function]):
            if isinstance(node, ast.Return) and node.value is not None:
                yield from self.said(node.value)

    def written_in(self, name: str) -> Iterator[str]:
        """The notes of a function that hands them back rather than writing them on a plan."""
        if name not in self.functions:
            for node in ast.walk(self.tree):
                if isinstance(node, ast.Assign) and ast.unparse(node.targets[0]) == name:
                    yield from self.said(node.value)
            return
        for node in ast.walk(self.functions[name]):
            match node:
                case ast.Return(value=ast.JoinedStr() as one):
                    yield _template(one)
                case ast.Assign(targets=[ast.Name(id="out")], value=ast.ListComp(elt=one)):
                    yield from self.said(one)
                case ast.Call(func=ast.Name(id="Shaped"), args=args, keywords=keywords):
                    for one in [*args[2:], *(k.value for k in keywords if k.arg == "note")]:
                        yield from self.said(one)
                case ast.Call(func=ast.Attribute(attr="_say"), args=args):
                    yield from self.said(args[-1])
                case ast.AugAssign(target=ast.Name(id=to), value=one) if to in _HANDED_BACK:
                    yield from self.said(one)
                case ast.Return(value=one) | ast.Assign(targets=[ast.Name()], value=one) if (
                    added := _added_to(one)
                ):
                    for each in added:
                        yield from self.said(each)
                case ast.Expr(value=ast.Call(func=ast.Name(id=by), args=args)) if any(
                    map(_handed_back, args)
                ):
                    yield f"<{by}>"
                case ast.Attribute(attr=how, value=ast.Name(id=to)) if (
                    how in _PUTS and to in _HANDED_BACK
                ):
                    yield from self.put(node)


def _handed_back(node: ast.expr) -> bool:
    return isinstance(node, ast.Name) and node.id in _HANDED_BACK


def _added_to(value: ast.expr | None) -> list[ast.expr]:
    """What a new list has beside one that is handed back: `[*notes, "x"]` or `notes + ["x"]`."""
    match value:
        case ast.List(elts=parts):
            left = [p for p in parts if not (isinstance(p, ast.Starred) and _handed_back(p.value))]
            return left if len(left) < len(parts) else []
        case ast.BinOp(op=ast.Add(), left=one, right=other):
            if _handed_back(one) or _handed_back(other):
                return [other if _handed_back(one) else one]
    return []


#: What is given the list to read, and puts nothing on it.
_ONLY_READ = {
    *("told_apart", "still_told", "why_stopped", "cut_short", "of_the_checks"),
    *("list", "len", "'; '.join"),
}

#: How something is put on a list, but for `+=`.
_PUTS = {"append", "extend", "insert"}

#: What the functions of `WRITTEN_IN` call the list they hand back.
_HANDED_BACK = {"notes", "out", "refused"}


def _in_the_source() -> dict[str, str]:
    """Each template, or `<expression>`, with the module it was found in."""
    found: dict[str, str] = {}
    for path in sorted(ROOT.rglob("*.py")):
        module = path.relative_to(ROOT).as_posix()
        text = path.read_text(encoding="utf-8")
        if "degradation" in text or "budget.note(" in text:
            found |= {said: module for said in _Notes(module).on_a_plan()}
    for where in sorted(set(WRITTEN_IN.values()) - {""}):
        module, name = where.split(":")
        found |= {said: module for said in _Notes(module).written_in(name)}
    return found


def test_every_note_the_code_can_write_is_on_a_side() -> None:
    found = _in_the_source()
    known = {*SIDES, AVOIDED, *(f"<{each}>" for each in WRITTEN_IN)}
    new = {said: module for said, module in found.items() if said not in known}
    assert not new, (
        "a note that nobody has decided about. If the runner asked for something and did not get "
        "it, or something they rely on was not read, it is a warning: teach "
        "`core.plan.warnings` its words. Then put it in SIDES here, or, if it is written "
        f"somewhere else, that place in WRITTEN_IN: {new}"
    )
    assert not (gone := {*SIDES, AVOIDED} - found.keys()), f"no longer written: {gone}"


@pytest.mark.parametrize(
    "written",
    [
        'manifest.degradation.append("new")',
        'manifest.degradation += ["new"]',
        'manifest.degradation.insert(0, "new")',
        'manifest.degradation.extend(["new"])',
        'said = manifest.degradation\n    said += ["new"]',
        'budget.note("new")',
        'b = x.budget\n    b.note("new")',
        'manifest.degradation = [*manifest.degradation, "new"]',
        'manifest.degradation = manifest.degradation + ["new"]',
        'manifest.degradation[:0] = ["new"]',
        'said = manifest.degradation if x else []\n    said.append("new")',
        'for said in (manifest.degradation, x.other):\n        said.append("new")',
    ],
)
def test_a_new_note_is_found_however_it_is_written(
    written: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "new.py").write_text(f"def f(manifest, budget, x):\n    {written}\n", "utf-8")
    monkeypatch.setattr(f"{__name__}.ROOT", tmp_path)
    assert list(_Notes("new.py").on_a_plan()) == ["new"]


@pytest.mark.parametrize(
    ("written", "by"),
    [
        ("x.say(manifest.degradation.append)", "<x.say>"),
        ("say(manifest.degradation.extend)", "<say>"),
        ("say(manifest.degradation)", "<say>"),
        ("x.say(1, on=manifest.degradation)", "<x.say>"),
        ("x.say(ctx.budget.note)", "<x.say>"),
        ("say = manifest.degradation.append", "<say = manifest.degradation.append>"),
    ],
)
def test_whoever_is_handed_the_list_to_write_on_is_looked_at(
    written: str, by: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "new.py").write_text(f"def f(manifest, ctx, x, say):\n    {written}\n", "utf-8")
    monkeypatch.setattr(f"{__name__}.ROOT", tmp_path)
    assert list(_Notes("new.py").on_a_plan()) == [by]


@pytest.mark.parametrize(
    "written",
    [
        'notes.append("new")',
        'notes += ["new"]',
        'notes.insert(0, "new")',
        'notes.extend(["new"])',
        'notes = [*notes, "new"]',
        'return notes + ["new"]',
        'return [*notes, "new"]',
    ],
)
def test_a_new_note_that_is_handed_back_is_found(
    written: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "new.py").write_text(f"def f(notes):\n    {written}\n    return notes\n", "utf-8")
    monkeypatch.setattr(f"{__name__}.ROOT", tmp_path)
    assert list(_Notes("new.py").written_in("f")) == ["new"]


def test_whoever_is_handed_a_list_that_is_handed_back_is_looked_at(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "new.py").write_text("def f(notes):\n    more(notes)\n    return notes\n", "utf-8")
    monkeypatch.setattr(f"{__name__}.ROOT", tmp_path)
    assert list(_Notes("new.py").written_in("f")) == ["<more>"]


def test_nothing_else_writes_the_list() -> None:
    whole = {
        path.relative_to(ROOT).as_posix()
        for path in ROOT.rglob("*.py")
        if "degradation" in (text := path.read_text(encoding="utf-8"))
        for node in ast.walk(ast.parse(text))
        if isinstance(node, ast.Constant)
        and node.value == "degradation"
        or isinstance(node, ast.keyword)
        and node.arg == "degradation"
    }
    assert whole == WHOLE


@pytest.mark.parametrize(("template", "side", "note"), [(k, *v) for k, v in SIDES.items()])
def test_each_note_is_on_its_side(template: str, side: str, note: str) -> None:
    words = "(.*)".join(re.escape(part) for part in template.split("{}"))
    assert re.fullmatch(words, note), "the example is not what the code writes"
    assert runner_must_know(note) is (side == WARNING)
    told, rest = told_apart([note])
    assert (told, rest) == (([], [note]) if side == NOTE else (told, [])) and len(told + rest) == 1


@pytest.mark.parametrize(
    ("said", "side"),
    [
        ("avoid 'Main Street': closed to running along it, not to crossing it (1 piece)", NOTE),
        ("avoid 'Nowhere Lane' was not honoured: no street near this run is called that", WARNING),
    ],
)
def test_a_name_that_was_closed_is_a_note_and_one_that_was_not_is_a_warning(
    said: str, side: str
) -> None:
    assert runner_must_know(said) is (side == WARNING)
