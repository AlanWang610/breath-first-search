"""Scope 13's last line: "The only California-specific code in the repository lives in adapters
registered for California jurisdictions." Checked on the source rather than claimed.

Comments and docstrings may cite a California measurement. Strings and names the program runs
on may not, except the licence credits, which are what a sheet prints about a source and
decide nothing.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path

from longrun.adapters.registry import discover

ROOT = Path(__file__).parents[2]
SOURCE = ROOT / "src" / "longrun"
CALIFORNIA = re.compile(
    r"caltrans|511[ _.-]?sf|sfbay|sf bay|bay ?area|california|calfire|datasf|sfmta|san francisco"
    r"|oakland|los[ _]angeles|san (?:jose|diego|mateo)|sacramento|berkeley|\bmarin\b|yosemite"
    r"|\bbart\b|caltrain|muni_|ca\.gov|tiger:\w+:06",
    re.I,
)
#: A point between San Diego and the Oregon line, however a page writes one.
COORDINATES = re.compile(r"-1(?:1[4-9]|2[0-4])\.\d+")
CREDITS = Path("core/export/attribution.py")


def _run_on(tree: ast.Module) -> Iterator[str]:
    """Every name and string constant in a module that is not a bare docstring."""
    prose = {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if id(node) not in prose:
                yield node.value
        elif isinstance(node, ast.Name):
            yield node.id
        elif isinstance(node, ast.Attribute):
            yield node.attr
        elif isinstance(node, ast.FunctionDef | ast.ClassDef | ast.AsyncFunctionDef):
            yield node.name


def test_nothing_outside_the_adapters_runs_on_california() -> None:
    found = {
        (path.relative_to(SOURCE).as_posix(), text[:80])
        for path in sorted(SOURCE.rglob("*.py"))
        if path.relative_to(SOURCE).parts[0] != "adapters" and path.relative_to(SOURCE) != CREDITS
        for text in _run_on(ast.parse(path.read_text(encoding="utf-8")))
        if CALIFORNIA.search(text)
    }
    assert not found


def test_the_page_opens_nowhere_in_particular() -> None:
    """The form came filled in with two San Francisco addresses, and the map opened there."""
    found = {
        (path.relative_to(ROOT).as_posix(), line.strip()[:80])
        for path in sorted((ROOT / "ui" / "src").rglob("*.ts*"))
        if ".test." not in path.name and "fixtures" not in path.parts
        for line in path.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith(("*", "//", "/*"))
        if CALIFORNIA.search(line) or COORDINATES.search(line)
    }
    assert not found


def test_an_adapter_that_is_californias_answers_for_california_alone() -> None:
    """The other half of the sentence: "registered for California jurisdictions"."""
    adapters, failures = discover()
    assert not failures
    theirs = {}
    for adapter in adapters:
        claims = [str(claim) for claim in adapter.jurisdictions]
        named = f"{adapter.name} {adapter.source} {type(adapter).__module__}"
        if CALIFORNIA.search(" ".join([named, *claims])) or re.search(r"\bsf\b", named):
            theirs[adapter.name] = {claim for claim in claims if ":06" not in claim}
    assert len(theirs) >= 5 and not any(theirs.values()), theirs


def test_the_check_would_see_one() -> None:
    seen = list(_run_on(ast.parse('"""California."""\nURL = "https://cwwp2.dot.ca.gov/caltrans"')))
    assert [text for text in seen if CALIFORNIA.search(text)] == [
        "https://cwwp2.dot.ca.gov/caltrans"
    ]
    for each in ("e.g. bart=data/gtfs/bart.zip", "https://data.ca.gov/x", "Los Angeles", "Marin"):
        assert CALIFORNIA.search(each)
    assert not CALIFORNIA.search("a submarine Bartlett community_center")
