"""The documents a host files through Bond, kept as a journal of filings: for a host whose store is a log.

A host that appends Bond's writes to a log (an event store, an orchestrator's journal) and applies them later keeps a
record of each filing beside its other events. Reading the log back, it replays those records here, in log order:
the first filing from a base wins, and a later one from the same base is passed over (counted in lost), exactly as
the log would settle two writes from one head. During a turn, keep checks a plan against the journal and files it,
so the turn's later reads see its own writes (docs/hosts.md, keep's rules) before the log has them.

The journal holds the documents Bond wrote and their manifests, and answers those parts of the Resolver: a host
adds its sources (its own files) and its bytes. It stores nothing and publishes nothing: what a filing becomes in the
host's store is the host's to write.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from .host import Document, filing_problem
from .models import Content, VersionId, WriteError
from .plans import WritePlan


@dataclass(frozen=True)
class Filing:
    """One filing as a host records it: the content filed in document (its head from then on), the head it was
    filed from (None for a new document), its title if given, and the manifest of the version, for one Bond wrote."""

    document: str
    content: Content
    base: VersionId | None = None
    title: str | None = None
    manifest: bytes | None = None

    @classmethod
    def of(cls, plan: WritePlan) -> Filing:
        """What a plan Bond accepted files, as the host records it."""
        f = plan.filing
        return cls(f.document, f.content, f.base, f.title, None if plan.new is None else plan.new.manifest)


class Journal:
    """The documents Bond wrote, from a host's filings in log order, plus those a turn files since."""

    def __init__(self, filings: Iterable[Filing] = ()):
        self._documents: dict[str, Document] = {}
        self._contents: dict[VersionId, Content] = {}
        self._manifests: dict[VersionId, bytes] = {}
        self.lost: Counter[str] = Counter()  # per document, the filings passed over: their base had moved on
        for filing in filings:
            if self.problem(filing.document, filing.base, filing.content.id) is None:
                self.file(filing)
            else:
                self.lost[filing.document] += 1

    def problem(self, document: str, base: VersionId | None, version: VersionId) -> WriteError | None:
        """Why version can't be filed in document from base now (filing_problem's conflict), or None."""
        doc = self._documents.get(document)
        conflict = filing_problem(None if doc is None else doc.head.id, document, base, version)
        return None if conflict is None else WriteError([conflict.issue()])

    def check(self, plan: WritePlan) -> bool:
        """For keep: raise WriteError if the plan's document moved past its base; else whether filing it changes
        anything (its head, or its title). False when the document holds it as its head already, titled so."""
        f = plan.filing
        if (error := self.problem(f.document, f.base, f.version)) is not None:
            raise error
        doc = self._documents.get(f.document)
        return doc is None or doc.head.id != f.version or (f.title is not None and f.title != doc.title)

    def file(self, filing: Filing) -> bool:
        """Apply a filing: its content becomes its document's head, the head before it joins its history. Returns
        whether the document advanced (False for a new title on the same head)."""
        self._contents[filing.content.id] = filing.content
        if filing.manifest is not None:
            self._manifests[filing.content.id] = filing.manifest
        doc = self._documents.get(filing.document)
        if doc is not None and doc.head == filing.content:
            if filing.title is not None:
                self._documents[filing.document] = Document(doc.name, doc.head, filing.title, doc.earlier)
            return False
        earlier = () if doc is None else (*(doc.earlier or ()), doc.head)
        title = filing.title if filing.title is not None else (None if doc is None else doc.title)
        self._documents[filing.document] = Document(filing.document, filing.content, title, earlier)
        return True

    # --- the Resolver, for the documents Bond wrote ---

    def names(self) -> list[str]:
        return list(self._documents)

    def documents(self, names: Sequence[str]) -> Mapping[str, Document]:
        return {n: self._documents[n] for n in names if n in self._documents}

    def contents(self, ids: Sequence[str]) -> Mapping[str, Content]:
        return {i: c for i in ids if (c := self._contents.get(VersionId(i))) is not None}

    def manifests(self, versions: Sequence[VersionId]) -> Mapping[VersionId, bytes]:
        return {v: self._manifests[v] for v in versions if v in self._manifests}
