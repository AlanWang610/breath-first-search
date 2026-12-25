"""Which page tier 4 reads for a jurisdiction, and which it refuses (M22.8, ADR 0062).

ADR 0035 named the cheaper shape before any crawler: "most of what a search would find is a
link a region author already knows". This is that list - `pages.yaml`, packaged beside the
extractor - and it is the only place a tier-4 page comes from at plan time. Discovery
(`longrun pages discover`, M22.13) proposes rows; a person adopts or refuses them
(`longrun pages adopt` / `refuse`, M22.14). Nothing here searches.

**A page answers for one body, where the route crosses it.** A row is matched by the exact id
*and* an extent - a box, or a National Park Service unit's boxes from `nps_units.json` - that
meets the corridor. The box alone does not say whose a park is: until ADR 0121 `padus:CITY:20`
was every city park in Kansas, so what was decided about Roeland Park's page was said of
Shawnee's parks, four towns away in one box. The id names the manager now, and one that does
not - a class - has no page: the loader refuses it.

**Append-only, one list.** Every row carries a `status`, adopted or refused, in a single
`pages:` list, so the review commands append text and never re-dump the file - re-dumping
would drop every comment a reviewer wrote. Read the way `portals/catalog.yaml` is read: a
row that does not validate is a `LoadFailure` naming it, never an exception.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from longrun.adapters.base import LoadFailure, valid_jurisdiction_id
from longrun.core.models.jurisdiction import OTHER_FEDERAL, is_class

if TYPE_CHECKING:  # pragma: no cover
    from longrun.adapters.extraction.seam import ExtractionRequest

#: The committed list, beside this module.
PAGES = Path(__file__).with_name("pages.yaml")

PageKind = Literal["closures", "trail_status", "access_hours"]

#: Why a page was not adopted, from a closed set - the catalog's discipline (M21): a free
#: text reason is one nobody can count.
PageRefusalReason = Literal[
    "no_page",  # the manager publishes nothing of the kind
    "pdf_only",  # only as a PDF tier 4 cannot read: a scan, or refused before it read any
    "script_rendered",  # the text is drawn by script; the HTML holds none of it
    "not_the_manager",  # the pages found are someone else's
    "needs_login",
    "blocks_readers",  # refuses every non-browser request (a 403), so no plan could read it
    "private_land",  # a private manager; nothing public to read
    "too_large",  # past the text ceiling, and a page cut short reads as "nothing closed"
    "covered",  # a tier 1-3 adapter already answers; names it in `adapter`
]

#: Whether the page's terms let a reading of it be committed - recorded, not enforced:
#: the user decided readings of any adopted page may enter a cassette (ADR 0063). The page
#: text never does.
LicenceBasis = Literal["public_domain", "none"]

Box = tuple[float, float, float, float]


class Extent(BaseModel):
    """Where on the ground a page answers for its jurisdiction: one box, or an NPS unit."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: West, south, east, north, in degrees.
    bbox: tuple[float, float, float, float] | None = None
    #: An NPS boundary code, resolved to its boxes through `portals/nps_units.json` - the
    #: same file that tells `portal.nps` which parks a corridor meets.
    nps_unit: str | None = None

    @model_validator(mode="after")
    def _one(self) -> Extent:
        if (self.bbox is None) == (self.nps_unit is None):
            raise ValueError("an extent is a bbox or an nps_unit, exactly one")
        if self.bbox is not None:
            west, south, east, north = self.bbox
            if not (-180 <= west < east <= 180 and -90 <= south < north <= 90):
                raise ValueError(f"bbox {self.bbox} is not west, south, east, north")
        return self

    def boxes(self) -> tuple[Box, ...]:
        if self.bbox is not None:
            return (self.bbox,)
        from longrun.adapters.portals.nps_units import load_units

        return tuple(load_units().get(str(self.nps_unit).lower(), ()))

    def meets(self, bounds: Box) -> bool:
        west, south, east, north = bounds
        return any(
            not (b_east < west or b_west > east or b_north < south or b_south > north)
            for b_west, b_south, b_east, b_north in self.boxes()
        )


class PageLicence(BaseModel):
    """What the page's own terms say about reuse, and where that was read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    basis: LicenceBasis
    evidence: str
    read_on: date


def _qualified(jurisdiction: str) -> str:
    """A jurisdiction id a page may answer for, or `ValueError` naming why not."""
    if not valid_jurisdiction_id(jurisdiction):
        raise ValueError(f"malformed jurisdiction id {jurisdiction!r}")
    _, code, *rest = jurisdiction.split(":")
    if is_class(jurisdiction):
        stateless = not rest and code != OTHER_FEDERAL
        raise ValueError(f"{jurisdiction} {STATELESS if stateless else UNNAMED}")
    return jurisdiction


#: Why a non-federal PAD-US code without a state can have no page.
STATELESS = "names every such manager in the country, so no page may be matched to it"

#: Why land whose manager PAD-US does not name can have none (ADR 0121).
UNNAMED = (
    "is land whose manager is not named, by PAD-US or in a region loaded before the name was "
    "read, so no body's page may be matched to it"
)


class PageRow(BaseModel):
    """One adopted page."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["adopted"]
    jurisdiction: str
    #: Required for a PAD-US id, whose manager can hold ground anywhere in a state; optional
    #: for a TIGER place or county, which is one patch of ground.
    extent: Extent | None = None
    publisher: str = Field(min_length=1)
    url: str
    kinds: tuple[PageKind, ...] = Field(min_length=1)
    #: The IANA zone the page's dates are local to (ADR 0046) - the publisher's, read once.
    zone: str
    licence: PageLicence
    read_on: date
    found_by: Literal["discovery", "hand"]
    checked: list[str] = Field(default_factory=list)
    note: str | None = None

    @field_validator("jurisdiction")
    @classmethod
    def _jurisdiction(cls, value: str) -> str:
        return _qualified(value)

    @field_validator("url")
    @classmethod
    def _https(cls, value: str) -> str:
        if not value.startswith("https://"):
            raise ValueError("a page is read over https")
        return value

    @field_validator("zone")
    @classmethod
    def _zone(cls, value: str) -> str:
        from zoneinfo import ZoneInfo

        ZoneInfo(value)  # raises for a name it does not know
        return value

    @model_validator(mode="after")
    def _extent_for_a_park(self) -> PageRow:
        if self.jurisdiction.startswith("padus:") and self.extent is None:
            raise ValueError("a PAD-US jurisdiction's page needs an extent")
        if len(set(self.kinds)) != len(self.kinds):
            raise ValueError("a kind is listed twice")
        return self


class PageRefusal(BaseModel):
    """A jurisdiction and kind looked at and not adopted, with why and what was checked."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["refused"]
    jurisdiction: str
    extent: Extent | None = None
    kind: PageKind
    reason: PageRefusalReason
    #: The tier 1-3 adapter that answers instead, for a `covered` refusal.
    adapter: str | None = None
    #: What was searched or read. At least one: a refusal nobody can retrace is
    #: indistinguishable from not having looked.
    checked: list[str] = Field(min_length=1)
    read_on: date
    note: str

    @field_validator("jurisdiction")
    @classmethod
    def _jurisdiction(cls, value: str) -> str:
        # Federal land whose agency PAD-US does not name: no page can be its manager's, and that
        # somebody looked for one there and why they stopped is still worth saying.
        return value if value == f"padus:{OTHER_FEDERAL}" else _qualified(value)

    @model_validator(mode="after")
    def _names_its_adapter(self) -> PageRefusal:
        if (self.reason == "covered") != (self.adapter is not None):
            raise ValueError("a covered refusal names its adapter, and only it does")
        return self


@dataclass(frozen=True)
class PageBook:
    """Everything `pages.yaml` says, and every row it could not say."""

    adopted: list[PageRow] = field(default_factory=list)
    refused: list[PageRefusal] = field(default_factory=list)
    failures: list[LoadFailure] = field(default_factory=list)

    def select(self, request: ExtractionRequest) -> list[PageRow]:
        """The adopted pages for this jurisdiction and kind, where the corridor meets them."""
        bounds = _bounds(request.polygon)
        return [
            row
            for row in self.adopted
            if row.jurisdiction == request.jurisdiction.id
            and request.kind in row.kinds
            and (row.extent is None or bounds is None or row.extent.meets(bounds))
        ]

    def decided(self, request: ExtractionRequest) -> bool:
        """Whether a row adopts or refuses a page for this jurisdiction and kind here - what
        `longrun pages discover` asks before searching, so nothing decided is searched twice."""
        bounds = _bounds(request.polygon)
        return bool(self.select(request)) or any(
            refusal.jurisdiction == request.jurisdiction.id
            and refusal.kind == request.kind
            and (refusal.extent is None or bounds is None or refusal.extent.meets(bounds))
            for refusal in self.refused
        )

    def reason(self, request: ExtractionRequest) -> str:
        """The sentence for a jurisdiction no page answers for here."""
        jid = request.jurisdiction.id
        bounds = _bounds(request.polygon)
        for refusal in self.refused:
            if (
                refusal.jurisdiction == jid
                and refusal.kind == request.kind
                and (refusal.extent is None or bounds is None or refusal.extent.meets(bounds))
            ):
                said = refusal.reason.replace("_", " ")
                by = f" by {refusal.adapter}" if refusal.adapter else ""
                return f"pages.yaml refuses {jid} for {request.kind}: {said}{by} ({refusal.note})"
        try:
            _qualified(jid)
        except ValueError as exc:
            return str(exc)
        return f"no page in pages.yaml covers {jid} where this route crosses it"


def _bounds(polygon: Any) -> Box | None:
    """A corridor's bounds, from a shapely geometry or a GeoJSON mapping."""
    if polygon is None:
        return None
    try:
        from shapely.geometry import shape

        geometry = shape(polygon) if isinstance(polygon, dict) else polygon
        west, south, east, north = geometry.bounds
        return (float(west), float(south), float(east), float(north))
    except Exception:  # noqa: BLE001 - no shape means no extent test, not no page
        return None


def read(path: Path = PAGES) -> PageBook:
    """The list, row by row. Never raises: a row that does not validate is a failure naming
    it, and a file that does not parse is one failure naming the file."""
    import yaml

    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception as exc:  # noqa: BLE001 - a broken list is not a broken plan
        return PageBook(failures=[LoadFailure(name=path.name, reason=f"unreadable: {exc}")])
    if not isinstance(document, dict):
        return PageBook(failures=[LoadFailure(name=path.name, reason="is not a mapping")])

    book = PageBook()
    for index, row in enumerate(document.get("pages") or []):
        status = row.get("status") if isinstance(row, dict) else None
        label = f"pages[{index}]"
        if isinstance(row, dict):
            label = f"pages[{index}: {row.get('jurisdiction')}]"
        try:
            if status == "adopted":
                book.adopted.append(PageRow.model_validate(row))
            elif status == "refused":
                book.refused.append(PageRefusal.model_validate(row))
            else:
                book.failures.append(
                    LoadFailure(name=label, reason="status is neither adopted nor refused")
                )
        except ValidationError as exc:
            book.failures.append(LoadFailure(name=label, reason=_first(exc)))
    seen: set[tuple[str, str]] = set()
    for row in book.adopted:
        if (row.jurisdiction, row.url) in seen:
            book.failures.append(
                LoadFailure(name=f"pages[{row.jurisdiction}]", reason=f"{row.url} adopted twice")
            )
        seen.add((row.jurisdiction, row.url))
    return book


def append(path: Path, row: dict[str, Any]) -> list[LoadFailure]:
    """Append one row to the list as text, re-read it, and revert if it no longer reads.

    Text rather than a re-dump, so every comment a reviewer wrote survives (M22.14). The
    file is checked whole after the write: a row that would add a load failure - a typo, a
    page adopted twice - is taken back out, and the failures it caused are returned. Nothing
    is returned when the row went in.
    """
    import yaml

    before = path.read_text(encoding="utf-8")
    baseline = len(read(path).failures)
    text = before.rstrip("\n")
    if text.endswith("pages: []"):
        text = text[: -len(" []")]
    block = yaml.safe_dump(
        [row], sort_keys=False, allow_unicode=True, width=100, default_flow_style=None
    )
    indented = "\n".join(f"  {line}" if line else line for line in block.splitlines())
    path.write_text(f"{text}\n{indented}\n", encoding="utf-8", newline="\n")
    after = read(path)
    if len(after.failures) > baseline:
        path.write_text(before, encoding="utf-8", newline="\n")
        return after.failures[baseline:] or after.failures
    default_book.cache_clear()
    return []


@lru_cache(maxsize=1)
def default_book() -> PageBook:
    """The committed list, read once per process."""
    return read(PAGES)


def _first(exc: ValidationError) -> str:
    error = exc.errors()[0]
    where = ".".join(str(p) for p in error.get("loc", ()))
    message = str(error.get("msg")).removeprefix("Value error, ")
    return f"{where}: {message}" if where else message


__all__ = [
    "PAGES",
    "STATELESS",
    "UNNAMED",
    "Extent",
    "PageBook",
    "PageKind",
    "PageLicence",
    "PageRefusal",
    "PageRefusalReason",
    "PageRow",
    "append",
    "default_book",
    "read",
]
