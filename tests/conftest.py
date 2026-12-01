from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

import case_001
from bond import Citation, Format, VersionId, WriteError, api
from bond.authoring import Outcome, Refused, Written
from bond.folder import Folder
from bond.host import Document, filing_problem
from bond.ids import dumps, hash_bytes, version_id
from bond.manifest import NewVersion, now
from bond.models import Content, Issue, Workspace, WriteResult
from bond.parsers import JsonDoc, Malformed
from bond.plans import FilingChange, WritePlan
from bond.sync import Bond
from bond.workspaces import Fixed

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"


def local(root: Path, links: Iterable[Bond] = ()) -> Bond:
    """A workspace on the folder at root, made if missing."""
    root.mkdir(parents=True, exist_ok=True)
    return Bond(Folder(root).bond([b._inner for b in links]))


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
        self.data: dict[str, bytes] = {}  # bytes by their sha256
        self.stored: dict[VersionId, bytes] = {}  # manifests by version
        self.docs: dict[str, Document] = {}

    def bond(self, links: Iterable[Bond] = ()) -> Bond:
        return Bond(api.Bond(self, self.workspace, keep=self.keep, links=[b._inner for b in links]))

    async def names(self) -> list[str]:
        return list(self.docs)

    async def documents(self, names: Sequence[str]) -> Mapping[str, Document]:
        return {n: self.docs[n] for n in names if n in self.docs}

    async def contents(self, ids: Sequence[str]) -> Mapping[str, Content]:
        wanted = set(ids)
        found: dict[str, Content] = {}
        for d in self.docs.values():
            for c in (*(d.earlier or ()), d.head):
                if c.id in wanted:
                    found.setdefault(c.id, c)  # the same bytes held in two formats: the first document's
        return found

    async def read(self, sha256s: Sequence[str]) -> Mapping[str, bytes]:
        return {h: self.data[h] for h in sha256s if h in self.data}

    async def manifests(self, versions: Sequence[VersionId]) -> Mapping[VersionId, bytes]:
        return {v: self.stored[v] for v in versions if v in self.stored}

    async def keep(self, plan: WritePlan) -> bool:
        f = plan.filing
        doc = self.docs.get(f.document)
        if conflict := filing_problem(doc.head.id if doc else None, f.document, f.base, f.version):
            raise WriteError([conflict.issue()])
        if plan.new is not None:
            self.data[plan.new.content_hash] = plan.new.data
            if (body := plan.new.manifest) is not None:
                self.stored.setdefault(plan.new.id, body)
        if doc is not None and doc.head.id == f.version:
            if f.title is not None:
                self.docs[f.document] = Document(doc.name, doc.head, f.title, doc.earlier)
            return False
        earlier = () if doc is None else (*(doc.earlier or ()), doc.head)
        title = f.title if f.title is not None else (doc.title if doc else None)
        self.docs[f.document] = Document(f.document, f.content, title, earlier)
        return True


@pytest.fixture
def versioned() -> Bond:
    """A workspace on a system of record that keeps every version (Versioned)."""
    return Versioned().bond()


@pytest.fixture
def case(bond: Bond) -> dict[str, VersionId]:
    """Case 001 sources ingested and the fax's OCR output imported: document -> version."""
    return case_001.ingest(bond)


def manifest_path(bond: Bond, version: VersionId) -> Path:
    """Where the manifest of a version Bond wrote is in its folder."""
    path = folder(bond).meta / "manifests" / f"{version}.json"
    assert path.is_file(), f"{version[:12]}… has no manifest: a source has none"
    return path


def rewrite_record(bond: Bond, version: VersionId, change: Callable[[dict[str, Any]], None]) -> None:
    """Change a version's manifest (its JSON, as bond.manifest writes it) behind Bond's back, on either host."""
    host = bond._source.resolver
    if isinstance(host, Versioned):
        record = json.loads(host.stored[version])
        change(record)
        host.stored[version] = dumps(record).encode()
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
    asyncio.run(host.keep(WritePlan(bond.workspace.id, new, FilingChange(document, new.content, None))))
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


def transcribe(bond: Bond, document: str) -> WriteResult:
    """Read the PDF document holds with pypdf, and write its text as `<document>.pypdf`: what a host does with a
    producer's output, here the one Bond runs."""
    from bond.importers import text_layer

    pdf = bond.document(document).head
    output, cited = text_layer.transcribe(bond.blob(pdf), pdf)
    name = f"{document}.pypdf"
    existing = bond.find(name)  # this helper is the only writer of its transcriptions
    return bond.write_document(name, output, cited, format=Format.JSON, base=existing.head if existing else None)


def fixed(workspaces: Mapping[str, Bond | api.Bond]) -> Fixed:
    """Workspaces a server is given: the async Bonds the test's sync ones wrap, read from workspaces as it is
    then (a test grants and revokes while the server runs)."""
    return Fixed(_Unwrapped(workspaces))


class _Unwrapped(Mapping[str, api.Bond]):
    def __init__(self, workspaces: Mapping[str, Bond | api.Bond]):
        self.workspaces = workspaces

    def __getitem__(self, name: str) -> api.Bond:
        b = self.workspaces[name]
        return b._inner if isinstance(b, Bond) else b

    def __iter__(self):
        return iter(self.workspaces)

    def __len__(self) -> int:
        return len(self.workspaces)
