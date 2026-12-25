"""Storage contracts implemented by a workspace backend.

The backend controls readable content, document listings, and persistence.
Read batching and memoization are implemented by WorkspaceReader, not providers.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from .models import DocumentEntry, Format, Issue, PreparedVersion, VersionId, VersionKind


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
class VersionIndex(Protocol):
    """Optional index for hosts that retain more versions than they list as documents."""

    async def list_version_ids(self) -> Sequence[VersionId]:
        """All versions the caller may address by handle, including sources and historical writes.
        Listing and search still use list_documents. Ordinary read permissions apply to every lookup."""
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


@runtime_checkable
class VersionMetadata(Protocol):
    """Optional authoritative classification, independent of manifest availability.

    Omit IDs this workspace does not hold. Keep the kind immutable with the version.
    """

    async def version_kinds(self, version_ids: Sequence[VersionId]) -> Mapping[VersionId, VersionKind]: ...
