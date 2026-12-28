"""A host may inspect a complete draft and its evidence before committing it."""

import pytest

from bond import (
    ALLOW_UNCOVERED_CONTENT,
    BondError,
    Citation,
    CitationKind,
    ContentRef,
    DraftRef,
    Format,
    TextLocator,
    UnknownVersionId,
    VersionId,
    WriteError,
    inspection,
)
from bond.authoring import AuthoringTools, Edit, WriteRejected, WriteValidationSuccess, prepare_document, prepare_edit
from bond.backend import VersionWriter
from bond.models import PreparedVersion
from conftest import ingest, written


async def test_prepared_quote_resolves_without_publishing(bond):
    source = await ingest(bond, "book.md", b"Amber")
    tools = AuthoringTools(bond)
    [hit] = await tools.search_text("Amber")
    draft = f'<bond:cite kind="quote" from="{hit.citation_handle}">Amber</bond:cite>'
    before = await bond.list_documents()
    prepared = await prepare_document(bond, "note.md", draft)
    assert isinstance(prepared, PreparedVersion)
    assert prepared.data == b"Amber" and prepared.document_name == "note.md"

    ref = VersionId("new-id")
    preview = await bond.preview(prepared, ref)
    root = ContentRef(ref, TextLocator(0, 5))
    trace = await preview.trace_provenance(root)
    assert trace.traversal_complete and trace.nodes == [root, ContentRef(source, root.locator)]
    assert list(await inspection.dependencies(preview, ref)) == [source]
    with pytest.raises(BondError, match="read-only"):
        await preview.save_version(prepared)
    assert await bond.list_documents() == before
    with pytest.raises(UnknownVersionId):
        await bond.read_bytes(ref)
    for taken in [source, VersionId("self"), VersionId("")]:
        with pytest.raises(ValueError):
            await bond.preview(prepared, taken)

    saved = await bond.save_version(prepared)
    assert await bond.read_bytes(saved) == prepared.data
    assert await inspection.dependencies(bond, saved) == await inspection.dependencies(preview, ref)


async def test_read_only_backend_can_prepare_and_check_an_edit_without_a_writer(bond):
    policy = ALLOW_UNCOVERED_CONTENT
    pending = await prepare_document(bond, "note.md", "Buy milk", policy=policy)
    assert isinstance(pending, PreparedVersion)
    preview = await bond.preview(pending, VersionId("candidate"))
    assert not isinstance(preview.backend, VersionWriter)

    tools = AuthoringTools(preview, policy)
    base = (await tools.read_document("note.md")).version_handle
    changes = [Edit("milk", "tea")]
    edited = await prepare_edit(preview, "note.md", changes, base, policy=policy)
    assert isinstance(edited, PreparedVersion) and edited.data == b"Buy tea"
    assert await tools.edit_document("note.md", changes, base, dry_run=True) == WriteValidationSuccess()
    with pytest.raises(BondError, match="read-only"):
        await tools.edit_document("note.md", changes, base)
    assert (await tools.read_document("note.md")).text == "Buy milk"
    assert await bond.list_documents() == []


async def test_prepared_edit_preserves_base_and_save_still_checks_for_conflicts(bond):
    tools = AuthoringTools(bond, ALLOW_UNCOVERED_CONTENT)
    base = written(await tools.write_document("todo.md", "Buy milk")).version_handle
    original = await bond.resolve_version_id("todo.md")
    changes = [Edit("milk", "fruit"), Edit("fruit", "pears")]
    pending = await prepare_edit(bond, "todo.md", changes, base, policy=tools.policy)
    assert isinstance(pending, PreparedVersion)
    assert pending.data == b"Buy pears" and pending.base_version_id == original
    assert await bond.resolve_version_id("todo.md") == original

    written(await tools.edit_document("todo.md", [Edit("milk", "tea")], base))
    with pytest.raises(WriteError):
        await bond.save_version(pending)
    assert (await tools.read_document("todo.md")).text == "Buy tea"


async def test_rejections_match_normal_authoring(bond):
    tools = AuthoringTools(bond)
    bad = await prepare_document(bond, "note.md", "No evidence")
    assert isinstance(bad, WriteRejected)
    assert bad == await tools.write_document("note.md", "No evidence")
    assert bad == await tools.write_document("note.md", "No evidence", dry_run=True)
    base = written(await tools.write_document("note.md", '<bond:cite kind="unsourced">Plan</bond:cite>'))
    edits = [Edit("missing", "updated")]
    result = await prepare_edit(bond, "note.md", edits, base.version_handle)
    assert isinstance(result, WriteRejected)
    assert result == await tools.edit_document("note.md", edits, base.version_handle)


async def test_host_can_use_the_same_custom_policy_for_drafts_and_edits(bond):
    tools = AuthoringTools(bond, ALLOW_UNCOVERED_CONTENT)
    draft = await prepare_document(bond, "todo.md", "Buy milk", policy=tools.policy)
    assert isinstance(draft, PreparedVersion)
    await bond.save_version(draft)
    base = (await tools.read_document("todo.md")).version_handle
    changes = [Edit("milk", "tea")]
    assert isinstance(await prepare_edit(bond, "todo.md", changes, base), WriteRejected)
    edited = await prepare_edit(bond, "todo.md", changes, base, policy=tools.policy)
    assert isinstance(edited, PreparedVersion)
    assert edited.data == b"Buy tea"
    assert (await tools.read_document("todo.md")).text == "Buy milk"


async def test_internal_support_is_local_to_each_preview(log):
    first, second = TextLocator(0, 3), TextLocator(4, 7)
    prepared = await log.prepare_version("red red", [
        Citation(CitationKind.UNSOURCED, first, []),
        Citation(CitationKind.QUOTE, second, [DraftRef(first)]),
    ], format=Format.MARKDOWN)
    for name in ("one", "two"):
        version = VersionId(name)
        preview = await log.preview(prepared, version)
        trace = await preview.trace_provenance(ContentRef(version, second))
        assert trace.nodes == [ContentRef(version, second), ContentRef(version, first)]
    assert await log.list_documents() == []


async def test_exact_base_matches_handle_without_enumerating_handle_candidates(bond, monkeypatch):
    tools = AuthoringTools(bond)
    handle = written(await tools.write_document("todo.md", '<bond:cite kind="unsourced">Buy milk</bond:cite>')).version_handle
    version = await bond.resolve_version_id("todo.md")
    changes = [Edit("milk", "tea")]
    draft = '<bond:cite kind="unsourced">Buy tea</bond:cite>'
    expected = await prepare_edit(bond, "todo.md", changes, handle)
    assert isinstance(expected, PreparedVersion) and expected.base_version_id == version

    async def no_scan(bond):
        pytest.fail("an exact base should not need a handle search")

    monkeypatch.setattr(inspection, "refs", no_scan)
    assert await prepare_edit(bond, "todo.md", changes, base_version_id=version) == expected
    assert await prepare_document(bond, None, draft, base_version_id=version) == expected
    assert isinstance(await prepare_document(bond, "todo.md", "uncited", base_version_id=version), WriteRejected)
    assert await bond.resolve_version_id("todo.md") == version


async def test_ambiguous_missing_and_unavailable_bases_are_refused(bond):
    version = await ingest(bond, "book.md", b"Amber")
    handle = (await AuthoringTools(bond).read_document("book.md")).version_handle
    changes = [Edit("Amber", "Honey")]
    draft = '<bond:cite kind="unsourced">Honey</bond:cite>'
    for base, exact in [(handle, version), (None, VersionId("absent"))]:
        for result in [
            await prepare_document(bond, "book.md", draft, base, base_version_id=exact),
            await prepare_edit(bond, "book.md", changes, base, base_version_id=exact),
        ]:
            assert isinstance(result, WriteRejected) and "base_version_id" in result.issues[0]
    assert isinstance(await prepare_edit(bond, "book.md", changes), WriteRejected)


async def test_exact_base_preserves_host_conflict_checks(bond):
    first = await ingest(bond, "first.md", b"Milk")
    second = await ingest(bond, "second.md", b"Tea")
    draft = '<bond:cite kind="unsourced">Coffee</bond:cite>'
    mismatch = await prepare_document(bond, "first.md", draft, base_version_id=second)
    assert isinstance(mismatch, WriteRejected)
    pending = await prepare_document(bond, "first.md", draft, base_version_id=first)
    assert isinstance(pending, PreparedVersion)
    newer = await ingest(bond, "first.md", b"Juice", replace=True)
    with pytest.raises(WriteError):
        await bond.save_version(pending)
    assert await bond.resolve_version_id("first.md") == newer
