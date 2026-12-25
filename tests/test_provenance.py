"""The public guarantee: direct declarations, structural checks, and application trust are distinct."""

import json

import pytest

from bond import (
    ALLOW_UNCOVERED_CONTENT,
    Citation,
    ContentRef,
    DraftRef,
    Format,
    JsonLocator,
    SourceChainStatus,
    TextLocator,
    WholeVersionLocator,
    inspection,
)
from bond import (
    CitationKind as K,
)
from bond.authoring import AuthoringTools, SourceChainIssue
from bond.locators import Locator, TableLocator
from bond.models import SourceChainReason
from bond.parsers.base import Malformed, ParsedDoc
from bond.parsers.markdown import MarkdownDoc
from bond.parsers.table import CsvDoc
from conftest import ingest, json_doc, local, refused, written


def table(text: str) -> CsvDoc:
    doc = CsvDoc.parse(text, ",")
    assert not isinstance(doc, Malformed), doc
    return doc


async def test_search_reports_support_for_the_entire_match_and_the_passage(bond):
    await ingest(bond, "source", b"Known fact.")
    tools = AuthoringTools(bond)
    [source] = await tools.search_text("Known fact.")
    written(await tools.write_document("mixed", f'<bond:cite kind="quote" from="{source.citation_handle}">Known fact.</bond:cite> '
                        '<bond:cite kind="unsourced">Unsubstantiated assertion.</bond:cite>'))
    text = "Known fact. Unsubstantiated assertion."
    [hit] = await tools.search_text(text, document_name="mixed")
    assert hit.source_chain_status is SourceChainStatus.PARTIAL
    assert hit.kinds == [K.QUOTE, K.UNSOURCED]
    assert (await bond.get_citation_coverage(ContentRef(await bond.resolve_version_id("mixed"), TextLocator(0, len(text))))).uncovered == ()
    assert (await tools.trace_provenance(hit.citation_handle)).status is SourceChainStatus.PARTIAL
    [safe] = await tools.search_text("Known fact.", document_name="mixed")
    assert safe.source_chain_status is SourceChainStatus.COMPLETE
    assert (await tools.trace_provenance(safe.citation_handle)).status is SourceChainStatus.COMPLETE
    assert safe.passage_handle == hit.citation_handle
    assert (await tools.trace_provenance(safe.passage_handle)).status is SourceChainStatus.PARTIAL

    # Quoting that whole span is structurally valid; ancestry still exposes the unsourced assertion.
    written(await tools.write_document("copy", f'<bond:cite kind="quote" from="{hit.citation_handle}">{text}</bond:cite>'))
    assert await bond.verify_provenance(await bond.resolve_version_id("copy")) == []
    [copy] = await tools.search_text(text, document_name="copy")
    assert copy.source_chain_status is SourceChainStatus.INCOMPLETE
    why = await tools.trace_provenance(copy.citation_handle)
    # The one shortfall is the assertion, in the document the quote copied it from.
    unsourced = hit.citation_handle.split("@")[0] + f"@{text.index('Unsubstantiated')}-{len(text)}"
    assert why.status is SourceChainStatus.INCOMPLETE and why.issues == [SourceChainIssue(SourceChainReason.UNSOURCED, unsourced)]
    assert not why.truncated and why.unreachable == []
    assert any(link.kind is K.UNSOURCED for s in why.spans for link in s.citations)


async def test_several_citations_jointly_cover_a_match(bond):
    source = (await ingest(bond, "source", b"alpha beta"))
    result = await bond.write_version(b"alpha beta", [
        Citation(K.QUOTE, TextLocator(0, 5), [ContentRef(source, TextLocator(0, 5))]),
        Citation(K.QUOTE, TextLocator(6, 10), [ContentRef(source, TextLocator(6, 10))]),
    ], format=Format.MARKDOWN, document_name="joined")
    [hit] = await bond.search_text("alpha beta", document_names=["joined"])
    assert (await bond.check_source_chains(hit.content_ref)).status is SourceChainStatus.COMPLETE
    assert hit.citation_coverage == await bond.get_citation_coverage(ContentRef(result, TextLocator(0, 10)))
    assert hit.citation_coverage.uncovered == ()


async def test_partial_words_and_overlapping_declarations_remain_visible(bond):
    result = await bond.write_version(b"alpha", [
        Citation(K.SOURCE, TextLocator(0, 2), []),
        Citation(K.UNSOURCED, TextLocator(0, 5), []),
    ], format=Format.MARKDOWN, document_name="mixed")
    p = await bond.get_citation_coverage(ContentRef(result, TextLocator(0, 5)))
    assert p.uncovered == ()
    assert [await bond.read_text(ContentRef(result, c.subject)) for c in p.citations if c.kind is K.UNSOURCED] == ["alpha"]
    [whole] = await bond.search_text("alpha")
    assert (await bond.check_source_chains(whole.content_ref)).status is SourceChainStatus.INCOMPLETE
    # The overlapping unsourced declaration is retained even where source also covers the span.
    [covered] = await bond.search_text("al")
    assert (await bond.check_source_chains(covered.content_ref)).status is SourceChainStatus.INCOMPLETE
    assert covered.kinds == {K.SOURCE, K.UNSOURCED}


@pytest.mark.parametrize("fmt, data, full, left, right", [
    (Format.MARKDOWN, b"alpha beta", TextLocator(0, 10), TextLocator(0, 5), TextLocator(6, 10)),
    (Format.JSON, b'{"x":"alpha beta"}', JsonLocator((0,)), JsonLocator((0,), (0, 5)), JsonLocator((0,), (6, 10))),
    (Format.CSV, b"alpha beta", TableLocator(0, 0), TableLocator(0, 0, (0, 5)), TableLocator(0, 0, (6, 10))),
    (Format.TSV, b"alpha beta", TableLocator(0, 0), TableLocator(0, 0, (0, 5)), TableLocator(0, 0, (6, 10))),
])
async def test_gap_scopes_are_exact_across_text_formats(bond, fmt, data, full, left, right):
    result = await bond.write_version(data, [Citation(K.SOURCE, left, [])], format=fmt, policy=ALLOW_UNCOVERED_CONTENT, document_name="partial")
    p = await bond.get_citation_coverage(ContentRef(result, full))
    assert [await bond.read_text(r) for r in p.uncovered] == ["beta"]
    assert (await bond.get_citation_coverage(ContentRef(result, left))).uncovered == ()
    assert (await bond.get_citation_coverage(ContentRef(result, right))).uncovered == (ContentRef(result, right),)


@pytest.mark.parametrize("doc, whole, scope", [
    (MarkdownDoc("! unknown"), TextLocator(0, 9), TextLocator(0, 1)),
    (json_doc('{"x":"! unknown"}'), JsonLocator((0,)), JsonLocator((0,), (0, 1))),
    (table("! unknown"), TableLocator(0, 0), TableLocator(0, 0, (0, 1))),
])
async def test_scoping_a_gap_to_punctuation_does_not_report_words_outside_it(doc: ParsedDoc, whole: Locator, scope: Locator):
    assert doc.gaps([]) == [whole]  # the enclosing gap contains words
    assert doc.gaps([], within=scope) == []


async def test_json_ancestor_coverage_and_scoped_scalar_gaps(bond):
    data = json.dumps({"covered": {"text": "alpha", "number": 42}, "other": ["beta", False, None]}).encode()
    version = (await bond.write_version(
        data,
        [Citation(K.SOURCE, JsonLocator((0,)), [])],
        format=Format.JSON,
        policy=ALLOW_UNCOVERED_CONTENT,
        document_name="json",
    ))
    assert (await bond.get_citation_coverage(ContentRef(version, JsonLocator((0,))))).uncovered == ()
    p = await bond.get_citation_coverage(ContentRef(version, JsonLocator((1,))))
    assert [await bond.read_text(r) for r in p.uncovered] == ["beta", "false"]
    assert (await bond.get_citation_coverage(ContentRef(version, JsonLocator((1, 0), (1, 3))))).uncovered == (
        ContentRef(version, JsonLocator((1, 0), (1, 3))),)


async def test_table_row_column_and_partial_cell_coverage_combine(bond):
    data = b"a,b\nc,delta\n"
    version = (await bond.write_version(data, [
        Citation(K.SOURCE, TableLocator(row=0), []),
        Citation(K.SOURCE, TableLocator(column=0), []),
        Citation(K.SOURCE, TableLocator(1, 1, (0, 2)), []),
    ], format=Format.CSV, policy=ALLOW_UNCOVERED_CONTENT, document_name="table"))
    assert (await bond.get_citation_coverage(ContentRef(version, TableLocator(row=0)))).uncovered == ()
    assert (await bond.get_citation_coverage(ContentRef(version, TableLocator(column=0)))).uncovered == ()
    p = await bond.get_citation_coverage(ContentRef(version, TableLocator(column=1)))
    assert p.uncovered == (ContentRef(version, TableLocator(1, 1, (2, 5))),)


async def test_structural_validation_does_not_establish_semantic_support(bond):
    await ingest(bond, "contract", b"The contract expires on 30 June.")
    tools = AuthoringTools(bond)
    [source] = await tools.search_text("The contract expires on 30 June.")
    subject = "The contract never expires."
    written(await tools.write_document(
        "contradiction",
        f'<bond:cite kind="paraphrase" from="{source.citation_handle}">{subject}</bond:cite>',
    ))
    assert await bond.verify_provenance(await bond.resolve_version_id("contradiction")) == []
    [mismatch] = refused(await tools.write_document(
        "bad-quote",
        f'<bond:cite kind="quote" from="{source.citation_handle}">{subject}</bond:cite>',
    ))
    assert "does not match" in mismatch


async def test_strict_requires_declarations_not_external_evidence(bond):
    tools = AuthoringTools(bond)
    out = written(await tools.write_document("draft", '<bond:cite kind="unsourced">An unsupported assertion.</bond:cite>'))
    assert await bond.verify_provenance(await bond.resolve_version_id("draft")) == []
    assert out.source_chain_status is SourceChainStatus.INCOMPLETE
    [hit] = await tools.search_text("unsupported assertion")
    assert hit.source_chain_status is SourceChainStatus.INCOMPLETE and hit.kinds == [K.UNSOURCED]
    assert (await tools.trace_provenance(hit.citation_handle)).status is SourceChainStatus.INCOMPLETE


async def test_citation_changes_change_identity_even_when_bytes_match(bond):
    source = (await ingest(bond, "source", b"alpha"))
    support = ContentRef(source, TextLocator(0, 5))
    a = await bond.write_version(b"alpha", [Citation(K.QUOTE, TextLocator(0, 5), [support])], format=Format.MARKDOWN, document_name="a")
    b = await bond.write_version(
        b"alpha",
        [Citation(K.PARAPHRASE, TextLocator(0, 5), [support])],
        format=Format.MARKDOWN,
        document_name="b",
    )
    assert a != b
    assert (await inspection.get_version(bond, a)).content_hash == (await inspection.get_version(bond, b)).content_hash


async def test_trace_reports_gaps_inside_partly_cited_ancestry_and_honest_limits(bond):
    partial = await bond.write_version(b"Known. Unknown.", [
        Citation(K.SOURCE, TextLocator(0, 6), []),
    ], format=Format.MARKDOWN, policy=ALLOW_UNCOVERED_CONTENT, document_name="partial")
    tools = AuthoringTools(bond)
    [hit] = await tools.search_text("Known. Unknown.")
    written(await tools.write_document("summary", f'<bond:cite kind="paraphrase" from="{hit.citation_handle}">A conclusion.</bond:cite>'))
    [summary] = await tools.search_text("A conclusion.")
    why = await tools.trace_provenance(summary.citation_handle)
    assert not why.truncated and why.unreachable == []
    partial_node = next(s for s in why.spans if s.document_names == ["partial"])
    assert partial_node.uncovered == [partial_node.citation_handle.split("@")[0] + "@7-15"]  # "Unknown."
    bounded = await tools.trace_provenance(summary.citation_handle, max_display_spans=1)
    assert bounded.truncated and bounded.unreachable == []
    assert not (await bond.trace_provenance(ContentRef(await bond.resolve_version_id("summary"), WholeVersionLocator()), max_depth=0)).traversal_complete
    assert (await bond.trace_provenance(ContentRef(partial, TextLocator(7, 15)), max_depth=0)).traversal_complete


async def test_linked_unsourced_material_stays_unsourced(bond, tmp_path):
    source = local(tmp_path / "external")
    written(await AuthoringTools(source).write_document("draft", '<bond:cite kind="unsourced">Unsupported assertion.</bond:cite>'))
    bond.set_readable_workspaces([source])
    tools = AuthoringTools(bond)
    [hit] = await tools.search_text("Unsupported assertion.")
    assert (hit.workspace, hit.document_names, hit.source_chain_status) == ("external", ["draft"], SourceChainStatus.INCOMPLETE)
    assert (await bond.list_citations(await source.resolve_version_id("draft")))[0].kind is K.UNSOURCED
    assert await bond.list_documents() == []  # nothing was copied


async def test_trace_distinguishes_unreachable_from_truncated(bond, tmp_path):
    source = local(tmp_path / "external")
    library = local(tmp_path / "library")
    root = (await ingest(source, "root", b"Root fact."))
    library.set_readable_workspaces([source])
    await library.write_version(
        b"Root fact.",
        [Citation(K.QUOTE, TextLocator(0, 10), [ContentRef(root, TextLocator(0, 10))])],
        format=Format.MARKDOWN,
        document_name="derived",
    )
    library.set_readable_workspaces([])  # the library stops linking to what derived rests on
    bond.set_readable_workspaces([library])
    tools = AuthoringTools(bond)
    [hit] = await tools.search_text("Root fact.")
    assert hit.source_chain_status is SourceChainStatus.UNRESOLVED and hit.workspace == "library"
    why = await tools.trace_provenance(hit.citation_handle)
    assert why.status is SourceChainStatus.UNRESOLVED and not why.truncated and why.unreachable == [root]
    assert why.spans[-1].citation_handle == root and why.spans[-1].citations == [] and why.spans[-1].unreachable
    library.set_readable_workspaces([source])
    again = await tools.trace_provenance(hit.citation_handle)
    assert again.status is SourceChainStatus.COMPLETE and again.unreachable == []
    assert [g.workspace for g in again.spans] == ["library", "external"]


async def test_trace_detects_unsourced_self_support(bond):
    version = (await bond.write_version(b"guess result", [
        Citation(K.UNSOURCED, TextLocator(0, 5), []),
        Citation(K.PARAPHRASE, TextLocator(6, 12), [DraftRef(TextLocator(0, 5))]),
    ], format=Format.MARKDOWN, document_name="self"))
    tools = AuthoringTools(bond)
    [hit] = await tools.search_text("result")
    assert hit.source_chain_status is SourceChainStatus.INCOMPLETE
    why = await tools.trace_provenance(hit.citation_handle)
    assert not why.truncated and why.status is SourceChainStatus.INCOMPLETE
    assert why.spans[-1].uncovered == []
    assert any(link.kind is K.UNSOURCED for link in why.spans[-1].citations)
    assert await bond.verify_provenance(version) == []


async def test_search_annotates_every_match_rather_than_filtering(bond):
    tools = AuthoringTools(bond)
    written(await tools.write_document("first", '<bond:cite kind="unsourced">Repeated phrase.</bond:cite>'))
    await ingest(bond, "second", b"Repeated phrase.")
    hits = await tools.search_text("Repeated phrase.")
    assert [(h.document_names, h.source_chain_status) for h in hits] == [
        (["first"], SourceChainStatus.INCOMPLETE), (["second"], SourceChainStatus.COMPLETE)]
    assert len(await tools.search_text("Repeated phrase.", max_results_per_phrase_per_workspace=1)) == 1


async def test_invalid_agent_query_limits_are_repairable_errors(bond):
    from bond.authoring import ToolError

    await ingest(bond, "source", b"Source.")
    tools = AuthoringTools(bond)
    [hit] = await tools.search_text("Source.")
    with pytest.raises(ToolError, match="must be at least 1"):
        await tools.trace_provenance(hit.citation_handle, max_display_spans=0)
    with pytest.raises(ToolError, match="must be at least 1"):
        await tools.search_text("Source.", max_results_per_phrase_per_workspace=0)
