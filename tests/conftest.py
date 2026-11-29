from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

import case_001
from bond import Bond, Citation, Format, VersionId, WriteError
from bond.api import Links
from bond.authoring import Outcome, Refused, Written
from bond.folder import Folder
from bond.host import filing_problem
from bond.ids import dumps, hash_bytes, version_id
from bond.manifest import NewVersion, Record, from_manifest, manifest, now, source_version
from bond.models import DocumentId, DocumentRef, HistoryEntry, Issue, Version, Workspace
from bond.parsers import JsonDoc, Malformed
from bond.plans import FilingChange, WritePlan

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"


def local(root: Path, links: Links = ()) -> Bond:
    """A workspace on the folder at root, made if missing."""
    root.mkdir(parents=True, exist_ok=True)
    return Folder(root).bond(links)


def folder(bond: Bond) -> Folder:
    """The folder a workspace is, for tests that reach behind the engine."""
    resolver = bond._source.resolver
    assert isinstance(resolver, Folder)
    return resolver


@pytest.fixture
def bond(tmp_path: Path) -> Bond:
    return local(tmp_path / "case")


class Versioned:
    """A system of record that keeps every version of every document, as S3 versioning, git or a document platform's
    revisions do, in memory: for testing what Bond does with superseded versions, which a plain folder doesn't keep."""

    def __init__(self, name: str = "case"):
        self.workspace = Workspace("ws_" + hash_bytes(name.encode())[:32], name, now())
        self.manifests: dict[VersionId, bytes] = {}
        self.kept_at: dict[VersionId, str] = {}
        self.data: dict[str, bytes] = {}
        self.docs: dict[str, tuple[DocumentRef, list[HistoryEntry]]] = {}

    def bond(self, links: Links = ()) -> Bond:
        return Bond(self, self.workspace, keep=self.keep, links=links)

    def record(self, version: VersionId) -> Record | None:
        found = self.manifests.get(version)
        return None if found is None else from_manifest(found, self.kept_at[version], version)

    def blob(self, content_hash: str) -> bytes | None:
        return self.data.get(content_hash)

    def versions(self) -> list[Version]:
        return sorted((from_manifest(m, self.kept_at[v]).version for v, m in self.manifests.items()),
                      key=lambda v: (v.created_at, v.id))

    def documents(self) -> list[DocumentRef]:
        return [doc for doc, _ in self.docs.values()]

    def document(self, name: str) -> DocumentRef | None:
        found = self.docs.get(name)
        return None if found is None else found[0]

    def history(self, document: DocumentId) -> list[HistoryEntry]:
        return next((list(h) for doc, h in self.docs.values() if doc.id == document), [])

    def holding(self, version: VersionId) -> list[DocumentRef]:
        return [doc for doc, h in self.docs.values() if any(e.version == version for e in h)]

    def keep(self, plan: WritePlan) -> bool:
        f = plan.filing
        doc = self.document(f.document)
        if conflict := filing_problem(doc, f.document, f.base, f.version):
            raise WriteError([conflict.issue()])
        if plan.new is not None:
            self.data[plan.new.content_hash] = plan.new.data
            self.manifests.setdefault(plan.new.id, manifest(plan.new))
            self.kept_at.setdefault(plan.new.id, now())
        history = [] if doc is None else self.docs[f.document][1]
        advanced = doc is None or doc.head != f.version
        if advanced:
            history.append(HistoryEntry(len(history) + 1, f.version, f.base, now()))
        title = f.title if f.title is not None else (doc.title if doc else None)
        made = DocumentRef(DocumentId("doc_" + hash_bytes(f.document.encode())[:32]), f.document, f.version,
                           doc.created_at if doc else now(), title)
        self.docs[f.document] = (made, history)
        return advanced


@pytest.fixture
def versioned() -> Bond:
    """A workspace on a system of record that keeps every version (Versioned)."""
    return Versioned().bond()


@pytest.fixture
def case(bond: Bond) -> dict[str, VersionId]:
    """Case 001 sources ingested and the fax's OCR output imported: document -> version."""
    return case_001.ingest(bond)


def manifest_path(bond: Bond, version: VersionId) -> Path:
    """Where a version's manifest is in its folder; written first for a source Bond keeps none for yet."""
    path = folder(bond).meta / "manifests" / f"{version}.json"
    if not path.is_file():
        v = bond._version(version)
        path.write_bytes(manifest(source_version(bond.blob(version), v.format)))
    return path


def rewrite_record(bond: Bond, version: VersionId, change: Callable[[dict[str, Any]], None]) -> None:
    """Change a version's manifest (its JSON, as bond.manifest writes it) behind Bond's back, on either host."""
    host = bond._source.resolver
    if isinstance(host, Versioned):
        record = json.loads(host.manifests[version])
        change(record)
        host.manifests[version] = dumps(record).encode()
        return
    path = manifest_path(bond, version)
    record = json.loads(path.read_bytes())
    change(record)
    path.write_bytes(dumps(record).encode())


def store_unchecked(bond: Bond, content: str, citations: list[Citation], document: str) -> VersionId:
    """Keep a version the way another code path might: with a valid id, but none of Bond's checks."""
    data = content.encode()
    version = version_id(hash_bytes(data), Format.MARKDOWN, citations)
    new = NewVersion(version, hash_bytes(data), Format.MARKDOWN, data, citations)
    host = bond._source.resolver
    assert isinstance(host, Folder | Versioned)
    host.keep(WritePlan(bond.workspace.id, new, FilingChange(document, version, None)))
    return version


def planned_issues(bond: Bond, document: str, content: str | bytes, citations: list[Citation],
                   **kwargs: Any) -> list[Issue]:
    """Every issue a write would be refused for, filing included, found by planning it: nothing is stored."""
    try:
        bond.plan_write(document, content, citations, **kwargs)
    except WriteError as e:
        return e.errors
    return []


def written(out: Outcome) -> Written:
    """A write or edit's outcome, which must be that it went through."""
    assert isinstance(out, Written), out
    return out


def refused(out: Outcome) -> list[str]:
    """The issues a write or edit was refused for; it must have been refused."""
    assert isinstance(out, Refused), out
    return out.issues


def json_doc(text: str) -> JsonDoc:
    """A JSON document the test knows is well-formed."""
    doc = JsonDoc.parse(text)
    assert not isinstance(doc, Malformed), doc
    return doc
