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

SOURCE = Path(__file__).parents[2] / "src" / "longrun"
CALIFORNIA = re.compile(r"caltrans|511[ _.-]?sf|sfbay|sf bay|california|calfire|datasf|sfmta", re.I)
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


def test_the_check_would_see_one() -> None:
    seen = list(_run_on(ast.parse('"""California."""\nURL = "https://cwwp2.dot.ca.gov/caltrans"')))
    assert [text for text in seen if CALIFORNIA.search(text)] == [
        "https://cwwp2.dot.ca.gov/caltrans"
    ]
