"""What people call a street for short and no map does: "Mass Ave", "Comm Ave".

Whole names of particular streets, so they are kept here and not in `core/` (ADR 0060). A rule
in place of the table was measured against the names in six regions: a short word read as the
start of a long one makes Bellefontaine of "Bell Street" and Hillsborough of "Hill Street".
"""

from __future__ import annotations

#: Only for a name that matches nothing as written: a town may have a Penn Avenue as well.
SHORTHAND = {
    "mass": "massachusetts",
    "comm": "commonwealth",
    "cal": "california",
    "penn": "pennsylvania",
}

__all__ = ["SHORTHAND"]
