"""Who owns the ground a route crosses (scope 7.10, 13 step 4).

An adapter claims jurisdictions; a route crosses them; the registry matches the two. This
module is the vocabulary both sides agree on, and it lives in `core/models/` rather than in
`adapters/` because `regions/build.py` resolves jurisdictions with a live database and no
adapter in sight, while a scorer resolves them from a frozen fixture with no database. Two
callers, two queries, one set of records — which is the only thing that stops them drifting.

**An id is a string with a grammar, and the grammar is load-bearing.** `tiger:county:29095`
and `padus:NPS` are the two shapes, and a park that is not federal has
`padus:CITY:06:city-of-oakland`. Matching is exact set membership against
`Jurisdiction.ids`, never a prefix test: county `29095` is a lexical prefix of a possible
place `2909512`, so `startswith` would silently claim a county adapter covers a city inside
it. Containment is declared in `within`, where it can be checked, rather than inferred from
the digits.

**PAD-US `Mang_Name` is a coded domain, not an agency name**, and this is the subtlety the
layer's own docstring understates. The committed fixtures hold `CITY`, `JNT`, `NGO`, `NPS`,
`PVT`, `UNK`, `SDOL`. Only the federal codes name one agency nationally — `NPS` is the
National Park Service everywhere. `CITY` names a *class* of manager, so `padus:CITY` would
resolve every municipal park in America to one adapter.

**So a manager that is not federal is named in its id** (ADR 0121): the state, and then the
name PAD-US gives in `Loc_Mang`. Until then the id stopped at the state, and `padus:CITY:20`
was every city park in Kansas: what a person decided about one city's page was said of
another's park. An id that still stops there is a *class* id - land whose manager PAD-US does
not name - and nothing may be registered to answer for it (`is_class`).
"""

from __future__ import annotations

import re
import unicodedata
from typing import Literal

from pydantic import BaseModel, ConfigDict

from longrun.core.models.coverage import Tier
from longrun.core.models.features import FeatureKind

#: TIGER's three nesting levels, plus the one PAD-US contributes.
JurisdictionLevel = Literal["state", "county", "place", "park"]

#: PAD-US `Mang_Name` codes that identify one agency nationally. Everything else — `CITY`,
#: `CNTY`, `SDOL`, `REG`, `NGO`, `PVT`, `UNK` — names a class of manager, and an id built
#: from one of those has to carry the state or it claims the whole country.
#:
#: **Measured, not recalled** (M17, 2026-09-24): the distinct `Mang_Name` values where
#: `Mang_Type = 'FED'` on USGS's `PADUS_Management_Areas` service. The list this replaced
#: had `ACE` and `BOR`, neither of which PAD-US uses - the Army Corps is `USACE` and
#: Reclamation is `USBR` - and lacked `ARS`, `DOE` and `NOAA`. So a Corps lake was being
#: fragmented into one jurisdiction per state. It is now the *fallback* only: a row that
#: carries `Mang_Type` is judged by it (`is_federal`), and a network contract test checks
#: this set still covers what the service calls federal.
FEDERAL_AGENCIES: dict[str, str] = {
    "ARS": "Agricultural Research Service",
    "BLM": "Bureau of Land Management",
    "DOD": "Department of Defense",
    "DOE": "Department of Energy",
    "FWS": "US Fish and Wildlife Service",
    "NOAA": "National Oceanic and Atmospheric Administration",
    "NPS": "National Park Service",
    "NRCS": "Natural Resources Conservation Service",
    "OTHF": "another federal agency",
    "TVA": "Tennessee Valley Authority",
    "USACE": "US Army Corps of Engineers",
    "USBR": "Bureau of Reclamation",
    "USFS": "US Forest Service",
}
FEDERAL_AGENCY_CODES = frozenset(FEDERAL_AGENCIES)

#: The federal code that is not one agency: Veterans Affairs and NASA are both `OTHF`, so what
#: tells them apart is the manager's name, as it is for a city.
OTHER_FEDERAL = "OTHF"

#: PAD-US `Mang_Type` for a federal manager. The type is the source's own statement of
#: federal-ness; the code list above is what is used when a row does not carry it.
FEDERAL_AGENCY_TYPE = "FED"

#: Agency codes that name nobody at all. PAD-US uses several spellings of "unknown", and a
#: park managed by nobody-in-particular must not become a jurisdiction an adapter can claim.
UNKNOWN_AGENCY_CODES = frozenset({"", "UNK", "UNKL", "UNKN", "OTHR", "UNKNOWN"})

#: What `Loc_Mang` holds where it says what sort of owner a park has and not who, or which
#: department and not whose: `DPW` would be the same body in every city that has one. Read off
#: the six built regions and the federal rows (2026-12-25); `Unknown ...` in any form is matched
#: by its first word.
UNNAMED_MANAGERS = frozenset(
    {
        "city",
        "commonwealth",
        "community-group-nonprofit",
        "county",
        "county-parks",
        "dpw",
        "federal",
        "joint",
        "library",
        "local",
        "local-government",
        "mixed",
        "mixed-ownership",
        "n-a",
        "na",
        "nan",
        "none",
        "null",
        "other",
        "private",
        "private-individual",
        "private-landowner",
        "private-owner",
        "prns",
        "public",
        "public-works",
        "recreation-and-park",
        "rpd",
        "state",
        "u-s-federal-government",
        "unk",
        "united-states-of-america",
        "us-federal",
        "us-government",
        "usa",
    }
)

#: How a park whose manager PAD-US does not name is called on a sheet.
UNNAMED_MANAGER = "manager not named"

#: And parks that could not be tied to a state: one id for the whole country's, so no one name.
UNPLACED_MANAGER = "state not known"

#: "Alameda, City of" and "EVERETT CITY OF" are "City of Alameda" and "City of Everett".
_NAME_FIRST = re.compile(
    r"^(?P<name>.+?),?\s+(?P<body>city and county|city|town|township|village|borough|county"
    r"|state|commonwealth) of$",
    re.IGNORECASE,
)
_SMALL_WORDS = frozenset({"and", "at", "for", "in", "of", "on", "the"})


class Jurisdiction(BaseModel):
    """One body that governs part of a route, and what it is nested inside."""

    model_config = ConfigDict(frozen=True)

    #: `tiger:{level}:{geoid}`, `padus:{CODE}` for a federal agency, or
    #: `padus:{CODE}:{statefp}:{manager}` for any other body.
    id: str
    level: JurisdictionLevel
    #: The body's own name: the place, or who manages the park. Not the park's.
    name: str
    #: Coarser jurisdictions containing this one, as ids. A state DOT's WZDx feed answers
    #: for every county and place inside the state, and this is how the registry knows
    #: that without doing arithmetic on GEOIDs.
    within: tuple[str, ...] = ()
    #: PAD-US `Mang_Name`, which is a *code*. `None` for a census boundary.
    agency: str | None = None
    agency_type: str | None = None
    source: Literal["tiger", "padus"] = "tiger"
    #: Of a park manager: which of its parks the line enters, the one the run ends in first and
    #: the rest in the order they are met, and which it only passes. Empty off a route.
    parks: tuple[str, ...] = ()
    beside: tuple[str, ...] = ()

    @property
    def ids(self) -> tuple[str, ...]:
        """This jurisdiction and everything it sits inside, for adapter matching."""
        return (self.id, *self.within)


class AdapterInfo(BaseModel):
    """An adapter's declaration, without the adapter.

    `regions/build.py` step 4 asks "which adapters exist for each jurisdiction crossed" and
    has no business importing `adapters/` to find out — scope 13 ends with "the only
    California-specific code in the repository lives in adapters registered for California
    jurisdictions", and a region build that imported one would be a second place.
    """

    model_config = ConfigDict(frozen=True)

    name: str
    tier: Tier
    kind: FeatureKind
    source: str
    #: Whether the adapter can actually be asked: `False` when it declares a key that is
    #: not set (M17). A region with an adapter nobody can ask is not a covered region, and
    #: counting it as one is the inflation `adapters/wzdx/__init__.py` warned about.
    key_present: bool = True
    #: Of closures: whether it publishes this jurisdiction's own roads, and not only those of a
    #: state or a county around it (ADR 0120).
    own_roads: bool = False


def tiger_id(level: str, geoid: str) -> str:
    return f"tiger:{level}:{geoid}"


def is_federal(agency: str | None, agency_type: str | None = None) -> bool:
    """Whether a PAD-US manager is one agency nationally.

    `Mang_Type` decides when the row carries it, because it is the source saying so; the
    code list decides only for a fixture frozen before that column was loaded.
    """
    if agency_type is not None and agency_type.strip():
        return agency_type.strip().upper() == FEDERAL_AGENCY_TYPE
    return agency is not None and agency.strip().upper() in FEDERAL_AGENCY_CODES


def manager_name(said: str | None) -> str | None:
    """A PAD-US `Loc_Mang` as a name to print, or `None` when it names nobody.

    The publisher's words, put the right way round and out of capitals. No more than that:
    `Kansas City Parks & Recreation` stays apart from `City of Kansas City`, because a rule that
    could tell they are one body would also join two that are not, and what it costs to keep
    them apart is one answer more on the sheet.
    """
    shouted = (said or "").isupper()
    text = " ".join((said or "").replace("&", " and ").split())
    if shouted and " " in text:
        text = " ".join(word.capitalize() for word in text.split())
    turned = _NAME_FIRST.match(text)
    if turned:
        text = f"{turned['body']} of {turned['name']}"
    if text.casefold().startswith("the "):
        text = text[4:]
    words = text.split()
    text = " ".join(
        [*words[:1], *(w.lower() if w.lower() in _SMALL_WORDS else w for w in words[1:])]
    )
    slug = _slug(text)
    if not slug or slug in UNNAMED_MANAGERS or slug.split("-")[0] == "unknown":
        return None
    return text


#: What PAD-US has for a park's name where nobody named it: the class of its owner with a number,
#: or a word for there being none. "Unnamed Site - Fremont, City of" is one of them.
_NO_PARK_NAME = re.compile(
    r"(local government|unknown|unnamed|unknown or unnamed|unnamed (site|property|trail)"
    r"|(unknown|unnamed) park)( ?#?\d+)?( ?[-,] .*)?",
    re.IGNORECASE,
)

#: And where it was made up of who owns the ground and what sort of ground it is.
_PRIVATE_GROUND = re.compile(
    r".* Privately-owned (open space or common|natural) area", re.IGNORECASE
)


def park_name(said: str | None) -> str:
    """What to call a PAD-US unit to somebody running through it.

    2,706 units of the six regions have a name no sign has: `Local Government 6`, or `Public
    Privately-owned open space or common area`. Such ground is said to be what it is. Whose it is
    is in the coverage section, beside it.
    """
    text = " ".join((said or "").split())
    if _PRIVATE_GROUND.fullmatch(text):
        return "a private open space"
    return "a park with no name" if not text or _NO_PARK_NAME.fullmatch(text) else text


def _slug(name: str) -> str:
    """A name as the last part of an id: lower case ASCII words, with a letter among them."""
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
    plain = plain.casefold().replace("&", " and ").replace("'", "")
    slug = re.sub(r"[^a-z0-9]+", "-", plain).strip("-")
    return slug if re.search("[a-z]", slug) else ""


def padus_id(
    agency: str,
    statefp: str | None = None,
    agency_type: str | None = None,
    manager: str | None = None,
) -> str:
    """A PAD-US manager's id: the agency when it is federal, and otherwise the state and who.

    A federal code with a state would fragment one agency into fifty — an adapter for the
    National Park Service covers Yosemite and Acadia alike. Any other code is a class, and the
    manager's own name is what makes it one body (ADR 0121). With no name the id is the class's
    (`is_class`); with no state it is the code alone, whoever manages the park.
    """
    code = agency.strip().upper()
    name = manager_name(manager)
    who = f":{_slug(name)}" if name else ""
    if is_federal(code, agency_type):
        return f"padus:{code}{who}" if code == OTHER_FEDERAL else f"padus:{code}"
    if statefp is None:
        return f"padus:{code}"
    return f"padus:{code}:{statefp}{who}"


def is_class(jurisdiction_id: str) -> bool:
    """Whether an id is a class of park managers and not one: `padus:CITY:20` is every city in
    Kansas. A park has one when PAD-US does not name its manager, or when its region was loaded
    before the name was read."""
    scheme, *parts = jurisdiction_id.split(":")
    if scheme != "padus" or not parts:
        return False
    named = len(parts) > 1 and not parts[-1].isdigit()
    return not named and (parts[0] == OTHER_FEDERAL or parts[0] not in FEDERAL_AGENCY_CODES)


def is_unknown_agency(agency: str | None) -> bool:
    """Whether a PAD-US agency code names anybody at all."""
    return agency is None or agency.strip().upper() in UNKNOWN_AGENCY_CODES


__all__ = [
    "FEDERAL_AGENCIES",
    "FEDERAL_AGENCY_CODES",
    "FEDERAL_AGENCY_TYPE",
    "OTHER_FEDERAL",
    "UNKNOWN_AGENCY_CODES",
    "UNNAMED_MANAGER",
    "UNNAMED_MANAGERS",
    "UNPLACED_MANAGER",
    "AdapterInfo",
    "Jurisdiction",
    "JurisdictionLevel",
    "is_class",
    "is_federal",
    "is_unknown_agency",
    "manager_name",
    "park_name",
    "padus_id",
    "tiger_id",
]
