"""A page as text, refused rather than cut (M22.9).

ADR 0035 listed the pieces a page needed before a model could read it: a fetch through
`cache.fetch` under its own tool name, and HTML or PDF to text. This is both. `html.parser`
reads the HTML, dropping what is not prose (scripts, styles, navigation, headers and footers)
and preferring the page's `<main>` when it has one. `pypdf` reads a PDF's text layer, page by
page (scope 7.6: "agency pages and PDFs"; ADR 0062, addendum); it is in the `agent` extra,
beside the model that would read the result.

**Refused, never cut.** A page past the ceiling, a scanned or locked PDF, and a page whose
text is drawn by script are each a named reason rather than whatever text happened to come
back. A page cut short reads as "nothing closed" - the false negative `massdot.py` names -
and an empty script-rendered shell reads the same way, so neither is allowed to become a
reading.

The text goes into the user's own cache under `extraction.page` and never into a golden
cassette (ADR 0063): a county's page carries its own terms, and what a golden may hold is
the reading, not the page.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover
    from longrun.adapters.base import AdapterContext
    from longrun.adapters.extraction.model import SearchedPage
    from longrun.adapters.extraction.pages import PageRow
    from longrun.adapters.extraction.seam import ExtractionRequest

#: The cache tool a page's text is kept under - the user's cache only (ADR 0063).
PAGE_TOOL = "extraction.page"

#: The largest page body read. A park's conditions page is tens of kilobytes; four
#: megabytes is a page that is mostly not prose, or not a page.
MAX_PAGE_BYTES = 4 * 1024 * 1024

#: The most text a model is handed. Past it the page is refused, not cut: a reading of
#: the first half of a list of closures is a confident reading of half the closures.
MAX_TEXT_CHARS = 60_000

#: Less than this is a page whose content arrives by script, and an empty shell reads as
#: "nothing closed".
MIN_TEXT_CHARS = 200

#: The most PDF pages read. A closure notice is a page or two and a district's weekly list
#: under twenty; past this it is a plan or a report, and reading it costs seconds.
MAX_PDF_PAGES = 60

#: Elements whose text is not the page's content.
_SKIPPED = frozenset(
    {"script", "style", "noscript", "template", "svg", "nav", "header", "footer", "form"}
)
#: Elements that end a line of prose.
_BLOCKS = frozenset(
    {
        "p", "div", "li", "tr", "td", "th", "section", "article", "main", "table", "ul", "ol",
        "dl", "dt", "dd", "br", "hr", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote",
    }
)  # fmt: skip

_META_CHARSET = re.compile(rb"""<meta[^>]+charset\s*=\s*["']?([A-Za-z0-9_\-]+)""", re.IGNORECASE)


class PageRefused(RuntimeError):
    """A page tier 4 will not read, and why - a reason, never a truncated reading."""


class _Prose(HTMLParser):
    """Collects the text a person would read, and separately the text inside `<main>`."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.everything: list[str] = []
        self.main: list[str] = []
        self._skip = 0
        self._in_main = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIPPED:
            self._skip += 1
        if tag == "main" or dict(attrs).get("role") == "main":
            self._in_main += 1
        if tag in _BLOCKS:
            self._newline()

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIPPED and self._skip:
            self._skip -= 1
        if tag in _BLOCKS:
            self._newline()
        if tag == "main" and self._in_main:
            self._in_main -= 1

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        self.everything.append(data)
        if self._in_main:
            self.main.append(data)

    def _newline(self) -> None:
        self.everything.append("\n")
        if self._in_main:
            self.main.append("\n")


def _tidy(parts: list[str]) -> str:
    lines = (" ".join(line.split()) for line in "".join(parts).splitlines())
    return "\n".join(line for line in lines if line)


def html_to_text(html: str) -> str:
    """The prose of a page: its `<main>` if it has a substantial one, else the whole body."""
    reader = _Prose()
    reader.feed(html)
    reader.close()
    main = _tidy(reader.main)
    return main if len(main) >= MIN_TEXT_CHARS else _tidy(reader.everything)


def decode(body: bytes, charset: str | None = None) -> str:
    """Bytes as text: the header's charset, else the page's `<meta>`, else UTF-8."""
    if not charset:
        found = _META_CHARSET.search(body[:4096])
        charset = found.group(1).decode("ascii") if found else None
    try:
        return body.decode(charset or "utf-8", errors="replace")
    except LookupError:  # a charset name Python does not know
        return body.decode("utf-8", errors="replace")


def pdf_to_text(body: bytes) -> str:
    """A PDF's text layer, or `PageRefused`: locked, damaged, too long, or no reader here.

    Stops at the first page that takes it past the ceiling, so a document built to expand
    costs one page and not all of them; `page_text` then refuses it.
    """
    import io

    try:
        from pypdf import PdfReader
    except ImportError:
        raise PageRefused("the page is a PDF, and reading one needs the `agent` extra") from None

    try:
        reader = PdfReader(io.BytesIO(body))
        # Many public notices are encrypted with an empty password; only a real one locks it.
        if reader.is_encrypted and not reader.decrypt(""):
            raise PageRefused("the page is a PDF that needs a password")
        pages = len(reader.pages)
        if pages > MAX_PDF_PAGES:
            raise PageRefused(f"the page is a PDF of {pages} pages, past {MAX_PDF_PAGES}")
        parts: list[str] = []
        length = 0
        for page in reader.pages:
            parts.append(page.extract_text())
            length += len(parts[-1])
            if length > 2 * MAX_TEXT_CHARS:
                break
    except PageRefused:
        raise
    except Exception as exc:  # noqa: BLE001 - whatever a damaged file raises is one reason
        raise PageRefused(f"the page is a PDF that could not be read ({type(exc).__name__})") from (
            exc
        )
    return _tidy(["\n".join(parts)])


def page_text(body: bytes, content_type: str) -> str:
    """A fetched body as the text a model may read, or `PageRefused` naming why not."""
    media, _, params = content_type.partition(";")
    media = media.strip().lower()
    is_pdf = media == "application/pdf" or body[:5] == b"%PDF-"
    if not is_pdf and media and media not in ("text/html", "application/xhtml+xml", "text/plain"):
        raise PageRefused(f"the page is {media}, not HTML or PDF")
    charset = None
    for param in params.split(";"):
        name, _, value = param.partition("=")
        if name.strip().lower() == "charset":
            charset = value.strip().strip('"') or None
    if is_pdf:
        text = pdf_to_text(body)
    else:
        raw = decode(body, charset)
        text = _tidy([raw]) if media == "text/plain" else html_to_text(raw)
    if len(text) > MAX_TEXT_CHARS:
        raise PageRefused(
            f"the page's text runs to {len(text):,} characters, past {MAX_TEXT_CHARS:,}; "
            f"refused rather than cut"
        )
    if len(text) < MIN_TEXT_CHARS:
        why = "it is a scan of one" if is_pdf else "its content is drawn by script"
        raise PageRefused(f"the page has {len(text)} characters of text; {why}")
    return text


def fetch_page_text(
    row: PageRow | SearchedPage, request: ExtractionRequest, ctx: AdapterContext
) -> str:
    """A page's text, through the cache under `extraction.page` (M22.9).

    The one way tier 4 reaches the network for a page: streamed and capped by
    `http.get_public_bytes`, which checks every address it is sent to, on the plan's clock,
    one API call from the plan's budget, and cached for the plan's day so a second candidate
    - or a second kind read from the same page - does not fetch it again. Offline, a miss is
    `CacheMiss`, which reads "not in the cassette": the page text is never recorded into one.
    """
    from longrun.adapters.http import get_public_bytes
    from longrun.core.data.cache import fetch

    def produce() -> dict[str, str]:
        ctx.budget.check_deadline()
        ctx.budget.spend_api_call()
        body, content_type = get_public_bytes(row.url, ctx, max_bytes=MAX_PAGE_BYTES)
        return {"url": row.url, "text": page_text(body, content_type)}

    return str(fetch(ctx.cache, PAGE_TOOL, {"url": row.url}, request.day, produce)["text"])


__all__ = [
    "MAX_PAGE_BYTES",
    "MAX_PDF_PAGES",
    "MAX_TEXT_CHARS",
    "MIN_TEXT_CHARS",
    "PAGE_TOOL",
    "PageRefused",
    "decode",
    "fetch_page_text",
    "html_to_text",
    "page_text",
    "pdf_to_text",
]
