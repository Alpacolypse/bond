"""The authoring tools: search, read, write and edit a document as text with inline citations, citing
what is in the workspace and in the workspaces it links to.

Each tool is a plain function of a workspace and its arguments; nothing is remembered between calls.
Handles name their spans outright (see handles.py), and the base a write or edit starts from is passed
in explicitly: read returns it, and a successful write returns the next one. The tools translate; the
core enforces: every write goes through Bond.prepare_version under the policy given. Where a write goes is the host's:
the tools pass on the document's name and the base, and the host lists the version as it does (a folder writes the
file of that name, and refuses one that changed since the base).

A write the core would refuse is an WriteResult (WriteRejected, with every issue in the writer's terms), never an
error: the writer fixes it and writes again. A ToolError is a call that can't be carried out at all.

AuthoringTools binds a workspace and a policy once, so a host can hand an agent tools it can't widen. What the agent can read
besides the workspace is what the workspace links to, which its deployment decides.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath

from .. import inspection
from ..engine import Bond, one_view
from ..formats import from_suffix, spec
from ..ids import ref_digest
from ..locators import JsonLocator, Locator, LocatorTarget, WholeVersionLocator, contains, overlaps
from ..models import (
    Citation,
    CitationKind,
    ContentRef,
    DraftRef,
    EvidenceRef,
    Format,
    Issue,
    IssueCode,
    PreparedVersion,
    VersionId,
    WriteError,
)
from ..models import (
    ProvenanceTrace as CoreProvenanceTrace,
)
from ..normalize import clip
from ..policies import CitationPolicy
from .codecs import CODECS, DEFAULT_FORMAT, Codec
from .drafts import Compiled, Entry
from .handles import BadHandle, Pointer, format_handle, parse_handle
from .markup import Unrenderable
from .models import (
    CitationLink,
    DocumentReadResult,
    DocumentSummary,
    Edit,
    EvidenceSpan,
    Problem,
    ProvenanceSpan,
    ProvenanceTrace,
    SearchMatch,
    SourceChainIssue,
    ToolError,
    WriteRejected,
    WriteResult,
    WriteSuccess,
    WriteValidationSuccess,
)

# What an agent may write by default: every word covered, and nothing marked as a declared source.
AGENT_KINDS = frozenset({CitationKind.QUOTE, CitationKind.PARAPHRASE, CitationKind.UNSOURCED})
AGENT_POLICY = CitationPolicy(allowed_citation_kinds=AGENT_KINDS)

SUPPORT_LIMIT = 1000  # references inspected per support check: a match's, a span's or a written version's


# --- search ---------------------------------------------------------------------


@one_view
async def search_text(
    bond: Bond, phrases: str | Sequence[str], document_name: str | None = None, within_handle: str | None = None, max_results_per_phrase_per_workspace: int = 20,
    source_workspace: str | None = None,
) -> list[SearchMatch]:
    """Matching text with exact handles, each with whether its support reaches declared sources.

    Searches every document the host lists in the workspace and every workspace it links to, or only
    one of those workspaces (workspace, by name), or one document (in that workspace, or this one), or only
    inside the span of a handle (within), e.g. to find a phrase inside a passage found earlier. Several phrases
    are searched in one call, up to limit matches each, per workspace searched; each match says which phrase it
    matched, which workspace it is in, where it is, the text around it, and the handle of the whole passage it
    sits in, which can be cited instead. EvidenceRef is structural: it does not evaluate semantic support or source
    authority.
    """
    if max_results_per_phrase_per_workspace < 1:
        raise ToolError("max_results_per_phrase_per_workspace must be at least 1")
    if within_handle is not None and (document_name is not None or source_workspace is not None):
        raise ToolError("search within one handle's span, or in a document or workspace, not both: the span is "
                        "in one version")
    scope: ContentRef | None = None
    if within_handle is not None:
        resolved = await _resolve(bond, within_handle)
        if isinstance(resolved, Problem):
            raise ToolError(resolved.message)
        scope = resolved
    searched = [bond] if scope is not None else [linked(bond, source_workspace)] if source_workspace is not None else (
        [bond] if document_name is not None else [bond, *bond.list_readable_workspaces()])
    if document_name is not None:
        await _named(searched[0], document_name)  # the document must exist
    phrases = [phrases] if isinstance(phrases, str) else list(phrases)
    found: list[SearchMatch] = []
    for phrase in phrases:
        for workspace_bond in searched:
            hits = await workspace_bond.search_text(phrase, document_names=None if document_name is None else [document_name], within=scope,
                                      max_results=max_results_per_phrase_per_workspace)
            found += [await _hit(bond, phrase, hit.content_ref, hit.workspace, hit.document_names) for hit in hits]
    return found


def linked(bond: Bond, workspace: str) -> Bond:
    """The workspace bond can read by this name: itself, or one it links to (directly or not)."""
    if workspace == bond.workspace.name:
        return bond
    list_readable_workspaces = bond.list_readable_workspaces()
    for other in list_readable_workspaces:
        if other.workspace.name == workspace:
            return other
    names = ", ".join(repr(b.workspace.name) for b in list_readable_workspaces) or "none"
    raise ToolError(f"this workspace doesn't link to {workspace!r} (it links to: {names})")


async def _hit(bond: Bond, phrase: str, ref: ContentRef, workspace: str, document_names: list[str]) -> SearchMatch:
    evidence = await _evidence(bond, ref, workspace, document_names)
    passage_handle = await _passage(bond, ref)
    return SearchMatch(evidence.citation_handle, evidence.workspace, evidence.document_names, evidence.text, evidence.source_chain_status,
                     evidence.kinds, phrase=phrase, location_label=await _where(bond, ref),
                     context=await _context(bond, ref), passage_handle=None if passage_handle is None else await _handle(bond, passage_handle))


async def _evidence(bond: Bond, ref: ContentRef, workspace: str | None = None, document_names: list[str] | None = None) -> EvidenceSpan:
    """A span to cite, with whether its support reaches declared sources and the kinds overlapping it."""
    if workspace is None or document_names is None:
        workspace = (await inspection.held_by(bond, ref.version_id)).workspace.name
        document_names = await inspection.list_document_names(bond, ref.version_id)
    kinds = sorted({c.kind for c in (await bond.get_citation_coverage(ref)).citations}, key=lambda k: k.value)
    support = (await bond.check_source_chains(ref, max_references=SUPPORT_LIMIT)).status
    return EvidenceSpan(await _handle(bond, ref), workspace, document_names, await bond.read_text(ref) or "", support, kinds)


async def _passage(bond: Bond, ref: ContentRef) -> ContentRef | None:
    """The claim unit a match lies in, if it is larger than the match: what a paraphrase would rest on."""
    for unit in await inspection.claim_units(bond, ref.version_id):
        if unit.locator != ref.locator and contains(unit.locator, ref.locator):
            return unit
    return None


async def _where(bond: Bond, ref: ContentRef) -> str:
    """Where a match is, as a reader would find it: the region it was read from, if any, then its place."""
    read_from = dict.fromkeys([
        await inspection.describe_location(bond, s)
        for c in await bond.list_citations(ref.version_id) if overlaps(c.subject, ref.locator)
        for s in c.evidence_refs if s.locator.addresses is LocatorTarget.REGION
    ])
    return " · ".join(part for part in [", ".join(read_from), await inspection.describe_location(bond, ref)] if part)


async def _context(bond: Bond, ref: ContentRef, pad: int = 40) -> str:
    """The text around a match, on one line, with the match marked."""
    before, at, after = await inspection.excerpt(bond, ref, pad)

    def flat(t: str) -> str:
        return " ".join(t.split())

    return (("…" if len(before) == pad else "") + flat(before) + (" " if before[-1:].isspace() else "")
            + f"▸{at}◂" + (" " if after[:1].isspace() else "") + flat(after) + ("…" if len(after) == pad else ""))


# --- documents ------------------------------------------------------------------


@one_view
async def list_documents(bond: Bond) -> list[DocumentSummary]:
    """Every document the workspace's host lists, in its order, with its format, title and whether it is a source."""
    listed = await bond.list_documents()
    written = await inspection.written(bond, [d.version_id for d in listed])
    return [DocumentSummary(d.name, d.format, d.title, d.version_id not in written) for d in listed]


# --- trace ----------------------------------------------------------------------

TRACE_TEXT = 200  # characters of a span's text to show; a whole document would be far too long


@one_view
async def trace_provenance(bond: Bond, citation_handle: str, max_display_spans: int = 30) -> ProvenanceTrace:
    """Whether the span a handle names rests on declared sources, and what it rests on, hop by hop, down to
    its sources: pages, declared sources, or text with no declared support.

    status is the structural support check of the whole span, with issues saying where it falls short. Up to
    limit spans follow, nearest first. Each comes with its own handle, so anything along the way can be cited
    directly, or asked about again where the limit cut the chain short.
    """
    if max_display_spans < 1:
        raise ToolError("max_display_spans must be at least 1")
    ref = await _resolve(bond, citation_handle)
    if isinstance(ref, Problem):
        raise ToolError(ref.message)
    trace = await bond.trace_provenance(ref, max_references=SUPPORT_LIMIT)  # one walk: the support check and the spans it followed
    assert trace.source_chains is not None
    report = trace.source_chains
    shown = trace.nodes[:max_display_spans]
    return ProvenanceTrace(report.status, [SourceChainIssue(i.reason, await _ref_handle(bond, i.content_ref)) for i in report.issues],
                 [await _grounds(bond, trace, node) for node in shown],
                 not trace.traversal_complete or len(trace.nodes) > max_display_spans, sorted(trace.unreachable))


async def _grounds(bond: Bond, trace: CoreProvenanceTrace, node: ContentRef) -> ProvenanceSpan:
    if node.version_id in trace.unreachable:  # nothing of it is here to show or cite: only its id, which can't change
        return ProvenanceSpan(node.version_id, None, [], None, "", [], [], unreachable=True)
    text = await bond.read_text(node)
    readable_workspaces = [
        CitationLink(e.citation.kind, [await _ref_handle(bond, s) for s in e.citation.evidence_refs])
        for e in trace.edges_at(node)
    ]
    return ProvenanceSpan(await _handle(bond, node), (await inspection.held_by(bond, node.version_id)).workspace.name,
                   await inspection.list_document_names(bond, node.version_id),
                   None if text is None else clip(text, TRACE_TEXT), await inspection.describe_location(bond, node), readable_workspaces,
                   [await _handle(bond, r) for r in (await bond.get_citation_coverage(node)).uncovered])


# --- read -----------------------------------------------------------------------


@one_view
async def read_document(bond: Bond, document_name: str, include_citation_markup: bool = False) -> DocumentReadResult:
    """The version a document names, and the base a write or edit of it starts from.

    As it is by default, to read in full: every heading, label and field, and nothing in it a handle. To cite
    part of it, search for that text (with document=, or within= a passage) and cite the handle of the match.
    With citations, its citations are written in as tags, with the evidence their handles point at: the text
    edit_document() changes and write_document() takes back. A format with no text of its own (a PDF) points to the documents
    that transcribe it instead.
    """
    version = await inspection.get_version(bond, await _named(bond, document_name))
    if not await inspection.readable(bond, version.id):
        raise ToolError(f"{document_name!r} can't be read: the version Bond checked was changed or removed where the "
                        "workspace keeps its files. Ask the person about it, or write the whole document again with "
                        f"base_version_handle={await _handle(bond, ContentRef(version.id, WholeVersionLocator()))!r}")
    if not spec(version.format).supports_text_queries:
        transcribing = sorted({n for t in await bond.list_transcription_versions(version.id) for n in await inspection.list_document_names(bond, t)})
        if transcribing:
            location_label = f"; documents that transcribe it: {', '.join(map(repr, transcribing))}"
        else:
            location_label = "; nothing transcribes it yet, so its text can't be read or cited: ask the person to have it "
            location_label += "transcribed"
        raise ToolError(f"Bond reads {document_name!r} ({version.format.value}) through a transcription{location_label}")
    base_version_handle = await _handle(bond, ContentRef(version.id, WholeVersionLocator()))
    if not include_citation_markup:
        return DocumentReadResult(bond.workspace.name, document_name, version.format,
                       await bond.read_text(ContentRef(version.id, WholeVersionLocator())) or "", base_version_handle)
    cited = [s.version_id for c in await bond.list_citations(version.id) for s in c.evidence_refs]
    await inspection.prefetch(bond, cited)  # what its citations rest on, in one batch
    if unreachable := [v for v in cited if await inspection.owner(bond, v) is None]:
        raise ToolError(f"{document_name!r} rests on {len(set(unreachable))} version(s) in workspaces this one doesn't "
                        "link to, so its citations can't be written out; read it without citations to see it as it is")
    text = await _render(bond, document_name, version.id)
    if isinstance(text, Problem):
        raise ToolError(text.message)
    return DocumentReadResult(bond.workspace.name, document_name, version.format, text, base_version_handle, await _evidence_of(bond, version.id))


async def _named(bond: Bond, document_name: str) -> VersionId:
    doc = await bond.find_document(document_name)
    if doc is None:
        raise ToolError(f"no document is named {document_name!r}")
    return doc.version_id


async def _render(bond: Bond, document_name: str, version: VersionId) -> str | Problem:
    """A version's text with its citations written in, or why it can't be written out."""
    fmt = (await inspection.get_version(bond, version)).format
    codec = CODECS.get(fmt)
    if codec is None:
        writable = ", ".join(f.value for f in CODECS)
        return Problem(f"{document_name!r} is {fmt.value}, which can't be read for editing yet (only {writable})")
    citations = [c.as_written() for c in await bond.list_citations(version)]
    content = await bond.read_text(ContentRef(version, WholeVersionLocator())) or ""
    try:
        handles = {s: await _handle(bond, s) for c in citations for s in c.evidence_refs if isinstance(s, ContentRef)}
        return codec.render(content, citations, handles.__getitem__)
    except Unrenderable as e:  # found deep inside rendering, which stops there
        return Problem(f"{document_name!r} can't be shown with its citations: {e}")


async def _evidence_of(bond: Bond, version: VersionId) -> list[EvidenceSpan]:
    """What the version's citations rest on in other versions, each with its handle."""
    refs = dict.fromkeys(s for c in await bond.list_citations(version) for s in c.evidence_refs if s.version_id != version)
    return [await _evidence(bond, r) for r in refs]


# --- write / edit -----------------------------------------------------------------


@one_view
async def write_document(
    bond: Bond, document_name: str | None, draft: str, base_version_handle: str | None = None, *, policy: CitationPolicy, dry_run: bool = False,
    format: Format | None = None,
) -> WriteResult:
    """Write draft (the whole document, citations written in, as read_document(include_citation_markup=True) shows it), starting from base.

    base is the handle read_document() returned for the version this changes, or the base of the last write's outcome; leave
    it out to write a new document, in format (else the one document's suffix names, if writable, else
    DEFAULT_FORMAT). A change keeps its base's format. document is what to call it: a host that lists writes under
    writers' names (a folder) needs one for a new document; a change, unnamed, goes under the name its base is listed
    under. A host that names writes itself (an event log of artifacts) needs none. The outcome says the names the
    host lists the version under. JSON is stored in one layout (see jsonmarkup.canonical), so a document laid out
    otherwise is reformatted by its first write. With dry_run, nothing is written: the issues are what a write would
    find, the host's included.
    """
    result = await _prepare_document(bond, document_name, draft, base_version_handle, policy=policy, format=format)
    return await _finish(bond, result, dry_run)


@dataclass(frozen=True)
class _Pending:
    """Keep draft coordinates available if the host refuses the final save."""

    output: PreparedVersion
    compiled: Compiled
    codec: Codec
    label: str


@one_view
async def prepare_document(
    bond: Bond, document_name: str | None, draft: str, base_version_handle: str | None = None, *,
    base_version_id: VersionId | None = None, policy: CitationPolicy = AGENT_POLICY, format: Format | None = None,
) -> PreparedVersion | WriteRejected:
    """Check a complete draft and return its content and manifest or the writer's diagnostics.

    For a replacement, pass either the handle from read_document or the host's exact base_version_id.
    Omit both for a new document. The host can inspect the result with Bond.preview before saving it.
    """
    result = await _prepare_document(
        bond, document_name, draft, base_version_handle, base_version_id=base_version_id, policy=policy, format=format,
    )
    return result if isinstance(result, WriteRejected) else result.output


async def _prepare_document(
    bond: Bond, document_name: str | None, draft: str, base_version_handle: str | None, *,
    base_version_id: VersionId | None = None, policy: CitationPolicy, format: Format | None = None,
) -> _Pending | WriteRejected:
    if base_version_handle is not None or base_version_id is not None:
        started = await _whole_version(bond, document_name, base_version_handle, base_version_id)
        if isinstance(started, Problem):
            return WriteRejected([started.message])
        base_version_id = started
    return await _compile_document(bond, document_name, draft, base_version_id, policy=policy, format=format)


async def _compile_document(
    bond: Bond, document_name: str | None, draft: str, base_version: VersionId | None, *,
    policy: CitationPolicy, format: Format | None = None,
) -> _Pending | WriteRejected:
    if base_version is None:
        named = None if document_name is None else from_suffix(PurePosixPath(document_name).suffix)
        fmt = format or (named if named in CODECS else DEFAULT_FORMAT)
    else:
        fmt = (await inspection.get_version(bond, base_version)).format
        if document_name is None and (listed := await inspection.list_document_names(bond, base_version)):
            document_name = listed[0]
    label = document_name or "the draft"
    mismatch = [f"{label!r} is {fmt.value}; a change keeps its base's format"] if format not in (None, fmt) else []
    codec = CODECS.get(fmt)
    if codec is None:
        return WriteRejected(mismatch + [f"{fmt.value} documents can't be written yet (only "
                                   f"{', '.join(f.value for f in CODECS)})"])
    if mismatch:
        return WriteRejected(mismatch)
    compiled = codec.compile(draft)
    if compiled.issues:
        return WriteRejected(list(compiled.issues))
    citations = await _citations(bond, compiled)
    if isinstance(citations, WriteRejected):
        return citations
    try:
        output = await bond.prepare_version(compiled.content, citations, format=fmt, policy=policy, document_name=document_name,
                                  base_version_id=base_version)
    except WriteError as e:
        return WriteRejected(_explain(e.issues, compiled, codec, label))
    return _Pending(output, compiled, codec, label)


async def _finish(bond: Bond, result: _Pending | WriteRejected, dry_run: bool) -> WriteResult:
    if isinstance(result, WriteRejected):
        return result
    if dry_run:
        return WriteValidationSuccess()
    try:
        version = await bond.save_version(result.output)
    except WriteError as e:
        return WriteRejected(_explain(e.issues, result.compiled, result.codec, result.label))
    whole = ContentRef(version, WholeVersionLocator())
    return WriteSuccess(await _handle(bond, whole), (await bond.check_source_chains(whole, max_references=SUPPORT_LIMIT)).status,
                   await inspection.list_document_names(bond, version))


@one_view
async def edit_document(
    bond: Bond, document_name: str | None, edits: Sequence[Edit], base_version_handle: str, *, policy: CitationPolicy, dry_run: bool = False,
) -> WriteResult:
    """Apply find-and-replace edits, in order, to the draft of the base version, and write the result: as document,
    or unnamed, under the name the base is listed under (see write).

    The edits apply to what read_document(include_citation_markup=True) showed for that base. Every edit must apply and the result must pass the
    policy, or nothing is written.
    """
    result = await _prepare_edit(bond, document_name, edits, base_version_handle, policy=policy)
    return await _finish(bond, result, dry_run)


@one_view
async def prepare_edit(
    bond: Bond, document_name: str | None, edits: Sequence[Edit], base_version_handle: str | None = None, *,
    base_version_id: VersionId | None = None, policy: CitationPolicy = AGENT_POLICY,
) -> PreparedVersion | WriteRejected:
    """Apply edits to the exact base and check the complete draft with its citation markup.

    Supply either a handle from read_document or the host's base_version_id.
    """
    result = await _prepare_edit(
        bond, document_name, edits, base_version_handle, base_version_id=base_version_id, policy=policy,
    )
    return result if isinstance(result, WriteRejected) else result.output


async def _prepare_edit(
    bond: Bond, document_name: str | None, edits: Sequence[Edit], base_version_handle: str | None, *,
    base_version_id: VersionId | None = None, policy: CitationPolicy,
) -> _Pending | WriteRejected:
    started = await _whole_version(bond, document_name, base_version_handle, base_version_id)
    if isinstance(started, Problem):
        return WriteRejected([started.message])
    label = document_name or next(iter(await inspection.list_document_names(bond, started)), "the draft")
    if not await inspection.readable(bond, started):
        base = f"base_version_handle={base_version_handle!r}" if base_version_handle is not None else "the same base_version_id"
        return WriteRejected([f"{label!r} can't be edited: the version Bond checked was changed or removed where the "
                        f"workspace keeps its files. Write the whole document again with {base}"])
    text = await _render(bond, label, started)
    if isinstance(text, Problem):
        return WriteRejected([text.message])
    problems: list[str] = []
    for n, e in enumerate(edits, 1):
        applied = _apply(text, e, n)
        if isinstance(applied, Problem):
            problems.append(applied.message)
        else:
            text = applied
    if problems:
        return WriteRejected(problems)
    return await _compile_document(bond, document_name, text, started, policy=policy)


async def _whole_version(
    bond: Bond, document_name: str | None, base_version_handle: str | None, base_version_id: VersionId | None,
) -> VersionId | Problem:
    """Resolve a base once. A host ID uses the backend's ordinary access checks without a handle search."""
    if base_version_id is not None:
        if base_version_handle is not None:
            return Problem("supply only one of base_version_handle and base_version_id")
        if await inspection.owner(bond, base_version_id) is None:
            return Problem("base_version_id is unavailable here. Read the document again before editing")
        return base_version_id
    if base_version_handle is None:
        return Problem("an edit requires a base_version_handle or base_version_id")
    ref = await _resolve(bond, base_version_handle)
    if isinstance(ref, Problem):
        if isinstance(parse_handle(base_version_handle), BadHandle):
            return Problem(f"base {ref.message}")
        # A host need keep nothing it no longer lists (a folder keeps no old bytes): a base that names nothing here
        # is most likely what the document held before someone else changed it.
        what = "the document" if document_name is None else repr(document_name)
        return Problem(f"base {base_version_handle!r} names no version here: if {what} changed since the base you started "
                       "from, read it again (with citations) and redo your change")
    if ref.locator.addresses is not LocatorTarget.WHOLE:
        return Problem(f"base {base_version_handle!r} names part of a version; pass the base read_document() returned, which names a whole one")
    return ref.version_id


# --- compiling a draft's entries into citations ----------------------------------------------------


async def _citations(bond: Bond, draft: Compiled) -> list[Citation] | WriteRejected:
    """The draft's citations, in its entries' order, or the issues that stop it compiling."""
    citations: list[Citation] = []
    issues: list[str] = []
    for entry in draft.entries:
        evidence_refs: list[EvidenceRef] = []
        for token in entry.sources:
            support = await _support(bond, token, draft.names)
            if isinstance(support, Problem):
                issues.append(f"{entry.label}: {support.message}")
            else:
                evidence_refs.append(support)
        citations.append(Citation(entry.kind, entry.subject, evidence_refs))
    return WriteRejected(issues) if issues else citations


async def _support(bond: Bond, token: str, names: dict[str, Locator]) -> EvidenceRef | Problem:
    if token.startswith("#"):
        locator = names.get(token[1:])
        if locator is None:
            return Problem(f"{token} isn't the id of a tag or anchor around text in this document; to rest on "
                           'part of a sentence, wrap it in <bond:anchor id="…">…</bond:anchor>')
        return DraftRef(locator)
    return await _resolve(bond, token)


# --- issues in the writer's terms -------------------------------------------------------


def _explain(issues: Sequence[Issue], draft: Compiled, codec: Codec, document_name: str) -> list[str]:
    return [_explain_one(i, draft, codec, document_name) for i in issues]


def _explain_one(issue: Issue, draft: Compiled, codec: Codec, document_name: str) -> str:
    if issue.code is IssueCode.STALE_BASE:
        return f"{document_name!r} changed since the base you started from; read it again (with citations) and redo your change"
    if issue.code is IssueCode.NAME_TAKEN:
        return (f"{document_name!r} already exists; pass the base read_document() returned for it, so your change is based on it, "
                "or choose a new name")
    if issue.code is IssueCode.UNCOVERED_CONTENT:
        location_label = f" at {at}" if issue.locator is not None and (at := codec.where(draft.content, issue.locator)) else ""
        return (f"{issue.message}{location_label} ({codec.how_to_cite}: a quote or paraphrase citing a handle from "
                'search_text(), or kind "unsourced" if you made it up; or remove it)')
    if issue.code is IssueCode.CIRCULAR_SUPPORT and issue.cycle:
        # The core names citations by position, which is the order of the draft's entries.
        path = [draft.entries[i] for i in issue.cycle + issue.cycle[:1] if i < len(draft.entries)]
        return (" rests on ".join(e.label for e in path) + ": a citation can't rest on itself, directly or "
                "through others; one inside another can't cite the one around it")
    entry = _entry_for(issue, draft)
    hint = f" ({issue.hint})" if issue.hint else ""
    if entry is None:
        return f"{issue.message}{hint}"
    if (j := issue.support_index) is not None:
        token = entry.sources[j] if j < len(entry.sources) else f"support {j}"
        return f"{entry.label}: from {token}: {issue.message}{hint}"
    return f"{entry.label}: {issue.message}{hint}"


def _entry_for(issue: Issue, draft: Compiled) -> Entry | None:
    if issue.citation_index is not None and issue.citation_index < len(draft.entries):
        return draft.entries[issue.citation_index]
    return None


# --- handles ------------------------------------------------------------------------------


async def _handle(bond: Bond, ref: ContentRef) -> str:
    """A ref's handle. A JSON value is named by its pointer, which only its version can give: the stored
    locator holds no keys."""
    locator = ref.locator
    named = Pointer(await inspection.pointer(bond, ref), locator.span) if isinstance(locator, JsonLocator) else locator
    return format_handle(_prefix(ref.version_id), named)


async def _ref_handle(bond: Bond, ref: ContentRef) -> str:
    """A ref's handle, or for an unreachable version, which nothing here can resolve, its whole ref."""
    if await inspection.owner(bond, ref.version_id) is None:
        return ref.version_id
    return await _handle(bond, ref)


# How much of a version's digest a handle shows: 48 bits, so two versions a workspace can read sharing a prefix is
# a one-in-many-billions event even at a million versions; resolving refuses an ambiguous one rather than guess.
HANDLE_PREFIX = 12


def _prefix(version: VersionId) -> str:
    """What a handle names a version by: the start of its ref's digest (ids.ref_digest), whatever the host's refs look
    like. Always the same, whatever else is stored, so a handle given out once never changes."""
    return ref_digest(version)[:HANDLE_PREFIX]


async def _resolve(bond: Bond, token: str) -> ContentRef | Problem:
    """The span a handle names, or why it names none."""
    citation_handle = parse_handle(token)
    if isinstance(citation_handle, BadHandle):
        return Problem(f"{citation_handle.message}; use search_text() to find evidence to cite")
    matches = [v for v in await inspection.refs(bond) if ref_digest(v).startswith(citation_handle.prefix)]
    if not matches:
        return Problem(f"no version here is named {citation_handle.prefix!r}, so {token!r} names nothing; search_text() again")
    if len(matches) > 1:
        return Problem(f"{citation_handle.prefix!r} names {len(matches)} versions; use more of it")
    version = matches[0]
    if problem := await inspection.locator_problem(bond, ContentRef(version, WholeVersionLocator())):  # held nowhere
        return Problem(f"{token!r} doesn't fit its version: {problem}")
    if isinstance(citation_handle.locator, Pointer):  # a JSON value: positioned in its version
        doc = await inspection.json_doc(bond, version)
        if doc is None:
            fmt = (await inspection.get_version(bond, version)).format.value
            return Problem(f"{token!r} doesn't fit its version: it names a JSON value, but the version is {fmt}")
        located = doc.locate(citation_handle.locator.pointer, citation_handle.locator.span)
        if located is None:
            return Problem(f"{token!r} doesn't fit its version: json pointer {citation_handle.locator.pointer!r} does not "
                           "exist in it")
        ref = ContentRef(version, located)
    else:
        ref = ContentRef(version, citation_handle.locator)
    if problem := await inspection.locator_problem(bond, ref):
        return Problem(f"{token!r} doesn't fit its version: {problem}")
    return ref


def _apply(text: str, edit: Edit, n: int) -> str | Problem:
    """text with one edit applied, or why the edit can't apply."""
    if not edit.old:
        return Problem(f"edit {n}: old is empty; give the exact text to replace")
    starts = [m.start() for m in re.finditer(re.escape(edit.old), text)]
    if not starts:
        return Problem(f"edit {n}: {clip(edit.old)!r} isn't in the text; copy it exactly from what read(citations=True) returned, tags included")
    if len(starts) > 1 and not edit.replace_all:
        shown = "; ".join(f"line {text.count(chr(10), 0, s) + 1}: …{clip(text[max(0, s - 30):s + len(edit.old) + 30])}…"
                          for s in starts)
        return Problem(f"edit {n}: {clip(edit.old)!r} occurs {len(starts)} times ({shown}); include more of the "
                       "surrounding text so it occurs once, or set replace_all")
    return text.replace(edit.old, edit.new) if edit.replace_all else text.replace(edit.old, edit.new, 1)


# --- binding a policy ---------------------------------------------------------------------
