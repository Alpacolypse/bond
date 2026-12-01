"""The public guarantee: direct declarations, structural checks, and application trust are distinct."""

import json

import pytest

from bond import (
    ALLOW_GAPS,
    Citation,
    Format,
    JsonLocator,
    Ref,
    SelfRef,
    SupportStatus,
    TextLocator,
    VersionLocator,
    details,
)
from bond import (
    CitationKind as K,
)
from bond.authoring import Shortfall, Tools
from bond.locators import CsvLocator, Locator
from bond.models import SupportReason
from bond.parsers import CsvDoc, Malformed, MarkdownDoc, ParsedDoc
from conftest import ingest, json_doc, local, refused, written


async def head(bond, document):
    return (await bond.document(document)).ref


def table(text: str) -> CsvDoc:
    doc = CsvDoc.parse(text, ",")
    assert not isinstance(doc, Malformed), doc
    return doc


async def test_search_reports_support_for_the_entire_match_and_the_passage(bond):
    await ingest(bond, "source", b"Known fact.")
    tools = Tools(bond)
    [source] = await tools.search("Known fact.")
    written(await tools.write("mixed", f'<bond:cite kind="quote" from="{source.handle}">Known fact.</bond:cite> '
                        '<bond:cite kind="unsourced">Unsubstantiated assertion.</bond:cite>'))
    text = "Known fact. Unsubstantiated assertion."
    [hit] = await tools.search(text, document="mixed")
    assert hit.support is SupportStatus.PARTIALLY_SUPPORTED
    assert hit.kinds == [K.QUOTE, K.UNSOURCED]
    assert (await bond.declarations(Ref(await head(bond, "mixed"), TextLocator(0, len(text))))).undeclared == ()
    assert (await tools.trace(hit.handle)).status is SupportStatus.PARTIALLY_SUPPORTED
    [safe] = await tools.search("Known fact.", document="mixed")
    assert safe.support is SupportStatus.SUPPORTED
    assert (await tools.trace(safe.handle)).status is SupportStatus.SUPPORTED
    assert safe.passage == hit.handle
    assert (await tools.trace(safe.passage)).status is SupportStatus.PARTIALLY_SUPPORTED

    # Quoting that whole span is structurally valid; ancestry still exposes the unsourced assertion.
    written(await tools.write("copy", f'<bond:cite kind="quote" from="{hit.handle}">{text}</bond:cite>'))
    assert await bond.verify(await head(bond, "copy")) == []
    [copy] = await tools.search(text, document="copy")
    assert copy.support is SupportStatus.UNSUPPORTED
    why = await tools.trace(copy.handle)
    # The one shortfall is the assertion, in the document the quote copied it from.
    unsourced = hit.handle.split("@")[0] + f"@{text.index('Unsubstantiated')}-{len(text)}"
    assert why.status is SupportStatus.UNSUPPORTED and why.issues == [Shortfall(SupportReason.UNSOURCED, unsourced)]
    assert not why.truncated and why.unreachable == []
    assert any(link.kind is K.UNSOURCED for s in why.spans for link in s.rests_on)


async def test_several_citations_jointly_cover_a_match(bond):
    source = (await ingest(bond, "source", b"alpha beta")).version
    result = await bond.write_document(
        "joined",
        b"alpha beta",
        [
        Citation(K.QUOTE, TextLocator(0, 5), [Ref(source, TextLocator(0, 5))]),
        Citation(K.QUOTE, TextLocator(6, 10), [Ref(source, TextLocator(6, 10))]),
    ],
        format=Format.MARKDOWN,
    )
    [hit] = await bond.search("alpha beta", documents=["joined"])
    assert (await bond.check_support(hit.ref)).status is SupportStatus.SUPPORTED
    assert hit.declarations == await bond.declarations(Ref(result.version, TextLocator(0, 10)))
    assert hit.declarations.undeclared == ()


async def test_partial_words_and_overlapping_declarations_remain_visible(bond):
    result = await bond.write_document(
        "mixed",
        b"alpha",
        [
        Citation(K.SOURCE, TextLocator(0, 2), []),
        Citation(K.UNSOURCED, TextLocator(0, 5), []),
    ],
        format=Format.MARKDOWN,
    )
    p = await bond.declarations(Ref(result.version, TextLocator(0, 5)))
    assert p.undeclared == ()
    assert [await bond.text(Ref(result.version, c.claim)) for c in p.citations if c.kind is K.UNSOURCED] == ["alpha"]
    [whole] = await bond.search("alpha")
    assert (await bond.check_support(whole.ref)).status is SupportStatus.UNSUPPORTED
    # The overlapping unsourced declaration is retained even where source also covers the span.
    [covered] = await bond.search("al")
    assert (await bond.check_support(covered.ref)).status is SupportStatus.UNSUPPORTED
    assert covered.kinds == {K.SOURCE, K.UNSOURCED}


@pytest.mark.parametrize("fmt, data, full, left, right", [
    (Format.MARKDOWN, b"alpha beta", TextLocator(0, 10), TextLocator(0, 5), TextLocator(6, 10)),
    (Format.JSON, b'{"x":"alpha beta"}', JsonLocator((0,)), JsonLocator((0,), (0, 5)), JsonLocator((0,), (6, 10))),
    (Format.CSV, b"alpha beta", CsvLocator(0, 0), CsvLocator(0, 0, (0, 5)), CsvLocator(0, 0, (6, 10))),
    (Format.TSV, b"alpha beta", CsvLocator(0, 0), CsvLocator(0, 0, (0, 5)), CsvLocator(0, 0, (6, 10))),
])
async def test_gap_scopes_are_exact_across_text_formats(bond, fmt, data, full, left, right):
    result = await bond.write_document("partial", data, [Citation(K.SOURCE, left, [])], format=fmt, policy=ALLOW_GAPS)
    p = await bond.declarations(Ref(result.version, full))
    assert [await bond.text(r) for r in p.undeclared] == ["beta"]
    assert (await bond.declarations(Ref(result.version, left))).undeclared == ()
    assert (await bond.declarations(Ref(result.version, right))).undeclared == (Ref(result.version, right),)


@pytest.mark.parametrize("doc, whole, scope", [
    (MarkdownDoc("! unknown"), TextLocator(0, 9), TextLocator(0, 1)),
    (json_doc('{"x":"! unknown"}'), JsonLocator((0,)), JsonLocator((0,), (0, 1))),
    (table("! unknown"), CsvLocator(0, 0), CsvLocator(0, 0, (0, 1))),
])
async def test_scoping_a_gap_to_punctuation_does_not_report_words_outside_it(doc: ParsedDoc, whole: Locator, scope: Locator):
    assert doc.gaps([]) == [whole]  # the enclosing gap contains words
    assert doc.gaps([], within=scope) == []


async def test_json_ancestor_coverage_and_scoped_scalar_gaps(bond):
    data = json.dumps({"covered": {"text": "alpha", "number": 42}, "other": ["beta", False, None]}).encode()
    version = (await bond.write_document(
        "json",
        data,
        [Citation(K.SOURCE, JsonLocator((0,)), [])],
        format=Format.JSON,
        policy=ALLOW_GAPS,
    )).version
    assert (await bond.declarations(Ref(version, JsonLocator((0,))))).undeclared == ()
    p = await bond.declarations(Ref(version, JsonLocator((1,))))
    assert [await bond.text(r) for r in p.undeclared] == ["beta", "false"]
    assert (await bond.declarations(Ref(version, JsonLocator((1, 0), (1, 3))))).undeclared == (
        Ref(version, JsonLocator((1, 0), (1, 3))),)


async def test_table_row_column_and_partial_cell_coverage_combine(bond):
    data = b"a,b\nc,delta\n"
    version = (await bond.write_document(
        "table",
        data,
        [
        Citation(K.SOURCE, CsvLocator(row=0), []),
        Citation(K.SOURCE, CsvLocator(column=0), []),
        Citation(K.SOURCE, CsvLocator(1, 1, (0, 2)), []),
    ],
        format=Format.CSV,
        policy=ALLOW_GAPS,
    )).version
    assert (await bond.declarations(Ref(version, CsvLocator(row=0)))).undeclared == ()
    assert (await bond.declarations(Ref(version, CsvLocator(column=0)))).undeclared == ()
    p = await bond.declarations(Ref(version, CsvLocator(column=1)))
    assert p.undeclared == (Ref(version, CsvLocator(1, 1, (2, 5))),)


async def test_structural_validation_does_not_establish_semantic_support(bond):
    await ingest(bond, "contract", b"The contract expires on 30 June.")
    tools = Tools(bond)
    [source] = await tools.search("The contract expires on 30 June.")
    claim = "The contract never expires."
    written(await tools.write("contradiction", f'<bond:cite kind="paraphrase" from="{source.handle}">{claim}</bond:cite>'))
    assert await bond.verify(await head(bond, "contradiction")) == []
    [mismatch] = refused(await tools.write("bad-quote", f'<bond:cite kind="quote" from="{source.handle}">{claim}</bond:cite>'))
    assert "does not match" in mismatch


async def test_strict_requires_declarations_not_external_evidence(bond):
    tools = Tools(bond)
    out = written(await tools.write("draft", '<bond:cite kind="unsourced">An unsupported assertion.</bond:cite>'))
    assert await bond.verify(await head(bond, "draft")) == []
    assert out.support is SupportStatus.UNSUPPORTED
    [hit] = await tools.search("unsupported assertion")
    assert hit.support is SupportStatus.UNSUPPORTED and hit.kinds == [K.UNSOURCED]
    assert (await tools.trace(hit.handle)).status is SupportStatus.UNSUPPORTED


async def test_citation_changes_change_identity_even_when_bytes_match(bond):
    source = (await ingest(bond, "source", b"alpha")).version
    support = Ref(source, TextLocator(0, 5))
    a = await bond.write_document("a", b"alpha", [Citation(K.QUOTE, TextLocator(0, 5), [support])], format=Format.MARKDOWN)
    b = await bond.write_document("b", b"alpha", [Citation(K.PARAPHRASE, TextLocator(0, 5), [support])], format=Format.MARKDOWN)
    assert a.version != b.version
    assert (await details.version(bond, a.version)).content_hash == (await details.version(bond, b.version)).content_hash


async def test_trace_reports_gaps_inside_partly_cited_ancestry_and_honest_limits(bond):
    partial = await bond.write_document(
        "partial",
        b"Known. Unknown.",
        [
        Citation(K.SOURCE, TextLocator(0, 6), []),
    ],
        format=Format.MARKDOWN,
        policy=ALLOW_GAPS,
    )
    tools = Tools(bond)
    [hit] = await tools.search("Known. Unknown.")
    written(await tools.write("summary", f'<bond:cite kind="paraphrase" from="{hit.handle}">A conclusion.</bond:cite>'))
    [summary] = await tools.search("A conclusion.")
    why = await tools.trace(summary.handle)
    assert not why.truncated and why.unreachable == []
    partial_node = next(s for s in why.spans if s.documents == ["partial"])
    assert partial_node.undeclared == [partial_node.handle.split("@")[0] + "@7-15"]  # "Unknown."
    bounded = await tools.trace(summary.handle, limit=1)
    assert bounded.truncated and bounded.unreachable == []
    assert not (await bond.trace(Ref(await head(bond, "summary"), VersionLocator()), max_depth=0)).complete
    assert (await bond.trace(Ref(partial.version, TextLocator(7, 15)), max_depth=0)).complete


async def test_linked_unsourced_material_stays_unsourced(bond, tmp_path):
    source = local(tmp_path / "external")
    written(await Tools(source).write("draft", '<bond:cite kind="unsourced">Unsupported assertion.</bond:cite>'))
    bond.set_links([source])
    tools = Tools(bond)
    [hit] = await tools.search("Unsupported assertion.")
    assert (hit.workspace, hit.documents, hit.support) == ("external", ["draft"], SupportStatus.UNSUPPORTED)
    assert (await bond.citations(await head(source, "draft")))[0].kind is K.UNSOURCED
    assert await bond.documents() == []  # nothing was copied


async def test_trace_distinguishes_unreachable_from_truncated(bond, tmp_path):
    source = local(tmp_path / "external")
    library = local(tmp_path / "library")
    root = (await ingest(source, "root", b"Root fact.")).version
    library.set_links([source])
    await library.write_document("derived", b"Root fact.", [Citation(K.QUOTE, TextLocator(0, 10), [Ref(root, TextLocator(0, 10))])],
                           format=Format.MARKDOWN)
    library.set_links([])  # the library stops linking to what derived rests on
    bond.set_links([library])
    tools = Tools(bond)
    [hit] = await tools.search("Root fact.")
    assert hit.support is SupportStatus.UNKNOWN and hit.workspace == "library"
    why = await tools.trace(hit.handle)
    assert why.status is SupportStatus.UNKNOWN and not why.truncated and why.unreachable == [root]
    assert why.spans[-1].handle == root and why.spans[-1].rests_on == [] and why.spans[-1].unreachable
    library.set_links([source])
    again = await tools.trace(hit.handle)
    assert again.status is SupportStatus.SUPPORTED and again.unreachable == []
    assert [g.workspace for g in again.spans] == ["library", "external"]


async def test_trace_detects_unsourced_self_support(bond):
    version = (await bond.write_document(
        "self",
        b"guess result",
        [
        Citation(K.UNSOURCED, TextLocator(0, 5), []),
        Citation(K.PARAPHRASE, TextLocator(6, 12), [SelfRef(TextLocator(0, 5))]),
    ],
        format=Format.MARKDOWN,
    )).version
    tools = Tools(bond)
    [hit] = await tools.search("result")
    assert hit.support is SupportStatus.UNSUPPORTED
    why = await tools.trace(hit.handle)
    assert not why.truncated and why.status is SupportStatus.UNSUPPORTED
    assert why.spans[-1].undeclared == []
    assert any(link.kind is K.UNSOURCED for link in why.spans[-1].rests_on)
    assert await bond.verify(version) == []


async def test_search_annotates_every_match_rather_than_filtering(bond):
    tools = Tools(bond)
    written(await tools.write("first", '<bond:cite kind="unsourced">Repeated phrase.</bond:cite>'))
    await ingest(bond, "second", b"Repeated phrase.")
    hits = await tools.search("Repeated phrase.")
    assert [(h.documents, h.support) for h in hits] == [
        (["first"], SupportStatus.UNSUPPORTED), (["second"], SupportStatus.SUPPORTED)]
    assert len(await tools.search("Repeated phrase.", limit=1)) == 1


async def test_invalid_agent_query_limits_are_repairable_errors(bond):
    from bond.authoring import ToolError

    await ingest(bond, "source", b"Source.")
    tools = Tools(bond)
    [hit] = await tools.search("Source.")
    with pytest.raises(ToolError, match="limit must be at least 1"):
        await tools.trace(hit.handle, limit=0)
    with pytest.raises(ToolError, match="limit must be at least 1"):
        await tools.search("Source.", limit=0)
