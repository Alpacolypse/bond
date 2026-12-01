"""The core API of one workspace, in two layers.

Evidence: ingest, write_document (or plan_write, then commit), search, declarations, check_support, citations, trace, cited_by
and verify, plus blob and text to read what a version holds.
Filing: document, documents and history. Writes go through both: each stores a version and files it in a document.
Between workspaces: a workspace may link to others (a shared policy library, say), as its deployment decides.
Its citations can rest on versions in those, and in what they link to in turn; reading a version, checking a
citation, tracing and verifying all look there too. A link gives read access only: writes stay in this workspace.

Lower-level reads (version records, where a span is, JSON pointers) are in bond.details, and whole-workspace
reads for the viewer in bond.http.viewer, both on top of these."""

from __future__ import annotations

import functools
import os
from collections.abc import Awaitable, Callable, Coroutine, Iterable, Sequence
from contextlib import ExitStack
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Concatenate

from . import derived, kinds
from .formats import from_suffix, parse, sniff, spec
from .host import Keep, KeepResult, Reads, Resolver, filing_problem
from .ids import citation_id, hash_bytes, version_id
from .locators import CsvLocator, JsonLocator, Locator, PdfLocator, TextLocator, VersionLocator, contains, overlaps
from .manifest import NewVersion, Record
from .models import (
    BondError,
    Citation,
    CitationKind,
    Content,
    CorruptVersion,
    Declarations,
    DocumentRef,
    Format,
    Hit,
    Issue,
    IssueCode,
    Ref,
    SelfRef,
    StoredCitation,
    Support,
    SupportReport,
    Trace,
    TranscriptionOf,
    UnknownDocument,
    UnknownVersion,
    Version,
    VersionId,
    Workspace,
    WriteError,
    WriteResult,
)
from .parsers import Malformed, ParsedDoc
from .plans import FilingChange, WritePlan
from .policies import STRICT, Policy
from .support import check_support, partition, walk


def _one_view[**P, R](
    method: Callable[Concatenate[Bond, P], Awaitable[R]],
) -> Callable[Concatenate[Bond, P], Coroutine[Any, Any, R]]:
    """Run a query against one read of the workspace (and those it links to): each thing it needs is read from its
    host once, however many lookups it makes."""

    @functools.wraps(method)
    async def wrapper(self: Bond, *args: P.args, **kwargs: P.kwargs) -> R:
        with ExitStack() as views:
            for b in (self, *self.reachable()):
                views.enter_context(b._source.view())
            return await method(self, *args, **kwargs)

    return wrapper


class Bond:
    """The engine on one workspace: it checks writes, grounds search results in exact spans, traces and verifies.

    Bond isn't the system of record. It reads a workspace through its host's Resolver and hands each write it
    accepts to the host's keep (see bond.host; bond.folder is a host on a folder of files).
    A workspace is a world of its own, like a case: writes cite versions in it, or in the workspaces it links to
    (links), which a deployment decides and may change at any time. Safe to share across threads, with any
    host: Bond holds no connection or transaction of its own.
    """

    def __init__(
        self, resolver: Resolver, workspace: Workspace, *, keep: Keep | None = None,
        links: Links = (),
    ):
        """The engine on a host's workspace: it reads what resolver gives it, and commit hands each plan to keep.

        workspace names the host's workspace (plans are made in its id). Without keep, Bond checks and plans
        writes but commit refuses: the host keeps each plan its own way. links are the workspaces this one
        links to (see set_links)."""
        self.workspace = workspace
        self._source = Reads(resolver)  # what the engine reads: the host's resolver, and what follows from it
        self._keep = keep  # how the host keeps what the engine accepted
        self.set_links(links)
        # Per instance, so the cache doesn't keep this Bond alive.

    async def _record(self, version: VersionId) -> Record | None:
        """The record held here under version; raises BondError if it names another (a corrupt store)."""
        record = await self._source.record(version)
        if record is not None and record.stored_id != version:
            raise BondError(f"the manifest under version {version[:12]}… is version {record.stored_id[:12]}…'s; "
                            "the workspace is corrupt")
        return record

    async def _citations_here(self, version: VersionId) -> list[StoredCitation]:
        """The citations a version held here was written with, in id order; none if it isn't held here."""
        record = await self._record(version)
        return [] if record is None else list(record.citations)

    # --- links ---------------------------------------------------------------

    def set_links(self, links: Links) -> None:
        """Link this workspace to others: its citations may rest on their versions, and on those of the workspaces
        they link to, and so on. links is a list of opened workspaces, or a function giving them, asked on every
        read, for a deployment whose links change while it runs. A link gives read access, nothing more."""
        if isinstance(links, Iterable):
            fixed = tuple(links)
            self._links: Callable[[], Iterable[Bond]] = lambda: fixed
        else:
            self._links = links

    def links(self) -> list[Bond]:
        """The workspaces this one links to directly, as its deployment says now."""
        return [b for b in self._links() if b.workspace.id != self.workspace.id]

    def reachable(self) -> list[Bond]:
        """Every other workspace this one can read: those it links to, those they link to, and so on, nearest first.
        Each once, however often it is reached; links that loop back are followed no further."""
        seen = {self.workspace.id}
        found: list[Bond] = []
        level = self.links()
        while level:
            following: list[Bond] = []
            for b in level:
                if b.workspace.id in seen:
                    continue
                seen.add(b.workspace.id)
                found.append(b)
                following += b.links()
            level = following
        return found

    async def _owner(self, version: VersionId) -> Bond | None:
        """The workspace a version is read from: this one if it holds it, else the nearest reachable one that
        does; None if none does."""
        if await self._source.record(version) is not None:
            return self
        for b in self.reachable():
            if await b._source.record(version) is not None:
                return b
        return None

    async def _prefetch(self, versions: Iterable[VersionId], *, blobs: bool = False) -> None:
        """Read what versions need from their hosts in one batch per workspace, nearest first: their records, and
        with blobs their bytes. For a view's later lookups; outside one, it reads nothing that stays."""
        left = list(dict.fromkeys(versions))
        for b in (self, *self.reachable()):
            if not left:
                return
            await b._source.prefetch(left)
            held = [v for v in left if await b._source.record(v) is not None]
            if blobs and held:
                await b._source.prefetch(held, blobs=True)
            left = [v for v in left if v not in held]

    async def _held(self, version: VersionId) -> Bond:
        """The workspace a version is read from; raises UnknownVersion if none reachable holds it."""
        owner = await self._owner(version)
        if owner is None:
            raise UnknownVersion(version)
        return owner

    async def _citations_of(self, version: VersionId) -> list[StoredCitation]:
        """The citations a version was written with, wherever it is held; none if it is unreachable."""
        owner = await self._owner(version)
        return [] if owner is None else await owner._citations_here(version)

    # --- ingest --------------------------------------------------------------

    async def ingest(
        self, document: str, source: bytes | str | os.PathLike[str], *,
        format: Format | None = None, base: VersionId | None = None, title: str | None = None,
    ) -> WriteResult:
        """Store a file that is a source throughout, and file it in document.

        source is the file's bytes, or a path to read them from. A shortcut for write_document with one
        SOURCE citation over the whole version, so the same bytes in the same format are always the same
        version, and ingesting them again where they already are is a no-op. The format comes from a path's
        suffix, or is sniffed from the bytes, if not given; base and title work as in write_document. Raises
        WriteError (INVALID_CONTENT) for malformed content.

        Where the file came from (a path on someone's disk, say) isn't recorded: such a path can name a person,
        and Bond keeps no free text it doesn't need.
        """
        return await self.commit(await self.plan_ingest(document, source, format=format, base=base, title=title))

    @_one_view
    async def plan_ingest(
        self, document: str, source: bytes | str | os.PathLike[str], *,
        format: Format | None = None, base: VersionId | None = None, title: str | None = None,
    ) -> WritePlan:
        """The plan ingest commits; raises WriteError as ingest does. Stores nothing."""
        if isinstance(source, bytes):
            data, fmt = source, format or sniff(source)
        else:
            path = Path(source)
            data = path.read_bytes()
            fmt = format or from_suffix(path.suffix) or sniff(data)
        whole = [Citation(CitationKind.SOURCE, VersionLocator(), [])]
        version = version_id(hash_bytes(data), fmt, whole)
        if await self._record(version) is not None:  # stored already: only filing it is left, so skip parsing it again
            return await self._plan_filing(None, FilingChange(document, Content(hash_bytes(data), fmt), base, title))
        return await self._plan_written(data, fmt, document, whole, base, STRICT, title)

    # --- reading versions -----------------------------------------------------

    async def blob(self, version: VersionId) -> bytes:
        """A version's raw bytes, in any format; raises CorruptVersion if they are missing."""
        owner = await self._held(version)
        data = await owner._source.blob((await owner._version(version)).content_hash)
        if data is None:
            raise CorruptVersion(version, "its blob is missing")
        return data

    async def text(self, ref: Ref) -> str | None:
        """The text a reference addresses (a VersionLocator for the whole), or None if it addresses none, like
        a PDF region. Raises ValueError if the locator isn't valid in its version.
        """
        await self._check_ref(ref)
        return (await self._doc(ref.version)).text(ref.locator)

    async def _version(self, version: VersionId) -> Version:
        """A version's record, here or in a reachable workspace; raises UnknownVersion if there is none."""
        record = await self._record(version)
        if record is None:
            record = await (await self._held(version))._record(version)
        if record is None:
            raise UnknownVersion(version)
        return record.version

    # --- search --------------------------------------------------------------

    @_one_view
    async def search(
        self, phrase: str, *, documents: list[str] | None = None, within: Ref | None = None, limit: int = 50,
    ) -> list[Hit]:
        """Find a phrase in the current versions of documents and pin each match to a locator.

        Searches the heads of all documents in this workspace, or of the given documents, or only inside one
        reference (within), which may be in a workspace this one links to; search a linked workspace's documents
        on its own Bond.
        Matching is case-insensitive and forgives whitespace, quote characters, ligatures and hyphenated line
        breaks. Matches are not collapsed. Each hit carries its direct declarations; check_support() says
        whether a match's support reaches declared sources. A version whose bytes the host no longer has (its file
        changed or removed) has nothing to match, and is skipped.
        """
        if limit < 1:
            raise ValueError("limit must be at least 1")
        if documents is not None and within is not None:
            raise ValueError("search takes documents or within, not both: within is inside one version already")
        hits: list[Hit] = []
        scope = [v for v in await self._search_scope(documents, within) if spec(v.format).has_text]
        await self._prefetch((v.id for v in scope), blobs=True)  # every version searched, in one batch per workspace
        for version in scope:
            if isinstance(await self._loaded(version.id), Malformed):  # its bytes are gone or broken: nothing to match
                continue
            for hit in await self._search_version(version, phrase):
                if within is not None and not contains(within.locator, hit.ref.locator):
                    continue
                hits.append(hit)
                if len(hits) >= limit:
                    return hits
        return hits

    async def _search_scope(self, documents: list[str] | None, within: Ref | None) -> list[Version]:
        if within is not None:
            return [await self._version(within.version)]
        if documents is not None:
            heads = [(await self.document(d)).head for d in documents]
            return [await self._version(v) for v in dict.fromkeys(heads)]
        heads = {d.head for d in await self._source.documents()}
        return [v for v in await self._source.versions() if v.id in heads]

    async def _search_version(self, version: Version, phrase: str) -> list[Hit]:
        matches = (await self._doc(version.id)).search(phrase)
        if not matches:
            return []
        owner = await self._held(version.id)
        owned = await owner._citations_here(version.id)
        holding = await owner._source.holding(version.id)
        names = [d.name for d in holding]
        newer = {d.name: d.head for d in holding if d.head != version.id}
        return [
            Hit(Ref(version.id, m.locator), owner.workspace.name, list(names), version.format, m.snippet, m.context,
                await self._declarations(Ref(version.id, m.locator), owned), dict(newer))
            for m in matches
        ]

    @_one_view
    async def declarations(self, ref: Ref) -> Declarations:
        """Declarations overlapping a valid selection, with exact undeclared gaps.

        Citations retain their original subject spans. No recursive judgment is made. Text follows
        format coverage rules; PDF selections use geometric coverage rather than text extraction.
        """
        await self._check_ref(ref)
        return await self._declarations(ref, await self._citations_of(ref.version))

    async def _declarations(self, ref: Ref, citations: list[StoredCitation]) -> Declarations:
        selected = tuple(c for c in citations if overlaps(c.claim, ref.locator))
        doc = await self._doc(ref.version)
        gaps = [part for part in partition(doc, ref.locator, [c.claim for c in selected])
                if not any(contains(c.claim, part) for c in selected)]
        return Declarations(ref, selected, tuple(Ref(ref.version, gap) for gap in gaps))

    @_one_view
    async def check_support(self, ref: Ref, *, max_depth: int | None = None, limit: int = 1000) -> SupportReport:
        """Check every selected declaration's ancestry to declared sources, with region-level outcomes.

        All dependencies must pass. Missing versions and budgets yield UNKNOWN, never support. The limit
        counts distinct references, including the root. No semantic or source-authority judgment or
        integrity recheck is performed; verify() is the separate integrity operation. Outcomes are
        recomputed on every call, with shared ancestry memoized only within that call.
        """
        await self._check_ref(ref)
        return await check_support(_Graph(self), ref, max_depth, limit)

    # --- write_document ------------------------------------------------------

    async def write_document(
        self,
        document: str,
        content: bytes | str,
        citations: Sequence[Citation],
        *,
        format: Format | None = None,
        base: VersionId | None = None,
        policy: Policy = STRICT,
        title: str | None = None,
    ) -> WriteResult:
        """Store a version with its citations and file it in document, or raise WriteError with every problem.

        Text is stored as UTF-8. The format is sniffed if not given (Markdown or JSON: name CSV and TSV).

        Integrity is always checked: the content is well-formed, every locator is valid in its version, every
        supporting version exists, each citation passes its kind's validator, and supports within the version
        form no loop. Then the policy decides the rest. By default (STRICT) every word must be accounted for:
        inside the claim of a citation that rests on evidence, a SOURCE declaration of origin, or an UNSOURCED
        declaration of no supporting evidence. Only syntax and punctuation are exempt. Under ALLOW_GAPS,
        uncovered spans are stored as gaps instead; declarations() lists them as undeclared.

        A support SelfRef(locator) points into the version being written.
        Supports within the version must not form a loop.

        Filing: leave base out to create document; to write its next version,
        pass its head as base, which fails with STALE_BASE if another write moved
        it first. Writing the version document already points at is a no-op.
        title, if given, labels the document for people to read it by.

        A caller that expects refusals, like an agent's tools, plans first: plan_write raises the same WriteError
        and stores nothing, and commit does the write it planned.
        """
        return await self.commit(await self.plan_write(document, content, citations, format=format, base=base, policy=policy,
                                           title=title))

    @_one_view
    async def plan_write(
        self,
        document: str,
        content: bytes | str,
        citations: Sequence[Citation],
        *,
        format: Format | None = None,
        base: VersionId | None = None,
        policy: Policy = STRICT,
        title: str | None = None,
    ) -> WritePlan:
        """The plan write_document commits: checked now, against the workspace as it is, or WriteError with every
        issue. Stores nothing; commit(plan) does the write. See bond.plans."""
        data, fmt = _encoded(content, format)
        return await self._plan_written(data, fmt, document, citations, base, policy, title)

    async def _issues(
        self, content: bytes, format: Format, document: str, citations: Sequence[Citation], base: VersionId | None,
        policy: Policy, title: str | None,
    ) -> list[Issue]:
        issues = _label_issues(document, title) + await self._check(content, format, citations, policy, frozenset())
        version = version_id(hash_bytes(content), format, list(citations))
        if conflict := filing_problem(await self._head(document), document, base, version):
            issues.append(conflict.issue())
        return issues

    async def _plan_written(
        self, content: bytes, format: Format, document: str, citations: Sequence[Citation], base: VersionId | None,
        policy: Policy, title: str | None,
    ) -> WritePlan:
        await self._prefetch((s.version for c in citations for s in c.supports if isinstance(s, Ref)), blobs=True)
        if issues := await self._issues(content, format, document, citations, base, policy, title):
            raise WriteError(issues)
        content_hash = hash_bytes(content)
        version = version_id(content_hash, format, list(citations))
        new = NewVersion(version, content_hash, format, content, list(citations))
        return WritePlan(self.workspace.id, new, FilingChange(document, new.content, base, title),
                         tuple(await self._superseded(citations)), _SEAL)

    async def _head(self, document: str) -> VersionId | None:
        doc = await self._source.document(document)
        return None if doc is None else doc.head

    async def _plan_filing(self, new: NewVersion | None, filing: FilingChange) -> WritePlan:
        """A plan that files a version stored already, checked for its label and filing."""
        issues = _label_issues(filing.document, filing.title)
        conflict = filing_problem(await self._head(filing.document), filing.document, filing.base, filing.version)
        if conflict:
            issues.append(conflict.issue())
        if issues:
            raise WriteError(issues)
        return WritePlan(self.workspace.id, new, filing, _seal=_SEAL)

    async def commit(self, plan: WritePlan) -> WriteResult:
        """Do a planned write: hand it to the host's keep, which stores its version and files it, and say what
        changed. Raises
        WriteError(stale_base) if the document moved since the plan was made, having filed nothing; BondError on a
        Bond opened without keep. Committing again is harmless.

        Only a plan plan_write or plan_ingest made is committed: commit doesn't check it again, so it refuses one
        made any other way (ValueError). A plan is kept only in memory: to commit later or elsewhere, keep what
        was planned (document, content, citations, base) and plan it again there."""
        if plan._seal is not _SEAL:
            raise ValueError("this plan wasn't made by Bond's checks (plan_write or plan_ingest); plan it here")
        if plan.workspace != self.workspace.id:
            raise ValueError(f"this plan was made in another workspace ({plan.workspace}), not {self.workspace.id}")
        new = plan.new
        if new is not None and new.id != plan.filing.version:
            raise BondError(f"the plan files version {plan.filing.version[:12]}…, but holds {new.id[:12]}…")
        if new is not None and (hash_bytes(new.data) != new.content_hash
                                or version_id(new.content_hash, new.format, list(new.citations)) != new.id):
            raise BondError(f"the plan's version {new.id[:12]}… doesn't hash to its id")
        if self._keep is None:
            raise BondError("this Bond was opened without keep, so it stores nothing: keep the plan in the host's "
                            "store, where its resolver finds it")
        try:
            kept = await self._keep(plan)
            return WriteResult(plan.filing.version, kept.advanced if isinstance(kept, KeepResult) else kept,
                               plan.warnings, pending=kept.pending if isinstance(kept, KeepResult) else False)
        finally:
            self._source.changed()

    async def _check(
        self, content: bytes, format: Format, citations: Sequence[Citation], policy: Policy,
        unchecked: frozenset[VersionId],
    ) -> list[Issue]:
        """The issues a write of this content and these citations would have, except that supports into the
        versions unchecked (ones verify can't read: unreachable, or with bytes it reports itself) are
        taken as written: their citations still cover their claims, but nothing that needs what they rest on,
        like a quote's text, can be checked here."""
        issues: list[Issue] = []
        parsed = parse(format, content)
        doc: ParsedDoc | None = None
        if isinstance(parsed, Malformed):
            issues.append(Issue(IssueCode.INVALID_CONTENT, parsed.reason))
        else:
            doc = parsed

        # A citation whose locators are invalid is left out of the loop check and covers nothing.
        located: list[tuple[int, Citation]] = []
        for i, c in enumerate(citations):
            locator_issues = await self._check_locators(i, c, doc, unchecked)
            issues += locator_issues
            if locator_issues:
                continue
            if doc is not None and not any(isinstance(s, Ref) and s.version in unchecked for s in c.supports):
                issues += await self._check_kind(i, c, doc)
            located.append((i, c))
        issues += _circular_support_errors(located)

        if doc is not None:
            issues += policy.issues(doc, located)
        return issues

    async def _check_locators(
        self, i: int, c: Citation, doc: ParsedDoc | None, unchecked: frozenset[VersionId],
    ) -> list[Issue]:
        """Problems with where citation i's claim and supports point; supports into unchecked are not looked at."""
        errors = []
        if doc is not None and (problem := doc.check(c.claim)):
            errors.append(Issue(IssueCode.BAD_LOCATOR, f"claim: {problem}", citation_index=i, locator=c.claim))
        for j, support in enumerate(c.supports):
            match support:
                case SelfRef():
                    problem = doc.check(support.locator) if doc is not None else None
                case Ref() if support.version in unchecked:
                    continue
                case Ref() if await self._owner(support.version) is None:
                    errors.append(Issue(
                        IssueCode.UNKNOWN_VERSION, f"version {support.version!r} isn't in this workspace or any it "
                        "links to", citation_index=i, support_index=j, locator=support.locator,
                        hint="find versions with search() or document(name).head; use SelfRef for this version",
                    ))
                    continue
                case Ref():
                    problem = await self._locator_problem(support)
            if problem:
                errors.append(Issue(IssueCode.BAD_LOCATOR, problem, citation_index=i, support_index=j,
                                    locator=support.locator))
        return errors

    async def _check_kind(self, i: int, c: Citation, doc: ParsedDoc) -> list[Issue]:
        """Problems citation i's kind finds with it."""
        cited = {s.version: await self._doc(s.version) for s in c.supports if isinstance(s, Ref)}

        def text_at(support: Support) -> str | None:
            return (doc if isinstance(support, SelfRef) else cited[support.version]).text(support.locator)

        return kinds.validate_citation(c, i, text_at)

    # --- filing --------------------------------------------------------------

    async def document(self, name: str) -> DocumentRef:
        """The document with this name, with its head; raises UnknownDocument if there is none (find doesn't)."""
        doc = await self._source.document(name)
        if doc is None:
            raise UnknownDocument(name)
        return doc

    async def find(self, name: str) -> DocumentRef | None:
        """The document with this name, with its head; None if there is none."""
        return await self._source.document(name)

    async def retitle(self, name: str, title: str) -> DocumentRef:
        """Give a document a new title for people to read it by, changing no version or provenance: its head is
        filed again, with the title, and the latest title wins. Raises UnknownDocument; ValueError for a blank
        title."""
        if not title.strip():
            raise ValueError("a document's title must be a non-empty string")
        head = (await self.document(name)).head
        record = await self._record(head)
        if record is None:
            raise UnknownVersion(head)
        content = Content(record.version.content_hash, record.version.format,
                          None if record.version.id == record.version.content_hash else head)
        await self.commit(await self._plan_filing(None, FilingChange(name, content, head, title)))
        return await self.document(name)

    @_one_view
    async def documents(self) -> list[DocumentRef]:
        """Every document, oldest first."""
        return await self._source.documents()

    async def history(self, name: str) -> list[VersionId]:
        """The versions a document held, each once at its latest place, oldest first: its head is last. Its head alone
        if the host keeps no earlier versions."""
        return (await self.document(name)).history()

    # --- citations / trace ---------------------------------------------------

    async def citations(self, version: VersionId) -> list[StoredCitation]:
        """The citations a version was written with, in reading order of their claims (ties by id).

        A version's citations are a set; this order is only for showing them.
        """
        await self._version(version)
        return sorted(await self._citations_of(version), key=lambda c: (_reading_order(c.claim), c.id))

    @_one_view
    async def trace(self, ref: Ref, max_depth: int | None = None, limit: int = 1000) -> Trace:
        """Follow provenance from ref down to its sources, as a DAG, and say whether it is supported: one walk.

        A node (V, L) has an edge for every citation owned by V whose claim
        covers part of L; the citation's supports are the next nodes, which may be in
        workspaces this one links to. A chain ends at a SOURCE or UNSOURCED edge
        (no supports), or at a node with no edges (uncited), or at a version no
        reachable workspace holds: those are listed as unreachable. Each distinct ref is one
        node, at its shortest distance from ref; max_depth bounds that distance,
        and limit the number of nodes, the root included (the nearest are kept).
        The trace's support is check_support's report of the same walk. Raises
        ValueError if ref's locator isn't valid in its version.
        """
        await self._check_ref(ref)
        walked = await walk(_Graph(self), ref, max_depth, limit)
        nodes, edges, complete = walked.nodes, walked.edges, walked.complete
        owners = {v: await self._owner(v) for v in dict.fromkeys(n.version for n in nodes)}
        unreachable = frozenset(v for v, owner in owners.items() if owner is None)
        newer: dict[VersionId, dict[str, VersionId]] = {}
        for v, held in owners.items():
            if held is not None and (moved := {d.name: d.head for d in await held._source.holding(v) if d.head != v}):
                newer[v] = moved
        return Trace(ref, nodes, edges, complete, unreachable, newer, walked.report)

    @_one_view
    async def cited_by(self, ref: Ref) -> list[StoredCitation]:
        """Citations, from any version in this workspace, with a support in ref.version that overlaps ref.locator.

        The reverse of one hop of trace, within this workspace: what cites a version of a linked workspace is
        asked here, never there (a library can't list the cases that cite it). A VersionLocator matches every support
        in the version. Raises ValueError if ref's locator isn't valid in its version.
        """
        await self._check_ref(ref)
        return [
            c for c in await self._source.supported_by(ref.version)
            if any(s.version == ref.version and overlaps(s.locator, ref.locator) for s in c.supports)
        ]

    @_one_view
    async def transcriptions_of(self, version: VersionId) -> list[TranscriptionOf]:
        """Versions whose TRANSCRIPTION citations rest on version: its transcriptions, found by what they cite,
        never by their names, in the workspace that holds version. Each with where it is filed.
        Raises UnknownVersion."""
        if (owner := await self._held(version)) is not self:
            return await owner.transcriptions_of(version)
        found = dict.fromkeys(
            c.owner_version for c in await self.cited_by(Ref(version, VersionLocator()))
            if c.kind is CitationKind.TRANSCRIPTION
        )
        transcriptions = []
        for v in found:
            holding = await self._source.holding(v)
            transcriptions.append(TranscriptionOf(v, [d.name for d in holding],
                                                  [d.name for d in holding if d.head == v]))
        return transcriptions

    @_one_view
    async def _superseded(self, citations: Sequence[Citation]) -> list[Issue]:
        """A CITES_SUPERSEDED warning for each support, in a version this workspace can read and valid in it, that
        is filed and that no document holding it has as its head any more: there may be newer evidence to look at.

        Only ever a warning. Citing an older version is often right (the text a decision was made on), and only
        the writer knows which it meant; the citation stays exactly true either way, since versions never change.
        """
        found: list[Issue] = []
        for i, c in enumerate(citations):
            for j, s in enumerate(c.supports):
                if not isinstance(s, Ref) or (owner := await self._owner(s.version)) is None or await self._locator_problem(s):
                    continue
                holding = await owner._source.holding(s.version)
                if holding and all(d.head != s.version for d in holding):
                    moved = "; ".join(f"{d.name!r} has moved past it to {d.head[:12]}…" for d in holding)
                    found.append(Issue(
                        IssueCode.CITES_SUPERSEDED,
                        f"cites version {s.version[:12]}…, which no document holds as its head now: {moved}",
                        citation_index=i, support_index=j, locator=c.claim,
                        hint="search the newer version and cite it instead, unless the older one is what you mean"))
        return found

    # --- verify --------------------------------------------------------------

    @_one_view
    async def verify(self, version: VersionId, policy: Policy = STRICT) -> list[Issue]:
        """Check a version and every version its provenance rests on; returns the issues found, each with its version.

        For each version: its blob is there and hashes to its content hash, and
        its content hash, format and citations hash to its id. A version's id
        commits to the ids of the versions it cites, so an expected id anchors
        integrity checks of the available chain. Then each version is checked again as it was
        written, with check() under policy: hashes show nothing changed since it
        was stored, and check shows it met the rules, whatever wrote it.

        Rules are today's and policy is the one supplied now; the historical policy is not stored.
        Neither source authority nor semantic support is evaluated. Document names, histories and timestamps are not covered.

        Versions in workspaces this one links to are checked as well. A version
        no reachable workspace holds can't be checked here: it is reported once,
        as UNREACHABLE, and the
        citations resting on it are checked as far as they can be without it,
        as are those resting on a version whose own bytes are missing or damaged,
        which that version reports. So an empty list still means everything
        beneath version was checked. Raises UnknownVersion if version itself
        isn't in this workspace or one it links to.
        """
        if await self._owner(version) is None:
            raise UnknownVersion(version)
        issues: list[Issue] = []
        seen: set[VersionId] = set()
        unreachable: dict[VersionId, None] = {}
        stack = [version]
        while stack:
            v = stack.pop()
            if v in seen:
                continue
            seen.add(v)
            owner = await self._owner(v)
            record = None if owner is None else await owner._source.record(v)  # checked against v, whatever it names
            if owner is None or record is None:
                unreachable[v] = None
                continue
            stored, cited = record.version, record.citations
            beneath = [s.version for c in cited for s in c.supports if s.version != v]
            unchecked = frozenset([s for s in set(beneath) if not await self._intact(s)])
            issues += [replace(i, version=v) for i in await self._verify_one(owner, stored, cited, policy, unchecked)]
            stack += beneath
        return issues + [
            Issue(IssueCode.UNREACHABLE, "this version is in neither this workspace nor any it links to, so what "
                  "rests on it can't be checked here", hint="link this workspace to the one that holds it", version=v)
            for v in unreachable
        ]

    async def _verify_one(
        self, owner: Bond, version: Version, cited: list[StoredCitation], policy: Policy,
        unchecked: frozenset[VersionId],
    ) -> list[Issue]:
        """Issues with one version, held by owner, not with the versions it cites."""
        v = version.id
        issues = []
        written = [c.as_written() for c in cited]
        for c, w in zip(cited, written, strict=True):
            if citation_id(w) != c.id:
                issues.append(Issue(IssueCode.ID_MISMATCH, f"citation {c.id[:12]}… does not hash to its id"))
        if version_id(version.content_hash, version.format, written) != v:
            issues.append(Issue(IssueCode.ID_MISMATCH, "its content hash, format and citations do not hash to its id"))
        content = await owner._source.blob(version.content_hash)
        if content is None:
            return issues + [Issue(IssueCode.BLOB_MISSING, "its blob is missing")]
        if hash_bytes(content) != version.content_hash:
            issues.append(Issue(IssueCode.BLOB_MISMATCH, "its blob does not match its content hash"))
        return issues + await self._check(content, version.format, written, policy, unchecked)

    async def _intact(self, version: VersionId) -> bool:
        """Whether what rests on a version can be checked against it: it is reachable, and its bytes are there,
        hash to its content hash and are well-formed."""
        owner = await self._owner(version)
        record = None if owner is None else await owner._source.record(version)
        if owner is None or record is None or record.stored_id != version:
            return False
        stored = record.version
        data = await owner._source.blob(stored.content_hash)
        return (data is not None and hash_bytes(data) == stored.content_hash
                and not isinstance(await self._loaded(version), Malformed))

    # --- helpers -------------------------------------------------------------

    async def _loaded(self, version: VersionId) -> ParsedDoc | Malformed:
        """A version, parsed, or what is wrong with its bytes (missing, or malformed). The bytes are read from the
        host each time (once per view), so content the host no longer has is missing; the parse is shared by every
        engine in the process, by the bytes' sha256 (bond.derived), and bytes that don't hash to it are malformed."""
        owner = await self._held(version)
        stored = await owner._version(version)
        loaded = derived.parsed(stored.content_hash, stored.format, await owner._source.blob(stored.content_hash))
        return Malformed("its blob is missing") if loaded is None else loaded

    async def _doc(self, version: VersionId) -> ParsedDoc:
        """A stored version, parsed; raises CorruptVersion if its bytes are missing or malformed."""
        loaded = await self._loaded(version)
        if isinstance(loaded, Malformed):
            raise CorruptVersion(version, loaded.reason)
        return loaded

    async def _check_ref(self, ref: Ref) -> None:
        """Raise UnknownVersion if ref's version doesn't exist, or ValueError if its locator isn't valid in it."""
        await self._version(ref.version)
        if problem := await self._locator_problem(ref):
            raise ValueError(problem)

    async def _locator_problem(self, ref: Ref) -> str | None:
        """Why ref's locator isn't valid in its version, which must exist; None if it is. The whole version is
        valid whatever its bytes, so naming it needs none (a version whose bytes are gone can still be a base)."""
        if isinstance(ref.locator, VersionLocator):
            return None
        return (await self._doc(ref.version)).check(ref.locator)


@dataclass(frozen=True)
class _Graph:
    """A workspace as a support check reads it (support.Graph)."""

    bond: Bond

    async def parsed(self, version: VersionId) -> ParsedDoc | None:
        """None for a version no reachable workspace holds, or whose bytes its host no longer has (a folder keeps
        no earlier versions): what rests on it is unknown, not a failure of the walk."""
        if await self.bond._owner(version) is None:
            return None
        loaded = await self.bond._loaded(version)
        return None if isinstance(loaded, Malformed) else loaded

    async def citations(self, version: VersionId) -> list[StoredCitation]:
        return await self.bond.citations(version)

    async def prefetch(self, versions: Sequence[VersionId]) -> None:
        await self.bond._prefetch(versions, blobs=True)


# What commit checks a plan was made by Bond's checks: only this module sets it (see bond.plans).
_SEAL = object()

# The workspaces a workspace links to: opened workspaces, or a function giving them now (see Bond.set_links).
Links = Iterable[Bond] | Callable[[], Iterable[Bond]]


def _reading_order(locator: Locator) -> tuple[float, ...]:
    """Where a claim starts, in reading order, from its locator alone (so a version's citations are ordered without
    its bytes): the whole version first. A JSON value's stored path is its place in the document, in order."""
    match locator:
        case TextLocator():
            return (locator.start, -locator.end)
        case JsonLocator():
            span = locator.span or (0, -1)
            return (*locator.path, -0.5, span[0], -span[1])  # a value before what it holds
        case CsvLocator():
            span = locator.span or (-1, 0)
            return (-1 if locator.row is None else locator.row, -1 if locator.column is None else locator.column,
                    span[0], -span[1])
        case PdfLocator():
            return (locator.page, locator.bbox[1], locator.bbox[0])
    return (-1,)


def _encoded(content: bytes | str, format: Format | None) -> tuple[bytes, Format]:
    """Content as stored, UTF-8 for text, and its format, sniffed if not given."""
    data = content.encode("utf-8") if isinstance(content, str) else content
    return data, format or sniff(data)


def _label_issues(document: str, title: str | None) -> list[Issue]:
    """Problems with the name a write files under, and the title it gives the document."""
    issues = []
    if not document.strip():
        issues.append(Issue(IssueCode.INVALID_NAME, "a document's name must be a non-empty string"))
    if title is not None and not title.strip():
        issues.append(Issue(IssueCode.INVALID_NAME, "a document's title must be a non-empty string, or None"))
    return issues


def _circular_support_errors(citations: list[tuple[int, Citation]]) -> list[Issue]:
    errors = []
    for cycle in _support_cycles(citations):
        path = " -> ".join(str(i) for i in cycle + [cycle[0]])
        errors.append(Issue(
            IssueCode.CIRCULAR_SUPPORT, f"citations {path} support each other in a loop", citation_index=cycle[0],
            cycle=tuple(cycle), hint="a claim cannot rest, directly or through other claims in this document, on itself",
        ))
    return errors


def _support_cycles(citations: list[tuple[int, Citation]]) -> list[list[int]]:
    """Loops among citations, by index, through supports into the version being written.

    Citation i rests on citation j if one of i's self-supports overlaps j's
    claim; this is exactly the edge trace() will follow.
    """
    rests_on = _self_support_graph(citations)
    cycles: list[list[int]] = []
    done: set[int] = set()
    # Depth first, without recursion: a chain of self-supports may be longer than Python's stack.
    for start in rests_on:
        if start in done:
            continue
        on_path, next_of = [start], [iter(rests_on[start])]
        while next_of:
            j = next(next_of[-1], None)
            if j is None:
                done.add(on_path.pop())
                next_of.pop()
            elif j in on_path:
                cycles.append(on_path[on_path.index(j):])
            elif j not in done:
                on_path.append(j)
                next_of.append(iter(rests_on[j]))
    return cycles


def _self_support_graph(citations: list[tuple[int, Citation]]) -> dict[int, list[int]]:
    """For each citation, the citations of the same version it rests on."""
    return {
        i: [j for s in c.supports if isinstance(s, SelfRef) for j, o in citations if overlaps(o.claim, s.locator)]
        for i, c in citations
    }
