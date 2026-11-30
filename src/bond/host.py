"""What a host gives Bond: its documents to read, and a way to keep what Bond accepted.

Bond is an engine: it checks writes, searches, traces and verifies. It isn't the system of record. A host (a
document platform, a case system, an object store, a folder: bond.folder) holds the documents and decides who may
read them, and hands Bond two things:

- a Resolver: three lookups over one workspace, as the caller may read it: its documents (each a name and the
  sha256 and format of its content), bytes by their sha256, and the manifest of a version Bond wrote;
- keep: how it keeps a WritePlan Bond accepted (its bytes, and its manifest, beside them in the host's store).

A host never computes a Bond id. Content people put there (a source) is known by its sha256; content Bond wrote
carries the version id keep was handed for it. Bond(resolver, workspace, keep=...) opens the engine on them, and
Bond works out everything else: versions, records, history, and what cites what.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Protocol

from .manifest import Record, from_manifest, source_record
from .models import (
    CitationCounts,
    CitationEdge,
    CitationKind,
    Content,
    DocumentRef,
    Issue,
    IssueCode,
    StoredCitation,
    Version,
    VersionId,
)
from .plans import WritePlan

Keep = Callable[[WritePlan], bool]
"""How a host keeps a plan Bond accepted: store plan.new (its bytes, and its manifest) if there is one, file
plan.filing (plan.filing.version as the document's head, from plan.filing.base, with plan.filing.title if given),
and return whether the document advanced.

Filing is a compare-and-set on the document's head as the host knows it, including writes it has accepted but not
yet applied: if filing_problem finds a conflict, keep raises WriteError with it. Once keep returns, the same
caller's Resolver shows what was kept (read your writes). Keeping a plan again is harmless. A host that applies
writes later (an event log) meets this with an overlay of its unapplied writes; docs/hosts.md says how."""


@dataclass(frozen=True)
class Document:
    """A document as its host reports it: its name (unique in the workspace), its content now, its title if it has
    one, and the content it held before, oldest first, if the host keeps a record of that (None if not: then Bond
    can't say that content no document holds now was superseded)."""

    name: str
    head: Content
    title: str | None = None
    earlier: tuple[Content, ...] | None = None


class Resolver(Protocol):
    """One workspace, as the caller may read it: all Bond requires of a host to read. What documents() leaves out
    can't be found or cited: that is the host's access control."""

    def documents(self) -> list[Document]:
        """Every document."""
        ...

    def read(self, sha256: str) -> bytes | None:
        """Bytes by their sha256, or None if the host no longer has them. Bond checks them against it."""
        ...

    def manifest(self, version: VersionId) -> bytes | None:
        """The manifest keep stored for a version Bond wrote, or None (a source has none)."""
        ...


@dataclass(frozen=True)
class Conflict:
    """Why a version can't be filed where asked: the document isn't where the writer thought it was."""

    code: IssueCode
    message: str
    hint: str

    def issue(self) -> Issue:
        """The conflict as a write's issue: what WriteError carries."""
        return Issue(self.code, self.message, hint=self.hint)


def filing_problem(head: VersionId | None, document: str, base: VersionId | None, v: VersionId) -> Conflict | None:
    """Why v can't be filed in document (whose head is head, None if there is no such document) from base; None if
    it can.

    Filing v where it already is the head is a no-op, whatever the base, so a retried write succeeds. Otherwise a
    new document needs no base, and an existing one needs its current head as base: a writer who started from an
    older head would overwrite someone else's version."""
    if head is None:
        if base is None:
            return None
        return Conflict(IssueCode.UNKNOWN_DOCUMENT, f"no document is named {document!r}, but a base was given",
                        "leave base out to create the document")
    if head == v:
        return None
    if base is None:
        return Conflict(IssueCode.DOCUMENT_EXISTS, f"document {document!r} already exists (head {head[:12]}…)",
                        "pass its head as base to write its next version, or choose a new name")
    if base != head:
        return Conflict(IssueCode.STALE_BASE, f"document {document!r} has moved past base {base[:12]}… to "
                        f"{head[:12]}…", "read its head, reconcile your changes with it, and write again with "
                        "it as base")
    return None


_WHOLE_VERSION = {"type": "version"}


class Reads:
    """What Bond's engine reads: a host's Resolver, and everything Bond works out from it.

    Bond's own; hosts don't implement it. A document's id for its content is the version id keep handed for it, or
    a source's sha256; a version's record is its manifest, or for a source, follows from its sha256 and format.
    Inside view(), the host's documents and the records are read once (per thread)."""

    def __init__(self, resolver: Resolver):
        self.resolver = resolver
        self._local = threading.local()  # each thread's snapshot, inside view()

    @contextmanager
    def view(self) -> Generator[None]:
        """A scope in which the host's documents and the records are read once."""
        if getattr(self._local, "snapshot", None) is not None:  # nested: the outer view's snapshot stands
            yield
            return
        self._local.snapshot = _Snapshot(self.resolver.documents())
        self._local.records = None
        try:
            yield
        finally:
            self._local.snapshot = None
            self._local.records = None

    def _snapshot(self) -> _Snapshot:
        snapshot = getattr(self._local, "snapshot", None)
        return snapshot if snapshot is not None else _Snapshot(self.resolver.documents())

    def documents(self) -> list[DocumentRef]:
        return list(self._snapshot().refs.values())

    def document(self, name: str) -> DocumentRef | None:
        return self._snapshot().refs.get(name)

    def record(self, version: VersionId) -> Record | None:
        data = self.resolver.manifest(version)
        if data is not None:
            return from_manifest(data, version)
        source = self._snapshot().sources.get(version)
        return None if source is None else source_record(source)

    def blob(self, content_hash: str) -> bytes | None:
        return self.resolver.read(content_hash)

    def versions(self) -> list[Version]:
        """Every version a document holds or held, as far as the host keeps a record of them."""
        return [r.version for v in self._snapshot().held if (r := self.record(v)) is not None]

    def holding(self, version: VersionId) -> list[DocumentRef]:
        """The documents that hold version now or held it before, each with its head now."""
        return [d for d in self.documents() if version == d.head or version in (d.versions or ())]

    def _read_records(self) -> list[Record]:
        return [r for v in self._snapshot().held if (r := self.record(v)) is not None]

    def _records(self) -> list[Record]:
        if getattr(self._local, "snapshot", None) is None:
            return self._read_records()
        if self._local.records is None:
            self._local.records = self._read_records()
        return self._local.records

    def supported_by(self, version: VersionId) -> list[StoredCitation]:
        """Citations, from any version held here, with at least one support in version."""
        return [c for r in self._records() for c in r.citations if any(s.version == version for s in c.supports)]

    def outside(self) -> list[VersionId]:
        """Versions supports here point at that aren't held here."""
        records = self._records()
        here = {r.version.id for r in records}
        found: dict[VersionId, None] = {}
        for r in records:
            for c in r.citations:
                for s in c.supports:
                    if s.version not in here:
                        found.setdefault(s.version)
        return list(found)

    def counts(self) -> dict[VersionId, CitationCounts]:
        """Per version with citations, for the viewer."""
        return {
            r.version.id: CitationCounts(
                len(r.citations),
                sum(1 for c in r.citations if any(s.version == r.version.id for s in c.supports)),
                any(c.kind is CitationKind.SOURCE and c.claim.to_dict() == _WHOLE_VERSION for c in r.citations),
            )
            for r in self._records() if r.citations
        }

    def edges(self) -> list[CitationEdge]:
        """Supports between distinct versions, counted by citing version, cited version and kind. For the viewer."""
        found: dict[tuple[VersionId, VersionId, CitationKind], set[str]] = {}
        for r in self._records():
            for c in r.citations:
                for s in c.supports:
                    if s.version != r.version.id:
                        found.setdefault((r.version.id, s.version, c.kind), set()).add(c.id)
        return [CitationEdge(a, b, kind, len(ids)) for (a, b, kind), ids in found.items()]


class _Snapshot:
    """The host's documents at one moment, as Bond reads them: by name, every version held, and the sources' content
    by id."""

    def __init__(self, documents: list[Document]):
        self.refs: dict[str, DocumentRef] = {}
        self.sources: dict[VersionId, Content] = {}
        held: dict[VersionId, None] = {}
        for d in documents:
            states = [*(d.earlier or ()), d.head]
            for c in states:
                held.setdefault(c.id)
                if c.version is None:
                    self.sources.setdefault(c.id, c)
            versions = None if d.earlier is None else tuple(c.id for c in d.earlier)
            self.refs[d.name] = DocumentRef(d.name, d.head.id, d.title, versions)
        self.held = list(held)
