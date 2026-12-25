"""Validated writes and verify_provenance(): integrity always, a policy for the rest, at write time and offline alike."""

import pytest

from bond import (
    ALLOW_UNCOVERED_CONTENT,
    REQUIRE_CITATION_COVERAGE,
    Citation,
    CitationKind,
    CitationPolicy,
    ContentRef,
    DraftRef,
    Format,
    IssueCode,
    TextLocator,
    VersionId,
    WholeVersionLocator,
    inspection,
)
from bond.backend import VersionContent
from bond.models import Issue, SourceChainStatus
from case_001 import SUMMARY, build_citations
from conftest import Log, planned_issues, rewrite_record, store_unchecked

FIRST = "Water leaking through the bathroom ceiling for 8 weeks."


async def quote(bond, subject, version, phrase):
    [hit] = await supported(bond, phrase, version)
    return Citation(CitationKind.QUOTE, subject, [hit.content_ref])


async def supported(bond, phrase, version):
    """Matches in version whose support reaches declared sources (an OCR parse also holds unsourced copies)."""
    return [h for h in await bond.search_text(phrase, within=ContentRef(version, WholeVersionLocator()))
            if (await bond.check_source_chains(h.content_ref)).status is SourceChainStatus.COMPLETE]


async def prepare_version(bond, content: str, citations: list[Citation], policy: CitationPolicy = REQUIRE_CITATION_COVERAGE) -> list[Issue]:
    """The issues a write of a new document would have; nothing is stored."""
    return await planned_issues(bond, "checked", content, citations, format=Format.MARKDOWN, policy=policy)


@pytest.fixture
def bond():
    """A host that hands Bond whatever it holds, so these can damage it as a failing disk or a careless hand might."""
    return Log().open_workspace()


def host(bond) -> Log:
    found = bond.backend
    assert isinstance(found, Log)
    return found


async def set_bytes(bond, version: VersionId, data: bytes) -> None:
    """Replace the bytes the host holds under a ref: what a host must never do."""
    host(bond).blobs[version] = VersionContent(data, host(bond).blobs[version].format)


async def lose_bytes(bond, version: VersionId) -> None:
    """Lose the bytes the host holds for a version."""
    del host(bond).blobs[version]


def codes(issues: list[Issue]) -> set[IssueCode]:
    return {i.code for i in issues}


# --- check ------------------------------------------------------------------------


async def test_a_checked_write_finds_everything_and_stores_nothing(bond, case):
    content = f"{FIRST}\n\nLandlord ignored every notice.\n"
    citations = [await quote(bond, TextLocator(0, len(FIRST)), case["fax"], FIRST)]
    before, documents = await inspection.versions(bond), await bond.list_documents()
    [gap] = await prepare_version(bond, content, citations)
    assert gap.code is IssueCode.UNCOVERED_CONTENT and gap.version_id is None
    assert await planned_issues(bond, "draft", content, citations, format=Format.MARKDOWN, policy=ALLOW_UNCOVERED_CONTENT) == []
    assert await inspection.versions(bond) == before and await bond.list_documents() == documents  # nothing was stored
    assert (await bond.write_version(content, citations, format=Format.MARKDOWN, policy=ALLOW_UNCOVERED_CONTENT, document_name="draft"))


async def test_a_policy_is_data_coverage_and_allowed_kinds(bond, case):
    content = f"{FIRST} Pending."
    cite = await quote(bond, TextLocator(0, len(FIRST)), case["fax"], FIRST)
    pending = Citation(CitationKind.SOURCE, TextLocator(len(FIRST) + 1, len(content)), [])
    assert codes(await prepare_version(bond, content, [cite])) == {IssueCode.UNCOVERED_CONTENT}
    assert await prepare_version(bond, content, [cite], CitationPolicy(allow_uncovered_content=True)) == []
    no_sources = CitationPolicy(allowed_citation_kinds=frozenset({CitationKind.QUOTE, CitationKind.UNSOURCED}))
    [refused] = await prepare_version(bond, content, [cite, pending], no_sources)
    assert (refused.code, refused.citation_index) == (IssueCode.KIND_NOT_ALLOWED, 1)
    assert codes(await prepare_version(bond, content, [cite], no_sources)) == {IssueCode.UNCOVERED_CONTENT}
    assert (await bond.write_version(content, [cite], format=Format.MARKDOWN, policy=CitationPolicy(allow_uncovered_content=True), document_name="mostly"))


async def test_a_policy_cannot_waive_integrity(bond, case):
    citations = [await quote(bond, TextLocator(0, len(FIRST)), case["fax"], FIRST)]
    citations[0] = Citation(CitationKind.QUOTE, TextLocator(0, 999), citations[0].evidence_refs)
    assert codes(await prepare_version(bond, FIRST, citations, ALLOW_UNCOVERED_CONTENT)) == {IssueCode.BAD_LOCATOR}


# --- verify -----------------------------------------------------------------------


def set_kind(bond, version, citation, kind):
    """Change one stored citation's kind behind Bond's back."""

    def change(record):
        for c in record["citations"]:
            if c["id"] == citation:
                c["kind"] = kind

    rewrite_record(bond, version, change)


async def test_verify_detects_tampering_anywhere_beneath(bond, case):
    summary = (await bond.write_version(
        SUMMARY.encode(),
        await build_citations(bond, case),
        format=Format.MARKDOWN,
        document_name="summary",
    ))
    assert await bond.verify_provenance(summary) == []
    # Rewriting one citation in the fax's OCR output, two hops down, breaks its id, and the
    # rewritten citation breaks its kind's rules too.
    first = (await bond.list_citations(case["fax"]))[0]
    set_kind(bond, case["fax"], first.id, "paraphrase")
    issues = await bond.verify_provenance(summary)
    assert codes(issues) == {IssueCode.CITATION_ID_MISMATCH, IssueCode.INVALID_CITATION, IssueCode.PIN_MISMATCH}
    # The summary pinned the fax's manifest as it was, so it finds the change too, whatever the host's refs are.
    assert {(i.code, i.version_id) for i in issues if i.code is IssueCode.PIN_MISMATCH} == {
        (IssueCode.PIN_MISMATCH, summary)}
    assert any(f"citation {first.id[:12]}… does not hash to its id" in i.message for i in issues)
    set_kind(bond, case["fax"], first.id, first.kind.value)
    assert await bond.verify_provenance(summary) == []
    # So does changing a source's bytes under its ref: what cites it pinned the bytes it cited.
    await set_bytes(bond, case["policy"], await bond.read_bytes(case["policy"]) + b"\nAmended.")
    [issue] = await bond.verify_provenance(summary)
    assert (issue.code, issue.version_id) == (IssueCode.PIN_MISMATCH, summary)
    # And losing them.
    await lose_bytes(bond, case["policy"])
    assert (IssueCode.UNREACHABLE, case["policy"]) in {(i.code, i.version_id) for i in await bond.verify_provenance(summary)}


async def test_verify_rechecks_the_rules_behind_valid_hashes(bond, case):
    [hit] = await supported(bond, "Active drip from the bathroom ceiling light fixture.", case["fax"])
    misquote = "No active drip."
    v = await store_unchecked(bond, misquote, [Citation(CitationKind.QUOTE, TextLocator(0, len(misquote)), [hit.content_ref])],
                        "misquote")
    # Its hashes are intact; its quote is not.
    [issue] = await bond.verify_provenance(v)
    assert (issue.code, issue.version_id, issue.citation_index) == (IssueCode.QUOTE_MISMATCH, v, 0)


async def test_verify_applies_the_policy(bond, case):
    content = f"{FIRST}\n\nLandlord ignored every notice.\n"
    v = await store_unchecked(bond, content, [await quote(bond, TextLocator(0, len(FIRST)), case["fax"], FIRST)], "draft")
    [issue] = await bond.verify_provenance(v)
    assert (issue.code, issue.version_id) == (IssueCode.UNCOVERED_CONTENT, v)
    assert await bond.verify_provenance(v, ALLOW_UNCOVERED_CONTENT) == []


async def test_verify_applies_the_policy_to_every_version_beneath(bond, case):
    content = f"{FIRST}\n\nLandlord ignored every notice.\n"
    cite = await quote(bond, TextLocator(0, len(FIRST)), case["fax"], FIRST)
    draft = (await bond.write_version(content.encode(), [cite], format=Format.MARKDOWN, policy=ALLOW_UNCOVERED_CONTENT, document_name="draft"))
    # A summary that cites only the draft's cited part passes on its own...
    summary = "Leg pain for eight weeks."
    v = (await bond.write_version(summary.encode(), [
        Citation(CitationKind.PARAPHRASE, TextLocator(0, len(summary)), [ContentRef(draft, TextLocator(0, len(FIRST)))]),
    ], format=Format.MARKDOWN, document_name="summary"))
    assert await prepare_version(bond, summary, await bond_citations(bond, v)) == []
    # ...but verify holds everything beneath it to the policy too.
    [issue] = await bond.verify_provenance(v, REQUIRE_CITATION_COVERAGE)
    assert (issue.code, issue.version_id) == (IssueCode.UNCOVERED_CONTENT, draft)
    assert await bond.verify_provenance(v, ALLOW_UNCOVERED_CONTENT) == []


async def test_every_written_version_verifies_under_the_policy_it_was_written_with(bond, case):
    content, p1 = f"{FIRST}\n\nLeg pain for two months.\n", TextLocator(0, len(FIRST))
    p2 = TextLocator(len(FIRST) + 2, len(content) - 1)
    v = (await bond.write_version(content.encode(), [
        await quote(bond, p1, case["fax"], FIRST),
        Citation(CitationKind.PARAPHRASE, p2, [DraftRef(p1)]),
    ], format=Format.MARKDOWN, document_name="self"))
    # Supports into the version itself are checked as they were written: as SELF.
    assert await bond.verify_provenance(v) == []
    for written in await inspection.versions(bond):
        assert await bond.verify_provenance(written.id) == []


async def test_verify_reports_a_cited_version_it_cant_read_without_failing(bond, case):
    summary = (await bond.write_version(
        SUMMARY.encode(),
        await build_citations(bond, case),
        format=Format.MARKDOWN,
        document_name="summary",
    ))
    # The policy's bytes are replaced by bytes that aren't text at all: the policy says so, and what rests on it is
    # taken as written, not checked against what can't be read.
    await set_bytes(bond, case["policy"], b"\xff\xfe not text")
    assert {(i.code, i.version_id) for i in await bond.verify_provenance(summary)} == {
        (IssueCode.PIN_MISMATCH, summary), (IssueCode.INVALID_CONTENT, case["policy"])}


async def test_a_lost_blob_beneath_hides_nothing_about_what_rests_on_it(bond, case):
    # A version stored with an uncovered claim, resting on the policy, whose blob is then lost.
    content = "Made up.\n\nNot cited at all.\n"
    v = await store_unchecked(bond, content, [
        Citation(CitationKind.PARAPHRASE, TextLocator(0, 8), [ContentRef(case["policy"], TextLocator(0, 5))])], "draft")
    await lose_bytes(bond, case["policy"])
    issues = await bond.verify_provenance(v)
    assert {(i.code, i.version_id) for i in issues} == {
        (IssueCode.UNCOVERED_CONTENT, v), (IssueCode.UNREACHABLE, case["policy"])}
    [uncovered] = [i for i in issues if i.version_id == v]
    assert uncovered.message == "no citation covers 'Not cited at all.'"


async def bond_citations(bond, version: VersionId) -> list[Citation]:
    return [Citation(c.kind, c.subject, list(c.evidence_refs)) for c in await bond.list_citations(version)]


async def test_a_whole_record_swapped_under_another_key_is_caught(bond):
    a = (await bond.write_version("First note.", [Citation(CitationKind.UNSOURCED, TextLocator(0, 11), [])], document_name="a"))
    b = (await bond.write_version("Second note.", [Citation(CitationKind.UNSOURCED, TextLocator(0, 12), [])], document_name="b"))
    host(bond).stored[a] = host(bond).stored[b]  # an intact manifest, misfiled
    assert IssueCode.BLOB_MISMATCH in {i.code for i in await bond.verify_provenance(a)}
