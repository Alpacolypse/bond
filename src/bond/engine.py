"""The Bond engine for one workspace.

Prepare and save immutable versions, read content, inspect citation coverage, check source chains,
trace provenance, and verify stored evidence. Document names belong to the workspace backend.
Reads may follow the deployment's readable workspace links; writes stay in this workspace.
Advanced inspection is in bond.inspection, and the viewer adapter is in bond.http.viewer.
"""

from __future__ import annotations

import functools
from collections.abc import Awaitable, Callable, Coroutine, Hashable, Iterable, Mapping, Sequence
from contextlib import ExitStack
from dataclasses import dataclass, field, replace
from typing import Any, Concatenate
from uuid import uuid4

from . import citation_validation, workspace_queries
from .backend import VersionWriter, WorkspaceBackend, WriteValidator
from .formats import parse, sniff, spec
from .ids import citation_id, hash_bytes
from .locations import Location, OffsetUnit, _Resolver
from .locator_index import LocatorIndex
from .locators import (
    JsonLocator,
    Locator,
    PdfLocator,
    TableLocator,
    TextLocator,
    WholeVersionLocator,
    contains,
    overlaps,
)
from .manifest import manifest
from .models import (
    SELF,
    BondError,
    Citation,
    CitationCoverage,
    CitationKind,
    CitationTrace,
    ContentRef,
    Dependency,
    DocumentEntry,
    DraftRef,
    EvidenceRef,
    Format,
    Issue,
    IssueCode,
    PreparedVersion,
    ProvenanceTrace,
    SearchMatch,
    SourceChainReport,
    StoredCitation,
    UnknownDocumentName,
    UnknownVersionId,
    UnreadableVersion,
    Version,
    VersionId,
    VersionRecord,
    WorkspaceInfo,
    WriteError,
)
from .parsers.base import Malformed, Match, ParsedDoc
from .policies import REQUIRE_CITATION_COVERAGE, CitationPolicy
from .preview import PreviewBackend
from .snapshot import DerivedVersion, SnapshotBackend, Source
from .source_chains import check_source_chains, partition, walk
from .workspace_reader import WorkspaceReader


def one_view[**P, R](
    operation: Callable[Concatenate[Bond, P], Awaitable[R]],
) -> Callable[Concatenate[Bond, P], Coroutine[Any, Any, R]]:
    """Run an operation on a Bond against one read of its workspace (and those it links to): each thing it needs
    is read from its host once, however many lookups it makes. An operation that calls others shares its view with
    them, so a tool built from many core calls (bond.authoring) still asks each thing of the host once."""

    @functools.wraps(operation)
    async def wrapper(bond: Bond, *args: P.args, **kwargs: P.kwargs) -> R:
        with ExitStack() as views:
            for b in (bond, *bond.list_readable_workspaces()):
                views.enter_context(b._source.view())
            return await operation(bond, *args, **kwargs)

    return wrapper


class Bond:
    """The engine on one workspace: it checks writes, grounds search results in exact spans, traces and verifies.

    Bond reads a workspace through its host's WorkspaceBackend. The host can publish checked
    versions itself or accept direct saves through VersionWriter.
    A workspace is a world of its own, like a case: writes cite versions in it, or in the workspaces it links to
    (links), which a deployment decides and may change at any time. Safe to share across threads, with any
    host: Bond holds no connection or transaction of its own.
    """

    def __init__(self, backend: WorkspaceBackend, workspace: WorkspaceInfo, *, readable_workspaces: ReadableWorkspaces = ()):
        """Open a workspace on the given backend with the readable links the host supplies."""
        self.workspace = workspace
        self.backend = backend
        self._source = WorkspaceReader(backend)  # what the engine reads: the host's backend, and what follows from it
        self.set_readable_workspaces(readable_workspaces)

    @classmethod
    def from_snapshot[Ref: Hashable](
        cls,
        *,
        workspace_id: str,
        documents: Mapping[str, str],
        versions: Mapping[str, Source[Ref] | DerivedVersion[Ref]],
        read_blob: Callable[[Ref], Awaitable[bytes | None]],
        readable_workspaces: ReadableWorkspaces = (),
    ) -> Bond:
        """Open a read-only workspace from names, readable versions and an async blob reader.

        Only named versions are listed and searched. Include older readable versions for citations.
        Blobs are read lazily and reused for this snapshot's lifetime. Open a new snapshot when
        the catalog or permissions change. Publish prepared versions through the host.
        """
        backend = SnapshotBackend(documents, versions, read_blob)
        return cls(backend, WorkspaceInfo(workspace_id, workspace_id), readable_workspaces=readable_workspaces)

    async def _record(self, version: VersionId) -> VersionRecord | None:
        """The record held here under version: its manifest, or for a source, what follows from its bytes."""
        return await self._source.record(version)

    async def _citations_here(self, version: VersionId) -> list[StoredCitation]:
        """The citations a version held here was written with, in id order; none if it isn't held here."""
        record = await self._record(version)
        return [] if record is None else list(record.citations)

    # --- links ---------------------------------------------------------------

    def set_readable_workspaces(self, readable_workspaces: ReadableWorkspaces) -> None:
        """CitationLink this workspace to others: its citations may rest on their versions, and on those of the workspaces
        they link to, and so on. links is a list of opened workspaces, or a function giving them, asked on every
        read, for a deployment whose links change while it runs. A link gives read access, nothing more."""
        if isinstance(readable_workspaces, Iterable):
            fixed = tuple(readable_workspaces)
            self._links: Callable[[], Iterable[Bond]] = lambda: fixed
        else:
            self._links = readable_workspaces

    def list_linked_workspaces(self) -> list[Bond]:
        """The workspaces this one links to directly, as its deployment says now."""
        return [b for b in self._links() if b.workspace.id != self.workspace.id]

    def list_readable_workspaces(self) -> list[Bond]:
        """Every other workspace this one can read: those it links to, those they link to, and so on, nearest first.
        Each once, however often it is reached; links that loop back are followed no further."""
        seen = {self.workspace.id}
        found: list[Bond] = []
        level = self.list_linked_workspaces()
        while level:
            following: list[Bond] = []
            for b in level:
                if b.workspace.id in seen:
                    continue
                seen.add(b.workspace.id)
                found.append(b)
                following += b.list_linked_workspaces()
            level = following
        return found

    async def _owner(self, version: VersionId) -> Bond | None:
        """The workspace a version is read from: this one if it holds it, else the nearest reachable one that
        does; None if none does."""
        if await self._source.record(version) is not None:
            return self
        for b in self.list_readable_workspaces():
            if await b._source.record(version) is not None:
                return b
        return None

    async def _prefetch(self, versions: Iterable[VersionId], *, blobs: bool = False) -> None:
        """Read what versions need from their hosts in one batch per workspace, nearest first: their records, and
        with blobs their bytes. For a view's later lookups; outside one, it reads nothing that stays."""
        left = list(dict.fromkeys(versions))
        for b in (self, *self.list_readable_workspaces()):
            if not left:
                return
            await b._source.prefetch(left)
            held = [v for v in left if await b._source.record(v) is not None]
            if blobs and held:
                await b._source.prefetch(held, blobs=True)
            left = [v for v in left if v not in held]

    async def _held(self, version: VersionId) -> Bond:
        """The workspace a version is read from; raises UnknownVersionId if none reachable holds it."""
        owner = await self._owner(version)
        if owner is None:
            raise UnknownVersionId(version)
        return owner

    async def _citations_of(self, version: VersionId) -> list[StoredCitation]:
        """The citations a version was written with, wherever it is held; none if it is unreachable."""
        owner = await self._owner(version)
        return [] if owner is None else await owner._citations_here(version)

    # --- reading versions -----------------------------------------------------

    async def read_bytes(self, version_id: VersionId) -> bytes:
        """A version's raw bytes, in any format; raises UnreadableVersion if they are missing."""
        owner = await self._held(version_id)
        data = await owner._source.read_bytes(version_id)
        if data is None:
            raise UnreadableVersion(version_id, "its blob is missing")
        return data

    async def read_text(self, content_ref: ContentRef) -> str | None:
        """The text a reference addresses (a WholeVersionLocator for the whole), or None if it addresses none, like
        a PDF region. Raises ValueError if the locator isn't valid in its version.
        """
        await self._check_ref(content_ref)
        return (await self._doc(content_ref.version_id)).read_text(content_ref.locator)

    @one_view
    async def resolve_locations(
        self, refs: Iterable[ContentRef], *, offset_unit: OffsetUnit = "codepoint",
    ) -> dict[ContentRef, Location | None]:
        """Resolve exact references to display coordinates, in a batch across readable workspaces.

        Each distinct reference has an entry. A version outside the readable workspaces gives None.
        Invalid locators raise ValueError and unreadable stored content raises UnreadableVersion.
        The offset unit affects only the returned text ranges.
        """
        resolver = _Resolver(offset_unit)
        unique = dict.fromkeys(refs)
        versions = dict.fromkeys(ref.version_id for ref in unique)
        await self._prefetch(versions, blobs=True)
        docs: dict[VersionId, tuple[ParsedDoc, Format]] = {}
        for version in versions:
            if (owner := await self._owner(version)) is not None:
                docs[version] = await owner._doc(version), (await owner._version(version)).format
        return {
            ref: resolver.resolve(*docs[ref.version_id], ref.locator) if ref.version_id in docs else None
            for ref in unique
        }

    async def _version(self, version: VersionId) -> Version:
        """A version's record, here or in a reachable workspace; raises UnknownVersionId if there is none."""
        record = await self._record(version)
        if record is None:
            record = await (await self._held(version))._record(version)
        if record is None:
            raise UnknownVersionId(version)
        return record.version_info

    # --- search --------------------------------------------------------------

    @one_view
    async def search_text(
        self, phrase: str, *, document_names: list[str] | None = None, within: ContentRef | None = None, max_results: int = 50,
    ) -> list[SearchMatch]:
        """Find a phrase in the versions the host lists and pin each match to a locator.

        Searches every version the host lists in this workspace, or those listed under the given names, or only inside one
        reference (within), which may be in a workspace this one links to; search a linked workspace's documents
        on its own Bond.
        Matching is case-insensitive and forgives whitespace, quote characters, ligatures and hyphenated line
        breaks. Matches are not collapsed. Each hit carries its direct declarations; check_support() says
        whether a match's support reaches declared sources. A version whose bytes the host no longer has (its file
        changed or removed) has nothing to match, and is skipped.
        """
        if max_results < 1:
            raise ValueError("limit must be at least 1")
        if document_names is not None and within is not None:
            raise ValueError("search takes names or within, not both: within is inside one version already")
        hits: list[SearchMatch] = []
        scope = [v for v in await self._search_scope(document_names, within) if spec(v.format).supports_text_queries]
        await self._prefetch((v.id for v in scope), blobs=True)  # every version searched, in one batch per workspace
        for version in scope:
            loaded = await self._loaded(version.id)
            if isinstance(loaded, Malformed):  # its bytes are gone or broken: nothing to match
                continue
            matches = loaded.search_text(phrase)
            if within is not None:
                matches = [m for m in matches if contains(within.locator, m.locator)]
            # Only the matches returned are worked out in full: a common word matches far more often than the limit.
            hits += await self._search_hits(version, matches[:max_results - len(hits)])
            if len(hits) >= max_results:
                break
        return hits

    async def _search_scope(self, names: list[str] | None, within: ContentRef | None) -> list[Version]:
        if within is not None:
            return [await self._version(within.version_id)]
        if names is not None:
            refs = [await self.resolve_version_id(n) for n in names]
        else:  # by the format the host lists, so a version with no text to search (a PDF) isn't read at all
            refs = [d.version_id for d in await self._source.list_documents() if spec(d.format).supports_text_queries]
        await self._prefetch(refs)
        return [await self._version(v) for v in dict.fromkeys(refs)]

    async def _search_hits(self, version: Version, matches: Sequence[Match]) -> list[SearchMatch]:
        """Matches in one version as search results: each with the names it is listed under and its declarations."""
        if not matches:
            return []
        owner = await self._held(version.id)
        owned = await owner._citations_here(version.id)
        names = await owner._source.list_document_names(version.id)
        return [
            SearchMatch(ContentRef(version.id, m.locator), owner.workspace.name, list(names), version.format, m.snippet, m.context,
                await self._declarations(ContentRef(version.id, m.locator), owned))
            for m in matches
        ]

    @one_view
    async def get_citation_coverage(self, content_ref: ContentRef) -> CitationCoverage:
        """CitationCoverage overlapping a valid selection, with exact undeclared gaps.

        Citations retain their original subject spans. No recursive judgment is made. Text follows
        format coverage rules; PDF selections use geometric coverage rather than text extraction.
        """
        await self._check_ref(content_ref)
        return await self._declarations(content_ref, await self._citations_of(content_ref.version_id))

    async def _declarations(self, ref: ContentRef, citations: list[StoredCitation]) -> CitationCoverage:
        selected = tuple(c for c in citations if overlaps(c.subject, ref.locator))
        doc = await self._doc(ref.version_id)
        gaps = [part for part in partition(doc, ref.locator, [c.subject for c in selected])
                if not any(contains(c.subject, part) for c in selected)]
        return CitationCoverage(ref, selected, tuple(ContentRef(ref.version_id, gap) for gap in gaps))

    @one_view
    async def check_source_chains(self, content_ref: ContentRef, *, max_depth: int | None = None, max_references: int = 1000) -> SourceChainReport:
        """Check every selected declaration's ancestry to declared sources, with region-level outcomes.

        All dependencies must pass. Missing versions and budgets yield UNKNOWN, never support. The limit
        counts distinct references, including the root. No semantic or source-authority judgment or
        integrity recheck is performed; verify_provenance() is the separate integrity operation. Outcomes are
        recomputed on every call, with shared ancestry memoized only within that call.
        """
        await self._check_ref(content_ref)
        return await check_source_chains(_Graph(self), content_ref, max_depth, max_references)

    # --- write ---------------------------------------------------------------

    @one_view
    async def prepare_version(
        self, content: bytes | str, citations: Sequence[Citation], *, format: Format | None = None,
        policy: CitationPolicy = REQUIRE_CITATION_COVERAGE, document_name: str | None = None, base_version_id: VersionId | None = None,
    ) -> PreparedVersion:
        """Check a version with its citations, and return it as the PreparedVersion its host keeps; or raise WriteError with
        every problem. Stores nothing: save_version(output), or write, keeps it.

        Text is stored as UTF-8. The format is sniffed if not given (Markdown or JSON: name CSV and TSV).

        Integrity is always checked: the content is well-formed, every locator is valid in its version, every
        supporting version exists, each citation passes its kind's validator, and supports within the version
        form no loop. Then the policy decides the rest. By default (REQUIRE_CITATION_COVERAGE) every word must be accounted for:
        inside the claim of a citation that rests on evidence, a SOURCE declaration of origin, or an UNSOURCED
        declaration of no supporting evidence. Only syntax and punctuation are exempt. Under ALLOW_UNCOVERED_CONTENT,
        uncovered spans are stored as gaps instead; declarations() lists them as undeclared. A support
        DraftRef(locator) points into the version being written; such supports must not form a loop.

        name and replaces are the writer's word on where the version goes: what to call it, and the version it
        changes. Bond checks neither and files nothing; it passes them to the host, which may use them (a folder
        writes the file of that name) or refuse (a folder won't replace a file the writer didn't start from).

        A host that checks what it keeps (bond.backend.WriteValidator: a schema, a name) is asked here too, and its issues come
        back with Bond's, so a check that passes is one put won't refuse for anything the host could see then.
        """
        data = content.encode("utf-8") if isinstance(content, str) else content
        fmt = format or sniff(data)
        cited = list(dict.fromkeys(s.version_id for c in citations for s in c.evidence_refs if isinstance(s, ContentRef)))
        await self._prefetch(cited, blobs=True)
        issues = _name_issues(document_name) + await self._check(data, fmt, citations, policy, frozenset())
        # Pin what can be read; a support that can't is an issue already, and the output is never put.
        pins = {v: await self._pin(v) for v in cited if await self._owner(v) is not None}
        output = PreparedVersion(data, fmt, manifest(hash_bytes(data), fmt, citations, pins), document_name, base_version_id)
        if isinstance(self.backend, WriteValidator) and not isinstance(parse(fmt, data), Malformed):
            issues += await self.backend.validate_write(output)
        if issues:
            raise WriteError(issues)
        return output

    @one_view
    async def preview(self, prepared_version: PreparedVersion, version_id: VersionId) -> Bond:
        """Open a checked draft under a fresh ID for inspection before publication.

        Only the draft is listed. Its evidence remains readable through this workspace and its
        links. The preview cannot save, and the ID is neither reserved nor added to the host.
        """
        if not version_id or version_id == SELF or await self._owner(version_id) is not None:
            raise ValueError("A preview requires a fresh version ID")
        return Bond(
            PreviewBackend(version_id, prepared_version),
            WorkspaceInfo(f"preview_{uuid4().hex}", "preview"),
            readable_workspaces=[self],
        )

    async def save_version(self, prepared_version: PreparedVersion) -> VersionId:
        """Publish a checked version through a VersionWriter. Read-only backends raise BondError."""
        if not isinstance(self.backend, VersionWriter):
            raise BondError("This workspace is read-only. Use prepare_version for host-managed saves.")
        try:
            return await self.backend.save_version(prepared_version)
        finally:
            self._source.changed()

    async def write_version(
        self, content: bytes | str, citations: Sequence[Citation], *, format: Format | None = None,
        policy: CitationPolicy = REQUIRE_CITATION_COVERAGE, document_name: str | None = None, base_version_id: VersionId | None = None,
    ) -> VersionId:
        """prepare_version(), then save_version(): the ref the host kept the version under, or WriteError with every problem."""
        return await self.save_version(await self.prepare_version(content, citations, format=format, policy=policy, document_name=document_name,
                                               base_version_id=base_version_id))

    async def _pin(self, version: VersionId) -> Dependency:
        """What a citation of version pins: its content hash (a source), or its manifest's sha256."""
        record = await (await self._held(version))._record(version)
        if record is None:
            raise UnknownVersionId(version)
        return record.pin

    async def _check(
        self, content: bytes, format: Format, citations: Sequence[Citation], policy: CitationPolicy,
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
            if doc is not None and not any(isinstance(s, ContentRef) and s.version_id in unchecked for s in c.evidence_refs):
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
        if doc is not None and (problem := doc.locator_problem(c.subject)):
            errors.append(Issue(IssueCode.BAD_LOCATOR, f"claim: {problem}", citation_index=i, locator=c.subject))
        for j, support in enumerate(c.evidence_refs):
            match support:
                case DraftRef():
                    problem = doc.locator_problem(support.locator) if doc is not None else None
                case ContentRef() if support.version_id in unchecked:
                    continue
                case ContentRef() if await self._owner(support.version_id) is None:
                    errors.append(Issue(
                        IssueCode.UNKNOWN_VERSION, f"version {support.version_id!r} isn't in this workspace or any it "
                        "links to", citation_index=i, support_index=j, locator=support.locator,
                        hint="find versions with search_text() or find(name).ref; use SelfRef for this version",
                    ))
                    continue
                case ContentRef():
                    problem = await self._locator_problem(support)
            if problem:
                errors.append(Issue(IssueCode.BAD_LOCATOR, problem, citation_index=i, support_index=j,
                                    locator=support.locator))
        return errors

    async def _check_kind(self, i: int, c: Citation, doc: ParsedDoc) -> list[Issue]:
        """Problems citation i's kind finds with it."""
        cited = {s.version_id: await self._doc(s.version_id) for s in c.evidence_refs if isinstance(s, ContentRef)}

        def text_at(support: EvidenceRef) -> str | None:
            return (doc if isinstance(support, DraftRef) else cited[support.version_id]).read_text(support.locator)

        return citation_validation.validate_citation(c, i, text_at)

    # --- what the host lists ------------------------------------------------

    @one_view
    async def list_documents(self) -> list[DocumentEntry]:
        """Every version the host lists, under its name, in the host's order."""
        return await self._source.list_documents()

    async def find_document(self, document_name: str) -> DocumentEntry | None:
        """What the host lists under name; None if nothing."""
        return await self._source.find_document(document_name)

    async def resolve_version_id(self, document_name: str) -> VersionId:
        """The version the host lists under name; raises UnknownDocumentName (find doesn't)."""
        if (found := await self.find_document(document_name)) is None:
            raise UnknownDocumentName(document_name)
        return found.version_id

    # --- citations / trace ---------------------------------------------------

    async def list_citations(self, version_id: VersionId) -> list[StoredCitation]:
        """The citations a version was written with, in reading order of their claims (ties by id).

        A version's citations are a set; this order is only for showing them.
        """
        await self._version(version_id)
        return sorted(await self._citations_of(version_id), key=lambda c: (_reading_order(c.subject), c.id))

    @one_view
    async def trace_provenance(self, content_ref: ContentRef, max_depth: int | None = None, max_references: int = 1000) -> ProvenanceTrace:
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
        return await self._trace(_Graph(self), content_ref, max_depth, max_references)

    @one_view
    async def trace_version(
        self, version_id: VersionId, max_depth: int | None = None, max_references: int = 1000,
    ) -> list[CitationTrace]:
        """Trace each declared claim in reading order. Each subject gets its own traversal budget.

        Shared reads and locator indexes last only for this call. For each distinct subject,
        the trace is equivalent to trace_provenance on that span, including overlapping claims.
        """
        if max_references < 1 or (max_depth is not None and max_depth < 0):
            raise ValueError("max_references must be positive and max_depth non-negative or None")
        graph = _Graph(self)
        citations = await self.list_citations(version_id)
        graph.index(version_id, citations)
        traces: dict[ContentRef, ProvenanceTrace] = {}
        results = []
        for citation in citations:
            ref = ContentRef(version_id, citation.subject)
            if ref not in traces:
                traces[ref] = await self._trace(graph, ref, max_depth, max_references)
            trace = traces[ref]
            results.append(CitationTrace(citation, trace, _origins(citation, trace)))
        return results

    async def _trace(
        self, graph: _Graph, content_ref: ContentRef, max_depth: int | None, max_references: int,
    ) -> ProvenanceTrace:
        await self._check_ref(content_ref)
        walked = await walk(graph, content_ref, max_depth, max_references)
        nodes, edges, complete = walked.nodes, walked.edges, walked.traversal_complete
        owners = {v: await self._owner(v) for v in dict.fromkeys(n.version_id for n in nodes)}
        unreachable = frozenset(v for v, owner in owners.items() if owner is None)
        return ProvenanceTrace(content_ref, nodes, edges, complete, unreachable, walked.report)

    @one_view
    async def find_citations_to(self, content_ref: ContentRef) -> list[StoredCitation]:
        """Citations, from any version in this workspace, with a support in ref.version_id that overlaps ref.locator.

        The reverse of one hop of trace, within this workspace: what cites a version of a linked workspace is
        asked here, never there (a library can't list the cases that cite it). A WholeVersionLocator matches every support
        in the version. Raises ValueError if ref's locator isn't valid in its version.
        """
        await self._check_ref(content_ref)
        return [
            c for c in await workspace_queries.citing(self, content_ref.version_id)
            if any(s.version_id == content_ref.version_id and overlaps(s.locator, content_ref.locator) for s in c.evidence_refs)
        ]

    @one_view
    async def list_transcription_versions(self, version_id: VersionId) -> list[VersionId]:
        """Versions whose TRANSCRIPTION citations rest on version: its transcriptions, found by what they cite,
        never by their names, in the workspace that holds version. Raises UnknownVersionId."""
        if (owner := await self._held(version_id)) is not self:
            return await owner.list_transcription_versions(version_id)
        return list(dict.fromkeys(
            c.version_id for c in await self.find_citations_to(ContentRef(version_id, WholeVersionLocator()))
            if c.kind is CitationKind.TRANSCRIPTION
        ))

    # --- verify --------------------------------------------------------------

    @one_view
    async def verify_provenance(self, version_id: VersionId, policy: CitationPolicy = REQUIRE_CITATION_COVERAGE) -> list[Issue]:
        """Check a version and every version its provenance rests on; returns the issues found, each with its version.

        For each version: its bytes are there and hash to its content hash, its citations hash to their ids, and
        every version it cites still is what it pinned when it was written (a source's content hash, or a written
        version's manifest, which pins in turn what that one cites). So a version's manifest anchors integrity
        checks of the available chain, whatever the host's refs are. Then each version is checked again as it was
        written, with prepare_version() under policy: hashes show nothing changed since it was kept, and check shows it met
        the rules, whatever wrote it.

        Rules are today's and policy is the one supplied now; the historical policy is not stored.
        Neither source authority nor semantic support is evaluated. Names and timestamps are not covered.

        Versions in workspaces this one links to are checked as well. A version
        no reachable workspace holds can't be checked here: it is reported once,
        as UNREACHABLE, and the
        citations resting on it are checked as far as they can be without it,
        as are those resting on a version whose own bytes are missing or damaged,
        which that version reports. So an empty list still means everything
        beneath version was checked. Raises UnknownVersionId if version itself
        isn't in this workspace or one it links to.
        """
        if await self._owner(version_id) is None:
            raise UnknownVersionId(version_id)
        issues: list[Issue] = []
        seen: set[VersionId] = set()
        unreachable: dict[VersionId, None] = {}
        stack = [version_id]
        while stack:
            v = stack.pop()
            if v in seen:
                continue
            seen.add(v)
            owner = await self._owner(v)
            record = None if owner is None else await owner._source.record(v)
            if owner is None or record is None:
                unreachable[v] = None
                continue
            beneath = [s.version_id for c in record.citations for s in c.evidence_refs if s.version_id != v]
            unchecked = frozenset([s for s in set(beneath) if not await self._intact(s)])
            issues += [replace(i, version_id=v) for i in await self._verify_one(owner, record, policy, unchecked)]
            stack += beneath
        return issues + [
            Issue(IssueCode.UNREACHABLE, "this version can't be read here (it is in neither this workspace nor any "
                  "it links to, or its host no longer has it), so what rests on it can't be checked against it",
                  hint="link this workspace to the one that holds it", version_id=v)
            for v in unreachable
        ]

    async def _verify_one(
        self, owner: Bond, record: VersionRecord, policy: CitationPolicy, unchecked: frozenset[VersionId],
    ) -> list[Issue]:
        """Issues with one version, held by owner, not with the versions it cites."""
        version, cited = record.version_info, record.citations
        issues = []
        written = [c.as_written() for c in cited]
        for c, w in zip(cited, written, strict=True):
            if citation_id(w) != c.id:
                issues.append(Issue(IssueCode.CITATION_ID_MISMATCH, f"citation {c.id[:12]}… does not hash to its id"))
        for v in dict.fromkeys(s.version_id for c in cited for s in c.evidence_refs if s.version_id != version.id):
            pinned = record.dependencies.get(v)
            now = None if (held := await self._owner(v)) is None else await held._record(v)
            if pinned is None:
                issues.append(Issue(IssueCode.PIN_MISMATCH, f"it cites {v!r} without pinning it"))
            elif now is not None and now.pin != pinned:
                issues.append(Issue(IssueCode.PIN_MISMATCH, f"{v!r} names something else now than when it was "
                                    "cited", hint="its host changed what the ref names, which refs must never do"))
        content = await owner._source.read_bytes(version.id)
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
        if owner is None or record is None:
            return False
        data = await owner._source.read_bytes(version)
        return (data is not None and hash_bytes(data) == record.version_info.content_hash
                and not isinstance(await self._loaded(version), Malformed))

    # --- helpers -------------------------------------------------------------

    async def _loaded(self, version: VersionId) -> ParsedDoc | Malformed:
        """A version, parsed, or what is wrong with its bytes (missing, or malformed). The bytes are read from the
        host each time (once per view), so content the host no longer has is missing; the parse is shared by every
        engine in the process, by the bytes' sha256 (bond.parse_cache), and bytes that don't hash to it are malformed."""
        owner = await self._held(version)
        stored = await owner._version(version)
        loaded = await owner._source.parsed_content(stored)
        return Malformed("its blob is missing") if loaded is None else loaded

    async def _doc(self, version: VersionId) -> ParsedDoc:
        """A stored version, parsed; raises UnreadableVersion if its bytes are missing or malformed."""
        loaded = await self._loaded(version)
        if isinstance(loaded, Malformed):
            raise UnreadableVersion(version, loaded.reason)
        return loaded

    async def _check_ref(self, ref: ContentRef) -> None:
        """Raise UnknownVersionId if ref's version doesn't exist, or ValueError if its locator isn't valid in it."""
        await self._version(ref.version_id)
        if problem := await self._locator_problem(ref):
            raise ValueError(problem)

    async def _locator_problem(self, ref: ContentRef) -> str | None:
        """Why ref's locator isn't valid in its version, which must exist; None if it is. The whole version is
        valid whatever its bytes, so naming it needs none (a version whose bytes are gone can still be a base)."""
        if isinstance(ref.locator, WholeVersionLocator):
            return None
        return (await self._doc(ref.version_id)).locator_problem(ref.locator)


def _origins(citation: StoredCitation, trace: ProvenanceTrace) -> dict[ContentRef, tuple[ContentRef, ...]]:
    """Group source nodes by the evidence of this declaration, even if another overlaps it."""
    sources: set[ContentRef] = set()
    children: dict[ContentRef, list[ContentRef]] = {}
    for edge in trace.edges:
        if edge.citation.kind is CitationKind.SOURCE:
            sources.add(edge.node)
        else:
            children.setdefault(edge.node, []).extend(edge.citation.evidence_refs)
    order = {node: i for i, node in enumerate(trace.nodes)}
    origins = {}
    for target in dict.fromkeys(citation.evidence_refs):
        reached = {target}
        pending = [target]
        while pending:
            for child in children.get(pending.pop(), ()):
                if child not in reached:
                    reached.add(child)
                    pending.append(child)
        origins[target] = tuple(sorted(reached & sources, key=order.__getitem__))
    return origins


@dataclass(frozen=True)
class _Graph:
    """A workspace as a support check reads it (support.Graph)."""

    bond: Bond
    indexes: dict[VersionId, LocatorIndex[StoredCitation]] = field(default_factory=dict)

    async def parsed(self, version: VersionId) -> ParsedDoc | None:
        """None for a version no reachable workspace holds, or whose bytes its host no longer has (a folder keeps
        no earlier versions): what rests on it is unknown, not a failure of the walk."""
        if await self.bond._owner(version) is None:
            return None
        loaded = await self.bond._loaded(version)
        return None if isinstance(loaded, Malformed) else loaded

    def index(self, version: VersionId, citations: list[StoredCitation]) -> None:
        self.indexes[version] = LocatorIndex((c.subject, c) for c in citations)

    async def citations_at(self, ref: ContentRef) -> list[StoredCitation]:
        if ref.version_id not in self.indexes:
            self.index(ref.version_id, await self.bond.list_citations(ref.version_id))
        return self.indexes[ref.version_id].matching(ref.locator)

    async def prefetch(self, versions: Sequence[VersionId]) -> None:
        await self.bond._prefetch(versions, blobs=True)


# The workspaces a workspace links to: opened workspaces, or a function giving them now (see Bond.set_links).
ReadableWorkspaces = Iterable[Bond] | Callable[[], Iterable[Bond]]


def _reading_order(locator: Locator) -> tuple[float, ...]:
    """Where a claim starts, in reading order, from its locator alone (so a version's citations are ordered without
    its bytes): the whole version first. A JSON value's stored path is its place in the document, in order."""
    match locator:
        case TextLocator():
            return (locator.start, -locator.end)
        case JsonLocator():
            span = locator.span or (0, -1)
            return (*locator.position_path, -0.5, span[0], -span[1])  # a value before what it holds
        case TableLocator():
            span = locator.span or (-1, 0)
            return (-1 if locator.row is None else locator.row, -1 if locator.column is None else locator.column,
                    span[0], -span[1])
        case PdfLocator():
            return (locator.page, locator.bbox[1], locator.bbox[0])
    return (-1,)


def _name_issues(name: str | None) -> list[Issue]:
    """Problems with the name a writer gives a version: if it gives one, it must say something."""
    if name is not None and not name.strip():
        return [Issue(IssueCode.INVALID_NAME, "a name must be a non-empty string, or None")]
    return []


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
    claim; this is exactly the edge trace_provenance() will follow.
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
    if not any(isinstance(s, DraftRef) for _, c in citations for s in c.evidence_refs):
        return {i: [] for i, _ in citations}
    index = LocatorIndex((c.subject, i) for i, c in citations)
    return {
        i: [j for s in c.evidence_refs if isinstance(s, DraftRef) for j in index.matching(s.locator)]
        for i, c in citations
    }
