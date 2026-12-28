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


def test_a_routed_golden_can_ask_for_a_loop_of_a_length_through_points(tmp_path: Path) -> None:
    """kc-long-loop (ADR 0091): no `to`, a target distance, and via points in their order."""
    loop = _golden(
        tmp_path,
        "long",
        'from: "38.9,-94.6"\nloop: true\nvia: ["38.91,-94.6", "38.92,-94.61"]\n'
        'target_km: "21-24"\ndate: 2026-12-26\nstart: "07:00"\n',
    )

    args = golden_args(loop, tmp_path / "out")

    assert args[0] == "plan" and "--loop" in args and "--to" not in args
    assert [args[i + 1] for i, arg in enumerate(args) if arg == "--via"] == [
        "38.91,-94.6",
        "38.92,-94.61",
    ]
    assert args[args.index("--target-km") + 1] == "21-24"
