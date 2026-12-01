"""CSV and TSV: cells, rows and columns are citable; every row is data; values are decoded."""

import re
from pathlib import Path

import pytest

from bond import (
    ALLOW_UNCOVERED_CONTENT,
    Bond,
    Citation,
    CitationKind,
    ContentRef,
    DraftRef,
    Format,
    TextLocator,
    WholeVersionLocator,
    WriteError,
    inspection,
)
from bond import IssueCode as E
from bond.authoring import AuthoringTools, ToolError
from bond.authoring.handles import BadHandle, format_handle, parse_handle
from bond.formats import sniff
from bond.locators import LocatorError, TableLocator, contains, locator_from_dict, overlaps
from conftest import ingest, refused, written

FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "expenses_case_001.csv"
NOTE = 'Leak traced to the unit above; "no response" from landlord'


@pytest.fixture
async def claims(bond: Bond):
    return (await ingest(bond, "expenses_case_001", FIXTURE))


def cell(row: int, column: int, start: int | None = None, end: int | None = None) -> TableLocator:
    return TableLocator(row, column, None if start is None or end is None else (start, end))


# --- reading -------------------------------------------------------------------------


async def test_a_csv_is_named_by_its_suffix_never_sniffed(bond, claims):
    assert (await inspection.get_version(bond, claims)).format is Format.CSV
    assert sniff(FIXTURE.read_bytes()) is Format.MARKDOWN  # any text would pass for a table


async def test_cells_hold_decoded_values_and_every_row_is_data(bond, claims):
    assert await bond.read_text(ContentRef(claims, cell(0, 0))) == "expense_id"  # the byte-order mark is skipped; the header is data
    assert await bond.read_text(ContentRef(claims, cell(1, 2))) == "Avery, Jordan"  # quotes are syntax
    assert await bond.read_text(ContentRef(claims, cell(2, 9))) == NOTE  # doubled quotes are one quote
    assert await bond.read_text(ContentRef(claims, cell(3, 9))) == "Repair and deduct requested.\nAwaiting landlord response."
    assert await bond.read_text(ContentRef(claims, cell(1, 9))) == ""  # an empty cell is a cell
    # A row or a column is many values, like a JSON object: it has no single text.
    assert await bond.read_text(ContentRef(claims, TableLocator(row=1))) is None and await bond.read_text(ContentRef(claims, TableLocator(column=4))) is None


async def test_claim_units_are_the_non_empty_cells_in_reading_order(bond, claims):
    units = [u.locator for u in await inspection.claim_units(bond, claims)]
    assert units[:3] == [cell(0, 0), cell(0, 1), cell(0, 2)]
    assert cell(1, 9) not in units and cell(4, 4) not in units  # empty
    assert len(units) == 10 + 9 + 10 + 10 + 8  # the last row is short and has an empty code


@pytest.mark.parametrize("locator, problem", [
    (TableLocator(row=5), "row 5 does not exist (the table has 5 rows"),
    (TableLocator(column=10), "column 10 does not exist (the table has 10 columns"),
    (cell(4, 9), "row 4 has no column 9 (it has 9 cells)"),
    (cell(1, 2, 0, 20), "ends past the cell at row 1, column 2 (13 characters)"),
    (TextLocator(0, 1), "text locator is not valid in a csv document"),
])
async def test_a_locator_must_fit_the_table(bond, claims, locator, problem):
    with pytest.raises(ValueError, match=re.escape(problem)):
        await bond.read_text(ContentRef(claims, locator))


async def test_malformed_csv_is_refused(bond):
    with pytest.raises(WriteError, match="invalid CSV"):
        await ingest(bond, "broken", b'a,"b\n', format=Format.CSV)
    with pytest.raises(WriteError, match="not valid UTF-8"):
        await ingest(bond, "latin", "café,1\n".encode("cp1252"), format=Format.CSV)


async def test_tsv_is_tab_separated(bond):
    v = (await ingest(bond, "codes", b"code\tdescription\nR300\tCeiling repair, bathroom\n", format=Format.TSV))
    assert await bond.read_text(ContentRef(v, cell(1, 1))) == "Ceiling repair, bathroom"


# --- locators and handles ----------------------------------------------------------------


def test_csv_locators_address_cells_rows_and_columns():
    for loc in (cell(2, 9), cell(2, 9, 3, 8), TableLocator(row=2), TableLocator(column=9)):
        assert locator_from_dict(loc.to_dict()) == loc
    assert cell(2, 9, 3, 8).to_dict() == {"type": "csv", "row": 2, "column": 9, "start": 3, "end": 8}
    for bad in ({"type": "csv"}, {"type": "csv", "row": -1}, {"type": "csv", "row": 1, "start": 0, "end": 2},
                {"type": "csv", "row": 1, "column": 1, "start": 0}):
        with pytest.raises(LocatorError):
            locator_from_dict(bad)
    row, column = TableLocator(row=2), TableLocator(column=9)
    assert contains(row, cell(2, 9)) and contains(column, cell(2, 9)) and contains(cell(2, 9), cell(2, 9, 0, 3))
    assert not contains(row, column) and not contains(cell(2, 9, 0, 3), cell(2, 9)) and not contains(row, cell(3, 9))
    assert overlaps(row, column) and overlaps(cell(2, 9), row) and overlaps(cell(2, 9, 0, 3), cell(2, 9, 2, 5))
    assert not overlaps(cell(2, 9, 0, 3), cell(2, 9, 3, 5)) and not overlaps(TableLocator(row=1), TableLocator(row=2))


def test_handles_number_rows_and_columns_from_one():
    for loc, handle in [(cell(2, 9), "4b7e0d21:r3:c10"), (cell(2, 9, 3, 8), "4b7e0d21:r3:c10@3-8"),
                        (TableLocator(row=2), "4b7e0d21:r3"), (TableLocator(column=9), "4b7e0d21:c10")]:
        assert format_handle("4b7e0d21", loc) == handle
        assert parse_handle(handle) == ("4b7e0d21", loc)
    for bad, why in [("4b7e0d21:r0:c1", "numbered from 1"), ("4b7e0d21:r1@0-2", "only a cell can have a range"),
                     ("4b7e0d21:c1:r1", "isn't a locator")]:
        problem = parse_handle(bad)
        assert isinstance(problem, BadHandle) and why in problem.message, bad


# --- searching and citing ------------------------------------------------------------------


async def test_search_finds_cells_and_says_where_they_are(bond, claims):
    tools = AuthoringTools(bond)
    [hit] = await tools.search_text('"no response"', document_name="expenses_case_001")
    assert hit.citation_handle.endswith(":r3:c10@31-44") and hit.text == '"no response"'
    assert hit.location_label == "row 3, column 10"
    assert hit.passage_handle is not None and hit.passage_handle.endswith(":r3:c10")
    with pytest.raises(ToolError, match="in a table draft every citation claims a cell"):
        await tools.read_document("expenses_case_001", include_citation_markup=True)  # an ingested file is a source throughout: one claim on the whole version
    assert (await tools.read_document("expenses_case_001")).text == FIXTURE.read_bytes().decode("utf-8")  # exactly as it is


async def test_a_summary_quotes_a_cell_and_paraphrases_a_row_and_a_column(bond, claims):
    tools = AuthoringTools(bond)
    code = next(h for h in await tools.search_text("R300", document_name="expenses_case_001") if h.location_label == "row 4, column 5")
    p = code.citation_handle.split(":")[0]
    draft = (f'<bond:cite kind="quote" from="{p}:r3:c10">{NOTE}</bond:cite>\n\n'
             f'<bond:cite kind="quote" from="{code.citation_handle}">R300</bond:cite> '
             f'<bond:cite kind="paraphrase" from="{p}:r4">is pending review</bond:cite>.\n\n'
             f'<bond:cite kind="paraphrase" from="{p}:c8">Four expenses were logged.</bond:cite>\n')
    written(await tools.write_document("summary", draft))
    trace = await bond.trace_provenance(ContentRef((await bond.resolve_version_id("summary")), WholeVersionLocator()))
    reached = {(n.version_id, n.locator) for n in trace.nodes}
    assert (claims, cell(2, 9)) in reached and (claims, TableLocator(row=3)) in reached
    assert (claims, TableLocator(column=7)) in reached
    # Each rests on the expense log, a source throughout.
    assert {e.citation.kind for e in trace.edges if e.node.version_id == claims} == {CitationKind.SOURCE}
    # A row isn't text, so it can't be quoted.
    [issue] = refused(await tools.write_document(
        "bad",
        f'<bond:cite kind="quote" from="{p}:r4">review</bond:cite>\n',
        dry_run=True,
    ))
    assert issue == '<bond:cite kind="quote">: quote support must address text, but its locator holds none'


async def test_a_written_table_accounts_for_every_cell(bond, claims):
    content = b"code,meaning\nR300,Ceiling repair\nR100,-\n"
    quote = Citation(CitationKind.QUOTE, cell(1, 0), [ContentRef(claims, cell(3, 4))])
    with pytest.raises(WriteError) as exc:
        await bond.write_version(content, [quote], format=Format.CSV, document_name="codes")
    gaps = [i.locator for i in exc.value.issues if i.code is E.UNCOVERED_CONTENT]
    # The header is data like any row; a cell with no word in it ("-") needs no citation.
    assert gaps == [cell(0, 0), cell(0, 1), cell(1, 1), cell(2, 0)]
    # A whole row or column covers its cells; a range covers part of one.
    header = Citation(CitationKind.UNSOURCED, TableLocator(row=0), [])
    codes = Citation(CitationKind.UNSOURCED, TableLocator(column=0), [])
    part = Citation(CitationKind.QUOTE, cell(1, 1, 0, 7), [ContentRef(claims, cell(3, 5, 0, 7))])
    v = (await bond.write_version(content, [quote, header, codes, part], format=Format.CSV, policy=ALLOW_UNCOVERED_CONTENT, document_name="codes"))
    assert [g.locator for g in (await bond.get_citation_coverage(ContentRef(v, WholeVersionLocator()))).uncovered] == [cell(1, 1, 8, 14)]
    # Listed in reading order: the column first (it spans every row), then row by row.
    assert [c.subject for c in await bond.list_citations(v)] == [TableLocator(column=0), TableLocator(row=0), cell(1, 0),
                                                     cell(1, 1, 0, 7)]
    assert await bond.verify_provenance(v, ALLOW_UNCOVERED_CONTENT) == []


async def test_a_cell_rests_on_another_cell_of_the_same_table(bond):
    content = b"total,note\n1250.00,see total\n"
    citations = [
        Citation(CitationKind.UNSOURCED, TableLocator(row=0), []),
        Citation(CitationKind.UNSOURCED, cell(1, 0), []),
        Citation(CitationKind.PARAPHRASE, cell(1, 1), [DraftRef(cell(1, 0))]),
    ]
    v = (await bond.write_version(content, citations, format=Format.CSV, document_name="totals"))
    [edge] = (await bond.trace_provenance(ContentRef(v, cell(1, 1)))).edges_at(ContentRef(v, cell(1, 1)))
    assert edge.citation.evidence_refs == [ContentRef(v, cell(1, 0))]


async def test_the_viewer_api_serves_cells(bond, claims):
    from bond.http import viewer

    a = await viewer.claim_annotations(bond, claims)
    assert a["units"][0] == {"locator": {"type": "csv", "row": 0, "column": 0}, "kinds": ["source"], "text": "expense_id"}
    assert a["gaps"] == []
