"""Bond on a system of record it doesn't own, here a folder: the customer's files are the documents, and Bond keeps
only provenance beside them, in .bond. Nothing of Bond's lives anywhere but the folder, so a fresh engine on it
answers as the first did.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from bond import BondError, Citation, CitationKind, Format, Ref, TextLocator, VersionLocator, WriteError, api
from bond.authoring import Edit, ToolError
from bond.folder import Folder
from bond.ids import hash_bytes
from bond.importers import reducto
from bond.manifest import from_manifest, manifest
from bond.models import IssueCode, SupportStatus
from bond.sync import Bond, Tools, call, details
from conftest import FIXTURES, local, refused, written

POLICY = (FIXTURES / "policy_ip112.md").read_bytes()
FAX = (FIXTURES / "fax_case_001.pdf").read_bytes()
PARSE = (FIXTURES / "fax_case_001.reducto.json").read_bytes()

QUOTE = "at least 6 weeks of written notice to the landlord"


def scenario(bond: Bond, policy_name: str = "policy", fax_name: str = "fax") -> dict[str, Any]:
    """Ingest a policy and a fax, record the fax's transcription, then write, refuse, edit and race as an agent."""
    tools = Tools(bond)
    bond.ingest(policy_name, POLICY)
    pdf = bond.ingest(fax_name, FAX, format=Format.PDF).version
    bond.write_document(f"{fax_name}.reducto", PARSE, reducto.citations(PARSE, pdf), format=Format.JSON)
    policy, fax = bond.document(policy_name).head, bond.document(fax_name).head

    hits = tools.search("written notice to the landlord", document=policy_name)
    draft = (f'# <bond:cite kind="unsourced">Summary</bond:cite>\n\n'
             f'<bond:cite kind="quote" from="{hits[0].handle}">{hits[0].text}</bond:cite>\n')
    first = written(tools.write("summary.md", draft))
    second = written(tools.edit("summary.md", [Edit("Summary", "Notice")], first.base))
    # The head: a folder keeps no earlier version's bytes, so what Bond reads of the first is gone with them.
    whole = Ref(bond.document("summary.md").head, VersionLocator())
    race = refused(tools.write("summary.md", draft.replace("Summary", "Overview"), first.base))
    uncited = refused(tools.write("other.md", "Words nobody cited.\n"))

    trace = bond.trace(whole)
    return {
        "hits": [(h.handle, h.text) for h in hits],
        "first": (first.base, first.advanced, first.support),
        "second": (second.base, second.advanced, second.support),
        "race": race,
        "uncited": uncited,
        "documents": [(d.name, d.head) for d in bond.documents()],
        "support": bond.check_support(whole).status,
        "trace": (sorted(map(repr, trace.nodes)), len(trace.edges), trace.complete),
        "verify": bond.verify(bond.document("summary.md").head),
        "transcriptions": [(t.version, t.documents) for t in bond.transcriptions_of(fax)],
        "cited_by": sorted(c.id for c in bond.cited_by(Ref(policy, VersionLocator()))),
        "counts": details.citation_counts(bond),
        "edges": sorted(map(repr, details.citation_edges(bond))),
    }


def cite_policy(bond: Bond, document: str = "notes/summary.md") -> str:
    """Write a summary quoting the policy, as an agent would; its document's name."""
    tools = Tools(bond)
    [hit] = tools.search(QUOTE, document="policies/ip112.md")
    written(tools.write(document, f'<bond:cite kind="quote" from="{hit.handle}">{hit.text}</bond:cite>\n'))
    return document


def with_policy(root: Path) -> Bond:
    (root / "policies").mkdir()
    (root / "policies" / "ip112.md").write_bytes(POLICY)  # put there by a person, not through Bond
    return Bond(Folder(root).bond())


def test_an_agent_works_end_to_end_in_a_folder(tmp_path: Path):
    bond = local(tmp_path)
    found = scenario(bond, "policy.md", "fax.pdf")
    assert found["support"] is SupportStatus.PARTIALLY_SUPPORTED and found["verify"] == []  # its heading is unsourced
    assert any("changed since the base" in i for i in found["race"])
    assert any("no citation covers" in i for i in found["uncited"])
    assert found["trace"][2]  # complete, down to the policy's source
    assert {name for name, _ in found["documents"]} == {
        "policy.md", "fax.pdf", "fax.pdf.reducto", "summary.md"}
    assert sorted(p.name for p in tmp_path.iterdir()) == [".bond", "fax.pdf", "fax.pdf.reducto", "policy.md",
                                                          "summary.md"]


def test_everything_bond_knows_is_in_the_folder(tmp_path: Path):
    bond = with_policy(tmp_path)
    summary = bond.document(cite_policy(bond)).head
    again = Bond(Folder(tmp_path).bond())  # a fresh engine: no state but the folder's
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
    assert policy == hash_bytes(POLICY)  # a source is its sha256: Bond needs no manifest for it
    [kept] = list((tmp_path / ".bond" / "manifests").iterdir())  # the summary's alone
    assert kept.stem == bond.document("notes/summary.md").head
    noted = [json.loads(p.read_text())["name"] for p in (tmp_path / ".bond" / "documents").iterdir()]
    assert sorted(noted) == ["notes/summary.md", "policies/ip112.md"]  # the cited source is noted, so edits show


def test_a_source_changed_or_removed_after_it_was_cited_is_reported_never_trusted(tmp_path: Path):
    bond = with_policy(tmp_path)
    summary = bond.document(cite_policy(bond)).head
    policy = bond.document("policies/ip112.md").head
    source = tmp_path / "policies" / "ip112.md"
    source.write_bytes(POLICY.replace(b"6 weeks", b"8 weeks"))
    fresh = Bond(Folder(tmp_path).bond())  # Bond keeps no copy: the version the summary cites is gone with the edit
    assert fresh.search("8 weeks of written notice")  # the folder's file is the document now
    assert {(i.code, i.version) for i in fresh.verify(summary)} == {(IssueCode.BLOB_MISSING, policy)}
    source.unlink()  # gone from the folder, so from the workspace: what cited it can't be checked here
    assert {(i.code, i.version) for i in Bond(Folder(tmp_path).bond()).verify(summary)} == {(IssueCode.UNREACHABLE, policy)}


def test_an_output_never_passes_for_a_source(tmp_path: Path):
    bond = with_policy(tmp_path)
    name = cite_policy(bond)
    summary = bond.document(name).head
    (tmp_path / name).write_text("Edited by hand: no citations at all.\n")
    folder = Folder(tmp_path)
    assert folder.drift() == [name]
    again = Bond(folder.bond())
    assert again.document(name).head == summary  # still the version Bond wrote, never the edit as a source
    assert {(i.code, i.version) for i in again.verify(summary)} == {(IssueCode.BLOB_MISSING, summary)}
    assert again.search("written notice") and not again.search("Edited by hand")  # one edit breaks no search
    assert "can't be read" in str(pytest.raises(ToolError, Tools(again).read, name).value)
    (tmp_path / name).unlink()  # a person removed it: it's no longer a document
    assert again.find(name) is None and folder.drift() == []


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
                                  "notes\\x.md", "policies", "policies/ip112.md/x.md"])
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
    other = Bond(Folder(tmp_path).bond())  # another process on the same folder
    unsourced = [Citation(CitationKind.UNSOURCED, TextLocator(0, 9), [])]
    one = bond.plan_write(name, "Draft one", unsourced, base=base)
    two = other.plan_write(name, "Draft two", unsourced, base=base)  # both planned from the same head
    bond.commit(one)
    with pytest.raises(WriteError) as refusal:
        other.commit(two)
    assert refusal.value.codes == [IssueCode.STALE_BASE]
    assert bond.document(name).head == one.version and (tmp_path / name).read_text() == "Draft one"
    [held] = [json.loads(e.read_text())["held"] for e in (tmp_path / ".bond" / "documents").glob("*.json")
              if json.loads(e.read_text())["name"] == name]
    assert [c["version"] for c in held] == [base, one.version]


def test_without_keep_the_engine_plans_but_stores_nothing(tmp_path: Path):
    folder = Folder(tmp_path)
    bond = Bond(api.Bond(folder, folder.workspace))
    plan = bond.plan_ingest("policy.md", POLICY)
    assert plan.new is not None and bond.documents() == []
    with pytest.raises(BondError, match="opened without keep"):
        bond.commit(plan)
    call(folder.keep, plan)  # the host keeps it its own way, and the engine reads it from there
    assert bond.document("policy.md").head == plan.new.id
    assert bond.search("written notice")


def test_a_source_a_person_edits_after_it_was_cited_is_superseded_evidence(tmp_path: Path):
    bond = with_policy(tmp_path)
    tools = Tools(bond)
    [old] = tools.search(QUOTE, document="policies/ip112.md")
    draft = f'<bond:cite kind="quote" from="{old.handle}">{old.text}</bond:cite>\n'
    written(tools.write("first.md", draft))  # noted in the policy's history when cited
    first = bond.document("first.md").head
    (tmp_path / "policies" / "ip112.md").write_bytes(POLICY + b"\nRevised.\n")
    policy = bond.document("policies/ip112.md")
    history = bond.history("policies/ip112.md")
    assert len(history) == 2 and history[-1] == policy.head and policy.versions == (history[0],)
    assert bond.trace(Ref(first, VersionLocator())).newer  # what first.md rests on has a newer version now


def test_a_manifest_depends_on_its_version_alone(tmp_path: Path):
    bond = with_policy(tmp_path)
    plan = bond.plan_write("note.md", "A note.", [Citation(CitationKind.UNSOURCED, TextLocator(0, 7), [])])
    assert plan.new is not None
    assert manifest(plan.new) == manifest(plan.new)  # keeping one version twice gives the same bytes
    assert json.loads(manifest(plan.new))["bond_manifest"] == 2 and "created_at" not in json.loads(manifest(plan.new))
    with pytest.raises(BondError, match="format 3"):
        from_manifest(manifest(plan.new).replace(b'"bond_manifest":2', b'"bond_manifest":3'))


def test_an_agent_recovers_a_document_a_person_edited_by_writing_it_again(tmp_path: Path):
    bond = with_policy(tmp_path)
    name = cite_policy(bond)
    (tmp_path / name).write_text("Edited by hand.\n")
    tools = Tools(Bond(Folder(tmp_path).bond()))  # a fresh engine: Bond's checked version can't be read now
    with pytest.raises(ToolError) as told:
        tools.read(name, citations=True)
    base = str(told.value).rsplit("base=", 1)[1].strip("'")  # read names the base to write from
    assert base == bond.document(name).head[:12]
    [issue] = refused(tools.edit(name, [Edit("hand", "Bond")], base))
    assert "can't be edited" in issue and f"base={base!r}" in issue
    [hit] = tools.search(QUOTE, document="policies/ip112.md")
    written(tools.write(name, f'<bond:cite kind="quote" from="{hit.handle}">{hit.text}</bond:cite>\n', base))
    assert Folder(tmp_path).drift() == [] and (tmp_path / name).read_text().startswith(QUOTE)
