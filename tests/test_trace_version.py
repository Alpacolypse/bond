"""Batch traces preserve the same reachability, per-root limits and gaps as independent traces."""

import json
from collections import Counter

import pytest

from bond import (
    ALLOW_UNCOVERED_CONTENT,
    Citation,
    ContentRef,
    DraftRef,
    Format,
    JsonLocator,
    PdfLocator,
    TableLocator,
    TextLocator,
    VersionId,
    WholeVersionLocator,
    parse_cache,
)
from bond import (
    CitationKind as K,
)
from bond.locator_index import LocatorIndex
from bond.locators import overlaps
from case_001 import SUMMARY, build_citations
from conftest import ingest


def test_index_matches_ordered_scan_including_ancestors_and_overlapping_spans():
    locations = [
        TextLocator(5, 10), JsonLocator((2, 4)), JsonLocator((2, 4, 0), (0, 3)),
        JsonLocator((2,)), JsonLocator((2, 4, 0), (3, 7)), JsonLocator(()),
        JsonLocator((3,)), TextLocator(0, 12), TextLocator(10, 12), TextLocator(2, 7),
        WholeVersionLocator(), TableLocator(row=1), TableLocator(column=2), TableLocator(1, 2),
        PdfLocator(0, (0, 0, 1, 1)), PdfLocator(1, (0, 0, 1, 1)), TextLocator(5, 10),
    ]
    index = LocatorIndex((loc, i) for i, loc in enumerate(locations))
    for query in locations:
        assert index.matching(query) == [i for i, loc in enumerate(locations) if overlaps(loc, query)]


@pytest.mark.parametrize("limits", [{}, {"max_depth": 1}, {"max_references": 2}])
async def test_batch_matches_individual_traces(bond, case, limits):
    version = await bond.write_version(
        SUMMARY, await build_citations(bond, case), format=Format.MARKDOWN, document_name="notes.md"
    )
    batch = await bond.trace_version(version, **limits)
    assert [r.citation for r in batch] == await bond.list_citations(version)
    for row in batch:
        root = ContentRef(version, row.citation.subject)
        assert row.trace == await bond.trace_provenance(root, **limits)
        assert list(row.origins) == list(dict.fromkeys(row.citation.evidence_refs))
    if limits:
        assert any(not row.trace.traversal_complete for row in batch)
    else:
        assert any(isinstance(src.locator, PdfLocator) for row in batch for refs in row.origins.values() for src in refs)


async def test_overlapping_claims_and_shared_evidence_keep_distinct_origins(log):
    text = TextLocator(0, 3)
    left = ContentRef(await ingest(log, "first.md", b"red one"), text)
    right = ContentRef(await ingest(log, "second.md", b"red two"), text)
    prepared = await log.prepare_version("red", [
        Citation(K.QUOTE, text, [left]),
        Citation(K.QUOTE, text, [right]),
        Citation(K.PARAPHRASE, text, [right, left]),
    ], format=Format.MARKDOWN)
    draft = VersionId("review")
    preview = await log.preview(prepared, draft)
    rows = await preview.trace_version(draft)
    assert len(rows) == 3
    for row in rows:
        assert row.origins == {target: (target,) for target in row.citation.evidence_refs}
    for row in await preview.trace_version(draft, max_references=1):
        assert not row.trace.traversal_complete
        assert not any(row.origins.values())


async def test_deep_chain_and_evidence_removed_between_calls(log):
    span = TextLocator(0, 3)
    origin = ContentRef(await ingest(log, "first.md", b"red"), span)
    target = origin
    for _ in range(7):
        version = await log.write_version("red", [Citation(K.QUOTE, span, [target])], format=Format.MARKDOWN)
        previous, target = target, ContentRef(version, span)
    [row] = await log.trace_version(target.version_id)
    assert row.origins == {previous: (origin,)}
    assert len(row.trace.nodes) == 8

    del log.backend.blobs[origin.version_id]
    [missing] = await log.trace_version(target.version_id)
    assert missing.trace.traversal_complete and missing.trace.unreachable == {origin.version_id}
    assert missing.origins == {previous: ()}


async def test_one_read_and_integrity_check_per_version_with_many_internal_links(log, monkeypatch):
    count = 150
    source = ContentRef(await ingest(log, "key.md", b"red"), TextLocator(0, 3))
    citations = []
    for i in range(count):
        claim = JsonLocator((i, 0))
        citations.append(Citation(K.QUOTE, claim, [source]))
        citations.append(Citation(K.ASSESSMENT, JsonLocator((i, 1)), [DraftRef(claim)]))
    version = await log.write_version(json.dumps([["red", "yes"]] * count), citations, format=Format.JSON)
    reads = Counter()
    checked = Counter()
    read = log.backend.read_contents
    parse = parse_cache.parsed

    async def observe(ids):
        reads.update(ids)
        return await read(ids)

    def check(digest, fmt, data):
        checked.update([digest])
        return parse(digest, fmt, data)

    monkeypatch.setattr(log.backend, "read_contents", observe)
    monkeypatch.setattr(parse_cache, "parsed", check)
    rows = await log.trace_version(version)
    assert len(rows) == 2 * count
    assert all(list(r.origins.values()) == [(source,)] for r in rows)
    assert reads == {source.version_id: 1, version: 1}
    assert sorted(checked.values()) == [1, 1]


async def test_empty_version_and_invalid_limits(log):
    version = await log.write_version("body", [], format=Format.MARKDOWN, policy=ALLOW_UNCOVERED_CONTENT)
    assert await log.trace_version(version) == []
    with pytest.raises(ValueError):
        await log.trace_version(version, max_references=0)
