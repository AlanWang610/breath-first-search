"""What a write endpoint reads."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class Body(BaseModel):
    """A request body that refuses a field it does not know, as `longrun plan request.yaml` does.

    Ignored, `arive_by` is a plan made without its last train and nothing that says so.
    """

    model_config = ConfigDict(extra="forbid")


__all__ = ["Body"]
