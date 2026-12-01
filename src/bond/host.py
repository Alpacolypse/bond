"""What a host gives Bond: the versions a caller may read, and a way to keep what Bond wrote.

Bond is an engine: it checks writes, searches, traces and verifies. It isn't the system of record. A host (a
document platform, a case system, an object store, a folder: bond.folder) holds the versions and decides who may
read them, and gives Bond a WorkspaceBackend over one workspace:

- list_documents: what the caller may list and search, each a DocumentEntry (a name, the version's ref and its format);
- read_contents: bytes and format by version ID, for the IDs the caller may read;
- read_manifests: the manifest kept beside each version Bond wrote;
- save_version: keep a version Bond checked (its bytes and manifest), and say its ref;
- optionally (WriteValidator), validate_write: why it wouldn't keep a version, asked while Bond checks it.

A ref is the host's own name for a version (an artifact ref, an object key, a content hash), and never changes what
it names: that is all Bond asks of it. Bond keeps no filing. It never says what a name holds now or held before, and
a write moves no name: what a host lists under which name is the host's alone. Bond(backend, workspace) opens the
engine on a backend, and Bond works out everything else: records, citations, and what cites what.
"""

from __future__ import annotations

from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from .ids import hash_bytes
from .manifest import PreparedVersion, VersionRecord, from_manifest, source_record
from .models import (
    CitationCounts,
    CitationEdge,
    CitationKind,
    DocumentEntry,
    Format,
    Issue,
    StoredCitation,
    Version,
    VersionId,
)


@dataclass(frozen=True)
class VersionContent:
    """A version's bytes, as its host gives them, and the format they are in."""

    data: bytes
    format: Format


class WorkspaceBackend(Protocol):
    """One workspace, as the caller may read it, and where what Bond writes in it is kept. Every lookup but list_documents
    takes a batch and answers for the refs it has, leaving the rest out, so a host answers each with one query. What
    the host leaves out can't be found or cited: that is its access control."""

    async def list_documents(self) -> Sequence[DocumentEntry]:
        """What the caller may list and search: each a name, the ref of the version it names, and its format. Bond
        reads it to list or search the workspace, and to name where a version is listed; it reads bytes only of the
        versions it needs."""
        ...

    async def read_contents(self, version_ids: Sequence[VersionId]) -> Mapping[VersionId, VersionContent]:
        """The bytes each ref names, and their format, for the refs the caller may read. A ref the catalog no longer
        lists may still be read, if the host still has it: what cites it can then still be checked."""
        ...

    async def read_manifests(self, version_ids: Sequence[VersionId]) -> Mapping[VersionId, bytes]:
        """The manifest put kept beside each version Bond wrote (a source has none)."""
        ...

    async def save_version(self, prepared_version: PreparedVersion) -> VersionId:
        """Keep a version Bond checked: its bytes (output.data), and its manifest (output.manifest), which records
        gives back. Returns the ref it is kept under; from then on read and records answer for that ref. Putting the
        same output again is harmless, and may return the same ref. A host that lists what is written under writers'
        names may refuse with WriteError (bond.models: invalid_name, name_taken, stale_base)."""
        ...


@runtime_checkable
class WriteValidator(Protocol):
    """A backend that checks what it keeps during Bond.prepare_version: an artifact schema, a name it can list it
    under. Optional: Bond.prepare_version asks a backend that has it and returns its issues with Bond's own, so a dry run sees
    them; put still refuses (WriteError) what changed in between."""

    async def validate_write(self, prepared_version: PreparedVersion) -> Sequence[Issue]:
        """Why the host wouldn't put output, as issues (bond.models: invalid_content, invalid_name, name_taken,
        stale_base, or its own message under one of those codes); empty if it would."""
        ...


@runtime_checkable
class SourceWriter(Protocol):
    """A backend people add sources to through Bond's tools (bond add, the app view). Optional: most hosts get their
    sources some other way, and an agent never adds one."""

    async def add_source(self, name: str, data: bytes, format: Format, *, replace: bool = False) -> VersionId:
        """Keep data as a source named name, and return its ref. Raises BondError if name is taken, unless replace."""
        ...


class Reads:
    """What Bond's engine reads: a host's WorkspaceBackend, and everything Bond works out from it.

    Bond's own; hosts don't implement it. A version's record is its manifest, or for a source, follows from its
    bytes and format. Inside view(), each thing is read from the host once (per task), and prefetch reads many in one
    batch; outside one, every lookup asks the host."""

    def __init__(self, backend: WorkspaceBackend):
        self.backend = backend

    @contextmanager
    def view(self) -> Generator[None]:
        """A scope (in this task, and those it starts) in which what the host gives is read from it once."""
        views = _VIEWS.get() or {}
        if self in views:  # nested: the outer view's memo stands
            yield
            return
        token = _VIEWS.set({**views, self: _Memo()})
        try:
            yield
        finally:
            _VIEWS.reset(token)

    def _memo(self) -> _Memo:
        return (_VIEWS.get() or {}).get(self) or _Memo()

    def changed(self) -> None:
        """The host kept a write: its catalog may have changed since this view read it."""
        if (memo := (_VIEWS.get() or {}).get(self)) is not None:
            memo.catalog, memo.records = None, None

    # --- the catalog ---

    async def list_documents(self) -> list[DocumentEntry]:
        memo = self._memo()
        if memo.catalog is None:
            memo.catalog = list(await self.backend.list_documents())
        return memo.catalog

    async def find_document(self, name: str) -> DocumentEntry | None:
        return next((d for d in await self.list_documents() if d.name == name), None)

    async def list_document_names(self, version: VersionId) -> list[str]:
        """The names the host lists a version under."""
        return [d.name for d in await self.list_documents() if d.version_id == version]

    # --- versions ---

    async def prefetch(self, versions: Sequence[VersionId], *, blobs: bool = False) -> None:
        """Read the records of versions in one batch, and the bytes of those that are sources (their record follows
        from them), or with blobs, of all of them, for what follows in this view."""
        await self._prefetch(self._memo(), versions, blobs)

    async def _prefetch(self, memo: _Memo, versions: Sequence[VersionId], blobs: bool) -> None:
        wanted = list(dict.fromkeys(versions))
        if missing := [v for v in wanted if v not in memo.manifests]:
            found = await self.backend.read_manifests(missing)
            for v in missing:
                memo.manifests[v] = found.get(v)
        await self._blobs(memo, [v for v in wanted if blobs or memo.manifests[v] is None])

    async def _blobs(self, memo: _Memo, versions: Sequence[VersionId]) -> None:
        if missing := [v for v in dict.fromkeys(versions) if v not in memo.blobs]:
            found = await self.backend.read_contents(missing)
            for v in missing:
                memo.blobs[v] = found.get(v)

    async def _record(self, memo: _Memo, version: VersionId) -> VersionRecord | None:
        if version in memo.parsed:
            return memo.parsed[version]
        await self._prefetch(memo, [version], False)
        data = memo.manifests[version]
        if data is not None:
            record: VersionRecord | None = from_manifest(data, version)
        else:
            blob = memo.blobs.get(version)
            record = None if blob is None else source_record(version, hash_bytes(blob.data), blob.format)
        memo.parsed[version] = record
        return record

    async def record(self, version: VersionId) -> VersionRecord | None:
        """A version's record; None if the host has neither its manifest nor (for a source) its bytes."""
        return await self._record(self._memo(), version)

    async def read_bytes(self, version: VersionId) -> bytes | None:
        """A version's bytes, as the host gives them now; None if it no longer has them."""
        memo = self._memo()
        await self._blobs(memo, [version])
        found = memo.blobs[version]
        return None if found is None else found.data

    # --- across the workspace: everything listed ---

    async def versions(self) -> list[Version]:
        return [r.version_info for r in await self._records(self._memo())]

    async def _records(self, memo: _Memo) -> list[VersionRecord]:
        if memo.records is None:
            listed = list(dict.fromkeys(d.version_id for d in await self.list_documents()))
            await self._prefetch(memo, listed, False)
            memo.records = [r for v in listed if (r := await self._record(memo, v)) is not None]
        return memo.records

    async def supported_by(self, version: VersionId) -> list[StoredCitation]:
        """Citations, from any version listed here, with at least one support in version."""
        return [c for r in await self._records(self._memo()) for c in r.citations
                if any(s.version_id == version for s in c.evidence_refs)]

    async def outside(self) -> list[VersionId]:
        """Versions supports here point at that aren't listed here."""
        records = await self._records(self._memo())
        here = {r.version_info.id for r in records}
        found: dict[VersionId, None] = {}
        for r in records:
            for c in r.citations:
                for s in c.evidence_refs:
                    if s.version_id not in here:
                        found.setdefault(s.version_id)
        return list(found)

    async def counts(self) -> dict[VersionId, CitationCounts]:
        """Per version with citations, for the viewer."""
        return {
            r.version_info.id: CitationCounts(
                len(r.citations),
                sum(1 for c in r.citations if any(s.version_id == r.version_info.id for s in c.evidence_refs)),
                any(c.kind is CitationKind.SOURCE and c.subject.to_dict() == _WHOLE_VERSION for c in r.citations),
            )
            for r in await self._records(self._memo()) if r.citations
        }

    async def edges(self) -> list[CitationEdge]:
        """Supports between distinct versions, counted by citing version, cited version and kind. For the viewer."""
        found: dict[tuple[VersionId, VersionId, CitationKind], set[str]] = {}
        for r in await self._records(self._memo()):
            for c in r.citations:
                for s in c.evidence_refs:
                    if s.version_id != r.version_info.id:
                        found.setdefault((r.version_info.id, s.version_id, c.kind), set()).add(c.id)
        return [CitationEdge(a, b, kind, len(ids)) for (a, b, kind), ids in found.items()]


_WHOLE_VERSION = {"type": "version"}

# Each Reads' memo in the views open in this task: a task (and those it starts) reads in its own views.
_VIEWS: ContextVar[dict[Reads, _Memo] | None] = ContextVar("bond_views", default=None)


@dataclass
class _Memo:
    """What one view has read from the host, and the records it parsed: None for what the host doesn't have."""

    catalog: list[DocumentEntry] | None = None
    manifests: dict[VersionId, bytes | None] = field(default_factory=dict)
    blobs: dict[VersionId, VersionContent | None] = field(default_factory=dict)
    parsed: dict[VersionId, VersionRecord | None] = field(default_factory=dict)
    records: list[VersionRecord] | None = None  # every version listed here, for reverse lookups
