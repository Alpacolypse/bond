"""Authoring tables: CSV drafts with citations as tags in their cells, which move with the cells they sit in."""

from pathlib import Path

import pytest
import seed

from bond import (
    ALLOW_UNCOVERED_CONTENT,
    Bond,
    Citation,
    CitationKind,
    ContentRef,
    DraftRef,
    Format,
    VersionId,
    WholeVersionLocator,
    inspection,
)
from bond.authoring import AuthoringTools, Edit
from bond.authoring.handles import Handle, format_handle, parse_handle
from bond.authoring.markup import Unrenderable
from bond.authoring.tablemarkup import canonical, compile, render
from bond.ids import ref_digest
from bond.locators import TableLocator
from conftest import ingest, local, refused, written


async def content(bond: Bond, version: VersionId) -> str:
    text = await bond.read_text(ContentRef(version, WholeVersionLocator()))
    assert text is not None
    return text


FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "expenses_case_001.csv"
OTHER = VersionId("e" * 64)


def evidence(ref):
    return "E1"


def cell(row: int, column: int, start: int | None = None, end: int | None = None) -> TableLocator:
    return TableLocator(row, column, None if start is None or end is None else (start, end))


@pytest.fixture
async def claims(bond: Bond):
    return (await ingest(bond, "expenses_case_001", FIXTURE))


def handle(claims: VersionId, locator: TableLocator) -> str:
    """The handle of a span of the expense log, as search_text() would give it: the store holds no other version
    whose id starts the same."""
    return format_handle(ref_digest(claims)[:8], locator)


# --- render and compile ---------------------------------------------------------------------


def test_render_puts_every_citation_in_a_cell_and_compile_reads_it_back():
    content = canonical([["code", "description"], ["R300", "Ceiling repair, bathroom"], ["R100", ""]], ",")
    citations = [
        Citation(CitationKind.UNSOURCED, TableLocator(row=0), []),
        Citation(CitationKind.UNSOURCED, TableLocator(column=0), []),
        Citation(CitationKind.QUOTE, cell(1, 1, 0, 7), [ContentRef(OTHER, WholeVersionLocator())]),
        Citation(CitationKind.PARAPHRASE, cell(1, 1, 8, 24), [DraftRef(cell(1, 0))]),  # rests on an uncited cell
        Citation(CitationKind.PARAPHRASE, cell(2, 0), [DraftRef(TableLocator(row=0))]),  # rests on a cited row
    ]
    draft = render(content, ",", citations, evidence)
    assert draft == (
        "\"<bond:cite kind='unsourced' on='column'/>"
        "<bond:cite id='c1' kind='unsourced' on='row'/>code\",description\n"
        "\"<bond:anchor id='a1'/>R300\",\"<bond:cite kind='quote' from='E1'>Ceiling</bond:cite> "
        "<bond:cite kind='paraphrase' from='#a1'>repair, bathroom</bond:cite>\"\n"
        "\"<bond:cite kind='paraphrase' from='#c1'/>R100\",\n"
    )
    compiled = compile(draft, ",")
    assert compiled.issues == [] and compiled.content == content
    assert [(e.kind, e.subject, e.sources) for e in compiled.entries] == [
        (CitationKind.UNSOURCED, TableLocator(column=0), []),
        (CitationKind.UNSOURCED, TableLocator(row=0), []),
        (CitationKind.QUOTE, cell(1, 1, 0, 7), ["E1"]),
        (CitationKind.PARAPHRASE, cell(1, 1, 8, 24), ["#a1"]),
        (CitationKind.PARAPHRASE, cell(2, 0), ["#c1"]),
    ]
    assert compiled.names == {"c1": TableLocator(row=0), "a1": cell(1, 0)}


def test_a_table_is_stored_in_one_layout():
    compiled = compile('﻿a,"b"\r\n"x,y","say ""hi"""\r\n\r\n', ",")
    assert compiled.issues == [] and compiled.content == 'a,b\n"x,y","say ""hi"""\n\n'
    assert compile("a\tb\n1\t2\n", "\t").content == "a\tb\n1\t2\n"


@pytest.mark.parametrize("draft, message", [
    ('a,"b\n', "the draft can't be read as a table"),
    ("\"<bond:cite kind='quote' on='row'>x</bond:cite>\"", "wraps text, so it cites that text; on='row' is only for"),
    ("\"<bond:cite kind='source' on='table'/>x\"", "has on='table'; a self-closing tag cites its cell"),
    ("\"<bond:anchor id='k' on='sheet'/>x\"", "the anchor 'k' at row 1, column 1 has on='sheet'"),
    ("\"<bond:anchor id='k'/>x\",\"<bond:anchor id='k'/>y\"", 'two citations or anchors have the id "k"'),
    ("\"<bond:cite kind='quote'>x\"", "in the cell at row 1, column 1: "),
])
def test_compile_says_what_is_malformed(draft, message):
    issues = compile(draft, ",").issues
    assert any(message in i for i in issues), issues


def test_render_refuses_what_a_table_draft_cant_show():
    with pytest.raises(Unrenderable, match="every citation claims a cell"):
        render("a\n", ",", [Citation(CitationKind.SOURCE, WholeVersionLocator(), [])], evidence)
    with pytest.raises(Unrenderable, match="reserved for citation tags"):
        render("see <bond:x>\n", ",", [], evidence)
    with pytest.raises(Unrenderable, match="row 2 has no cell to hold its citation"):
        render("a\n\n", ",", [Citation(CitationKind.UNSOURCED, TableLocator(row=1), [])], evidence)


# --- through the tools ------------------------------------------------------------------


async def test_an_agent_writes_a_cited_table(bond, claims):
    tools = AuthoringTools(bond)  # the agent policy
    repair = handle(claims, cell(3, 4))
    [hit] = await tools.search_text("bathroom", document_name="expenses_case_001")
    assert hit.source_chain_status == "supported" and hit.kinds == [CitationKind.SOURCE]
    draft = (
        "\"<bond:cite kind='unsourced' on='row'/>code\",description\n"
        f"\"<bond:cite kind='quote' from='{repair}'/>R300\",\"<bond:cite kind='quote' from='{hit.citation_handle}'>bathroom"
        "</bond:cite>, <bond:cite kind='unsourced'>ceiling</bond:cite>\"\n"
    )
    written(await tools.write_document("rollup", draft, format=Format.CSV))
    version = await bond.resolve_version_id("rollup")
    assert await content(bond, version) == "code,description\nR300,\"bathroom, ceiling\"\n"
    claims_cited = {s.locator for c in await bond.list_citations(version) for s in c.evidence_refs}
    assert claims_cited == {cell(3, 4), hit_locator(bond, hit.citation_handle)}
    reading = await tools.read_document("rollup", include_citation_markup=True)
    written(await tools.write_document("rollup", reading.text, reading.version_handle))
    assert await bond.resolve_version_id("rollup") == version


def hit_locator(bond: Bond, h: str) -> TableLocator:
    """The cell, or part of one, a search hit's handle names."""
    named = parse_handle(h)
    assert isinstance(named, Handle) and isinstance(named.locator, TableLocator), named
    return named.locator


async def test_an_uncited_cell_is_named_by_its_row_and_column(bond, claims):
    assert refused(await AuthoringTools(bond).write_document("t", "code\nR300\n", format=Format.CSV, dry_run=True)) == [
        "no citation covers 'code' at row 1, column 1 (tag it in its cell: <bond:cite …>part of it</bond:cite>, or a "
        "self-closing <bond:cite …/> for the whole cell (with on='row' or on='column' for its row or column): a quote "
        'or paraphrase citing a handle from search_text(), or kind "unsourced" if you made it up; or remove it)',
        "no citation covers 'R300' at row 2, column 1 (tag it in its cell: <bond:cite …>part of it</bond:cite>, or a "
        "self-closing <bond:cite …/> for the whole cell (with on='row' or on='column' for its row or column): a quote "
        'or paraphrase citing a handle from search_text(), or kind "unsourced" if you made it up; or remove it)',
    ]


CODES = """\
code,description
R100,Dehumidifier rental
R200,"Plumber visit, leak diagnosis"
R300,"Ceiling repair, bathroom"
"""


async def test_citations_move_with_the_cells_they_sit_in(bond, claims):
    # A table whose cells quote the expense log: rows 1-3 here are its rows 1-3, columns 4 and 5.
    citations = [Citation(CitationKind.UNSOURCED, TableLocator(row=0), [])]
    citations += [Citation(CitationKind.QUOTE, cell(r, c), [ContentRef(claims, cell(r, 4 + c))]) for r in (1, 2, 3) for c in (0, 1)]
    await bond.write_version(CODES.encode(), citations, format=Format.CSV, document_name="codes")
    tools = AuthoringTools(bond)
    reading = await tools.read_document("codes", include_citation_markup=True)
    header, rental, visit, repair = reading.text.splitlines(keepends=True)
    # Moving a row moves its citations: the repair row, now first, still quotes the expense log's repair line.
    written(await tools.edit_document("codes", [Edit(rental + visit + repair, repair + rental + visit)], reading.version_handle))
    by_claim = {c.subject: c.evidence_refs for c in await bond.list_citations(await bond.resolve_version_id("codes"))}
    assert by_claim[cell(1, 0)] == [ContentRef(claims, cell(3, 4))] and by_claim[cell(3, 1)] == [ContentRef(claims, cell(2, 5))]
    # Deleting a row deletes its citations with it.
    reading = await tools.read_document("codes", include_citation_markup=True)
    written(await tools.edit_document("codes", [Edit(reading.text.splitlines(keepends=True)[3], "")], reading.version_handle))
    assert {c.subject.row for c in await bond.list_citations(await bond.resolve_version_id("codes")) if isinstance(c.subject, TableLocator)} == {0, 1, 2}
    # Inserting a column moves the cells after it: the agent adds its cell, cited, to every row.
    reading = await tools.read_document("codes", include_citation_markup=True)
    lines = reading.text.splitlines(keepends=True)
    edits = [Edit(lines[0], "\"<bond:cite kind='unsourced' on='column'/>line\"," + lines[0])]
    edits += [Edit(line, f"{n}," + line) for n, line in enumerate(lines[1:], 1)]
    written(await tools.edit_document("codes", edits, reading.version_handle))
    by_claim = {c.subject: c.evidence_refs for c in await bond.list_citations(await bond.resolve_version_id("codes"))}
    assert TableLocator(column=0) in by_claim and by_claim[cell(1, 1)] == [ContentRef(claims, cell(3, 4))]


async def test_every_seeded_table_written_with_citations_round_trips(tmp_path):
    bond = local(tmp_path / "store")
    await seed.seed(bond)
    tools = AuthoringTools(bond, ALLOW_UNCOVERED_CONTENT)
    tables = [d for d in await bond.list_documents() if (await inspection.get_version(bond, d.version_id)).format in (Format.CSV, Format.TSV)
              and not any(c.subject == WholeVersionLocator() for c in await bond.list_citations(d.version_id))]  # not sources
    assert [d.name for d in tables] == ["expense_rollup_case_001"]
    for doc in tables:
        reading = await tools.read_document(doc.name, include_citation_markup=True)
        written(await tools.write_document(doc.name, reading.text, reading.version_handle))
        assert await bond.resolve_version_id(doc.name) == doc.version_id, doc.name


async def test_a_tsv_is_written_the_same_way(bond, claims):
    tools = AuthoringTools(bond)
    draft = f"<bond:cite kind='quote' from='{handle(claims, cell(3, 4))}'/>R300\tok\n"
    written(await tools.write_document("codes", draft.replace("\tok", "\t<bond:cite kind='unsourced'/>ok"), format=Format.TSV))
    assert await content(bond, await bond.resolve_version_id("codes")) == "R300\tok\n"
