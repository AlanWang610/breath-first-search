"""`longrun pages show / adopt / refuse`: how a candidate becomes a row, or a refusal (M22.14).

The list is appended as text, never re-dumped, so a reviewer's comments survive; a row that
would not load is taken back out. Every test works on a copy of the packaged `pages.yaml`.
"""

from __future__ import annotations

from contextlib import nullcontext
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
import yaml
from tests.conftest import PUBLIC_ADDRESS
from typer.testing import CliRunner

from longrun.adapters.extraction.pages import PAGES, read
from longrun.cli.main import app
from longrun.cli.pages import licence_hint, write_candidates

runner = CliRunner()
URL = "https://parks.example.gov/conditions"


@pytest.fixture
def pages_file(tmp_path: Path) -> Path:
    """The packaged list's header over an empty list - not a copy of its rows, which the
    seeding grows (M22.16, M22.19) and these tests must not count."""
    header = PAGES.read_text(encoding="utf-8").split("\npages:")[0]
    copy = tmp_path / "pages.yaml"
    copy.write_text(header + "\npages: []\n", encoding="utf-8")
    return copy


@pytest.fixture
def candidates(tmp_path: Path) -> Path:
    from longrun.agent.discovery import Candidate, Discovery, Target

    pytest.importorskip("pydantic_ai")
    path = tmp_path / "candidates.yaml"
    target = Target(
        jurisdiction="padus:CITY:29:city-of-kansas-city",
        name="Neighborhood 407",
        kinds=["trail_status", "access_hours"],
        extent={"bbox": [-94.66, 39.01, -94.55, 39.08]},
        state="Missouri",
    )
    write_candidates(
        path,
        [
            Discovery(
                target=target,
                candidates=[
                    Candidate(url=URL, publisher="Example City Parks", kinds=["access_hours"])
                ],
                composed=["https://parks.example.gov/made-up"],
            )
        ],
    )
    return path


def _invoke(*args: Any) -> Any:
    return runner.invoke(app, ["pages", *[str(a) for a in args]])


def test_a_candidate_is_adopted_as_a_row_and_the_comments_survive(
    candidates: Path, pages_file: Path
) -> None:
    header = pages_file.read_text(encoding="utf-8").split("pages:")[0]

    result = _invoke("adopt", candidates, "--kinds", "access_hours", "--pages", pages_file)

    assert result.exit_code == 0, result.output
    book = read(pages_file)
    assert book.failures == []
    (row,) = book.adopted
    assert (row.jurisdiction, row.url, row.found_by, row.zone) == (
        "padus:CITY:29:city-of-kansas-city",
        URL,
        "discovery",
        "America/Chicago",
    )
    assert row.licence.basis == "none", "a .gov that is not federal is not public domain"
    assert row.checked == [URL, "https://parks.example.gov/made-up"]
    assert pages_file.read_text(encoding="utf-8").startswith(header)


@pytest.mark.parametrize(
    ("managers", "filed", "said"),
    [
        (["padus:NGO:29:nature-conservancy"], "padus:NGO:29:nature-conservancy", ""),
        (["padus:NGO:29:a", "padus:NGO:29:b"], None, "has 2 managers there"),
        (["padus:NGO:29", "padus:NGO:29:a"], None, "has 2 managers there"),
        (["padus:NGO:29"], None, "PAD-US names no manager for it"),
        ([], None, "PAD-US has no park called Neighborhood 407 there"),
        (None, None, "PAD-US could not be asked (OperationalError)"),
    ],
)
def test_a_candidate_from_before_managers_were_named_is_filed_under_the_one_there_is(
    candidates: Path,
    pages_file: Path,
    monkeypatch: pytest.MonkeyPatch,
    managers: list[str] | None,
    filed: str | None,
    said: str,
) -> None:
    """Two waited under every charity in Missouri and every other body in Kansas. No page may be
    adopted for one of those, so neither could be taken from the file."""
    import psycopg

    waiting = candidates.read_text(encoding="utf-8")
    waiting = waiting.replace("padus:CITY:29:city-of-kansas-city", "padus:NGO:29")
    candidates.write_text(waiting, encoding="utf-8")
    asked: list[Any] = []

    def connect(*_: Any, **__: Any) -> Any:
        if managers is None:
            raise psycopg.OperationalError("nobody there")
        return nullcontext()

    def managers_of(_: Any, *what: Any) -> list[str]:
        asked.append(what)
        return managers or []

    monkeypatch.setattr(psycopg, "connect", connect)
    monkeypatch.setattr("longrun.core.data.padus.managers_of", managers_of)
    result = _invoke("adopt", candidates, "--kinds", "access_hours", "--pages", pages_file)

    rows = [row.jurisdiction for row in read(pages_file).adopted]
    if filed:
        assert (result.exit_code, rows) == (0, [filed]), result.output
        assert asked == [("padus:NGO:29", (-94.66, 39.01, -94.55, 39.08), "Neighborhood 407")]
    else:
        assert (result.exit_code, rows) == (2, [])
        assert said in result.output
    assert candidates.read_text(encoding="utf-8") == waiting, "the file is not written"


def test_a_row_that_would_not_load_is_not_written(pages_file: Path) -> None:
    before = pages_file.read_text(encoding="utf-8")

    result = _invoke(
        "adopt",
        "--jurisdiction",
        "padus:CITY:29:city-of-kansas-city",
        "--url",
        "http://insecure.example/",
        "--publisher",
        "x",
        "--bbox",
        "-94.66,39.01,-94.55,39.08",
        "--kinds",
        "closures",
        "--pages",
        pages_file,
    )

    assert result.exit_code == 2
    assert "nothing written" in result.output
    assert pages_file.read_text(encoding="utf-8") == before


def test_a_page_adopted_twice_is_taken_back_out(pages_file: Path) -> None:
    args = [
        "adopt",
        "--jurisdiction",
        "padus:NPS",
        "--nps-unit",
        "ozar",
        "--url",
        "https://www.nps.gov/ozar/planyourvisit/hours.htm",
        "--publisher",
        "Ozark National Scenic Riverways",
        "--kinds",
        "access_hours",
        "--pages",
        pages_file,
    ]
    assert _invoke(*args).exit_code == 0
    after_one = pages_file.read_text(encoding="utf-8")

    again = _invoke(*args)

    assert again.exit_code == 2 and "adopted twice" in again.output
    assert pages_file.read_text(encoding="utf-8") == after_one


def test_a_target_is_refused_once_per_kind_with_what_was_checked(
    candidates: Path, pages_file: Path
) -> None:
    result = _invoke(
        "refuse",
        candidates,
        "--reason",
        "no_page",
        "--note",
        "the department posts events, not closures",
        "--pages",
        pages_file,
    )

    assert result.exit_code == 0, result.output
    book = read(pages_file)
    assert [(r.kind, r.reason) for r in book.refused] == [
        ("trail_status", "no_page"),
        ("access_hours", "no_page"),
    ]
    assert URL in book.refused[0].checked


@respx.mock
def test_show_reads_a_page_the_way_a_plan_would_and_hints_at_its_licence(
    public_dns: dict[str, str],
) -> None:
    page = "<main>" + "<p>The north gate opens at 6 am and closes at 10 pm daily.</p>" * 6
    respx.get(str(httpx.URL(URL).copy_with(host=PUBLIC_ADDRESS))).mock(
        return_value=httpx.Response(200, html=page, headers={"content-type": "text/html"})
    )

    result = _invoke("show", "--url", URL, "--bbox", "-94.66,39.01,-94.55,39.08")

    assert result.exit_code == 0, result.output
    assert "characters" in result.output
    assert "zone:      America/Chicago" in result.output
    assert "The north gate opens at 6 am" in result.output


def test_a_federal_host_is_hinted_public_domain_and_a_city_is_not() -> None:
    assert licence_hint("https://www.nps.gov/ozar/index.htm")[0] == "public_domain"
    assert licence_hint("https://kcparks.org/")[0] == "none"
    assert licence_hint("https://notnps.gov.example.com/")[0] == "none"


def test_the_list_appends_under_an_empty_list(pages_file: Path) -> None:
    """The packaged list ships as `pages: []`; the first append turns it into a block list."""
    assert pages_file.read_text(encoding="utf-8").rstrip().endswith("pages: []")
    _invoke(
        "refuse",
        "--jurisdiction",
        "padus:PVT:29:ewing-marion-kauffman",
        "--bbox",
        "-94.66,39.01,-94.55,39.08",
        "--kinds",
        "trail_status",
        "--reason",
        "private_land",
        "--note",
        "a private landowner",
        "--checked",
        "PAD-US Mang_Name",
        "--pages",
        pages_file,
    )

    document = yaml.safe_load(pages_file.read_text(encoding="utf-8"))
    assert [r["status"] for r in document["pages"]] == ["refused"]
