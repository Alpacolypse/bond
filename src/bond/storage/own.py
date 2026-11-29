"""Bond's own storage, as one host among others: a workspace's keys in a Store, its bytes in Blobs.

OwnStorage is a Resolver (bond.host) over records, filing and the index derived from both, and keeps a plan by
writing its blob, then its record, then the history entry that files it, then its title. Bond.open and Bond.local
open the engine on it; a host with a system of record of its own leaves it out.
"""

from __future__ import annotations

from contextlib import AbstractContextManager
from functools import partial

from ..models import DocumentId, DocumentRef, HistoryEntry, Issue, StoredCitation, Version, VersionId, WriteError
from ..plans import WritePlan
from . import Blobs, CitationCounts, CitationEdge, Conflict
from .filing import Filing
from .index import MemoryIndex
from .records import Record, Records
from .store import Store
from .workspace import open_workspace


class OwnStorage:
    """One workspace in Bond's own storage: the workspace named workspace in store (created if missing, unless create
    is False; with no name, the only one there is), its bytes in blobs."""

    def __init__(self, store: Store, blobs: Blobs, workspace: str | None = None, create: bool = True):
        self.store = store
        self.blobs = blobs
        self.workspace = open_workspace(store, workspace, create)
        self.records = Records(store, self.workspace.id)  # its versions
        self.filing = Filing(store, self.workspace.id)  # its documents
        self.index = MemoryIndex(self.records, self.filing)  # reverse lookups, derived from both

    # --- the Resolver ---

    def record(self, version: VersionId) -> Record | None:
        return self.records.as_stored(version)

    def blob(self, content_hash: str) -> bytes | None:
        return self.blobs.get(content_hash)

    def versions(self) -> list[Version]:
        return self.index.versions()

    def documents(self) -> list[DocumentRef]:
        return self.filing.documents()

    def document(self, name: str) -> DocumentRef | None:
        return self.filing.document(name)

    def supported_by(self, version: VersionId) -> list[StoredCitation]:
        return self.index.supported_by(version)

    def outside(self) -> list[VersionId]:
        return self.index.outside()

    def counts(self) -> dict[VersionId, CitationCounts]:
        return self.index.counts()

    def edges(self) -> list[CitationEdge]:
        return self.index.edges()

    def history(self, document: DocumentId) -> list[HistoryEntry]:
        return self.filing.history(document)

    def holding(self, version: VersionId) -> list[DocumentRef]:
        return self.index.holding(version)

    def view(self) -> AbstractContextManager[None]:
        return self.index.view()

    # --- keeping ---

    def keep(self, plan: WritePlan) -> bool:
        """Store a plan's version (blob, then record) and file it (its history entry, then its title); whether the
        document advanced. Raises WriteError(stale_base) if the document moved since the plan was made, having
        filed nothing (an orphan blob or record may stay, harmlessly: both are content-addressed)."""
        new = plan.new
        before = None
        if new is not None:
            self.blobs.put(new.content_hash, new.data)  # before any record names it
            before = partial(self.records.put, new)  # stored with its filing, only if that goes through
        f = plan.filing
        filed = self.filing.file(f.version, f.document, f.base, before=before)
        if isinstance(filed, Conflict):  # another write moved the document since the plan was made
            raise WriteError([Issue(filed.code, filed.message, hint=filed.hint)])
        if f.title is not None and (filed.advanced or f.base == f.version or self._untitled_since_filed(f.document)):
            self.filing.retitle(f.document, f.title)
        return filed.advanced

    def _untitled_since_filed(self, document: str) -> bool:
        """For a plan kept again, its version already the head: whether no title came since it was filed, so its
        title is still to apply (as after a crash between filing and titling). A later title wins over a replay; a
        plan made to relabel the head (its base its version) applies its title whatever came before."""
        head = self.filing.get(document)
        return head is not None and self.filing.titled_after(head.ref.id) < head.seq

    def retitle(self, name: str, title: str | None) -> DocumentRef:
        return self.filing.retitle(name, title)
