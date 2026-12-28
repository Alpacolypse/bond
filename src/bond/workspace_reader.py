"""Read a backend in batches with memoization scoped to one engine operation."""

from __future__ import annotations

from collections.abc import Generator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from . import parse_cache
from .backend import VersionContent, VersionIndex, VersionMetadata, WorkspaceBackend
from .ids import hash_bytes
from .manifest import source_record
from .models import DocumentEntry, UnreadableVersion, Version, VersionId, VersionKind, VersionRecord


class WorkspaceReader:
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
        """The host kept a write: what this view read may no longer be what the host has (a new listing, a manifest
        where there was none, bytes a folder replaced), so the view reads again from here on."""
        if (memo := (_VIEWS.get() or {}).get(self)) is not None:
            memo.clear()

    # --- the catalog ---

    async def list_documents(self) -> list[DocumentEntry]:
        memo = self._memo()
        if memo.catalog is None:
            memo.catalog = list(await self.backend.list_documents())
        return memo.catalog

    async def indexed_versions(self) -> list[VersionId] | None:
        """An explicit handle index, if supplied. An empty index is authoritative."""
        if not isinstance(self.backend, VersionIndex):
            return None
        memo = self._memo()
        if memo.index is None:
            memo.index = list(await self.backend.list_version_ids())
        return memo.index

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
        wanted = await self._manifests(memo, versions)
        await self._blobs(memo, [v for v in wanted if blobs or memo.manifests[v] is None])

    async def _kinds(self, memo: _Memo, versions: Sequence[VersionId]) -> dict[VersionId, VersionKind | None] | None:
        if not isinstance(self.backend, VersionMetadata):
            return None
        if missing := [v for v in dict.fromkeys(versions) if v not in memo.kinds]:
            found = await self.backend.version_kinds(missing)
            for v in missing:
                kind = found.get(v)
                if kind is not None and not isinstance(kind, VersionKind):
                    raise UnreadableVersion(v, "unknown version kind")
                memo.kinds[v] = kind
                if kind is None:
                    memo.blobs[v] = None
        return memo.kinds

    async def _manifests(self, memo: _Memo, versions: Sequence[VersionId]) -> list[VersionId]:
        wanted = list(dict.fromkeys(versions))
        if missing := [v for v in wanted if v not in memo.manifests]:
            kinds = await self._kinds(memo, missing)
            needed = missing if kinds is None else [v for v in missing if kinds[v] is VersionKind.DERIVED]
            found = await self.backend.read_manifests(needed) if needed else {}
            if kinds is not None:
                for v in needed:
                    if found.get(v) is None:
                        raise UnreadableVersion(v, "its manifest is missing")
            for v in missing:
                memo.manifests[v] = found.get(v) if kinds is None or kinds[v] is VersionKind.DERIVED else None
        return wanted

    async def written(self, versions: Sequence[VersionId]) -> set[VersionId]:
        """Of versions, those Bond wrote (the host keeps a manifest beside them); the rest are sources. Uses
        metadata when available, otherwise reads manifests in one batch."""
        memo = self._memo()
        kinds = await self._kinds(memo, versions)
        if kinds is not None:
            for v in versions:
                if kinds[v] is None:
                    raise UnreadableVersion(v, "listed without a version kind")
            return {v for v in versions if kinds[v] is VersionKind.DERIVED}
        return {v for v in await self._manifests(memo, versions) if memo.manifests[v] is not None}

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
            record: VersionRecord | None = parse_cache.record(data, version)
        else:
            blob = memo.blobs.get(version)
            record = None if blob is None else source_record(version, hash_bytes(blob.data), blob.format)
        memo.parsed[version] = record
        return record

    async def record(self, version: VersionId) -> VersionRecord | None:
        """A version's record; None if the host has neither its manifest nor (for a source) its bytes."""
        return await self._record(self._memo(), version)

    async def parsed_content(self, version: Version) -> parse_cache.Parsed | None:
        """Verify the bytes once per version per read view, even for many distinct spans."""
        memo = self._memo()
        key = version.id
        if key not in memo.documents:
            data = await self.read_bytes(key)
            memo.documents[key] = parse_cache.parsed(version.content_hash, version.format, data)
        return memo.documents[key]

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

    async def list_records(self) -> list[VersionRecord]:
        """Listed version records, read in one batch and reused within the current read scope."""
        return await self._records(self._memo())

    async def written_records(self) -> list[VersionRecord]:
        """The records of the listed versions Bond wrote, from their manifests in one batch: no bytes are read. A
        source cites nothing, so these hold every citation made in the workspace."""
        memo = self._memo()
        if memo.written is None:
            listed = await self._manifests(memo, [d.version_id for d in await self.list_documents()])
            memo.written = [r for v in listed if memo.manifests[v] is not None
                            and (r := await self._record(memo, v)) is not None]
        return memo.written


# Each reader's memo in the views open in this task: a task (and those it starts) reads in its own views.
_VIEWS: ContextVar[dict[WorkspaceReader, _Memo] | None] = ContextVar("bond_views", default=None)


@dataclass
class _Memo:
    """What one view has read from the host, and the records it parsed: None for what the host doesn't have."""

    index: list[VersionId] | None = None
    catalog: list[DocumentEntry] | None = None
    manifests: dict[VersionId, bytes | None] = field(default_factory=dict)
    blobs: dict[VersionId, VersionContent | None] = field(default_factory=dict)
    kinds: dict[VersionId, VersionKind | None] = field(default_factory=dict)
    documents: dict[VersionId, parse_cache.Parsed | None] = field(default_factory=dict)
    parsed: dict[VersionId, VersionRecord | None] = field(default_factory=dict)
    records: list[VersionRecord] | None = None  # every version listed here
    written: list[VersionRecord] | None = None  # those of them Bond wrote, for reverse lookups

    def clear(self) -> None:
        self.index = None
        self.catalog, self.records, self.written = None, None, None
        self.manifests.clear()
        self.blobs.clear()
        self.kinds.clear()
        self.parsed.clear()
        self.documents.clear()
