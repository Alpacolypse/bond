"""What a host gives Bond: its documents to read, and a way to keep what Bond accepted.

Bond is an engine: it checks writes, searches, traces and verifies. It isn't the system of record. A host (a
document platform, a case system, an object store, a folder: bond.folder) holds the documents and decides who may
read them, and hands Bond two things:

- a Resolver: the versions and documents of one workspace, as the caller may read them (five methods);
- keep: how it keeps a WritePlan Bond accepted (its bytes, and its manifest, beside them in the host's store).

Bond(resolver, workspace, keep=...) opens the engine on them. A host that keeps the versions each document held
also offers History; without it, a document holds only its head. Everything else Bond works out itself.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from .manifest import Record
from .models import (
    CitationCounts,
    CitationEdge,
    CitationKind,
    DocumentId,
    DocumentRef,
    HistoryEntry,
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


class Resolver(Protocol):
    """A workspace's versions and documents, as the caller may read them: all Bond requires of a host to read.

    What versions and documents leave out can't be found or cited: that is the host's access control. A version
    must stay readable by its id once something cites it."""

    def record(self, version: VersionId) -> Record | None:
        """The version under this id and its citations (from its manifest, or for a source, source_record), or
        None if the workspace doesn't hold it."""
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
    """Optional: the versions each document held before its head. Without it, Bond can't tell that cited evidence
    was superseded once no head holds it."""

    def history(self, document: DocumentId) -> list[HistoryEntry]:
        """A document's history, oldest first."""
        ...

    def holding(self, version: VersionId) -> list[DocumentRef]:
        """The documents whose history holds version, oldest first, each with its head now."""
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


def filing_problem(doc: DocumentRef | None, document: str, base: VersionId | None, v: VersionId) -> Conflict | None:
    """Why v can't be filed in document (currently doc, None if there is none) from base; None if it can.

    Filing v where it already is the head is a no-op, whatever the base, so a retried write succeeds. Otherwise a
    new document needs no base, and an existing one needs its current head as base: a writer who started from an
    older head would overwrite someone else's version."""
    if doc is None:
        if base is None:
            return None
        return Conflict(IssueCode.UNKNOWN_DOCUMENT, f"no document is named {document!r}, but a base was given",
                        "leave base out to create the document")
    if doc.head == v:
        return None
    if base is None:
        return Conflict(IssueCode.DOCUMENT_EXISTS, f"document {document!r} already exists (head {doc.head[:12]}…)",
                        "pass its head as base to write its next version, or choose a new name")
    if base != doc.head:
        return Conflict(IssueCode.STALE_BASE, f"document {document!r} has moved past base {base[:12]}… to "
                        f"{doc.head[:12]}…", "read its head, reconcile your changes with it, and write again with "
                        "it as base")
    return None


_WHOLE_VERSION = {"type": "version"}


class Reads:
    """What Bond's engine reads: a host's Resolver, and what Bond works out from it.

    Bond's own; hosts don't implement it. History goes to the host when it offers it; otherwise a document's
    history is its head alone. Reverse lookups scan every record, read once per view()."""

    def __init__(self, resolver: Resolver):
        self.resolver = resolver
        self._history = resolver if isinstance(resolver, History) else None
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

    def history(self, document: DocumentId) -> list[HistoryEntry]:
        if self._history is not None:
            return self._history.history(document)
        doc = next((d for d in self.documents() if d.id == document), None)
        return [] if doc is None else [HistoryEntry(1, doc.head, None, doc.created_at)]

    def holding(self, version: VersionId) -> list[DocumentRef]:
        if self._history is not None:
            return self._history.holding(version)
        return [d for d in self.documents() if d.head == version]

    @contextmanager
    def view(self) -> Generator[None]:
        """A scope in which reverse lookups read the records once."""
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
