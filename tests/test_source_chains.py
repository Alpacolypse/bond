"""Recursive support is complete declared ancestry, not semantic entailment or an integrity audit."""

import pytest

from bond import (
    ALLOW_UNCOVERED_CONTENT,
    Bond,
    Citation,
    ContentRef,
    DraftRef,
    Format,
    JsonLocator,
    PdfLocator,
    TextLocator,
    VersionId,
    WholeVersionLocator,
    inspection,
)
from bond import (
    CitationKind as K,
)
from bond import (
    SourceChainStatus as S,
)
from bond.authoring import AuthoringTools, ToolError
from bond.locators import TableLocator
from bond.models import SourceChainReason as R
from conftest import FIXTURES, ingest, local, rewrite_record, store_unchecked


async def write_version(bond, name, text, citations):
    return (await bond.write_version(text.encode(), citations, format=Format.MARKDOWN, policy=ALLOW_UNCOVERED_CONTENT, document_name=name))


async def source(bond, text="source"):
    return ContentRef((await ingest(bond, text, text.encode())), TextLocator(0, len(text)))


async def declared_source(bond, text: str) -> ContentRef:
    """A version Bond wrote whose one citation declares its text a source: unlike a source a host holds (known by its
    sha256 alone), it has a manifest that rests_on can rewrite."""
    return ContentRef(await write_version(bond, text, text, [Citation(K.SOURCE, TextLocator(0, len(text)), [])]), TextLocator(0, len(text)))


def rests_on(bond: Bond, citing: ContentRef, *cited: ContentRef) -> None:
    """Rewrite the records of citing's version, whose one citation is a source, so that it is a paraphrase resting on
    cited: what no write can store, since a version's id commits to what it rests on, but another code path writing
    rows could. Bond reads such records as they are."""
    def change(record):
        [c] = record["citations"]
        c["kind"] = "paraphrase"
        c["supports"] += [[ref.version_id, ref.locator.to_dict()] for ref in cited]
        for ref in cited:
            if ref.version_id != citing.version_id:
                record["dependencies"][ref.version_id] = {"kind": "derived", "hash": "0" * 64}

    rewrite_record(bond, citing.version_id, change)


async def derived(bond, name, evidence_refs):
    return ContentRef(await write_version(bond, name, name, [Citation(K.PARAPHRASE, TextLocator(0, len(name)), evidence_refs)]),
               TextLocator(0, len(name)))


async def test_recursive_region_results_and_issue_paths(bond):
    root = await source(bond)
    mixed = await write_version(bond, "mixed", "good bad gap", [
        Citation(K.PARAPHRASE, TextLocator(0, 4), [root]),
        Citation(K.UNSOURCED, TextLocator(5, 8), []),
    ])
    ref = ContentRef(mixed, WholeVersionLocator())
    result = await bond.check_source_chains(ref)
    assert result.status is S.PARTIAL
    assert [(await bond.read_text(r.content_ref), r.status) for r in result.regions] == [
        ("good", S.COMPLETE), ("bad", S.INCOMPLETE), ("gap", S.INCOMPLETE),
    ]
    assert {i.reason for i in result.issues} == {R.UNSOURCED, R.UNDECLARED}
    assert all(i.path[0] == ref and i.path[-1] == i.content_ref for i in result.issues)
    top = await derived(bond, "top", [ContentRef(mixed, TextLocator(0, 12))])
    checked = await bond.check_source_chains(top)
    assert checked.status is S.INCOMPLETE  # no invented word-level attribution from a mixed dependency
    assert all(i.path[:2] == (top, ContentRef(mixed, TextLocator(0, 12))) for i in checked.issues)


async def test_every_support_must_pass_even_when_another_is_a_source(bond):
    good = await source(bond)
    bad = ContentRef(await write_version(bond, "bad", "bad", [Citation(K.UNSOURCED, TextLocator(0, 3), [])]), TextLocator(0, 3))
    top = await derived(bond, "top", [good, bad])
    assert (await bond.check_source_chains(top)).status is S.INCOMPLETE
    [hit] = await AuthoringTools(bond).search_text("top")
    assert hit.source_chain_status is S.INCOMPLETE


async def test_source_does_not_hide_overlapping_unsourced_or_broken_declarations(bond):
    good = await source(bond)
    bad = ContentRef(await write_version(bond, "bad", "bad", []), TextLocator(0, 3))
    version = await write_version(bond, "overlap", "alpha", [
        Citation(K.SOURCE, TextLocator(0, 5), []),
        Citation(K.UNSOURCED, TextLocator(0, 2), []),
        Citation(K.PARAPHRASE, TextLocator(2, 4), [good, bad]),
    ])
    r = await bond.check_source_chains(ContentRef(version, TextLocator(0, 5)))
    assert r.status is S.PARTIAL
    assert [part.status for part in r.regions] == [S.INCOMPLETE, S.INCOMPLETE, S.COMPLETE]
    assert len((await bond.get_citation_coverage(ContentRef(version, TextLocator(0, 5)))).citations) == 3


async def test_budget_unknown_keeps_established_regions_and_unreachable_is_not_unsupported(bond, tmp_path):
    external = local(tmp_path / "external")
    s = await source(external)
    bond.set_readable_workspaces([external])
    v = await write_version(bond, "mixed", "known missing bad", [
        Citation(K.SOURCE, TextLocator(0, 5), []),
        Citation(K.PARAPHRASE, TextLocator(6, 13), [s]),
        Citation(K.UNSOURCED, TextLocator(14, 17), []),
    ])
    bond.set_readable_workspaces([])  # the link is removed: what rests on external can't be followed
    ref = ContentRef(v, WholeVersionLocator())
    r = await bond.check_source_chains(ref)
    assert r.status is S.UNRESOLVED
    assert [part.status for part in r.regions] == [S.COMPLETE, S.UNRESOLVED, S.INCOMPLETE]
    assert R.UNREACHABLE in {i.reason for i in r.issues}
    bond.set_readable_workspaces([external])
    assert (await bond.check_source_chains(ref)).status is S.PARTIAL
    for kwargs, reason in [({"max_references": 1}, R.LIMIT), ({"max_depth": 0}, R.DEPTH_LIMIT)]:
        r = await bond.check_source_chains(ref, **kwargs)
        assert r.status is S.UNRESOLVED
        assert reason in {i.reason for i in r.issues}
    assert (await bond.check_source_chains(ref, max_references=2, max_depth=2)).status is S.PARTIAL


async def test_shared_ancestry_uses_one_budget_slot_and_one_inspection(bond):
    base = await source(bond)
    left = await derived(bond, "left", [base])
    right = await derived(bond, "right", [base])
    top = await derived(bond, "top", [left, right])
    # Four references in all, base counted once though two paths reach it: the budget says so.
    assert (await bond.check_source_chains(top, max_references=4)).status is S.COMPLETE
    assert (await bond.check_source_chains(top, max_references=3)).status is S.UNRESOLVED


async def test_shared_dependency_uses_shortest_path_for_depth_budget(bond):
    base = await source(bond)
    middle = await derived(bond, "middle", [base])
    top = await derived(bond, "top", [middle, base])
    # max_depth counts hops, as a trace does: base is one hop from top (and two through middle), so 2 reaches it.
    assert (await bond.check_source_chains(top, max_depth=2, max_references=3)).status is S.COMPLETE
    assert (await bond.check_source_chains(top, max_depth=1, max_references=3)).status is S.UNRESOLVED


@pytest.mark.parametrize("fmt,data,loc", [
    (Format.MARKDOWN, b"# Heading\n\n---\n", TextLocator(11, 14)),
    (Format.MARKDOWN, b"! word", TextLocator(0, 1)),
    (Format.JSON, b'{"x":null}', JsonLocator((0,))),
    (Format.JSON, b'{"x":""}', JsonLocator((0,))),
    (Format.JSON, b'{"x":"!"}', JsonLocator((0,))),
    (Format.JSON, b'{"x":[]}', JsonLocator((0,))),
    (Format.CSV, b"!,hello", TableLocator(0, 0)),
    (Format.TSV, b"!\thello", TableLocator(0, 0)),
])
async def test_not_applicable_means_exempt_content_not_absence_of_citations(bond, fmt, data, loc):
    v = (await bond.write_version(data, [], format=fmt, policy=ALLOW_UNCOVERED_CONTENT, document_name="doc"))
    r = await bond.check_source_chains(ContentRef(v, loc))
    assert r.status is S.NOT_APPLICABLE
    assert r.regions == r.issues == ()


async def test_heading_still_needs_declaration_and_empty_support_does_not_prove_claim(bond):
    v = await write_version(bond, "heading", "# Findings", [])
    assert (await bond.check_source_chains(ContentRef(v, WholeVersionLocator()))).status is S.INCOMPLETE
    empty = await source(bond, "!")
    top = await derived(bond, "assertion", [empty])
    r = await bond.check_source_chains(top)
    assert r.status is S.INCOMPLETE and r.issues[0].reason is R.NO_REQUIRED_CONTENT


@pytest.mark.parametrize("fmt,data,whole,left,right", [
    (Format.JSON, b'{"text":"alpha beta"}', JsonLocator((0,)), JsonLocator((0,), (0, 5)), JsonLocator((0,), (6, 10))),
    (Format.CSV, b"alpha beta", TableLocator(0, 0), TableLocator(0, 0, (0, 5)), TableLocator(0, 0, (6, 10))),
    (Format.TSV, b"alpha beta", TableLocator(0, 0), TableLocator(0, 0, (0, 5)), TableLocator(0, 0, (6, 10))),
])
async def test_partial_coverage_on_arbitrary_structured_spans(bond, fmt, data, whole, left, right):
    v = (await bond.write_version(data, [Citation(K.SOURCE, left, [])], format=fmt, policy=ALLOW_UNCOVERED_CONTENT, document_name="mixed"))
    r = await bond.check_source_chains(ContentRef(v, whole))
    assert r.status is S.PARTIAL
    assert [(p.content_ref.locator, p.status) for p in r.regions] == [(left, S.COMPLETE), (right, S.INCOMPLETE)]
    assert (await bond.check_source_chains(ContentRef(v, left))).status is S.COMPLETE
    assert (await bond.check_source_chains(ContentRef(v, right))).status is S.INCOMPLETE


async def test_json_container_scalar_and_table_scope_results(bond):
    v = (await bond.write_version(b'{"a":42,"b":false,"c":"yes"}', [
        Citation(K.SOURCE, JsonLocator((0,)), []),
    ], format=Format.JSON, policy=ALLOW_UNCOVERED_CONTENT, document_name="json"))
    r = await bond.check_source_chains(ContentRef(v, JsonLocator()))
    assert r.status is S.PARTIAL
    assert [p.status for p in r.regions] == [S.COMPLETE, S.INCOMPLETE, S.INCOMPLETE]
    v = (await bond.write_version(b"a,b\nc,d", [
        Citation(K.SOURCE, TableLocator(row=0), []),
    ], format=Format.CSV, policy=ALLOW_UNCOVERED_CONTENT, document_name="csv"))
    assert (await bond.check_source_chains(ContentRef(v, TableLocator(row=0)))).status is S.COMPLETE
    assert (await bond.check_source_chains(ContentRef(v, TableLocator(column=0)))).status is S.PARTIAL


async def test_pdf_coverage_is_geometric_and_never_vacuously_supported(bond):
    data = next(FIXTURES.rglob("*.pdf")).read_bytes()
    left, right = PdfLocator(0, (0, 0, .5, 1)), PdfLocator(0, (.5, 0, 1, 1))
    v = (await bond.write_version(data, [Citation(K.SOURCE, left, [])], format=Format.PDF, document_name="partial"))
    whole = ContentRef(v, PdfLocator(0, (0, 0, 1, 1)))
    r = await bond.check_source_chains(whole)
    assert r.status is S.PARTIAL
    assert (await bond.get_citation_coverage(whole)).uncovered == (ContentRef(v, right),)
    assert (await bond.check_source_chains(ContentRef(v, left))).status is S.COMPLETE
    empty = (await bond.write_version(data, [], format=Format.PDF, document_name="empty"))
    assert (await bond.check_source_chains(ContentRef(empty, right))).status is S.INCOMPLETE
    both = (await bond.write_version(data, [
        Citation(K.SOURCE, left, []), Citation(K.SOURCE, right, []),
    ], format=Format.PDF, document_name="both"))
    assert (await bond.check_source_chains(ContentRef(both, whole.locator))).status is S.COMPLETE
    ingested = (await ingest(bond, "source-pdf", data, format=Format.PDF))
    assert (await bond.check_source_chains(ContentRef(ingested, WholeVersionLocator()))).status is S.COMPLETE


async def test_cycle_does_not_loop_or_pass_and_invalid_ancestor_is_diagnosed(bond):
    base = await declared_source(bond, "source")
    top = await derived(bond, "top", [base])
    rests_on(bond, base, top)  # base now rests on top, which rests on base
    r = await bond.check_source_chains(top)
    assert r.status is S.INCOMPLETE
    assert [i.reason for i in r.issues] == [R.CYCLE]


async def test_an_invalid_ancestor_is_diagnosed(bond):
    base = await source(bond)
    top = await derived(bond, "top", [base])
    def past_the_end(record):  # of base's text
        for c in record["citations"]:
            c["supports"] = [[v, TextLocator(0, 1000).to_dict()] for v, _ in c["supports"]]

    rewrite_record(bond, top.version_id, past_the_end)
    r = await bond.check_source_chains(top)
    assert r.status is S.INCOMPLETE
    assert [(i.reason, i.content_ref) for i in r.issues] == [(R.INVALID_REFERENCE, ContentRef(base.version_id, TextLocator(0, 1000)))]


async def test_support_budgets_are_validated_and_agent_status_matches_core(bond):
    base = await source(bond)
    top = await derived(bond, "top", [base])
    for kwargs, problem in (({"max_references": 0}, "limit must be at least 1"),
                            ({"max_depth": -1}, "max_depth must be non-negative")):
        with pytest.raises(ValueError, match=problem):
            await bond.check_source_chains(top, **kwargs)
    tools = AuthoringTools(bond)
    [hit] = await tools.search_text("top")
    assert hit.source_chain_status is S.COMPLETE
    assert (await tools.trace_provenance(hit.citation_handle)).status is S.COMPLETE is (await bond.check_source_chains(top)).status
    with pytest.raises(ToolError, match="max_display_spans must be at least 1"):
        await tools.trace_provenance(hit.citation_handle, max_display_spans=0)


def chain(length: int) -> list[Citation]:
    """Each character resting on the next, and the last a source: a chain of self-supports length long."""
    return [Citation(K.PARAPHRASE, TextLocator(i, i + 1), [DraftRef(TextLocator(i + 1, i + 2))]) for i in range(length - 1)] + [
        Citation(K.SOURCE, TextLocator(length - 1, length), [])]


async def test_deep_chain_does_not_depend_on_python_recursion_limit(bond):
    length = 1050
    v = await store_unchecked(bond, "x" * length, chain(length), "deep")
    ref = ContentRef(v, TextLocator(0, 1))
    assert (await bond.check_source_chains(ref, max_references=length)).status is S.COMPLETE
    assert (await bond.check_source_chains(ref)).status is S.UNRESOLVED  # the default budget is 1000 references


async def test_a_chain_deeper_than_the_stack_can_be_written(bond):
    length = 1050
    v = (await bond.write_version("x" * length, chain(length), format=Format.MARKDOWN, document_name="deep"))
    assert len(await bond.list_citations(v)) == length


async def test_unknown_propagates_through_a_cycle_without_hiding_other_regions(bond):
    a, b = await declared_source(bond, "a"), await declared_source(bond, "b")
    missing = ContentRef(VersionId("f" * 64), TextLocator(0, 1))
    rests_on(bond, a, b)
    rests_on(bond, b, a, missing)
    r = await bond.check_source_chains(a)
    assert r.status is S.UNRESOLVED
    assert {i.reason for i in r.issues} == {R.CYCLE, R.UNREACHABLE}


async def test_support_is_recomputed_from_workspace_evidence_without_persisting_assessments(bond, tmp_path):
    async def snapshot():
        versions = await inspection.versions(bond)
        documents = await bond.list_documents()
        return (versions, documents, [await bond.list_citations(v.id) for v in versions])

    external = local(tmp_path / "external")
    library = local(tmp_path / "library")
    other = local(tmp_path / "other")
    base = await source(external)
    library.set_readable_workspaces([external])
    top = await derived(library, "top", [base])
    library.set_readable_workspaces([])  # the library no longer links to what top rests on
    bond.set_readable_workspaces([library])
    other.set_readable_workspaces([library])
    before = await snapshot()
    unknown = await bond.check_source_chains(top)
    assert unknown.status is S.UNRESOLVED
    assert await snapshot() == before

    bond.set_readable_workspaces([library, external])  # bond can read what top rests on directly
    after_import = await snapshot()
    supported = await bond.check_source_chains(top)
    assert supported.content_ref == unknown.content_ref and supported.status is S.COMPLETE
    assert await snapshot() == after_import
    assert unknown.status is S.UNRESOLVED  # an earlier result remains a snapshot, not mutable version metadata
    assert (await other.check_source_chains(top)).status is S.UNRESOLVED  # same version, different available dependencies
    assert (await bond.check_source_chains(top, max_references=1)).status is S.UNRESOLVED  # query budgets also affect the result
