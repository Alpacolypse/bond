"""A read-only workspace over a fixed catalog and immutable blobs."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Hashable, Mapping, Sequence
from dataclasses import dataclass

from .backend import VersionContent
from .models import SELF, DocumentEntry, Format, UnreadableVersion, VersionId, VersionKind


@dataclass(frozen=True)
class Source[Ref: Hashable]:
    """An original version with no manifest."""

    format: Format | str
    content_ref: Ref
    title: str | None = None


@dataclass(frozen=True)
class DerivedVersion[Ref: Hashable]:
    """A checked version. Its manifest is required even when it cites nothing."""

    format: Format | str
    content_ref: Ref
    manifest_ref: Ref
    title: str | None = None


class SnapshotBackend[Ref: Hashable]:
    """Copy the caller's catalog at open. Share immutable bytes only within this snapshot."""

    def __init__(
        self,
        documents: Mapping[str, str],
        versions: Mapping[str, Source[Ref] | DerivedVersion[Ref]],
        read_blob: Callable[[Ref], Awaitable[bytes | None]],
    ):
        self._versions = {VersionId(key): row for key, row in versions.items()}
        for key, row in self._versions.items():
            if not key or key == SELF:
                raise ValueError(f"invalid version ID {key!r}")
            if not isinstance(row, (Source, DerivedVersion)):
                raise TypeError("expected a Source or DerivedVersion")
            Format(row.format)
        entries = []
        for name, key in documents.items():
            version = VersionId(key)
            if version not in self._versions:
                raise ValueError(f"document {name!r} names an unknown version {key!r}")
            row = self._versions[version]
            entries.append(DocumentEntry(name, version, Format(row.format), row.title))
        self._documents = tuple(entries)
        self._read_blob = read_blob
        self._blobs: dict[Ref, bytes] = {}

    async def list_documents(self) -> Sequence[DocumentEntry]:
        return self._documents

    async def list_version_ids(self) -> Sequence[VersionId]:
        return tuple(self._versions)

    async def version_kinds(self, version_ids: Sequence[VersionId]) -> Mapping[VersionId, VersionKind]:
        return {
            v: VersionKind.SOURCE if isinstance(self._versions[v], Source) else VersionKind.DERIVED
            for v in version_ids if v in self._versions
        }

    async def _fetch(self, refs: dict[VersionId, Ref], part: str) -> dict[VersionId, bytes]:
        missing = dict.fromkeys(ref for ref in refs.values() if ref not in self._blobs)
        if missing:
            data = await asyncio.gather(*(self._read_blob(ref) for ref in missing))
            for ref, blob in zip(missing, data, strict=True):
                if isinstance(blob, bytes):
                    self._blobs[ref] = blob
        for version, ref in refs.items():
            if ref not in self._blobs:
                raise UnreadableVersion(version, f"its {part} is missing")
        return {v: self._blobs[ref] for v, ref in refs.items()}

    async def read_contents(self, version_ids: Sequence[VersionId]) -> Mapping[VersionId, VersionContent]:
        refs = {v: self._versions[v].content_ref for v in version_ids if v in self._versions}
        data = await self._fetch(refs, "content")
        return {v: VersionContent(blob, Format(self._versions[v].format)) for v, blob in data.items()}

    async def read_manifests(self, version_ids: Sequence[VersionId]) -> Mapping[VersionId, bytes]:
        refs = {v: row.manifest_ref for v in version_ids if isinstance(row := self._versions.get(v), DerivedVersion)}
        return await self._fetch(refs, "manifest")
