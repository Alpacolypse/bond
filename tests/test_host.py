"""The engine over a host's resolver: a host that keeps versions in its own system of record gets the same checks,
search, support, trace, verify and transcriptions as Bond's own storage, from tiers 1 and 2 alone.

HostRecord stands in for such a host: it keeps each version's bytes and manifest, and its documents' heads, in
plain dicts, and knows nothing of Bond's Store. The same scenario runs on Bond's own storage and on the host, and
must come out the same, except for what only history gives (superseded-evidence warnings), which a host without
history gives up.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence

import pytest

from bond import Bond, BondError, Format, Ref, VersionLocator, WriteError
from bond.authoring import Edit, Tools
from bond.details import citation_counts, citation_edges
from bond.host import Derived, Found, Record, from_manifest, manifest
from bond.importers.reducto import REDUCTO
from bond.models import DocumentId, DocumentRef, Issue, Version, VersionId, Workspace
from bond.plans import WritePlan
from bond.storage import filing_problem
from bond.storage.local import MemoryBlobs
from bond.storage.store import MemoryStore
from bond.transcription import record
from conftest import FIXTURES, refused, written

POLICY = (FIXTURES / "policy_ip112.md").read_bytes()
FAX = (FIXTURES / "fax_case_001.pdf").read_bytes()
PARSE = (FIXTURES / "fax_case_001.reducto.json").read_bytes()
AT = "2026-11-28T00:00:00Z"


class HostRecord(Derived):
    """A system of record that isn't Bond's: versions (bytes and manifests) and documents' heads, in dicts."""

    def __init__(self) -> None:
        self.manifests: dict[VersionId, bytes] = {}
        self.bytes: dict[str, bytes] = {}
        self.heads: dict[str, DocumentRef] = {}

    # tier 1
    def record(self, version: VersionId) -> Record | None:
        data = self.manifests.get(version)
        return None if data is None else from_manifest(data, version)

    def blob(self, content_hash: str) -> bytes | None:
        return self.bytes.get(content_hash)

    # tier 2
    def versions(self) -> list[Version]:
        return [from_manifest(data, v).version for v, data in self.manifests.items()]

    def documents(self) -> list[DocumentRef]:
        return list(self.heads.values())

    def document(self, name: str) -> DocumentRef | None:
        return self.heads.get(name)

    # how the host keeps what Bond planned
    def keep(self, plan: WritePlan) -> bool:
        if plan.new is not None:
            self.bytes[plan.new.content_hash] = plan.new.data
            self.manifests.setdefault(plan.new.id, manifest(plan.new, AT))
        f = plan.filing
        doc = self.heads.get(f.document)
        if conflict := filing_problem(doc, f.document, f.base, f.version):
            raise WriteError([Issue(conflict.code, conflict.message, hint=conflict.hint)])
        if doc is not None and doc.head == f.version:
            return False
        doc_id = doc.id if doc is not None else DocumentId("doc_" + hashlib.sha256(f.document.encode()).hexdigest()[:32])
        self.heads[f.document] = DocumentRef(doc_id, f.document, f.version, AT, f.title)
        return True


def on_bonds_storage() -> Bond:
    return Bond.open(MemoryStore(), MemoryBlobs(), "case")


def on_a_host() -> tuple[Bond, HostRecord]:
    host = HostRecord()
    return Bond(host, Workspace("ws_" + "0" * 32, "case", AT), keep=host.keep), host


def scenario(bond: Bond, policy_name: str = "policy", fax_name: str = "fax") -> dict[str, object]:
    """Ingest a policy and a fax, record the fax's transcription, then write, refuse, edit and race as an agent."""
    tools = Tools(bond)
    bond.ingest(policy_name, POLICY)
    bond.ingest(fax_name, FAX, format=Format.PDF)
    record(bond, fax_name, REDUCTO, PARSE)
    policy, fax = bond.document(policy_name).head, bond.document(fax_name).head

    hits = tools.search("written notice to the landlord")
    draft = (f'# <bond:cite kind="unsourced">Summary</bond:cite>\n\n'
             f'<bond:cite kind="quote" from="{hits[0].handle}">{hits[0].text}</bond:cite>\n')
    first = written(tools.write("summary.md", draft))
    summary = bond.document("summary.md").head
    whole = Ref(summary, VersionLocator())

    second = written(tools.edit("summary.md", [Edit("Summary", "Notice")], first.base))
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
        "transcriptions": [(t.version, t.producer, t.documents) for t in bond.transcriptions_of(fax)],
        "cited_by": sorted(c.id for c in bond.cited_by(Ref(policy, VersionLocator()))),
        "counts": citation_counts(bond),
        "edges": sorted(map(repr, citation_edges(bond))),
    }


def test_a_host_gets_the_same_answers_as_bonds_own_storage():
    host_bond, _ = on_a_host()
    assert scenario(host_bond) == scenario(on_bonds_storage())


def test_what_the_host_keeps_is_bonds_manifest_and_bytes_and_nothing_else():
    bond, host = on_a_host()
    scenario(bond)
    with pytest.raises(BondError, match="stores nothing of its own"):
        _ = bond.storage
    assert set(host.manifests) == {v.id for v in bond._source.versions()}
    for v, data in host.manifests.items():  # every manifest reads back as the version it was kept under
        assert from_manifest(data).version.id == v
    assert bond.verify(bond.document("summary.md").head) == []


def test_without_keep_the_engine_plans_but_stores_nothing():
    host = HostRecord()
    bond = Bond(host, Workspace("ws_" + "1" * 32, "case", AT))
    plan = bond.plan_ingest("policy", POLICY)
    assert plan.new is not None and host.manifests == {}
    with pytest.raises(Exception, match="opened without keep"):
        bond.commit(plan)
    host.keep(plan)  # the host keeps it its own way, and the engine reads it from there
    assert bond.document("policy").head == plan.new.id
    assert bond.search("written notice")


def test_without_history_a_host_gives_up_only_warnings_about_superseded_evidence():
    def cite_old_policy(bond: Bond) -> list[str]:
        tools = Tools(bond)
        bond.ingest("policy", POLICY)
        old = tools.search("written notice to the landlord")[0]
        bond.ingest("policy", POLICY + b"\nRevised.\n", base=bond.document("policy").head)
        draft = f'<bond:cite kind="quote" from="{old.handle}">{old.text}</bond:cite>\n'
        return written(tools.write("summary.md", draft)).warnings

    host_bond, _ = on_a_host()
    assert cite_old_policy(on_bonds_storage())  # Bond's history knows the policy moved past the cited version
    assert cite_old_policy(host_bond) == []  # a host with heads alone doesn't: no document holds the old version


# --- a host's own search, grounded by Bond ---


class Index:
    """A host's search: it answers queries with passages it indexed, as a keyword or vector index would."""

    def __init__(self, answers: dict[str, list[Found]]):
        self.answers = answers
        self.asked: list[tuple[str, Sequence[str] | None]] = []

    def search(self, query: str, documents: Sequence[str] | None, limit: int) -> Sequence[Found]:
        self.asked.append((query, documents))
        return self.answers.get(query, [])[:limit]


def searched(answers: dict[str, list[Found]]) -> tuple[Bond, Index]:
    index = Index(answers)
    bond = Bond.open(MemoryStore(), MemoryBlobs(), "case", searcher=index)
    bond.ingest("policy", POLICY)
    bond.ingest("fax", FAX, format=Format.PDF)
    record(bond, "fax", REDUCTO, PARSE)
    return bond, index


def test_bond_grounds_what_a_hosts_search_found_in_exact_spans():
    passage = "at least 6 weeks of written notice to the landlord"
    bond, index = searched({"how long must a tenant wait?": [Found("policy", passage)]})
    hits = bond.discover("how long must a tenant wait?")
    assert index.asked == [("how long must a tenant wait?", None)]
    assert [h.ref for h in hits] == [h.ref for h in bond.search(passage)]  # the span search would pin
    assert hits[0].documents == ["policy"]


def test_a_hosts_search_cant_reach_past_the_workspace_or_invent_text():
    bond, _ = searched({"q": [
        Found("someone-elses-case", "written notice"),  # not in this workspace: the resolver decides what is
        Found("policy", "words the policy never says"),  # not in the document: nothing to pin
        Found("policy", "written notice", VersionId("0" * 64)),  # a version this workspace doesn't hold
    ]})
    assert bond.discover("q") == []


def test_a_passage_of_a_pdf_is_grounded_in_its_transcription():
    bond, _ = searched({"who sent the fax?": [Found("fax", "Riverside Tenants Union")]})
    hits = bond.discover("who sent the fax?")
    assert hits and {h.ref.version for h in hits} == {bond.document("fax.reducto").head}
    assert any(bond.check_support(h.ref).status.value == "supported" for h in hits)  # a block read from a page


def test_without_a_searcher_discover_is_search():
    bond = on_bonds_storage()
    bond.ingest("policy", POLICY)
    assert bond.discover("written notice") == bond.search("written notice")


def test_an_agents_search_goes_to_the_hosts_search_and_within_stays_literal():
    passage = "at least 6 weeks of written notice to the landlord"
    bond, index = searched({"notice period": [Found("policy", passage)]})
    tools = Tools(bond)
    [hit] = tools.search("notice period")
    assert hit.text == passage and index.asked == [("notice period", None)]
    [inner] = tools.search("6 weeks", within=hit.handle)
    assert inner.text == "6 weeks" and len(index.asked) == 1
    tools.search("notice period", document="policy")
    assert index.asked[-1] == ("notice period", ["policy"])
