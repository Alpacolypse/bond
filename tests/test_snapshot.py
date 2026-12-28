from collections import Counter

import pytest

from bond import (
    Bond,
    BondError,
    Citation,
    CitationKind,
    ContentRef,
    DerivedVersion,
    Format,
    Source,
    SourceChainStatus,
    TextLocator,
    UnknownVersionId,
    UnreadableVersion,
    VersionId,
)
from bond.authoring import AuthoringTools
from bond.models import DocumentEntry


async def test_snapshot_lists_heads_and_resolves_a_retained_quote_without_publishing():
    reads = Counter()
    blobs = {"original": b"Amber", "latest": b"Blue"}

    async def read(key: str) -> bytes:
        reads[key] += 1
        return blobs[key]

    source = VersionId("source-000000000001")
    previous = VersionId("draft-000000000002")
    current = VersionId("draft-000000000003")
    span = TextLocator(0, 5)
    original = ContentRef(source, span)
    versions: dict[str, Source[str] | DerivedVersion[str]] = {source: Source("markdown", "original")}
    initial = Bond.from_snapshot(workspace_id="w", documents={}, versions=versions, read_blob=read)
    old = await initial.prepare_version("Amber", [Citation(CitationKind.QUOTE, span, [original])], format=Format.MARKDOWN)
    new = await initial.prepare_version("Blue", [Citation(CitationKind.UNSOURCED, TextLocator(0, 4), [])], format=Format.MARKDOWN)
    blobs.update(old=old.manifest, new=new.manifest)
    versions[previous] = DerivedVersion("markdown", "original", "old")
    earlier = Bond.from_snapshot(workspace_id="w", documents={"note": previous}, versions=versions, read_blob=read)
    handle = (await AuthoringTools(earlier).read_document("note")).version_handle
    versions[current] = DerivedVersion(Format.MARKDOWN, "latest", "new", title="Notes")
    documents = {"note": str(current)}
    reads.clear()
    bond = Bond.from_snapshot(workspace_id="w", documents=documents, versions=versions, read_blob=read)
    documents.clear()
    versions.clear()

    tools = AuthoringTools(bond)
    assert await bond.list_documents() == [DocumentEntry("note", current, Format.MARKDOWN, "Notes")]
    [entry] = await tools.list_documents()
    assert not entry.is_source and not reads
    assert not await tools.search_text("Amber")
    assert set(reads) == {"latest", "new"}
    assert (await tools.trace_provenance(handle)).status is SourceChainStatus.COMPLETE

    cited = ContentRef(previous, span)
    prepared = await bond.prepare_version("Amber", [Citation(CitationKind.QUOTE, span, [cited])], format=Format.MARKDOWN)
    candidate = VersionId("candidate")
    preview = await bond.preview(prepared, candidate)
    root = ContentRef(candidate, span)
    assert (await preview.trace_provenance(root)).nodes == [root, cited, original]
    assert reads == Counter(dict.fromkeys(blobs, 1))
    with pytest.raises(BondError, match="read-only"):
        await bond.save_version(prepared)
    with pytest.raises(UnknownVersionId):
        await bond.read_bytes(candidate)


async def test_identical_content_keeps_distinct_manifests_and_reads_each_blob_once_per_snapshot():
    calls = []

    async def read(ref: int) -> bytes:
        calls.append(ref)
        return str(ref).encode()

    a, b = VersionId("a"), VersionId("b")
    versions: dict[str, DerivedVersion[int]] = {a: DerivedVersion("json", 0, 1), b: DerivedVersion("json", 0, 2)}

    def open_snapshot():
        return Bond.from_snapshot(workspace_id="w", documents={}, versions=versions, read_blob=read)

    bond = open_snapshot()
    assert set(await bond.backend.read_contents([a, b])) == {a, b}
    assert await bond.backend.read_manifests([a, b]) == {a: b"1", b: b"2"}
    contents = await bond.backend.read_contents([a, b])
    assert contents[a].data == contents[b].data == b"0"
    assert calls == [0, 1, 2]
    assert (await open_snapshot().backend.read_contents([b]))[b].data == b"0"
    assert calls == [0, 1, 2, 0]


async def test_missing_blob_fails_closed_and_unknown_versions_never_reach_storage():
    calls = []

    async def read(key: str) -> bytes | None:
        calls.append(key)
        return None

    bond = Bond.from_snapshot(
        workspace_id="w",
        documents={"note": "derived", "upload": "source"},
        versions={"derived": DerivedVersion("markdown", "body", "manifest"), "source": Source("markdown", "raw")},
        read_blob=read,
    )
    assert [entry.is_source for entry in await AuthoringTools(bond).list_documents()] == [False, True]
    with pytest.raises(UnknownVersionId):
        await bond.read_bytes(VersionId("unlisted"))
    with pytest.raises(UnreadableVersion, match="manifest is missing"):
        await bond.list_citations(VersionId("derived"))
    with pytest.raises(UnreadableVersion, match="content is missing"):
        await bond.read_bytes(VersionId("source"))
    assert calls == ["manifest", "raw"]


def test_snapshot_rejects_invalid_catalog_before_reading():
    async def read(key: str) -> bytes:
        raise AssertionError(key)

    with pytest.raises(ValueError, match="unknown version"):
        Bond.from_snapshot(workspace_id="w", documents={"note": "missing"}, versions={}, read_blob=read)
    for reserved in ["", "self"]:
        with pytest.raises(ValueError, match="invalid version"):
            Bond.from_snapshot(workspace_id="w", documents={}, versions={reserved: Source("json", "blob")}, read_blob=read)
