"""A page as text, refused rather than cut (M22.9).

The HTML here is written by hand with invented content - nobody's page - for the reason ADR
0055 gives for shape fixtures: what is under test is how a page's *shape* becomes text, and
a committed copy of a real page would carry that page's terms into the repository.
"""

from __future__ import annotations

from datetime import date
from typing import Any

import httpx
import pytest
import respx
from shapely.geometry import Polygon
from tests.conftest import PUBLIC_ADDRESS

from longrun.adapters.base import AdapterContext
from longrun.adapters.extraction.pages import Extent, PageLicence, PageRow
from longrun.adapters.extraction.seam import ExtractionRequest
from longrun.adapters.extraction.text import (
    MAX_PDF_PAGES,
    MAX_TEXT_CHARS,
    PAGE_TOOL,
    PageRefused,
    fetch_page_text,
    html_to_text,
    page_text,
)
from longrun.core.data.cache import CacheMiss, SqliteCache
from longrun.core.models.context import Budget
from longrun.core.models.jurisdiction import Jurisdiction

URL = "https://parks.example.gov/conditions"
DAY = date(2026, 12, 5)

#: A conditions page in the shape park sites take: navigation and a banner around a main
#: column, a script, and the notices themselves in a list. Every word invented.
PAGE = """<!doctype html>
<html><head><title>Conditions</title><script>var tracking = "do not read me";</script>
<style>.alert { color: red }</style></head>
<body>
<header><a href="/">Example Riverways</a> | Plan your visit</header>
<nav><ul><li>Home</li><li>Things to do</li></ul></nav>
<main>
<h1>Current conditions</h1>
<p>The following closures are in effect along the river corridor. Conditions change with
water levels; check back before your trip.</p>
<ul>
<li>Example Spring Road is closed between the bridge and the campground through December 31
for culvert replacement.</li>
<li>Ridge Trail: the lower two miles are closed after a washout. No reopening date.</li>
</ul>
</main>
<footer>Example Riverways is a unit of an invented park service.</footer>
</body></html>
"""


def _at_its_address(url: str) -> str:
    return str(httpx.URL(url).copy_with(host=PUBLIC_ADDRESS))


def _row() -> PageRow:
    return PageRow(
        status="adopted",
        jurisdiction="padus:NPS",
        extent=Extent(bbox=(-92.0, 36.5, -91.0, 37.5)),
        publisher="Example Riverways",
        url=URL,
        kinds=("trail_status",),
        zone="America/Chicago",
        licence=PageLicence(basis="public_domain", evidence=URL, read_on=DAY),
        read_on=DAY,
        found_by="hand",
    )


def _request() -> ExtractionRequest:
    corridor = Polygon([(-91.45, 37.14), (-91.35, 37.14), (-91.35, 37.16), (-91.45, 37.16)])
    return ExtractionRequest(
        Jurisdiction(id="padus:NPS", level="park", name="NPS"), "trail_status", corridor, DAY
    )


def test_a_page_is_its_main_column_without_scripts_navigation_or_footers() -> None:
    text = html_to_text(PAGE)

    assert text.startswith("Current conditions")
    assert "Example Spring Road is closed between the bridge and the campground" in text
    assert "Ridge Trail: the lower two miles are closed" in text
    for gone in ("do not read me", "color: red", "Things to do", "invented park service"):
        assert gone not in text


def test_a_page_with_no_main_column_is_read_whole_minus_the_chrome() -> None:
    text = html_to_text(PAGE.replace("<main>", "<div>").replace("</main>", "</div>"))

    assert "Ridge Trail" in text
    assert "Things to do" not in text and "do not read me" not in text


def _pdf(lines: list[str], pages: int = 1, password: str | None = None) -> bytes:
    """A real PDF with a text layer, built here so no agency's document is committed."""
    import io

    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    for _ in range(pages):
        page = writer.add_blank_page(612, 792)
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
        )
        stream = DecodedStreamObject()
        drawn = " ".join(f"({line}) Tj T*" for line in lines)
        stream.set_data(f"BT /F1 10 Tf 12 TL 40 740 Td {drawn} ET".encode())
        page[NameObject("/Contents")] = writer._add_object(stream)
    if password is not None:
        writer.encrypt(user_password=password, algorithm="RC4-128")
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


NOTICE = [
    "Notice of temporary closure",
    "River Trail is closed from Mill Street to the footbridge from May 4 to May 18",
    "while the retaining wall is rebuilt. Use the signed detour on Mill Street.",
    "Questions about this work can be sent to the invented parks department.",
]


@pytest.mark.parametrize("content_type", ["application/pdf", "application/octet-stream"])
def test_a_pdf_is_read_by_its_type_or_its_first_bytes(content_type: str) -> None:
    text = page_text(_pdf(NOTICE), content_type)
    assert text.splitlines() == NOTICE


def test_a_pdf_with_no_text_layer_is_a_scan_and_not_an_empty_notice() -> None:
    with pytest.raises(PageRefused, match="it is a scan"):
        page_text(_pdf([]), "application/pdf")


def test_a_pdf_that_is_locked_damaged_or_a_book_is_refused_by_name() -> None:
    with pytest.raises(PageRefused, match="needs a password"):
        page_text(_pdf(NOTICE, password="secret"), "application/pdf")
    with pytest.raises(PageRefused, match="could not be read"):
        page_text(b"%PDF-1.7 ...", "application/pdf")
    with pytest.raises(PageRefused, match="PDF of 61 pages"):
        page_text(_pdf(NOTICE, pages=MAX_PDF_PAGES + 1), "application/pdf")


def test_a_pdf_locked_with_an_empty_password_is_open() -> None:
    assert page_text(_pdf(NOTICE, password=""), "application/pdf").startswith("Notice of")


def test_a_pdf_past_the_text_ceiling_is_refused_rather_than_cut() -> None:
    long = ["closed trail notice " * 5] * 60
    with pytest.raises(PageRefused, match="refused rather than cut"):
        page_text(_pdf(long, pages=20), "application/pdf")


def test_a_page_past_the_ceiling_is_refused_rather_than_cut() -> None:
    """A reading of the first half of a list of closures is a confident reading of half."""
    long_page = "<main>" + "<p>closed road notice text</p>" * (MAX_TEXT_CHARS // 20) + "</main>"

    with pytest.raises(PageRefused, match="refused rather than cut"):
        page_text(long_page.encode(), "text/html")


def test_a_page_drawn_by_script_is_refused_rather_than_read_as_empty() -> None:
    shell = b'<html><body><div id="app"></div><script>render()</script></body></html>'

    with pytest.raises(PageRefused, match="drawn by script"):
        page_text(shell, "text/html; charset=utf-8")


def test_the_charset_comes_from_the_header_else_the_page() -> None:
    body = PAGE.replace("Ridge Trail", "Côte Trail").encode("latin-1")

    assert "Côte Trail" in page_text(body, "text/html; charset=ISO-8859-1")
    tagged = body.replace(b"<head>", b'<head><meta charset="iso-8859-1">')
    assert "Côte Trail" in page_text(tagged, "text/html")


@respx.mock
def test_a_page_is_fetched_once_through_the_cache_and_costs_one_call(public_dns: Any) -> None:
    route = respx.get(_at_its_address(URL)).mock(
        return_value=httpx.Response(200, html=PAGE, headers={"content-type": "text/html"})
    )
    cache, budget = SqliteCache(), Budget()
    ctx = AdapterContext(cache=cache, budget=budget)

    first = fetch_page_text(_row(), _request(), ctx)
    second = fetch_page_text(_row(), _request(), ctx)

    assert first == second and "Ridge Trail" in first
    assert route.call_count == 1
    assert budget.api_calls_used == 1
    assert [tool for tool, _, _ in cache.keys()] == [PAGE_TOOL]


def test_offline_a_page_nobody_fetched_is_not_in_the_cassette() -> None:
    ctx = AdapterContext(cache=SqliteCache(offline=True), budget=Budget(), offline=True)

    with pytest.raises(CacheMiss):
        fetch_page_text(_row(), _request(), ctx)
