"""What a host gives Bond: its documents to read, a way to keep what Bond accepted, and optionally its own search.

Bond is an engine: it checks writes, grounds search results in exact spans, traces and verifies. It isn't the
system of record. A host (a document platform, a case system, an object store, or Bond's own storage in
bond.storage.own) holds the documents and decides who may read them, and hands Bond three things:

- a Resolver: the versions and documents of one workspace, as the caller may read them;
- keep: how it keeps a WritePlan Bond accepted (its bytes, and its manifest, beside them in the host's store);
- optionally a Searcher: the host's own search, whose results Bond grounds in exact spans with handles.

Bond(resolver, workspace, keep=..., searcher=...) opens the engine on them. Bond.open(store, blobs) is the same
engine on Bond's own storage, which is one host among others.

A Resolver answers in tiers:

1. Versions by id: record (the version and the citations it was written with) and blob (its bytes). Write checks,
   support, trace, verify and reading need only these.
2. What is in play: versions, documents and document. Search, listing documents and resolving handles need these.
   They are also the host's access control: what it leaves out can't be found or cited.
3. Reverse lookups: supported_by, and the viewer's outside, counts and edges. A host can answer them itself, or
   derive them from tiers 1 and 2 (Derived does).
4. History: history and holding. A host with no document histories derives them from its documents' heads
   (Derived does), and loses only superseded-evidence warnings for versions no head holds any more.

A host stores each planned version's bytes and its manifest (manifest(plan.new, created_at)) where its resolver
will find them: docs/manifest.md specifies the manifest. Sources need no manifest: a version whose only citation
is a whole-version SOURCE is named by its bytes and format alone (source_record).
"""

from __future__ import annotations

from collections.abc import Callable, Generator, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from typing import Protocol

from .models import CitationKind, DocumentId, DocumentRef, HistoryEntry, StoredCitation, Version, VersionId
from .plans import WritePlan
from .storage import CitationCounts, CitationEdge
from .storage.records import Record, from_manifest, manifest, source_record, source_version

__all__ = ["Derived", "Found", "Keep", "Record", "Resolver", "Searcher", "from_manifest", "manifest",
           "source_record", "source_version"]

Keep = Callable[[WritePlan], bool]
"""How a host keeps a plan Bond accepted: store plan.new (its bytes, and its manifest) if there is one, file
plan.filing (plan.filing.version as the document's head, from plan.filing.base), and return whether the document
advanced. It raises WriteError(stale_base) if the document moved since the plan was made: filing is a
compare-and-set on the document's head, the one coordination Bond asks of a host. Keeping a plan again is
harmless. Once keep returns, the host's Resolver must hold what it kept."""


@dataclass(frozen=True)
class Found:
    """One result of a host's search: a passage of a document, as the host's index found it.

    text is a verbatim excerpt of the document (Bond's normalization forgives whitespace, quote characters,
    ligatures and hyphenated line breaks): Bond finds it in the document and pins it to an exact span. version is
    the version the host searched, if it knows it; otherwise the document's head is meant. For a source with no
    text of its own (a PDF), text is from one of its transcriptions, and Bond grounds it there."""

    document: str
    text: str
    version: VersionId | None = None


class Searcher(Protocol):
    """A host's own search: keyword, semantic, anything. It finds; Bond grounds what it found in exact spans, each
    with a handle to cite. Results outside the workspace's Resolver are dropped, so a searcher can't widen what a
    caller may read."""

    def search(self, query: str, documents: Sequence[str] | None, limit: int) -> Sequence[Found]:
        """Up to limit passages for query, best first, in the given documents (by name) or in any."""
        ...


_WHOLE_VERSION = {"type": "version"}


class Resolver(Protocol):
    """A workspace's versions and documents, as Bond's engine reads them. See the module's docstring for the tiers."""

    # --- 1: versions by id ---

    def record(self, version: VersionId) -> Record | None:
        """The version stored under this id and its citations, or None if the workspace doesn't hold it. A record
        naming another id (Record.stored_id) is a corrupt store, which verify reports."""
        ...

    def blob(self, content_hash: str) -> bytes | None:
        """A version's bytes, by their sha256; None if they are missing."""
        ...

    # --- 2: what is in play ---

    def versions(self) -> list[Version]:
        """Every version the workspace holds, oldest first."""
        ...

    def documents(self) -> list[DocumentRef]:
        """Every document, oldest first, each with its head."""
        ...

    def document(self, name: str) -> DocumentRef | None:
        """The document with this name, or None."""
        ...

    # --- 3: reverse lookups ---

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

    # --- 4: history ---

    def history(self, document: DocumentId) -> list[HistoryEntry]:
        """A document's history, oldest first."""
        ...

    def holding(self, version: VersionId) -> list[DocumentRef]:
        """The documents whose history holds version, oldest first, each with its head now."""
        ...

    def view(self) -> AbstractContextManager[None]:
        """A scope in which every lookup reads one state of the workspace (one catch-up, one snapshot)."""
        ...


class Derived:
    """Tiers 3 and 4 derived from tiers 1 and 2, for a host that keeps neither reverse lookups nor histories.

    Subclass it and implement record, blob, versions, documents and document. A document's history is its head
    alone, so a version is held only by the documents it is the head of. Inside view(), the records are read once.
    """

    def record(self, version: VersionId) -> Record | None:
        raise NotImplementedError

    def blob(self, content_hash: str) -> bytes | None:
        raise NotImplementedError

    def versions(self) -> list[Version]:
        raise NotImplementedError

    def documents(self) -> list[DocumentRef]:
        raise NotImplementedError

    def document(self, name: str) -> DocumentRef | None:
        raise NotImplementedError

    _snapshot: list[Record] | None = None

    @contextmanager
    def _snapshotting(self) -> Generator[None]:
        if self._snapshot is not None:  # nested: the outer view's snapshot stands
            yield
            return
        self._snapshot = self._read_records()
        try:
            yield
        finally:
            self._snapshot = None

    def view(self) -> AbstractContextManager[None]:
        return self._snapshotting()

    def _read_records(self) -> list[Record]:
        return [r for v in self.versions() if (r := self.record(v.id)) is not None]

    def _records(self) -> list[Record]:
        return self._snapshot if self._snapshot is not None else self._read_records()

    def supported_by(self, version: VersionId) -> list[StoredCitation]:
        return [c for r in self._records() for c in r.citations if any(s.version == version for s in c.supports)]

    def outside(self) -> list[VersionId]:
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
        return {
            r.version.id: CitationCounts(
                len(r.citations),
                sum(1 for c in r.citations if any(s.version == r.version.id for s in c.supports)),
                any(c.kind is CitationKind.SOURCE and c.claim.to_dict() == _WHOLE_VERSION for c in r.citations),
            )
            for r in self._records() if r.citations
        }

    def edges(self) -> list[CitationEdge]:
        found: dict[tuple[VersionId, VersionId, CitationKind], set[str]] = {}
        for r in self._records():
            for c in r.citations:
                for s in c.supports:
                    if s.version != r.version.id:
                        found.setdefault((r.version.id, s.version, c.kind), set()).add(c.id)
        return [CitationEdge(a, b, kind, len(ids)) for (a, b, kind), ids in found.items()]

    def history(self, document: DocumentId) -> list[HistoryEntry]:
        doc = next((d for d in self.documents() if d.id == document), None)
        return [] if doc is None else [HistoryEntry(1, doc.head, None, doc.created_at)]

    def holding(self, version: VersionId) -> list[DocumentRef]:
        return [d for d in self.documents() if d.head == version]

