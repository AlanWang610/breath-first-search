"""What stands from one plan to the next and is not a preference (scope 6.2, 6.3, 7.8).

Three things a runner keeps beside their profile, each in a file of its own:

* `floors.yaml` - safety floors they raised. Scope 6.3 puts floors outside the profile "and
  not lowerable", so they are outside its file too, and one that would loosen a shipped
  floor is refused when it is read.
* `place_notes.yaml` - what they wrote about a way or an area ("overgrown in summer").
  Scope 7.8: stored as `stated`, fed to hostility as a prior, separate from the profile.
* `accepted_roads.yaml` - the OSM ways their history ran twice or more (scope 6.2): a prior,
  never a constraint, and evidence of what they accept rather than an answer to a question.
  It is not a label and nothing turns it into one.

Way ids say where somebody runs. The file stays on this machine, beside the profile, and is
written only by `longrun ingest-history --save`.

A missing file is empty. A file that will not read is an error and not an empty one: a
stricter floor that silently stopped applying is the worst way for this to go wrong.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from threading import Lock
from typing import IO, Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from longrun.core.geo.gpx import haversine_m
from longrun.core.models.geometry import LatLon, RoutePoint
from longrun.core.plan.whole import write_whole
from longrun.core.preferences.floors import (
    DEFAULT_FLOORS,
    FloorViolation,
    SafetyFloors,
    past_a_floor,
)
from longrun.core.preferences.store import ProfileError, profile_path_from_env

FLOORS_FILE = "floors.yaml"
NOTES_FILE = "place_notes.yaml"
ACCEPTED_FILE = "accepted_roads.yaml"

#: How far round a point a note reaches when nobody says.
DEFAULT_NOTE_RADIUS_M = 50.0

#: `avoid` is a reason to go elsewhere, `good` a reason to stay, `note` only words.
NoteEffect = Literal["avoid", "good", "note"]


class PlaceNote(BaseModel):
    """One note about one way, or about everything within an area."""

    model_config = ConfigDict(frozen=True, allow_inf_nan=False)

    id: str
    note: str = Field(min_length=1)
    effect: NoteEffect = "avoid"
    #: How much an `avoid` note counts, on the 0..1 scale every flag uses.
    severity: float = Field(default=0.5, ge=0.0, le=1.0)
    way_id: int | None = None
    #: A polygon, or one point with `radius_m` round it.
    area: list[LatLon] = Field(default_factory=list)
    radius_m: float | None = Field(default=None, gt=0)
    created: date | None = None
    provenance: Literal["stated"] = "stated"

    @model_validator(mode="after")
    def _is_somewhere(self) -> PlaceNote:
        if (self.way_id is None) == (not self.area):
            raise ValueError("a note is about a way or about an area: give one of them")
        if self.area and (len(self.area) == 1) != (self.radius_m is not None):
            raise ValueError("one point takes a radius; an area is three points or more")
        if len(self.area) == 2:
            raise ValueError("an area is three points or more")
        return self

    def covers(self, way_id: int | None, points: list[RoutePoint]) -> bool:
        """Whether a stretch is on the noted way, or enters the noted area."""
        if self.way_id is not None:
            return way_id == self.way_id
        if self.radius_m is not None:
            middle, reach = self.area[0], self.radius_m
            return any(haversine_m(middle.lat, middle.lon, p.lat, p.lon) <= reach for p in points)
        from shapely import make_valid
        from shapely.geometry import LineString, Point, Polygon

        # Drawn by hand, its edges may cross, and `buffer(0)` kept one side of it. By
        # "structure", since the default makes a hole of what the outline goes round twice.
        drawn = Polygon([(p.lon, p.lat) for p in self.area])
        ring = make_valid(drawn, method="structure", keep_collapsed=False)
        coords = [(p.lon, p.lat) for p in points]
        line = LineString(coords) if len(coords) > 1 else Point(coords[0])
        return bool(ring.intersects(line))


@dataclass(frozen=True)
class Standing:
    """What a plan is scored against besides the profile. Empty unless files say otherwise."""

    floors: SafetyFloors = DEFAULT_FLOORS
    notes: tuple[PlaceNote, ...] = ()
    #: Way id to how many recorded runs used it.
    accepted: dict[int, int] = field(default_factory=dict)
    #: What the runner said after earlier runs that could not be read, for the sheet to say.
    unread: tuple[str, ...] = ()


NOTHING_STANDING = Standing()


def standing_dir(profile_path: Path | None = None) -> Path:
    """The directory the profile in use lives in: `--profile`, then `LONGRUN_PROFILE_PATH`."""
    return (profile_path or profile_path_from_env()).parent


def load_standing(directory: Path | None = None) -> Standing:
    """All three files, from beside the profile unless told where, and what is wrong with the
    remarks kept there (ADR 0095), which stop no plan.

    Notes and roads are the named directory's alone. Floors are the stricter of it and the
    runner's own, limit by limit: pointing at another profile is not a way to loosen one.
    """
    where = directory or standing_dir()
    raw = _read(where / ACCEPTED_FILE)
    try:
        accepted = {int(way): int(runs) for way, runs in (raw.get("ways") or {}).items()}
    except (AttributeError, TypeError, ValueError) as exc:
        raise ProfileError(f"{where / ACCEPTED_FILE}: ways must map way ids to runs") from exc
    here, own = load_floors(where), load_floors()
    # Every floor is stricter when it is lower (`SafetyFloors._no_loosening`).
    floors = SafetyFloors.tighten(
        **{key: min(getattr(here, key), getattr(own, key)) for key in SafetyFloors.model_fields}
    )
    from longrun.core.preferences.remarks import unread

    return Standing(
        floors=floors, notes=tuple(load_notes(where)), accepted=accepted, unread=unread(where)
    )


def standing_for(profile_path: Path | None, *, leave_out: bool = False) -> Standing:
    """What one command's plan is scored against. `leave_out` is how a golden is run: with
    the shipped floors and nobody's notes or roads, whoever is running it."""
    return NOTHING_STANDING if leave_out else load_standing(standing_dir(profile_path))


def floor_note(key: str, value: Any, directory: Path | None = None) -> str | None:
    """What to say to a runner saving a preference one of their raised floors is stricter than."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return past_a_floor(key, value, load_standing(directory).floors)


def load_floors(directory: Path | None = None) -> SafetyFloors:
    path = (directory or standing_dir()) / FLOORS_FILE
    try:
        return _tightened(_read(path), path)
    except FloorViolation as exc:
        raise FloorViolation(f"{path}: {exc}") from exc


def raise_floor(
    name: str, value: float, directory: Path | None = None, *, save: bool = True
) -> SafetyFloors:
    """Make one floor stricter, for good. `FloorViolation` when it would loosen it. Without
    `save` it answers the same and writes nothing.

    Against the shipped floor and against the one already in the file: a limit somebody set to
    keep themselves safe is not taken back by the command that raises it.
    """
    path = (directory or standing_dir()) / FLOORS_FILE
    raw = {**_read(path), name: value}
    floors = _tightened(raw, path)
    held = getattr(load_floors(path.parent), name)
    if getattr(floors, name) > held:
        raise FloorViolation(
            f"{name} was raised to {held:g}, and {value:g} would loosen it; a floor set by "
            f"mistake is corrected by hand in {path}"
        )
    if save:
        _write(
            path,
            {key: getattr(floors, key) for key in raw},
            "Safety floors raised above the shipped ones. A looser value is refused when read.",
        )
    return floors


def load_notes(directory: Path | None = None) -> list[PlaceNote]:
    path = (directory or standing_dir()) / NOTES_FILE
    rows = _read(path).get("notes") or []
    try:
        return [PlaceNote.model_validate(row) for row in rows]
    except (TypeError, ValidationError) as exc:
        raise ProfileError(f"{path}: {exc}") from exc


def add_note(
    note: str, *, on: date | None = None, directory: Path | None = None, **where: Any
) -> PlaceNote:
    """Store a note, as `stated`. `where` is `way_id`, or `area` with `radius_m` for a point."""
    if len(where.get("area") or []) == 1 and where.get("radius_m") is None:
        where["radius_m"] = DEFAULT_NOTE_RADIUS_M
    with writing(directory):
        notes = load_notes(directory)
        number = max((int(n.id[1:]) for n in notes if n.id[1:].isdigit()), default=0) + 1
        try:
            added = PlaceNote(id=f"n{number}", note=note, created=on, **where)
        except ValidationError as exc:
            first = exc.errors()[0]
            at = ".".join(str(part) for part in first["loc"])
            raise ProfileError(f"{at + ': ' if at else ''}{first['msg']}") from exc
        _write_notes([*notes, added], directory)
    return added


def remove_note(note_id: str, directory: Path | None = None) -> PlaceNote:
    with writing(directory):
        notes = load_notes(directory)
        gone = next((n for n in notes if n.id == note_id), None)
        if gone is None:
            raise ProfileError(f"no note called {note_id!r}")
        _write_notes([n for n in notes if n.id != note_id], directory)
    return gone


def save_accepted(
    ways: dict[int, int], *, on: date | None = None, directory: Path | None = None
) -> Path:
    """Replace the accepted-road set. The history it came from is the whole of it."""
    path = (directory or standing_dir()) / ACCEPTED_FILE
    _write(
        path,
        {"updated": on, "ways": dict(sorted(ways.items()))},
        "OSM ways your recorded runs used twice or more. A prior, not a constraint (scope 6.2).",
    )
    return path


def _write_notes(notes: list[PlaceNote], directory: Path | None) -> None:
    rows = [n.model_dump(mode="json", exclude_none=True, exclude_defaults=True) for n in notes]
    for row, note in zip(rows, notes, strict=True):
        row.update(effect=note.effect, provenance=note.provenance)
    _write(
        (directory or standing_dir()) / NOTES_FILE,
        {"notes": rows},
        "Notes on ways and areas. `longrun notes` adds and removes them.",
    )


def _tightened(raw: dict[str, Any], path: Path) -> SafetyFloors:
    unknown = set(raw) - set(SafetyFloors.model_fields)
    if unknown:
        names = ", ".join(SafetyFloors.model_fields)
        raise ProfileError(f"{path}: no floor called {', '.join(sorted(unknown))} ({names})")
    try:
        return SafetyFloors.tighten(**raw)
    except FloorViolation:
        raise
    except ValidationError as exc:
        first = exc.errors()[0]
        raise ProfileError(f"{path}: {first['loc'][0]}: {first['msg']}") from exc


def _read(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise ProfileError(f"could not parse {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ProfileError(f"{path} should hold a mapping")
    return raw


def _write(path: Path, data: dict[str, Any], header: str) -> None:
    """All of it or none, so a failure leaves the old one whole."""
    text = f"# {header}\n" + yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
    write_whole(path, text)


#: The file two processes agree on. Empty, and left where it is.
LOCK_FILE = ".lock"

_THREADS = Lock()


@contextmanager
def writing(directory: Path | None = None) -> Iterator[None]:
    """Alone with the remarks and the notes for a read, a change and a write.

    Against the API's threads and against another process: the system drops the lock when its
    holder ends, however it ends. Not to be taken twice by one caller.
    """
    where = directory or standing_dir()
    where.mkdir(parents=True, exist_ok=True)
    with _THREADS, (where / LOCK_FILE).open("a+b") as handle:
        _hold(handle)
        try:
            yield
        finally:
            _let_go(handle)


if sys.platform == "win32":  # pragma: no cover
    import msvcrt

    def _hold(handle: IO[bytes]) -> None:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)

    def _let_go(handle: IO[bytes]) -> None:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def _hold(handle: IO[bytes]) -> None:
        fcntl.flock(handle, fcntl.LOCK_EX)

    def _let_go(handle: IO[bytes]) -> None:
        fcntl.flock(handle, fcntl.LOCK_UN)


__all__ = [
    "ACCEPTED_FILE",
    "DEFAULT_NOTE_RADIUS_M",
    "FLOORS_FILE",
    "NOTES_FILE",
    "NOTHING_STANDING",
    "PlaceNote",
    "Standing",
    "add_note",
    "floor_note",
    "load_floors",
    "load_notes",
    "load_standing",
    "raise_floor",
    "remove_note",
    "save_accepted",
    "standing_dir",
    "standing_for",
    "writing",
]
