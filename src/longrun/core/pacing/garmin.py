"""A Garmin account export, read where it sits (scope 6.2, 3.7).

Garmin's "export your data" archive holds the original files a device uploaded, in zips
inside the zip: `DI_CONNECT/<something>Uploaded-Files/UploadedFiles_0-_Part1.zip`. The middle
folder has been spelled both `DI-Connect-Fitness-Uploaded-Files` and
`DI-Connect-Uploaded-Files`, so it is not relied on: any `UploadedFiles*.zip` under
`DI_CONNECT/` is one.

**Written from descriptions of the archive, not from one** (ADR 0055's distinction): nobody
has given this project a Garmin export, where `strava.py` was written against a real one.

Two things follow from what the archive holds. The inner files are named after the account's
**email address**, so an activity is known here by its number in the archive and the name is
never kept or printed. And most of them are not activities - steps, sleep and heart rate all
day - so a file with no track is counted and is no fault.

A single activity's "Export Original" is a zip with one FIT file in it, and is read too. The
"Export to TCX" and "Export to GPX" files need nothing from here; `history.read_activity`
reads them.
"""

from __future__ import annotations

import dataclasses
import io
import re
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from longrun.core.pacing.history import READABLE_SUFFIXES, read_activity

if TYPE_CHECKING:  # pragma: no cover
    from longrun.core.pacing.history import Activity

_UPLOADS = re.compile(r"(^|/)DI_CONNECT/.*UploadedFiles[^/]*\.zip$", re.IGNORECASE)


@dataclass(frozen=True)
class GarminRead:
    """The activities an export held, and how many files were something else."""

    activities: list[Activity]
    files: int = 0
    no_track: int = 0
    unreadable: list[str] = field(default_factory=list)


def is_garmin_export(source: Path) -> bool:
    """An account export (zip or unzipped), or one activity's "Export Original" zip."""
    if source.is_dir():
        return any(True for _ in _upload_paths(source))
    if not (source.is_file() and zipfile.is_zipfile(source)):
        return False
    with zipfile.ZipFile(source) as archive:
        names = archive.namelist()
    return any(_UPLOADS.search(name) for name in names) or _is_original(names)


def read_garmin(source: Path) -> GarminRead:
    """Every activity file in the export. Nothing is extracted to disk."""
    activities: list[Activity] = []
    unreadable: list[str] = []
    files = no_track = 0
    for name, data in _files(source):
        files += 1
        # The number, never the name: the name is the account's email address.
        activity_id = f"garmin-{files:05d}"
        try:
            activity = read_activity(name, data)
        except Exception as exc:  # noqa: BLE001 - one bad file is not the whole history
            unreadable.append(f"{activity_id}: {type(exc).__name__}")
            continue
        if activity is None:
            no_track += 1
            continue
        activities.append(dataclasses.replace(activity, activity_id=activity_id))
    return GarminRead(activities, files=files, no_track=no_track, unreadable=unreadable)


def _is_original(names: list[str]) -> bool:
    return bool(names) and all(name.lower().endswith(READABLE_SUFFIXES) for name in names)


def _upload_paths(root: Path) -> Iterator[Path]:
    for path in sorted(root.rglob("*.zip")):
        # The folder itself may be `DI_CONNECT`, unzipped and pointed at directly.
        if _UPLOADS.search(f"{root.name}/{path.relative_to(root).as_posix()}"):
            yield path


def _files(source: Path) -> Iterator[tuple[str, bytes]]:
    if source.is_dir():
        for path in _upload_paths(source):
            with zipfile.ZipFile(path) as inner:
                yield from _readable(inner)
        return
    with zipfile.ZipFile(source) as outer:
        yield from _readable(outer)
        for name in sorted(outer.namelist()):
            if _UPLOADS.search(name):
                with zipfile.ZipFile(io.BytesIO(outer.read(name))) as inner:
                    yield from _readable(inner)


def _readable(archive: zipfile.ZipFile) -> Iterator[tuple[str, bytes]]:
    for name in sorted(archive.namelist()):
        if name.lower().endswith(READABLE_SUFFIXES):
            yield name, archive.read(name)


__all__ = ["GarminRead", "is_garmin_export", "read_garmin"]
