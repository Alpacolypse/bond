"""Bond on a system of record it doesn't own, here a folder: the customer's files are the documents, and Bond keeps
only provenance beside them, in .bond. Nothing of Bond's lives anywhere but the folder, so a fresh engine on it
answers as the first did.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from bond import (
    Bond,
    BondError,
    Citation,
    CitationKind,
    ContentRef,
    Format,
    TextLocator,
    VersionId,
    WholeVersionLocator,
    WriteError,
    workspace_queries,
)
from bond import folder as folder_module
from bond.authoring import AuthoringTools, Edit, ToolError
from bond.folder import FolderBackend
from bond.ids import hash_bytes, ref_digest
from bond.importers import reducto
from bond.manifest import from_manifest
from bond.models import IssueCode, SourceChainStatus
from conftest import FIXTURES, ingest, listed, local, refused, written

POLICY = (FIXTURES / "policy_ip112.md").read_bytes()
FAX = (FIXTURES / "fax_case_001.pdf").read_bytes()
PARSE = (FIXTURES / "fax_case_001.reducto.json").read_bytes()

QUOTE = "at least 6 weeks of written notice to the landlord"


async def scenario(bond: Bond, policy_name: str = "policy", fax_name: str = "fax") -> dict[str, Any]:
    """Ingest a policy and a fax, record the fax's transcription, then write, refuse, edit and race as an agent."""
    tools = AuthoringTools(bond)
    await ingest(bond, policy_name, POLICY)
    pdf = (await ingest(bond, fax_name, FAX, format=Format.PDF))
    await bond.write_version(PARSE, reducto.build_citations(PARSE, pdf), format=Format.JSON, document_name=f"{fax_name}.reducto")
    policy, fax = (await bond.resolve_version_id(policy_name)), (await bond.resolve_version_id(fax_name))

    hits = await tools.search_text("written notice to the landlord", document_name=policy_name)
    draft = (f'# <bond:cite kind="unsourced">Summary</bond:cite>\n\n'
             f'<bond:cite kind="quote" from="{hits[0].citation_handle}">{hits[0].text}</bond:cite>\n')
    first = written(await tools.write_document("summary.md", draft))
    second = written(await tools.edit_document("summary.md", [Edit("Summary", "Notice")], first.version_handle))
    # The head: a folder keeps no earlier version's bytes, so what Bond reads of the first is gone with them.
    whole = ContentRef((await bond.resolve_version_id("summary.md")), WholeVersionLocator())
    race = refused(await tools.write_document("summary.md", draft.replace("Summary", "Overview"), first.version_handle))
    uncited = refused(await tools.write_document("other.md", "Words nobody cited.\n"))

    trace = await bond.trace_provenance(whole)
    return {
        "hits": [(h.citation_handle, h.text) for h in hits],
        "first": (first.version_handle, first.source_chain_status),
        "second": (second.version_handle, second.source_chain_status),
        "race": race,
        "uncited": uncited,
        "documents": [(d.name, d.version_id) for d in await bond.list_documents()],
        "support": (await bond.check_source_chains(whole)).status,
        "trace": (sorted(map(repr, trace.nodes)), len(trace.edges), trace.traversal_complete),
        "verify": await bond.verify_provenance(await bond.resolve_version_id("summary.md")),
        "transcriptions": await bond.list_transcription_versions(fax),
        "cited_by": sorted(c.id for c in await bond.find_citations_to(ContentRef(policy, WholeVersionLocator()))),
        "counts": await workspace_queries.citation_counts(bond),
        "edges": sorted(map(repr, await workspace_queries.citation_edges(bond))),
    }


async def cite_policy(bond: Bond, document: str = "notes/summary.md") -> str:
    """Write a summary quoting the policy, as an agent would; its document's name."""
    tools = AuthoringTools(bond)
    [hit] = await tools.search_text(QUOTE, document_name="policies/ip112.md")
    written(await tools.write_document(document, f'<bond:cite kind="quote" from="{hit.citation_handle}">{hit.text}</bond:cite>\n'))
    return document


def with_policy(root: Path) -> Bond:
    (root / "policies").mkdir()
    (root / "policies" / "ip112.md").write_bytes(POLICY)  # put there by a person, not through Bond
    return FolderBackend(root).open_workspace()


async def test_an_agent_works_end_to_end_in_a_folder(tmp_path: Path):
    bond = local(tmp_path)
    found = await scenario(bond, "policy.md", "fax.pdf")
    assert found["support"] is SourceChainStatus.PARTIAL and found["verify"] == []  # its heading is unsourced
    assert any("changed since the base" in i for i in found["race"])
    assert any("no citation covers" in i for i in found["uncited"])
    assert found["trace"][2]  # complete, down to the policy's source
    assert {name for name, _ in found["documents"]} == {
        "policy.md", "fax.pdf", "fax.pdf.reducto", "summary.md"}
    assert sorted(p.name for p in tmp_path.iterdir()) == [".bond", "fax.pdf", "fax.pdf.reducto", "policy.md",
                                                          "summary.md"]


async def test_everything_bond_knows_is_in_the_folder(tmp_path: Path):
    bond = with_policy(tmp_path)
    summary = (await listed(bond, await cite_policy(bond))).version_id
    again = FolderBackend(tmp_path).open_workspace()  # a fresh engine: no state but the folder's
    assert again.workspace == bond.workspace
    assert await again.verify_provenance(summary) == []
    assert (await again.check_source_chains(ContentRef(summary, WholeVersionLocator()))).status is SourceChainStatus.COMPLETE
    assert (await again.trace_provenance(ContentRef(summary, WholeVersionLocator()))).traversal_complete
    assert QUOTE in (tmp_path / "notes" / "summary.md").read_text()  # the output is a plain file, for people


async def test_a_source_needs_nothing_from_bond_until_it_is_cited(tmp_path: Path):
    bond = with_policy(tmp_path)
    assert (await bond.resolve_version_id("policies/ip112.md"))
    assert list((tmp_path / ".bond" / "manifests").iterdir()) == []
    await cite_policy(bond)
    policy = (await bond.resolve_version_id("policies/ip112.md"))
    assert policy == hash_bytes(POLICY)  # a source is its sha256: Bond needs no manifest for it
    [kept] = list((tmp_path / ".bond" / "manifests").iterdir())  # the summary's alone
    assert kept.stem == (await bond.resolve_version_id("notes/summary.md"))
    noted = json.loads((tmp_path / ".bond" / "names.json").read_text())
    assert list(noted) == ["notes/summary.md"]  # what Bond wrote, and nothing of the source it cites


async def test_a_source_changed_or_removed_after_it_was_cited_is_reported_never_trusted(tmp_path: Path):
    bond = with_policy(tmp_path)
    summary = (await listed(bond, await cite_policy(bond))).version_id
    policy = (await bond.resolve_version_id("policies/ip112.md"))
    source = tmp_path / "policies" / "ip112.md"
    source.write_bytes(POLICY.replace(b"6 weeks", b"8 weeks"))
    fresh = FolderBackend(tmp_path).open_workspace()  # Bond keeps no copy: the version the summary cites is gone with the edit
    assert await fresh.search_text("8 weeks of written notice")  # the folder's file is the document now
    assert {(i.code, i.version_id) for i in await fresh.verify_provenance(summary)} == {(IssueCode.UNREACHABLE, policy)}
    source.unlink()  # gone from the folder, so from the workspace: what cited it can't be checked here
    assert {(i.code, i.version_id) for i in await FolderBackend(tmp_path).open_workspace().verify_provenance(summary)} == {(IssueCode.UNREACHABLE, policy)}


async def test_an_output_never_passes_for_a_source(tmp_path: Path):
    bond = with_policy(tmp_path)
    name = await cite_policy(bond)
    summary = (await bond.resolve_version_id(name))
    (tmp_path / name).write_text("Edited by hand: no citations at all.\n")
    folder = FolderBackend(tmp_path)
    assert folder.drift() == [name]
    again = folder.open_workspace()
    assert (await again.resolve_version_id(name)) == summary  # still the version Bond wrote, never the edit as a source
    assert {(i.code, i.version_id) for i in await again.verify_provenance(summary)} == {(IssueCode.BLOB_MISSING, summary)}
    assert await again.search_text("written notice") and not await again.search_text("Edited by hand")  # one edit breaks no search
    with pytest.raises(ToolError) as refused:
        await AuthoringTools(again).read_document(name)
    assert "can't be read" in str(refused.value)
    (tmp_path / name).unlink()  # a person removed it: it's no longer a document
    assert await again.find_document(name) is None and folder.drift() == []


async def test_the_next_write_puts_an_output_back_in_its_file(tmp_path: Path):
    bond = with_policy(tmp_path)
    name = await cite_policy(bond)
    (tmp_path / name).write_text("Edited by hand.\n")
    tools = AuthoringTools(bond)
    base = ref_digest(await bond.resolve_version_id(name))[:12]
    [hit] = await tools.search_text(QUOTE, document_name="policies/ip112.md")
    written(await tools.write_document(name, f'<bond:cite kind="quote" from="{hit.citation_handle}">{hit.text}</bond:cite>.\n', base))
    assert FolderBackend(tmp_path).drift() == []
    assert (tmp_path / name).read_text().startswith(QUOTE)


@pytest.mark.parametrize("name", ["../outside.md", "/tmp/outside.md", ".bond/x.md", "a/../../outside.md",
                                  "notes\\x.md", "policies", "policies/ip112.md/x.md"])
async def test_no_name_writes_outside_the_folder(tmp_path: Path, name: str):
    bond = with_policy(tmp_path)
    tools = AuthoringTools(bond)
    [hit] = await tools.search_text(QUOTE, document_name="policies/ip112.md")
    issues = refused(await tools.write_document(name, f'<bond:cite kind="quote" from="{hit.citation_handle}">{hit.text}</bond:cite>\n'))
    assert any("invalid_name" in i or "name" in i for i in issues), issues
    assert not (tmp_path.parent / "outside.md").exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == [".bond", "policies"]


async def test_only_files_of_known_formats_are_documents(tmp_path: Path):
    bond = with_policy(tmp_path)
    (tmp_path / "scan.tiff").write_bytes(b"II*\x00")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "notes.md").write_text("Not a document.\n")
    assert [d.name for d in await bond.list_documents()] == ["policies/ip112.md"]


async def test_two_writers_from_one_base_cant_both_win(tmp_path: Path):
    bond = with_policy(tmp_path)
    name = await cite_policy(bond)
    base = (await bond.resolve_version_id(name))
    other = FolderBackend(tmp_path).open_workspace()  # another process on the same folder
    unsourced = [Citation(CitationKind.UNSOURCED, TextLocator(0, 9), [])]
    one = await bond.prepare_version("Draft one", unsourced, base_version_id=base, document_name=name)
    two = await other.prepare_version("Draft two", unsourced, base_version_id=base, document_name=name)  # both planned from the same head
    kept = await bond.save_version(one)
    with pytest.raises(WriteError) as refusal:
        await other.save_version(two)
    assert refusal.value.codes == [IssueCode.STALE_BASE]
    assert (await bond.resolve_version_id(name)) == kept and (tmp_path / name).read_text() == "Draft one"


async def test_a_source_a_person_edits_after_it_was_cited_leaves_what_cites_it_unverifiable(tmp_path: Path):
    bond = with_policy(tmp_path)
    tools = AuthoringTools(bond)
    [old] = await tools.search_text(QUOTE, document_name="policies/ip112.md")
    draft = f'<bond:cite kind="quote" from="{old.citation_handle}">{old.text}</bond:cite>\n'
    written(await tools.write_document("first.md", draft))
    first = (await bond.resolve_version_id("first.md"))
    cited = (await bond.resolve_version_id("policies/ip112.md"))
    (tmp_path / "policies" / "ip112.md").write_bytes(POLICY + b"\nRevised.\n")
    # The folder keeps no old bytes: the version first.md cites is gone, said so, never quietly trusted.
    assert (await bond.resolve_version_id("policies/ip112.md")) != cited
    assert [(i.code, i.version_id) for i in await bond.verify_provenance(first)] == [(IssueCode.UNREACHABLE, cited)]


async def test_a_manifest_depends_on_its_version_alone(tmp_path: Path):
    bond = with_policy(tmp_path)
    output = await bond.prepare_version("A note.", [Citation(CitationKind.UNSOURCED, TextLocator(0, 7), [])], document_name="note.md")
    again = await bond.prepare_version("A note.", [Citation(CitationKind.UNSOURCED, TextLocator(0, 7), [])], document_name="note.md")
    assert output.manifest == again.manifest  # keeping one version twice gives the same bytes
    stored = json.loads(output.manifest)
    assert stored["bond_manifest"] == 3 and "created_at" not in stored and "id" not in stored
    with pytest.raises(BondError, match="format 3"):
        from_manifest(output.manifest.replace(b'"bond_manifest":3', b'"bond_manifest":4'), VersionId(output.manifest_hash))


async def test_an_agent_recovers_a_document_a_person_edited_by_writing_it_again(tmp_path: Path):
    bond = with_policy(tmp_path)
    name = await cite_policy(bond)
    (tmp_path / name).write_text("Edited by hand.\n")
    tools = AuthoringTools(FolderBackend(tmp_path).open_workspace())  # a fresh engine: Bond's checked version can't be read now
    with pytest.raises(ToolError) as told:
        await tools.read_document(name, include_citation_markup=True)
    base = str(told.value).rsplit("base_version_handle=", 1)[1].strip("'")  # read names the base to write from
    assert base == ref_digest(await bond.resolve_version_id(name))[:12]
    [issue] = refused(await tools.edit_document(name, [Edit("hand", "Bond")], base))
    assert "can't be edited" in issue and f"base_version_handle={base!r}" in issue
    [hit] = await tools.search_text(QUOTE, document_name="policies/ip112.md")
    written(await tools.write_document(name, f'<bond:cite kind="quote" from="{hit.citation_handle}">{hit.text}</bond:cite>\n', base))
    assert FolderBackend(tmp_path).drift() == [] and (tmp_path / name).read_text().startswith(QUOTE)


def test_lock_retries_windows_access_denied_during_handoff(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    backend = FolderBackend(tmp_path)
    lock = backend.meta / "lock"
    monkeypatch.setattr(folder_module, "sys", SimpleNamespace(platform="win32"))
    original_open = os.open
    failures = iter((PermissionError(13, "lock pending deletion"), FileExistsError(17, "another writer")))

    def opening(path, flags):
        if error := next(failures, None):
            raise error
        return original_open(path, flags)

    with patch.object(folder_module.os, "open", side_effect=opening) as attempt, patch.object(folder_module.time, "sleep") as pause:
        with backend._lock():
            assert lock.is_file()
        assert attempt.call_count == 3
        assert pause.call_count == 2
    assert not lock.exists()


@pytest.mark.parametrize(("platform", "attempts"), [("win32", 2), ("linux", 1)])
def test_lock_reports_persistent_permission_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str, attempts: int):
    backend = FolderBackend(tmp_path)
    monkeypatch.setattr(folder_module, "sys", SimpleNamespace(platform=platform))
    denied = PermissionError(13, "permission denied")
    with patch.object(folder_module.os, "open", side_effect=denied) as attempt, patch.object(folder_module, "time") as clock:
        clock.monotonic.side_effect = [0, 0, folder_module.LOCK_TIMEOUT + 1]
        with pytest.raises(PermissionError) as error, backend._lock():
            pytest.fail("a denied lock must not admit a writer")
        assert error.value is denied
        assert attempt.call_count == attempts
        assert clock.sleep.call_count == attempts - 1
    assert not (backend.meta / "lock").exists()


def test_lock_timeout_preserves_another_writers_lock(tmp_path: Path):
    backend = FolderBackend(tmp_path)
    lock = backend.meta / "lock"
    lock.touch()
    with patch.object(folder_module, "time") as clock:
        clock.monotonic.side_effect = [0, folder_module.LOCK_TIMEOUT + 1]
        with pytest.raises(BondError, match="another writer"), backend._lock():
            pytest.fail("a held lock must not admit another writer")
        clock.sleep.assert_not_called()
    assert lock.is_file()
