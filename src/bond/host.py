"""What a host gives Bond: its documents to read, and a way to keep what Bond accepted.

Bond is an engine: it checks writes, searches, traces and verifies. It isn't the system of record. A host (a
document platform, a case system, an object store, a folder: bond.folder) holds the documents and decides who may
read them, and hands Bond two things:

- a Resolver: batched point lookups over one workspace, as the caller may read it: its documents by name (each
  with the sha256 and format of its content), what an id names, bytes by their sha256, the manifest of a version
  Bond wrote, and the names of every document, for listing and searching the whole workspace. A host whose reads
  are awaited implements AsyncResolver, and Bond reads it through blocking(resolver, loop);
- keep: how it keeps a WritePlan Bond accepted (its bytes, and its manifest, beside them in the host's store).

A host never computes a Bond id. Content people put there (a source) is known by its sha256; content Bond wrote
carries the version id keep was handed for it. Bond(resolver, workspace, keep=...) opens the engine on them, and
Bond works out everything else: versions, records, history, and what cites what.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable, Coroutine, Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Protocol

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
    """One workspace, as the caller may read it: all Bond requires of a host to read. Every lookup but names takes a
    batch and answers for the ones it has, leaving the rest out, so a host answers each with one query. What the
    host leaves out can't be found or cited: that is its access control.

    An async host implements AsyncResolver instead, and opens Bond on blocking(resolver, loop)."""

    def names(self) -> list[str]:
        """Every document's name. Bond lists the workspace to list or search it, and to find which documents hold
        a version (where a search hit is filed, whether a cited version was superseded); it then asks for those
        documents by name, and reads the bytes of only the versions it needs."""
        ...

    def documents(self, names: Sequence[str]) -> Mapping[str, Document]:
        """The named documents there are, each with its head (and the content it held before, if the host keeps
        a record of it)."""
        ...

    def contents(self, ids: Sequence[str]) -> Mapping[str, Content]:
        """What each id names (a source's sha256, or a version id keep was handed), for the ids a document holds
        now or held before: its sha256, format and version id. Bond asks it of a source, which has no manifest."""
        ...

    def read(self, sha256s: Sequence[str]) -> Mapping[str, bytes]:
        """Bytes by their sha256, for those the host still has. Bond checks them against it."""
        ...

    def manifests(self, versions: Sequence[VersionId]) -> Mapping[VersionId, bytes]:
        """The manifest keep stored for each version Bond wrote (a source has none)."""
        ...


class AsyncResolver(Protocol):
    """Resolver, for a host whose reads are awaited (a network store, an async database driver)."""

    async def names(self) -> list[str]: ...

    async def documents(self, names: Sequence[str]) -> Mapping[str, Document]: ...

    async def contents(self, ids: Sequence[str]) -> Mapping[str, Content]: ...

    async def read(self, sha256s: Sequence[str]) -> Mapping[str, bytes]: ...

    async def manifests(self, versions: Sequence[VersionId]) -> Mapping[VersionId, bytes]: ...


def blocking(resolver: AsyncResolver, loop: asyncio.AbstractEventLoop) -> Resolver:
    """An async host's resolver as Bond reads it: each lookup is awaited on loop, the host's event loop, while Bond's
    engine waits for it in its own thread. So run Bond off that loop (asyncio.to_thread(tools.search, ...)): a
    lookup made on the loop itself would wait for itself, and raises RuntimeError instead."""
    return _Blocking(resolver, loop)


class _Blocking:
    def __init__(self, resolver: AsyncResolver, loop: asyncio.AbstractEventLoop):
        self._resolver, self._loop = resolver, loop

    def _wait[T](self, lookup: Coroutine[Any, Any, T]) -> T:
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is self._loop:
            lookup.close()
            raise RuntimeError("Bond's engine runs synchronously and its host's reads are awaited on this event "
                               "loop: call Bond off it, with asyncio.to_thread")
        return asyncio.run_coroutine_threadsafe(lookup, self._loop).result()

    def names(self) -> list[str]:
        return self._wait(self._resolver.names())

    def documents(self, names: Sequence[str]) -> Mapping[str, Document]:
        return self._wait(self._resolver.documents(names))

    def contents(self, ids: Sequence[str]) -> Mapping[str, Content]:
        return self._wait(self._resolver.contents(ids))

    def read(self, sha256s: Sequence[str]) -> Mapping[str, bytes]:
        return self._wait(self._resolver.read(sha256s))

    def manifests(self, versions: Sequence[VersionId]) -> Mapping[VersionId, bytes]:
        return self._wait(self._resolver.manifests(versions))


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

    Bond's own; hosts don't implement it. A document's id for its content is the version id keep was handed for it,
    or a source's sha256; a version's record is its manifest, or for a source, follows from its sha256 and format.
    Inside view(), each thing is read from the host once (per thread), and prefetch reads many in one batch; outside
    one, every lookup asks the host."""

    def __init__(self, resolver: Resolver):
        self.resolver = resolver
        self._local = threading.local()  # each thread's memo, inside view()

    @contextmanager
    def view(self) -> Generator[None]:
        """A scope in which what the host gives is read from it once."""
        if getattr(self._local, "memo", None) is not None:  # nested: the outer view's memo stands
            yield
            return
        self._local.memo = _Memo()
        try:
            yield
        finally:
            self._local.memo = None

    def _memo(self) -> _Memo:
        memo = getattr(self._local, "memo", None)
        return memo if memo is not None else _Memo()

    def changed(self) -> None:
        """The host filed a write: what it says of documents may have changed since this view read it."""
        memo = getattr(self._local, "memo", None)
        if memo is not None:
            memo.names, memo.records = None, None
            memo.docs.clear()

    # --- documents ---

    def _documents(self, memo: _Memo, names: Sequence[str]) -> dict[str, Document]:
        missing = [n for n in dict.fromkeys(names) if n not in memo.docs]
        if missing:
            found = self.resolver.documents(missing)
            for n in missing:
                memo.docs[n] = found.get(n)
        return {n: d for n in names if (d := memo.docs[n]) is not None}

    def _all(self, memo: _Memo) -> list[Document]:
        if memo.names is None:
            memo.names = list(dict.fromkeys(self.resolver.names()))
        found = self._documents(memo, memo.names)
        return [found[n] for n in memo.names if n in found]

    def documents(self) -> list[DocumentRef]:
        return [_ref(d) for d in self._all(self._memo())]

    def document(self, name: str) -> DocumentRef | None:
        found = self._documents(self._memo(), [name]).get(name)
        return None if found is None else _ref(found)

    # --- versions ---

    def prefetch(self, versions: Sequence[VersionId], *, blobs: bool = False) -> None:
        """Read the records of versions (and with blobs, their bytes) in one batch each, for what follows in this
        view."""
        self._prefetch(self._memo(), versions, blobs)

    def _prefetch(self, memo: _Memo, versions: Sequence[VersionId], blobs: bool) -> None:
        wanted = list(dict.fromkeys(versions))
        if missing := [v for v in wanted if v not in memo.manifests]:
            found = self.resolver.manifests(missing)
            for v in missing:
                memo.manifests[v] = found.get(v)
        if unwritten := [v for v in wanted if memo.manifests[v] is None and v not in memo.contents]:
            found_contents = self.resolver.contents(unwritten)
            for v in unwritten:
                memo.contents[v] = found_contents.get(v)
        if blobs:
            self._blobs(memo, [r.version.content_hash for v in wanted if (r := self._record(memo, v)) is not None])

    def _record(self, memo: _Memo, version: VersionId) -> Record | None:
        if version in memo.parsed:
            return memo.parsed[version]
        self._prefetch(memo, [version], False)
        data = memo.manifests[version]
        content = None if data is not None else memo.contents.get(version)
        record = (from_manifest(data, version) if data is not None
                  else source_record(content) if content is not None and content.version is None else None)
        memo.parsed[version] = record
        return record

    def record(self, version: VersionId) -> Record | None:
        return self._record(self._memo(), version)

    def _blobs(self, memo: _Memo, hashes: Sequence[str]) -> None:
        if missing := [h for h in dict.fromkeys(hashes) if h not in memo.blobs]:
            found = self.resolver.read(missing)
            for h in missing:
                memo.blobs[h] = found.get(h)

    def prefetch_blobs(self, hashes: Sequence[str]) -> None:
        """Read these bytes in one batch, for what follows in this view."""
        self._blobs(self._memo(), hashes)

    def blob(self, content_hash: str) -> bytes | None:
        memo = self._memo()
        self._blobs(memo, [content_hash])
        return memo.blobs[content_hash]

    # --- across the workspace: every document listed ---

    def _held(self, memo: _Memo) -> list[VersionId]:
        """Every version a document holds or held, as far as the host keeps a record of them."""
        return list(dict.fromkeys(c.id for d in self._all(memo) for c in (*(d.earlier or ()), d.head)))

    def versions(self) -> list[Version]:
        return [r.version for r in self._records(self._memo())]

    def holding(self, version: VersionId) -> list[DocumentRef]:
        """The documents that hold version now or held it before, each with its head now."""
        return [d for d in self.documents() if version == d.head or version in (d.versions or ())]

    def _records(self, memo: _Memo) -> list[Record]:
        if memo.records is None:
            held = self._held(memo)
            self._prefetch(memo, held, False)
            memo.records = [r for v in held if (r := self._record(memo, v)) is not None]
        return memo.records

    def supported_by(self, version: VersionId) -> list[StoredCitation]:
        """Citations, from any version held here, with at least one support in version."""
        return [c for r in self._records(self._memo()) for c in r.citations
                if any(s.version == version for s in c.supports)]

    def outside(self) -> list[VersionId]:
        """Versions supports here point at that aren't held here."""
        records = self._records(self._memo())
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
            for r in self._records(self._memo()) if r.citations
        }

    def edges(self) -> list[CitationEdge]:
        """Supports between distinct versions, counted by citing version, cited version and kind. For the viewer."""
        found: dict[tuple[VersionId, VersionId, CitationKind], set[str]] = {}
        for r in self._records(self._memo()):
            for c in r.citations:
                for s in c.supports:
                    if s.version != r.version.id:
                        found.setdefault((r.version.id, s.version, c.kind), set()).add(c.id)
        return [CitationEdge(a, b, kind, len(ids)) for (a, b, kind), ids in found.items()]


@dataclass
class _Memo:
    """What one view has read from the host, and the records it parsed: None for what the host doesn't have."""

    names: list[str] | None = None
    docs: dict[str, Document | None] = field(default_factory=dict)
    manifests: dict[VersionId, bytes | None] = field(default_factory=dict)
    contents: dict[str, Content | None] = field(default_factory=dict)
    blobs: dict[str, bytes | None] = field(default_factory=dict)
    parsed: dict[VersionId, Record | None] = field(default_factory=dict)
    records: list[Record] | None = None  # every version held here, for reverse lookups


def _ref(d: Document) -> DocumentRef:
    return DocumentRef(d.name, d.head.id, d.title, None if d.earlier is None else tuple(c.id for c in d.earlier))
