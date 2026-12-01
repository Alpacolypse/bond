"""Transcriptions: the text of a source with none of its own (a PDF), written like any document, citing where each
part was read.

A producer's output is written with bond.write and the citations its function gives: the same write an
agent's draft goes through, with the base the writer read. Bond runs only the PDF's own text layer (pypdf); another producer's output, Reducto's
say, is written as it was returned. What a writer may claim is its policy's to say: an agent can't write a
transcription, since a claim resting on a region of a page is declared, never checked.
"""

from __future__ import annotations

import io
import json

import pytest
from pypdf import PdfWriter

from bond import (
    ALLOW_UNCOVERED_CONTENT,
    Bond,
    Citation,
    CitationKind,
    ContentRef,
    Format,
    PdfLocator,
    TextLocator,
    WholeVersionLocator,
    WriteError,
)
from bond.authoring import AuthoringTools
from bond.ids import ref_digest
from bond.importers import InvalidImportOutput, reducto, text_layer
from bond.importers.reducto import import_parse
from bond.models import SourceChainStatus, VersionId
from conftest import FIXTURES, ingest, local, refused, transcribe, written

FAX = (FIXTURES / "fax_case_001.pdf").read_bytes()
PARSE = (FIXTURES / "fax_case_001.reducto.json").read_bytes()


def scan(pages: int = 2) -> bytes:
    """A PDF whose pages hold no text, as a scan's or a fax's don't."""
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(612, 792)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


async def test_a_pdfs_text_layer_is_its_transcription_and_what_cites_it_traces_to_the_page(bond: Bond):
    pdf = (await ingest(bond, "fax", FAX, format=Format.PDF))
    result = await transcribe(bond, "fax")
    assert (await bond.resolve_version_id("fax.pypdf")) == result
    output = json.loads(await bond.read_bytes(result))
    assert output["transcriber"] == "pypdf" and [p["page"] for p in output["pages"]] == [1, 2]
    assert await bond.verify_provenance(result) == []

    tools = AuthoringTools(bond)
    [hit] = await tools.search_text("Notice given", document_name="fax.pypdf")
    assert hit.source_chain_status is SourceChainStatus.COMPLETE and hit.kinds == [CitationKind.TRANSCRIPTION]
    assert hit.location_label.startswith("page 2")
    note = written(await tools.write_document("note", f'<bond:cite kind="quote" from="{hit.citation_handle}">Notice given</bond:cite>'))
    assert note.source_chain_status is SourceChainStatus.COMPLETE
    trace = await bond.trace_provenance(ContentRef((await bond.resolve_version_id("note")), WholeVersionLocator()))
    [page] = [n for n in trace.nodes if n.version_id == pdf]
    assert page.locator == PdfLocator(1, (0.0, 0.0, 1.0, 1.0))  # the whole of page 2


async def test_transcribing_again_changes_nothing_and_a_new_pdf_gets_a_new_transcription(bond: Bond):
    await ingest(bond, "fax", FAX, format=Format.PDF)
    first = await transcribe(bond, "fax")
    assert (await transcribe(bond, "fax")) == first
    await ingest(bond, "fax", (FIXTURES / "fax_case_002.pdf").read_bytes(), format=Format.PDF, replace=True)
    second = await transcribe(bond, "fax")
    assert second != first and (await bond.resolve_version_id("fax.pypdf")) == second


async def test_a_scan_has_no_text_layer_and_nothing_is_written(bond: Bond):
    await ingest(bond, "scan", scan(), format=Format.PDF)
    with pytest.raises(InvalidImportOutput, match="no text layer"):
        await transcribe(bond, "scan")
    assert [d.name for d in await bond.list_documents()] == ["scan"]


async def test_output_that_isnt_the_producers_is_refused_and_nothing_is_written(bond: Bond):
    pdf = (await ingest(bond, "fax", FAX, format=Format.PDF))
    for output, problem in ((b"not json", "not pypdf output"),
                            (PARSE, "its transcriber should be 'pypdf'"),
                            (json.dumps({"transcriber": "pypdf", "pages": [{"page": 0, "text": "x"}]}).encode(),
                             "page number from 1")):
        with pytest.raises(InvalidImportOutput, match=problem):
            text_layer.build_citations(output, pdf)
    with pytest.raises(InvalidImportOutput, match="not a Reducto parse"):
        reducto.build_citations(b"[]", pdf)
    nine = json.dumps({"transcriber": "pypdf", "pages": [{"page": 9, "text": "x"}]}).encode()
    with pytest.raises(WriteError, match="page 8 does not exist"):  # the PDF has 2: the write's own checks
        await bond.write_version(nine, text_layer.build_citations(nine, pdf), format=Format.JSON, document_name="fax.pypdf")
    assert [d.name for d in await bond.list_documents()] == ["fax"]


async def test_a_vendors_output_is_written_as_returned_and_is_the_same_however_it_came_in(bond: Bond, tmp_path):
    pdf = (await ingest(bond, "fax_case_001", FAX, format=Format.PDF))
    written_here = await bond.write_version(
        PARSE,
        reducto.build_citations(PARSE, pdf),
        format=Format.JSON,
        document_name="fax_case_001.reducto",
    )
    assert await bond.read_bytes(written_here) == PARSE  # byte-for-byte
    other = local(tmp_path / "other")
    imported = await import_parse(other, (await ingest(other, "fax_case_001", FAX, format=Format.PDF)), PARSE,
                                    "fax_case_001.reducto")
    assert imported == written_here  # the same version, written here or imported


def lines(text: str, pdf: VersionId) -> list[Citation]:
    """A made-up producer's citations: Markdown, one line per page, each read from the whole of its page."""
    cited, at = [], 0
    for page, line in enumerate(text.splitlines(keepends=True)):
        if line.strip():
            cited.append(Citation(CitationKind.TRANSCRIPTION, TextLocator(at, at + len(line.rstrip("\n"))),
                                  [ContentRef(pdf, PdfLocator(page, (0.0, 0.0, 1.0, 1.0)))]))
        at += len(line)
    return cited


async def test_any_producer_is_a_function_from_its_output_to_citations(bond: Bond):
    pdf = (await ingest(bond, "fax", FAX, format=Format.PDF))
    text = "Cover sheet, to the intake unit.\nIntake note: ceiling leak.\n"
    result = await bond.write_version(text.encode(), lines(text, pdf), format=Format.MARKDOWN, document_name="fax.acme")
    assert await bond.verify_provenance(result) == []  # nothing to register: Bond knows no producer by name
    [hit] = await AuthoringTools(bond).search_text("ceiling leak", document_name="fax.acme")
    assert hit.source_chain_status is SourceChainStatus.COMPLETE and hit.location_label.startswith("page 2")
    three = "one\ntwo\nthree\n"
    with pytest.raises(WriteError, match="page 2 does not exist"):  # the PDF has 2 pages, from 0
        await bond.write_version(three.encode(), lines(three, pdf), format=Format.MARKDOWN, base_version_id=result, document_name="fax.acme")
    assert (await bond.resolve_version_id("fax.acme")) == result


async def test_an_agent_can_claim_nothing_of_a_page_it_cant_quote(bond: Bond):
    pdf = (await ingest(bond, "fax", FAX, format=Format.PDF))
    region = f"{ref_digest(pdf)[:12]}:p1:0,0,1,1"
    for kind in ("transcription", "description", "classification"):
        issues = refused(await AuthoringTools(bond).write_document(
            "note",
            f'<bond:cite kind="{kind}" from="{region}">Stage IIIA</bond:cite>',
        ))
        assert any(f"{kind} citations are not allowed here" in i for i in issues), issues


async def test_a_description_says_what_a_region_shows_and_rests_on_it(bond: Bond):
    pdf = (await ingest(bond, "fax", FAX, format=Format.PDF))
    text = "A chart of pain scores falling over six weeks.\n"
    subject = TextLocator(0, len(text) - 1)
    figure = Citation(CitationKind.DESCRIPTION, subject, [ContentRef(pdf, PdfLocator(0, (0.1, 0.5, 0.9, 0.9)))])
    result = await bond.write_version(text, [figure], format=Format.MARKDOWN, document_name="fax.figures")
    assert await bond.verify_provenance(result) == []
    note = (await bond.write_version("Pain fell.\n", [], format=Format.MARKDOWN, policy=ALLOW_UNCOVERED_CONTENT, document_name="note"))
    with pytest.raises(WriteError, match="description support 0 must be a region of a page"):
        await bond.write_version(text, [Citation(CitationKind.DESCRIPTION, subject,
                                                             [ContentRef(note, TextLocator(0, 4))])], format=Format.MARKDOWN, document_name="fax.figures2")


async def test_an_agent_reading_an_untranscribed_pdf_is_told_why_it_cant(bond: Bond):
    from bond.authoring import ToolError

    await ingest(bond, "fax", FAX, format=Format.PDF)
    tools = AuthoringTools(bond)
    with pytest.raises(ToolError, match="nothing transcribes it yet"):
        await tools.read_document("fax")
    await transcribe(bond, "fax")
    with pytest.raises(ToolError, match="documents that transcribe it: 'fax.pypdf'"):
        await tools.read_document("fax")


async def test_any_json_output_is_cited_by_pointer_and_the_rest_is_unsourced(bond: Bond):
    from bond.importers import JsonValueCitation, build_json_citations

    pdf = (await ingest(bond, "fax", FAX, format=Format.PDF))
    region = ContentRef(pdf, PdfLocator(1, (0.1, 0.2, 0.9, 0.3)))
    output = json.dumps({"id": "job-1", "blocks": [{"content": "Notice given", "type": "Text", "confidence": 0.9,
                                                    "empty": ""}]}).encode()
    cited = build_json_citations(output, [
        JsonValueCitation(CitationKind.TRANSCRIPTION, "/blocks/0/content", [region]),
        JsonValueCitation(CitationKind.CLASSIFICATION, "/blocks/0/type", [region]),
        JsonValueCitation(CitationKind.ASSESSMENT, "/blocks/0/confidence", ["/blocks/0/content"]),
    ])
    assert [c.kind for c in cited] == [CitationKind.TRANSCRIPTION, CitationKind.CLASSIFICATION,
                                       CitationKind.ASSESSMENT, CitationKind.UNSOURCED]  # the id; "" needs nothing
    result = await bond.write_version(output, cited, format=Format.JSON, document_name="fax.acme")  # strict: every value accounted for
    assert await bond.verify_provenance(result) == []
    [hit] = await AuthoringTools(bond).search_text("Notice given", document_name="fax.acme")
    assert hit.source_chain_status is SourceChainStatus.COMPLETE and hit.kinds == [CitationKind.TRANSCRIPTION]
    whole = build_json_citations(output, [JsonValueCitation(CitationKind.TRANSCRIPTION, "/blocks", [region])])
    assert len(whole) == 2  # everything inside a cited value is covered by it: only the id is left


def test_citing_json_by_pointer_refuses_what_isnt_there(bond: Bond):
    from bond.importers import JsonValueCitation, build_json_citations

    with pytest.raises(InvalidImportOutput, match="not JSON"):
        build_json_citations(b"not json", [])
    with pytest.raises(InvalidImportOutput, match="nothing at '/missing'"):
        build_json_citations(b'{"a": "b"}', [JsonValueCitation(CitationKind.UNSOURCED, "/missing")])
    with pytest.raises(InvalidImportOutput, match="nothing at '/b'"):
        build_json_citations(b'{"a": "b"}', [JsonValueCitation(CitationKind.ASSESSMENT, "/a", ["/b"])])
    with pytest.raises(InvalidImportOutput, match="isn't a JSON Pointer"):
        build_json_citations(b'{"a": "b"}', [JsonValueCitation(CitationKind.UNSOURCED, "a")])
