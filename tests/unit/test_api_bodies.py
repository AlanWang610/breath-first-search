"""Every body the API takes refuses a field it does not know (`api/body.py`)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi", reason="the `api` extra is not installed")

from pydantic import BaseModel

from longrun.api.app import create_app
from longrun.jobs.runner import JobRunner, JobStore


def _bodies(app: Any) -> dict[str, Any]:
    """Each write endpoint with a JSON body, and the model that reads it."""
    found = {}
    for route in app.routes:
        field = getattr(route, "body_field", None)
        if field is not None:
            found[f"{sorted(route.methods)[0]} {route.path}"] = field.field_info.annotation
    return found


def test_a_misspelt_field_is_refused_and_not_dropped(tmp_path: Path) -> None:
    """Dropped, `bonds` for `bounds` is a verdict without its limits and nothing that says so."""
    runner = JobRunner(JobStore(tmp_path / "jobs"))
    try:
        bodies = _bodies(create_app(runner, plans_dir=tmp_path))
    finally:
        runner.shutdown()
    assert len(bodies) > 10
    lax = {
        where
        for where, model in bodies.items()
        if not (isinstance(model, type) and issubclass(model, BaseModel))
        or model.model_config.get("extra") != "forbid"
    }
    assert not lax
