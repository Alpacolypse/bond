"""Transcriptions: the text of a source with none of its own (a PDF), written like any document, citing where each
part was read.

A producer's output is written with bond.write_document and the citations its function gives: the same write an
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
    ALLOW_GAPS,
    Bond,
    Citation,
    CitationKind,
    Format,
    PdfLocator,
    Ref,
    TextLocator,
    VersionLocator,
    WriteError,
)
from bond.authoring import Tools
from bond.ids import ref_digest
from bond.importers import OutputError, reducto, text_layer
from bond.importers.reducto import import_reducto
from bond.models import SupportStatus, VersionId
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
    pdf = (await ingest(bond, "fax", FAX, format=Format.PDF)).version
    result = await transcribe(bond, "fax")
    assert (await bond.document("fax.pypdf")).ref == result.version
    output = json.loads(await bond.blob(result.version))
    assert output["transcriber"] == "pypdf" and [p["page"] for p in output["pages"]] == [1, 2]
    assert await bond.verify(result.version) == []

    tools = Tools(bond)
    [hit] = await tools.search("Notice given", document="fax.pypdf")
    assert hit.support is SupportStatus.SUPPORTED and hit.kinds == [CitationKind.TRANSCRIPTION]
    assert hit.where.startswith("page 2")
    note = written(await tools.write("note", f'<bond:cite kind="quote" from="{hit.handle}">Notice given</bond:cite>'))
    assert note.support is SupportStatus.SUPPORTED
    trace = await bond.trace(Ref((await bond.document("note")).ref, VersionLocator()))
    [page] = [n for n in trace.nodes if n.version == pdf]
    assert page.locator == PdfLocator(1, (0.0, 0.0, 1.0, 1.0))  # the whole of page 2


async def test_transcribing_again_changes_nothing_and_a_new_pdf_gets_a_new_transcription(bond: Bond):
    await ingest(bond, "fax", FAX, format=Format.PDF)
    first = await transcribe(bond, "fax")
    assert (await transcribe(bond, "fax")).version == first.version
    await ingest(bond, "fax", (FIXTURES / "fax_case_002.pdf").read_bytes(), format=Format.PDF, replace=True)
    second = await transcribe(bond, "fax")
    assert second.version != first.version and (await bond.document("fax.pypdf")).ref == second.version


async def test_a_scan_has_no_text_layer_and_nothing_is_written(bond: Bond):
    await ingest(bond, "scan", scan(), format=Format.PDF)
    with pytest.raises(OutputError, match="no text layer"):
        await transcribe(bond, "scan")
    assert [d.name for d in await bond.documents()] == ["scan"]


async def test_output_that_isnt_the_producers_is_refused_and_nothing_is_written(bond: Bond):
    pdf = (await ingest(bond, "fax", FAX, format=Format.PDF)).version
    for output, problem in ((b"not json", "not pypdf output"),
                            (PARSE, "its transcriber should be 'pypdf'"),
                            (json.dumps({"transcriber": "pypdf", "pages": [{"page": 0, "text": "x"}]}).encode(),
                             "page number from 1")):
        with pytest.raises(OutputError, match=problem):
            text_layer.citations(output, pdf)
    with pytest.raises(OutputError, match="not a Reducto parse"):
        reducto.citations(b"[]", pdf)
    nine = json.dumps({"transcriber": "pypdf", "pages": [{"page": 9, "text": "x"}]}).encode()
    with pytest.raises(WriteError, match="page 8 does not exist"):  # the PDF has 2: the write's own checks
        await bond.write_document("fax.pypdf", nine, text_layer.citations(nine, pdf), format=Format.JSON)
    assert [d.name for d in await bond.documents()] == ["fax"]


async def test_a_vendors_output_is_written_as_returned_and_is_the_same_however_it_came_in(bond: Bond, tmp_path):
    pdf = (await ingest(bond, "fax_case_001", FAX, format=Format.PDF)).version
    written_here = await bond.write_document("fax_case_001.reducto", PARSE, reducto.citations(PARSE, pdf), format=Format.JSON)
    assert await bond.blob(written_here.version) == PARSE  # byte-for-byte
    other = local(tmp_path / "other")
    imported = await import_reducto(other, (await ingest(other, "fax_case_001", FAX, format=Format.PDF)).version, PARSE,
                                    "fax_case_001.reducto")
    assert imported.version == written_here.version  # the same version, written here or imported


def lines(text: str, pdf: VersionId) -> list[Citation]:
    """A made-up producer's citations: Markdown, one line per page, each read from the whole of its page."""
    cited, at = [], 0
    for page, line in enumerate(text.splitlines(keepends=True)):
        if line.strip():
            cited.append(Citation(CitationKind.TRANSCRIPTION, TextLocator(at, at + len(line.rstrip("\n"))),
                                  [Ref(pdf, PdfLocator(page, (0.0, 0.0, 1.0, 1.0)))]))
        at += len(line)
    return cited


async def test_any_producer_is_a_function_from_its_output_to_citations(bond: Bond):
    pdf = (await ingest(bond, "fax", FAX, format=Format.PDF)).version
    text = "Cover sheet, to the intake unit.\nIntake note: ceiling leak.\n"
    result = await bond.write_document("fax.acme", text.encode(), lines(text, pdf), format=Format.MARKDOWN)
    assert await bond.verify(result.version) == []  # nothing to register: Bond knows no producer by name
    [hit] = await Tools(bond).search("ceiling leak", document="fax.acme")
    assert hit.support is SupportStatus.SUPPORTED and hit.where.startswith("page 2")
    three = "one\ntwo\nthree\n"
    with pytest.raises(WriteError, match="page 2 does not exist"):  # the PDF has 2 pages, from 0
        await bond.write_document("fax.acme", three.encode(), lines(three, pdf), format=Format.MARKDOWN, replaces=result.version)
    assert (await bond.document("fax.acme")).ref == result.version


async def test_an_agent_can_claim_nothing_of_a_page_it_cant_quote(bond: Bond):
    pdf = (await ingest(bond, "fax", FAX, format=Format.PDF)).version
    region = f"{ref_digest(pdf)[:12]}:p1:0,0,1,1"
    for kind in ("transcription", "description", "classification"):
        issues = refused(await Tools(bond).write("note", f'<bond:cite kind="{kind}" from="{region}">Stage IIIA</bond:cite>'))
        assert any(f"{kind} citations are not allowed here" in i for i in issues), issues


async def test_a_description_says_what_a_region_shows_and_rests_on_it(bond: Bond):
    pdf = (await ingest(bond, "fax", FAX, format=Format.PDF)).version
    text = "A chart of pain scores falling over six weeks.\n"
    claim = TextLocator(0, len(text) - 1)
    figure = Citation(CitationKind.DESCRIPTION, claim, [Ref(pdf, PdfLocator(0, (0.1, 0.5, 0.9, 0.9)))])
    result = await bond.write_document("fax.figures", text, [figure], format=Format.MARKDOWN)
    assert await bond.verify(result.version) == []
    note = (await bond.write_document("note", "Pain fell.\n", [], format=Format.MARKDOWN, policy=ALLOW_GAPS)).version
    with pytest.raises(WriteError, match="description support 0 must be a region of a page"):
        await bond.write_document("fax.figures2", text, [Citation(CitationKind.DESCRIPTION, claim,
                                                             [Ref(note, TextLocator(0, 4))])], format=Format.MARKDOWN)


async def test_an_agent_reading_an_untranscribed_pdf_is_told_why_it_cant(bond: Bond):
    from bond.authoring import ToolError

    await ingest(bond, "fax", FAX, format=Format.PDF)
    tools = Tools(bond)
    with pytest.raises(ToolError, match="nothing transcribes it yet"):
        await tools.read("fax")
    await transcribe(bond, "fax")
    with pytest.raises(ToolError, match="documents that transcribe it: 'fax.pypdf'"):
        await tools.read("fax")


async def test_any_json_output_is_cited_by_pointer_and_the_rest_is_unsourced(bond: Bond):
    from bond.importers import JsonCitation, cite_json

    pdf = (await ingest(bond, "fax", FAX, format=Format.PDF)).version
    region = Ref(pdf, PdfLocator(1, (0.1, 0.2, 0.9, 0.3)))
    output = json.dumps({"id": "job-1", "blocks": [{"content": "Notice given", "type": "Text", "confidence": 0.9,
                                                    "empty": ""}]}).encode()
    cited = cite_json(output, [
        JsonCitation(CitationKind.TRANSCRIPTION, "/blocks/0/content", [region]),
        JsonCitation(CitationKind.CLASSIFICATION, "/blocks/0/type", [region]),
        JsonCitation(CitationKind.ASSESSMENT, "/blocks/0/confidence", ["/blocks/0/content"]),
    ])
    assert [c.kind for c in cited] == [CitationKind.TRANSCRIPTION, CitationKind.CLASSIFICATION,
                                       CitationKind.ASSESSMENT, CitationKind.UNSOURCED]  # the id; "" needs nothing
    result = await bond.write_document("fax.acme", output, cited, format=Format.JSON)  # strict: every value accounted for
    assert await bond.verify(result.version) == []
    [hit] = await Tools(bond).search("Notice given", document="fax.acme")
    assert hit.support is SupportStatus.SUPPORTED and hit.kinds == [CitationKind.TRANSCRIPTION]
    whole = cite_json(output, [JsonCitation(CitationKind.TRANSCRIPTION, "/blocks", [region])])
    assert len(whole) == 2  # everything inside a cited value is covered by it: only the id is left


def test_citing_json_by_pointer_refuses_what_isnt_there(bond: Bond):
    from bond.importers import JsonCitation, cite_json

    with pytest.raises(OutputError, match="not JSON"):
        cite_json(b"not json", [])
    with pytest.raises(OutputError, match="nothing at '/missing'"):
        cite_json(b'{"a": "b"}', [JsonCitation(CitationKind.UNSOURCED, "/missing")])
    with pytest.raises(OutputError, match="nothing at '/b'"):
        cite_json(b'{"a": "b"}', [JsonCitation(CitationKind.ASSESSMENT, "/a", ["/b"])])
    with pytest.raises(OutputError, match="isn't a JSON Pointer"):
        cite_json(b'{"a": "b"}', [JsonCitation(CitationKind.UNSOURCED, "a")])
