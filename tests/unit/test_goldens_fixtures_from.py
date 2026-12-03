"""A golden may read a sibling's layers (`fixtures_from:`, M22)."""

from __future__ import annotations

from pathlib import Path

import pytest

from longrun.goldens import fixtures_of, golden_args


def _golden(root: Path, name: str, request: str) -> Path:
    directory = root / name
    directory.mkdir()
    (directory / "request.yaml").write_text(request, encoding="utf-8")
    return directory


def test_a_golden_reads_its_own_fixtures_or_a_named_siblings(tmp_path: Path) -> None:
    own = _golden(tmp_path, "kc-stateline", 'date: 2026-09-15\nstart: "08:00"\n')
    shared = _golden(
        tmp_path, "kc-reading", 'date: 2026-12-05\nstart: "08:00"\nfixtures_from: kc-stateline\n'
    )

    assert fixtures_of(own) == own / "fixtures"
    assert fixtures_of(shared) == own / "fixtures"
    args = golden_args(shared, tmp_path / "out")
    assert args[args.index("--fixtures") + 1] == str(own / "fixtures")


def test_a_sibling_is_named_never_reached_by_path(tmp_path: Path) -> None:
    bad = _golden(tmp_path, "g", 'date: 2026-12-05\nstart: "08:00"\nfixtures_from: ../elsewhere\n')

    with pytest.raises(ValueError, match="names no golden"):
        fixtures_of(bad)
