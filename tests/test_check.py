"""Checking a write apart from keeping it: check returns the PreparedVersion a host keeps, and put hands it over."""

from __future__ import annotations

import pytest

from bond import (
    Citation,
    CitationKind,
    ContentRef,
    Format,
    IssueCode,
    TextLocator,
    VersionId,
    WholeVersionLocator,
    WriteError,
)
from bond.folder import FolderBackend
from conftest import folder, ingest, local

TEXT = "A note."
WHOLE = [Citation(CitationKind.SOURCE, WholeVersionLocator(), [])]


async def test_checking_stores_nothing_and_put_keeps_it(bond):
    output = await bond.prepare_version(TEXT, WHOLE, format=Format.MARKDOWN, document_name="note")
    assert (output.document_name, output.data) == ("note", TEXT.encode())
    assert await bond.list_documents() == []
    version = await bond.save_version(output)
    assert (await bond.resolve_version_id("note")) == version == output.manifest_hash  # a folder's ref


async def test_check_refuses_with_every_issue_a_write_would_have(bond):
    with pytest.raises(WriteError) as checked:
        await bond.prepare_version("Uncovered words.", [], format=Format.MARKDOWN, document_name="note")
    with pytest.raises(WriteError) as written:
        await bond.write_version("Uncovered words.", [], format=Format.MARKDOWN, document_name="note")
    assert checked.value.codes == written.value.codes == [IssueCode.UNCOVERED_CONTENT]


async def test_putting_twice_is_harmless(bond):
    output = await bond.prepare_version(TEXT, WHOLE, format=Format.MARKDOWN, document_name="note")
    assert await bond.save_version(output) == await bond.save_version(output)
    assert [d.name for d in await bond.list_documents()] == ["note"]


async def test_an_output_its_host_wont_put_where_asked_keeps_nothing(bond):
    first = await bond.write_version(TEXT, WHOLE, format=Format.MARKDOWN, document_name="note")
    late = await bond.prepare_version("Mine.", WHOLE, format=Format.MARKDOWN, document_name="note", base_version_id=first)
    await bond.write_version("Theirs.", WHOLE, format=Format.MARKDOWN, document_name="note", base_version_id=first)
    with pytest.raises(WriteError) as e:
        await bond.save_version(late)
    assert e.value.codes == [IssueCode.STALE_BASE]
    assert await bond.backend.read_manifests([VersionId(late.manifest_hash)]) == {}


async def test_an_output_is_put_from_another_bond_of_its_workspace(bond):
    output = await bond.prepare_version(TEXT, WHOLE, format=Format.MARKDOWN, document_name="note")
    other = FolderBackend(folder(bond).root).open_workspace()  # another engine on the same folder
    version = await other.save_version(output)
    assert (await bond.resolve_version_id("note")) == version


async def test_a_write_may_cite_a_linked_workspace(bond):
    policies = local(folder(bond).root.parent / "policies")
    text = b"Six weeks of written notice."
    policy = await ingest(policies, "policy.md", text)
    bond.set_readable_workspaces([policies])
    quoted = [Citation(CitationKind.QUOTE, TextLocator(0, len(text)), [ContentRef(policy, TextLocator(0, len(text)))])]
    await bond.write_version(text, quoted, format=Format.MARKDOWN, document_name="summary")
    assert [d.name for d in await bond.list_documents()] == ["summary"]  # cited where it is, not copied
