"""A folder as the system of record: the customer's files are the documents, and Bond keeps only provenance beside
them, in .bond. Nothing of Bond's lives anywhere else, so a fresh engine on the folder answers as the first did.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_host import POLICY, scenario

from bond import Bond, Citation, CitationKind, Ref, TextLocator, VersionLocator, WriteError
from bond.authoring import Tools
from bond.folder import Folder
from bond.models import IssueCode, SupportStatus
from bond.storage.local import MemoryBlobs
from bond.storage.store import MemoryStore
from conftest import refused, written

QUOTE = "at least 6 weeks of written notice to the landlord"


def cite_policy(bond: Bond, document: str = "notes/summary.md") -> str:
    """Write a summary quoting the policy, as an agent would; its document's name."""
    tools = Tools(bond)
    [hit] = tools.search(QUOTE, document="policies/ip112.md")
    written(tools.write(document, f'<bond:cite kind="quote" from="{hit.handle}">{hit.text}</bond:cite>\n'))
    return document


def with_policy(root: Path) -> Bond:
    (root / "policies").mkdir()
    (root / "policies" / "ip112.md").write_bytes(POLICY)  # put there by a person, not through Bond
    return Folder.open(root)


def test_a_folder_gets_the_same_answers_as_bonds_own_storage(tmp_path: Path):
    on_folder = scenario(Folder.open(tmp_path), "policy.md", "fax.pdf")
    on_bond = scenario(Bond.open(MemoryStore(), MemoryBlobs(), "case"), "policy.md", "fax.pdf")
    folder_docs, bond_docs = on_folder.pop("documents"), on_bond.pop("documents")
    assert isinstance(folder_docs, list) and isinstance(bond_docs, list)
    assert sorted(folder_docs) == sorted(bond_docs)  # a folder lists by file time, Bond's storage by filing
    assert on_folder == on_bond


def test_everything_bond_knows_is_in_the_folder(tmp_path: Path):
    bond = with_policy(tmp_path)
    summary = bond.document(cite_policy(bond)).head
    again = Folder.open(tmp_path)  # a fresh engine: no state but the folder's
    assert again.workspace == bond.workspace
    assert again.verify(summary) == []
    assert again.check_support(Ref(summary, VersionLocator())).status is SupportStatus.SUPPORTED
    assert again.trace(Ref(summary, VersionLocator())).complete
    assert QUOTE in (tmp_path / "notes" / "summary.md").read_text()  # the output is a plain file, for people


def test_a_source_needs_nothing_from_bond_until_it_is_cited(tmp_path: Path):
    bond = with_policy(tmp_path)
    assert bond.document("policies/ip112.md").head
    assert list((tmp_path / ".bond" / "manifests").iterdir()) == []
    cite_policy(bond)
    policy = bond.document("policies/ip112.md").head
    assert (tmp_path / ".bond" / "manifests" / f"{policy}.json").is_file()  # pinned when cited


def test_a_source_changed_or_removed_after_it_was_cited_still_verifies(tmp_path: Path):
    bond = with_policy(tmp_path)
    summary = bond.document(cite_policy(bond)).head
    source = tmp_path / "policies" / "ip112.md"
    source.write_bytes(POLICY.replace(b"6 weeks", b"8 weeks"))
    assert bond.search("8 weeks of written notice")  # the folder's file is the document now
    assert bond.verify(summary) == []
    source.unlink()
    assert Folder.open(tmp_path).verify(summary) == []


def test_an_output_never_passes_for_a_source(tmp_path: Path):
    bond = with_policy(tmp_path)
    name = cite_policy(bond)
    summary = bond.document(name).head
    (tmp_path / name).write_text("Edited by hand: no citations at all.\n")
    folder = Folder(tmp_path)
    assert folder.drift() == [name]
    again = Bond(folder, folder.workspace, keep=folder.keep)
    assert again.document(name).head == summary  # still what Bond wrote, pinned
    assert again.check_support(Ref(summary, VersionLocator())).status is SupportStatus.SUPPORTED
    (tmp_path / name).unlink()
    assert again.document(name).head == summary and folder.drift() == [name]


def test_the_next_write_puts_an_output_back_in_its_file(tmp_path: Path):
    bond = with_policy(tmp_path)
    name = cite_policy(bond)
    (tmp_path / name).write_text("Edited by hand.\n")
    tools = Tools(bond)
    base = bond.document(name).head
    [hit] = tools.search(QUOTE, document="policies/ip112.md")
    written(tools.write(name, f'<bond:cite kind="quote" from="{hit.handle}">{hit.text}</bond:cite>.\n', base))
    assert Folder(tmp_path).drift() == []
    assert (tmp_path / name).read_text().startswith(QUOTE)


@pytest.mark.parametrize("name", ["../outside.md", "/tmp/outside.md", ".bond/x.md", "a/../../outside.md",
                                  "notes\\x.md", "no-suffix"])
def test_no_name_writes_outside_the_folder(tmp_path: Path, name: str):
    bond = with_policy(tmp_path)
    tools = Tools(bond)
    [hit] = tools.search(QUOTE, document="policies/ip112.md")
    issues = refused(tools.write(name, f'<bond:cite kind="quote" from="{hit.handle}">{hit.text}</bond:cite>\n'))
    assert any("invalid_name" in i or "name" in i for i in issues), issues
    assert not (tmp_path.parent / "outside.md").exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == [".bond", "policies"]


def test_only_files_of_known_formats_are_documents(tmp_path: Path):
    bond = with_policy(tmp_path)
    (tmp_path / "scan.tiff").write_bytes(b"II*\x00")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "notes.md").write_text("Not a document.\n")
    assert [d.name for d in bond.documents()] == ["policies/ip112.md"]


def test_two_writers_from_one_base_cant_both_win(tmp_path: Path):
    bond = with_policy(tmp_path)
    name = cite_policy(bond)
    base = bond.document(name).head
    other = Folder.open(tmp_path)  # another process on the same folder
    unsourced = [Citation(CitationKind.UNSOURCED, TextLocator(0, 9), [])]
    one = bond.plan_write(name, "Draft one", unsourced, base=base)
    two = other.plan_write(name, "Draft two", unsourced, base=base)  # both planned from the same head
    bond.commit(one)
    with pytest.raises(WriteError) as refusal:
        other.commit(two)
    assert refusal.value.codes == [IssueCode.STALE_BASE]
    assert bond.document(name).head == one.version and (tmp_path / name).read_text() == "Draft one"
    entries = list((tmp_path / ".bond" / "documents").glob("*.json"))
    assert [json.loads(e.read_text())["head"] for e in entries] == [one.version]
