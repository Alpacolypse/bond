import json

import pytest

from bond import (
    ALLOW_UNCOVERED_CONTENT,
    Citation,
    CitationKind,
    ContentRef,
    DraftRef,
    Format,
    JsonLocator,
    PdfLocator,
    TextLocator,
    WholeVersionLocator,
    inspection,
)
from bond.importers.reducto import import_parse
from bond.models import SourceChainStatus, StoredCitation
from case_001 import CITATIONS, SUMMARY, build_citations, claim_locator, ingest, leaves
from conftest import FIXTURES


async def supported(bond, phrase, **scope):
    """The matches of phrase whose support reaches declared sources (an OCR parse also holds unsourced copies)."""
    return [h for h in await bond.search_text(phrase, **scope) if (await bond.check_source_chains(h.content_ref)).status is SourceChainStatus.COMPLETE]


def kinds_at(trace, node):
    return sorted(e.citation.kind.value for e in trace.edges_at(node))


async def test_every_summary_claim_traces_to_a_pdf_region_or_source(bond, case):
    result = await bond.write_version(
        SUMMARY.encode(),
        await build_citations(bond, case),
        format=Format.MARKDOWN,
        document_name="summary",
    )
    for spec in CITATIONS:
        assert isinstance(spec.subject, str)
        trace = await bond.trace_provenance(ContentRef(result, claim_locator(SUMMARY, spec.subject)))
        assert trace.edges_at(trace.root), spec.subject
        if spec.kind is CitationKind.UNSOURCED:  # a heading the writer made up: a root, declared as such
            assert kinds_at(trace, trace.root) == ["unsourced"] and leaves(trace) == [trace.root]
            continue
        for leaf in leaves(trace):
            assert kinds_at(trace, leaf) == ["source"]
            if leaf.version_id == case["pdf"]:
                assert isinstance(leaf.locator, PdfLocator)
            else:
                assert leaf.version_id == case["policy"]
        # Claims citing the fax resolve to a bounding box on a page.
        if any(s.document == "fax" for s in spec.evidence_refs):
            assert any(isinstance(leaf.locator, PdfLocator) for leaf in leaves(trace))


async def test_trace_follows_overlap(bond, case):
    result = await bond.write_version(
        SUMMARY.encode(),
        await build_citations(bond, case),
        format=Format.MARKDOWN,
        document_name="summary",
    )
    item = claim_locator(
        SUMMARY,
        'The tenant reports a "progressive ceiling leak in the bathroom" with mold spreading over the wall behind the toilet.',
    )
    trace = await bond.trace_provenance(ContentRef(result, item))
    # The list item is claimed by a paraphrase and, inside it, by a quote.
    assert kinds_at(trace, trace.root) == ["paraphrase", "quote"]
    hops = [s for e in trace.edges_at(trace.root) for s in e.citation.evidence_refs]
    assert all(n.version_id == case["fax"] and kinds_at(trace, n) == ["transcription"] for n in hops)

    # A whole-document reference picks up every citation.
    whole = await bond.trace_provenance(ContentRef(result, WholeVersionLocator()))
    assert len(whole.edges_at(whole.root)) == len(CITATIONS)


async def test_uncited_regions_and_sources_are_roots(bond, case):
    title = "Intake summary: Jordan Avery"
    specs = [c for c in CITATIONS if c.subject != title]
    result = await bond.write_version(
        SUMMARY.encode(),
        await build_citations(bond, case, specs=specs),
        format=Format.MARKDOWN,
        policy=ALLOW_UNCOVERED_CONTENT,
        document_name="summary",
    )
    gap = ContentRef(result, claim_locator(SUMMARY, title))
    assert (await bond.get_citation_coverage(ContentRef(result, WholeVersionLocator()))).uncovered == (gap,)
    trace = await bond.trace_provenance(gap)
    assert trace.nodes == [gap] and trace.edges == []

    # An ingested file ends the chain with its whole-version source edge.
    trace = await bond.trace_provenance(ContentRef(case["policy"], TextLocator(0, 10)))
    [edge] = trace.edges
    assert edge.node == trace.root and edge.citation.kind is CitationKind.SOURCE and edge.citation.evidence_refs == []


async def test_max_depth(bond, case):
    result = await bond.write_version(
        SUMMARY.encode(),
        await build_citations(bond, case),
        format=Format.MARKDOWN,
        document_name="summary",
    )
    ref = ContentRef(result, claim_locator(SUMMARY, "No significant damage to other rooms."))
    full = await bond.trace_provenance(ref)
    assert [e.citation.kind for e in full.edges] == [CitationKind.QUOTE, CitationKind.TRANSCRIPTION, CitationKind.SOURCE]
    one = await bond.trace_provenance(ref, max_depth=1)
    assert len(one.nodes) == 2 and len(one.edges) == 1  # the fax node is reached, but not followed
    zero = await bond.trace_provenance(ref, max_depth=0)
    assert zero.nodes == [ref] and zero.edges == []
    with pytest.raises(ValueError, match="ends past the document"):
        await bond.trace_provenance(ContentRef(result, TextLocator(0, 10_000)))


async def test_shared_supports_are_one_node(bond, case):
    content = "One. Two."
    one = (await supported(bond, "Active drip from the bathroom ceiling light fixture.",
                    within=ContentRef(case["fax"], WholeVersionLocator())))[0].content_ref
    assert isinstance(one.locator, JsonLocator)
    whole = ContentRef(one.version_id, JsonLocator(one.locator.position_path))
    v = (await bond.write_version(content.encode(), [
        Citation(CitationKind.PARAPHRASE, TextLocator(0, 4), [whole]),
        Citation(CitationKind.PARAPHRASE, TextLocator(5, 9), [whole]),
    ], format=Format.MARKDOWN, document_name="twice"))
    trace = await bond.trace_provenance(ContentRef(v, WholeVersionLocator()))
    assert len(trace.nodes) == len(set(trace.nodes)) and trace.nodes[0] == trace.root
    # Both citations rest on the same fax value; it is one node, followed once.
    [a, b] = trace.edges_at(trace.root)
    assert a.citation.evidence_refs == b.citation.evidence_refs == [whole]
    assert kinds_at(trace, whole) == ["transcription"]
    assert sum(e.node == whole for e in trace.edges) == 1


async def test_self_supports(bond, case):
    content = "Finding. Conclusion."
    [hit] = await supported(bond, "No significant damage to other rooms.", within=ContentRef(case["fax"], WholeVersionLocator()))
    v = (await bond.write_version(content.encode(), [
        Citation(CitationKind.PARAPHRASE, TextLocator(0, 8), [hit.content_ref]),
        Citation(CitationKind.PARAPHRASE, TextLocator(9, 20), [DraftRef(TextLocator(0, 8))]),
    ], format=Format.MARKDOWN, policy=ALLOW_UNCOVERED_CONTENT, document_name="self"))
    trace = await bond.trace_provenance(ContentRef(v, TextLocator(9, 20)))
    [first] = trace.edges_at(trace.root)
    [finding] = first.citation.evidence_refs
    assert finding == ContentRef(v, TextLocator(0, 8)) and kinds_at(trace, finding) == ["paraphrase"]


async def test_summary_of_a_summary_resolves_to_the_page(bond, case):
    await bond.write_version(SUMMARY.encode(), await build_citations(bond, case), format=Format.MARKDOWN, document_name="summary")
    second = "Inspection: active drip from the bathroom ceiling."
    [hit] = await bond.search_text("Active drip from the bathroom ceiling light fixture.", document_names=["summary"])
    result = await bond.write_version(second.encode(), [
        Citation(CitationKind.PARAPHRASE, TextLocator(0, len(second)), [hit.content_ref])
    ], format=Format.MARKDOWN, document_name="brief")
    [leaf] = leaves(await bond.trace_provenance(ContentRef(result, TextLocator(0, len(second)))))
    assert leaf.version_id == case["pdf"]
    assert isinstance(leaf.locator, PdfLocator) and leaf.locator.page == 1


# --- importer -------------------------------------------------------------------


async def test_every_text_block_of_the_ocr_output_cites_a_region(bond, case):
    text = await bond.read_text(ContentRef(case["fax"], WholeVersionLocator()))
    assert text is not None
    ocr = json.loads(text)
    blocks = {
        f"/result/chunks/{ci}/blocks/{bi}/content": block
        for ci, chunk in enumerate(ocr["result"]["chunks"])
        for bi, block in enumerate(chunk["blocks"])
    }
    citations = await bond.list_citations(case["fax"])
    cited = {await inspection.pointer(bond, ContentRef(case["fax"], c.subject)): c for c in citations if c.kind is CitationKind.TRANSCRIPTION}
    assert set(cited) == set(blocks)
    for pointer, c in cited.items():
        [support] = c.evidence_refs
        assert support.version_id == case["pdf"] and isinstance(support.locator, PdfLocator)
        bbox = blocks[pointer]["bbox"]
        assert support.locator.page == bbox["page"] - 1
        assert support.locator.bbox[0] == bbox["left"]


async def test_each_vendor_field_of_the_ocr_output_is_cited_as_what_it_is(bond, case):
    by_kind: dict[CitationKind, dict[str, StoredCitation]] = {}
    for c in await bond.list_citations(case["fax"]):
        by_kind.setdefault(c.kind, {})[await inspection.pointer(bond, ContentRef(case["fax"], c.subject))] = c
    block = "/result/chunks/0/blocks/0"
    # type labels the same region the content was read from.
    label = by_kind[CitationKind.CLASSIFICATION][f"{block}/type"]
    assert label.evidence_refs == by_kind[CitationKind.TRANSCRIPTION][f"{block}/content"].evidence_refs
    unsourced = by_kind[CitationKind.UNSOURCED]
    assert {"/job_id", "/usage", "/result/type", "/result/chunks/0/content", f"{block}/bbox"} <= set(unsourced)
    assert not any("/blocks/" in p and p.endswith(("/content", "/type", "/confidence")) for p in unsourced)
    assert all(c.evidence_refs == [] for c in unsourced.values())
    assert (await bond.get_citation_coverage(ContentRef(case["fax"], WholeVersionLocator()))).uncovered == ()
    # An unsourced leaf traces to an edge with no supports: it rests on nothing.
    [edge] = (await bond.trace_provenance(await inspection.locate_pointer(bond, case["fax"], "/result/chunks/0/blocks/0/bbox/top"))).edges
    assert edge.citation.kind is CitationKind.UNSOURCED and edge.citation.evidence_refs == []


async def test_confidence_traces_through_the_transcribed_text_to_the_page(bond, case):
    block = "/result/chunks/0/blocks/0"
    trace = await bond.trace_provenance(await inspection.locate_pointer(bond, case["fax"], f"{block}/confidence"))
    [edge] = trace.edges_at(trace.root)
    assert edge.citation.kind is CitationKind.ASSESSMENT
    # The assessment rests on the text the transcriber read, which the transcription cites on the page.
    [judged] = edge.citation.evidence_refs
    assert judged == await inspection.locate_pointer(bond, case["fax"], f"{block}/content")
    assert await bond.read_text(judged) == "FAX COVER SHEET"  # the fax's first block, as OCR read it
    [transcription] = trace.edges_at(judged)
    assert transcription.citation.kind is CitationKind.TRANSCRIPTION
    assert ContentRef(case["fax"], transcription.citation.subject) == await inspection.locate_pointer(bond, case["fax"], f"{block}/content")
    [page] = transcription.citation.evidence_refs
    assert page.version_id == case["pdf"] and kinds_at(trace, page) == ["source"]


async def test_ocr_output_is_stored_byte_for_byte(bond, case):
    assert await bond.read_text(ContentRef(case["fax"], WholeVersionLocator())) == (FIXTURES / "fax_case_001.reducto.json").read_text(encoding="utf-8")
    # Re-importing is idempotent.
    again = await import_parse(bond, case["pdf"], (FIXTURES / "fax_case_001.reducto.json").read_bytes(),
                                 "fax_case_001.reducto")
    assert again == case["fax"]


async def test_reimporting_new_ocr_output_on_a_log_keeps_the_old_one(log):
    bond, case = log, await ingest(log)
    ocr = json.loads((FIXTURES / "fax_case_001.reducto.json").read_text(encoding="utf-8"))
    ocr["job_id"] = "synthetic-0002"
    other = await import_parse(bond, case["pdf"], json.dumps(ocr, indent=2, ensure_ascii=False).encode(),
                                 "fax_case_001.reducto")
    assert other != case["fax"]
    # A host with no filing lists both: each is its own version, and both are searched and traceable.
    assert len(await supported(bond, "Active drip")) == 2
    assert len(await supported(bond, "Active drip", within=ContentRef(case["fax"], WholeVersionLocator()))) == 1
    assert isinstance((await bond.list_citations(other))[0].subject, JsonLocator)


async def test_transcriptions_of_one_pdf_under_different_names_coexist(bond, case):
    ocr = json.loads((FIXTURES / "fax_case_001.reducto.json").read_text(encoding="utf-8"))
    ocr["job_id"] = "synthetic-0002"
    await import_parse(bond, case["pdf"], json.dumps(ocr, indent=2, ensure_ascii=False).encode(),
                         "fax_case_001_rerun.reducto")
    assert len(await bond.list_transcription_versions(case["pdf"])) == 2  # found by what they cite, never by name
    assert len(await supported(bond, "Active drip")) == 2


async def test_a_trace_limit_keeps_the_nearest_and_says_so(bond, case):
    trace = await bond.trace_provenance(ContentRef(case["fax"], WholeVersionLocator()), max_references=2)
    assert not trace.traversal_complete and len(trace.nodes) == 2
    everything = await bond.trace_provenance(ContentRef(case["fax"], WholeVersionLocator()))
    assert everything.traversal_complete and trace.nodes == everything.nodes[:2]


async def test_a_trace_carries_the_support_check_of_the_same_walk(bond, case):
    result = await bond.write_version(
        SUMMARY.encode(),
        await build_citations(bond, case),
        format=Format.MARKDOWN,
        document_name="summary",
    )
    ref = ContentRef(result, claim_locator(SUMMARY, "No significant damage to other rooms."))
    for kwargs in ({}, {"max_depth": 0}, {"max_depth": 1}, {"max_references": 2}):
        assert (await bond.trace_provenance(ref, **kwargs)).source_chains == await bond.check_source_chains(ref, **kwargs)
    bounded = await bond.trace_provenance(ref, max_references=2)
    assert len(bounded.nodes) == 2 and not bounded.traversal_complete
