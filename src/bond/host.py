"""What a host gives Bond: its documents to read, and a way to keep what Bond accepted.

Bond is an engine: it checks writes, searches, traces and verifies. It isn't the system of record. A host (a
document platform, a case system, an object store, or Bond's own storage in bond.storage.own) holds the documents
and decides who may read them, and hands Bond two things:

- a Resolver: the versions and documents of one workspace, as the caller may read them (five methods);
- keep: how it keeps a WritePlan Bond accepted (its bytes, and its manifest, beside them in the host's store).

Bond(resolver, workspace, keep=...) opens the engine on them. Bond.open(store, blobs) is the same engine on Bond's
own storage, which is one host among others.

Everything else Bond needs it works out from the Resolver: which citations rest on a version, and the viewer's
counts and edges. A host may offer two more things, and Bond uses them when it does:

- History (history, holding): which versions each document held before its head. Without it, a document holds
  only its head, and Bond can't warn that cited evidence was superseded once no head holds it.
- Index (supported_by, outside, counts, edges, view): reverse lookups the host keeps up to date, faster than Bond
  working them out from every record. Bond's own storage keeps one.

A host stores each planned version's bytes and its manifest (manifest(plan.new, created_at)) where its resolver
will find them: docs/hosts.md specifies the manifest. Sources need no manifest: a version whose only citation
is a whole-version SOURCE is named by its bytes and format alone (source_record).
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager, contextmanager
from typing import Protocol, runtime_checkable

from .models import CitationKind, DocumentId, DocumentRef, HistoryEntry, StoredCitation, Version, VersionId
from .plans import WritePlan
from .storage import CitationCounts, CitationEdge
from .storage.records import Record, from_manifest, manifest, source_record, source_version

__all__ = ["History", "Index", "Keep", "Record", "Resolver", "from_manifest", "manifest", "source_record",
           "source_version"]

Keep = Callable[[WritePlan], bool]
"""How a host keeps a plan Bond accepted: store plan.new (its bytes, and its manifest) if there is one, file
plan.filing (plan.filing.version as the document's head, from plan.filing.base), and return whether the document
advanced. It raises WriteError(stale_base) if the document moved since the plan was made: filing is a
compare-and-set on the document's head, the one coordination Bond asks of a host. Keeping a plan again is
harmless. Once keep returns, the host's Resolver must hold what it kept."""


class Resolver(Protocol):
    """A workspace's versions and documents, as the caller may read them: all Bond requires of a host to read.

    What versions and documents leave out can't be found or cited: that is the host's access control."""

    def record(self, version: VersionId) -> Record | None:
        """The version stored under this id and its citations (from its manifest, or for a source, source_record),
        or None if the workspace doesn't hold it. A record naming another id (Record.stored_id) is a corrupt
        store, which verify reports."""
        ...

    def blob(self, content_hash: str) -> bytes | None:
        """A version's bytes, by their sha256; None if they are missing."""
        ...

    def versions(self) -> list[Version]:
        """Every version the workspace holds, oldest first."""
        ...

    def documents(self) -> list[DocumentRef]:
        """Every document, oldest first, each with its head."""
        ...

    def document(self, name: str) -> DocumentRef | None:
        """The document with this name, or None."""
        ...


@runtime_checkable
class History(Protocol):
    """Optional: the versions each document held, for a host that keeps them."""

    def history(self, document: DocumentId) -> list[HistoryEntry]:
        """A document's history, oldest first."""
        ...

    def holding(self, version: VersionId) -> list[DocumentRef]:
        """The documents whose history holds version, oldest first, each with its head now."""
        ...


@runtime_checkable
class Index(Protocol):
    """Optional: reverse lookups a host keeps, in place of Bond working them out from every record."""

    def supported_by(self, version: VersionId) -> list[StoredCitation]:
        """Citations, from any version held here, with at least one support in version."""
        ...

    def outside(self) -> list[VersionId]:
        """Versions supports here point at that aren't held here."""
        ...

    def counts(self) -> dict[VersionId, CitationCounts]:
        """Per version with citations: how many, how many rest on itself, and whether a whole-version SOURCE
        covers it. For the viewer."""
        ...

    def edges(self) -> list[CitationEdge]:
        """Supports between distinct versions, counted by citing version, cited version and kind. For the viewer."""
        ...

    def view(self) -> AbstractContextManager[None]:
        """A scope in which every lookup reads one state of the workspace (one catch-up, one snapshot)."""
        ...


_WHOLE_VERSION = {"type": "version"}


class Reads:
    """What Bond's engine reads: a host's Resolver, with what it doesn't offer worked out from it.

    Bond's own; hosts don't implement it. Lookups the host offers (History, Index) go to the host. Otherwise a
    document's history is its head alone, and reverse lookups scan every record, read once per view()."""

    def __init__(self, resolver: Resolver):
        self.resolver = resolver
        self._history = resolver if isinstance(resolver, History) else None
        self._index = resolver if isinstance(resolver, Index) else None
        self._local = threading.local()  # each thread's snapshot of the records, inside view()

    def record(self, version: VersionId) -> Record | None:
        return self.resolver.record(version)

    def blob(self, content_hash: str) -> bytes | None:
        return self.resolver.blob(content_hash)

    def versions(self) -> list[Version]:
        return self.resolver.versions()

    def documents(self) -> list[DocumentRef]:
        return self.resolver.documents()

    def document(self, name: str) -> DocumentRef | None:
        return self.resolver.document(name)

    # --- history ---

    def history(self, document: DocumentId) -> list[HistoryEntry]:
        if self._history is not None:
            return self._history.history(document)
        doc = next((d for d in self.documents() if d.id == document), None)
        return [] if doc is None else [HistoryEntry(1, doc.head, None, doc.created_at)]

    def holding(self, version: VersionId) -> list[DocumentRef]:
        if self._history is not None:
            return self._history.holding(version)
        return [d for d in self.documents() if d.head == version]

    # --- reverse lookups ---

    def view(self) -> AbstractContextManager[None]:
        return self._index.view() if self._index is not None else self._snapshotting()

    @contextmanager
    def _snapshotting(self) -> Generator[None]:
        if getattr(self._local, "records", None) is not None:  # nested: the outer view's snapshot stands
            yield
            return
        self._local.records = self._read_records()
        try:
            yield
        finally:
            self._local.records = None

    def _read_records(self) -> list[Record]:
        return [r for v in self.versions() if (r := self.record(v.id)) is not None]

    def _records(self) -> list[Record]:
        records = getattr(self._local, "records", None)
        return records if records is not None else self._read_records()

    def supported_by(self, version: VersionId) -> list[StoredCitation]:
        if self._index is not None:
            return self._index.supported_by(version)
        return [c for r in self._records() for c in r.citations if any(s.version == version for s in c.supports)]

    def outside(self) -> list[VersionId]:
        if self._index is not None:
            return self._index.outside()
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
        if self._index is not None:
            return self._index.counts()
        return {
            r.version.id: CitationCounts(
                len(r.citations),
                sum(1 for c in r.citations if any(s.version == r.version.id for s in c.supports)),
                any(c.kind is CitationKind.SOURCE and c.claim.to_dict() == _WHOLE_VERSION for c in r.citations),
            )
            for r in self._records() if r.citations
        }

    def edges(self) -> list[CitationEdge]:
        if self._index is not None:
            return self._index.edges()
        found: dict[tuple[VersionId, VersionId, CitationKind], set[str]] = {}
        for r in self._records():
            for c in r.citations:
                for s in c.supports:
                    if s.version != r.version.id:
                        found.setdefault((r.version.id, s.version, c.kind), set()).add(c.id)
        return [CitationEdge(a, b, kind, len(ids)) for (a, b, kind), ids in found.items()]
