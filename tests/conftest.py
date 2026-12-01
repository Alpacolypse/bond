from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

import case_001
from bond import Bond, Citation, ContentRef, Format, VersionId, WriteError, engine
from bond.authoring import WriteRejected, WriteResult, WriteSuccess
from bond.backend import VersionContent
from bond.folder import FolderBackend
from bond.ids import dumps, hash_bytes
from bond.manifest import manifest
from bond.models import DocumentEntry, Issue, PreparedVersion, WorkspaceInfo
from bond.parsers.base import Malformed
from bond.parsers.json import JsonDoc
from bond.sources import add_source
from bond.timestamps import now
from bond.workspaces import FixedWorkspaces

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"


def local(root: Path, readable_workspaces: Iterable[Bond] = ()) -> Bond:
    """A workspace on the folder at root, made if missing."""
    root.mkdir(parents=True, exist_ok=True)
    return FolderBackend(root).open_workspace(list(readable_workspaces))


def folder(bond: Bond) -> FolderBackend:
    """The folder a workspace is, for tests that reach behind the engine."""
    backend = bond.backend
    assert isinstance(backend, FolderBackend)
    return backend


async def ingest(bond: Bond, name: str, source: bytes | str | Path, *, format: Format | None = None,
                 replace: bool = False) -> VersionId:
    """Add a source to bond's host under name (as a person does), and say its ref."""
    return await add_source(bond, name, source, format=format, replace=replace)


async def listed(bond: Bond, name: str) -> DocumentEntry:
    """What bond's host lists under name, which the test knows is there."""
    found = await bond.find_document(name)
    assert found is not None, f"nothing is listed as {name!r}"
    return found


@pytest.fixture
def bond(tmp_path: Path) -> Bond:
    return local(tmp_path / "case")


class Log:
    """A system of record like an agent platform's event log of artifacts, in memory: every version is kept as its
    own artifact under a content-addressed ref, nothing is ever replaced, and names are the host's own (an alias of
    each ref), never a writer's. The shape of a host with no filing, for tests that Bond needs none."""

    def __init__(self, name: str = "case"):
        self.workspace = WorkspaceInfo("ws_" + hash_bytes(name.encode())[:32], name, now())
        self.blobs: dict[VersionId, VersionContent] = {}
        self.stored: dict[VersionId, bytes] = {}  # manifests by ref
        self.listed: list[VersionId] = []  # in the order they were added: the log

    def open_workspace(self, readable_workspaces: Iterable[Bond] = ()) -> Bond:
        return engine.Bond(self, self.workspace, readable_workspaces=list(readable_workspaces))

    def _append(self, ref: VersionId, data: bytes, fmt: Format) -> VersionId:
        self.blobs[ref] = VersionContent(data, fmt)
        if ref not in self.listed:
            self.listed.append(ref)
        return ref

    async def list_documents(self) -> Sequence[DocumentEntry]:
        return [DocumentEntry(ref[-12:], ref, self.blobs[ref].format) for ref in self.listed]

    async def read_contents(self, version_ids: Sequence[VersionId]) -> Mapping[VersionId, VersionContent]:
        return {r: self.blobs[r] for r in version_ids if r in self.blobs}

    async def read_manifests(self, version_ids: Sequence[VersionId]) -> Mapping[VersionId, bytes]:
        return {r: self.stored[r] for r in version_ids if r in self.stored}

    async def save_version(self, prepared_version: PreparedVersion) -> VersionId:
        ref = VersionId(f"log://{self.workspace.id}/{prepared_version.manifest_hash}")
        self.stored[ref] = prepared_version.manifest
        return self._append(ref, prepared_version.data, prepared_version.format)

    async def add_source(self, name: str, data: bytes, format: Format, *, replace: bool = False) -> VersionId:
        return self._append(VersionId(f"log://{self.workspace.id}/{hash_bytes(data)}"), data, format)


@pytest.fixture
def log() -> Bond:
    """A workspace on a system of record with no filing (Log)."""
    return Log().open_workspace()


@pytest.fixture
async def case(bond: Bond) -> dict[str, VersionId]:
    """Case 001 sources ingested and the fax's OCR output imported: document -> version."""
    return await case_001.ingest(bond)


def manifest_path(bond: Bond, version: VersionId) -> Path:
    """Where the manifest of a version Bond wrote is in its folder."""
    path = folder(bond).meta / "manifests" / f"{version}.json"
    assert path.is_file(), f"{version[:12]}… has no manifest: a source has none"
    return path


def rewrite_record(bond: Bond, version: VersionId, change: Callable[[dict[str, Any]], None]) -> None:
    """Change a version's manifest (its JSON, as bond.manifest writes it) behind Bond's back, on either host."""
    host = bond.backend
    if isinstance(host, Log):
        record = json.loads(host.stored[version])
        change(record)
        host.stored[version] = dumps(record).encode()
        return
    path = manifest_path(bond, version)
    record = json.loads(path.read_bytes())
    change(record)
    path.write_bytes(dumps(record).encode())


async def store_unchecked(bond: Bond, content: str, citations: list[Citation], document: str) -> VersionId:
    """Keep a version the way another code path might: with a manifest pinning what it cites, but none of Bond's
    checks."""
    data = content.encode()
    pins = {s.version_id: await bond._pin(s.version_id) for c in citations for s in c.evidence_refs if isinstance(s, ContentRef)}
    body = manifest(hash_bytes(data), Format.MARKDOWN, citations, pins)
    return await bond.backend.save_version(PreparedVersion(data, Format.MARKDOWN, body, document))


async def planned_issues(bond: Bond, document: str, content: str | bytes, citations: list[Citation],
                   **kwargs: Any) -> list[Issue]:
    """Every issue a write would be refused for, found by checking it: nothing is stored."""
    try:
        await bond.prepare_version(content, citations, document_name=document, **kwargs)
    except WriteError as e:
        return e.issues
    return []


def written(out: WriteResult) -> WriteSuccess:
    """A write or edit's outcome, which must be that it went through."""
    assert isinstance(out, WriteSuccess), out
    return out


def refused(out: WriteResult) -> list[str]:
    """The issues a write or edit was refused for; it must have been refused."""
    assert isinstance(out, WriteRejected), out
    return out.issues


def json_doc(text: str) -> JsonDoc:
    """A JSON document the test knows is well-formed."""
    doc = JsonDoc.parse(text)
    assert not isinstance(doc, Malformed), doc
    return doc


async def transcribe(bond: Bond, document: str) -> VersionId:
    """Read the PDF document holds with pypdf, and write its text as `<document>.pypdf`: what a host does with a
    producer's output, here the one Bond runs."""
    from bond.importers import text_layer

    pdf = (await listed(bond, document)).version_id
    output, cited = text_layer.extract_text_with_citations(await bond.read_bytes(pdf), pdf)
    name = f"{document}.pypdf"
    existing = await bond.find_document(name)  # this helper is the only writer of its transcriptions
    return await bond.write_version(output, cited, format=Format.JSON, document_name=name, base_version_id=existing.version_id if existing else None)


def fixed(workspaces: Mapping[str, Bond]) -> FixedWorkspaces:
    """WorkspaceProvider a server is given, read from workspaces as it is then (a test grants and revokes while the server
    runs)."""
    return FixedWorkspaces(workspaces)


@pytest.fixture(scope="session", autouse=True)
def anyio_backend() -> str:
    """Bond runs on asyncio, for every test, so a sync test can use an async fixture too."""
    return "asyncio"
