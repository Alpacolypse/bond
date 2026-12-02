"""Input and result data for document authoring tools, independent of tool execution."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from ..models import BondError, CitationKind, Format, SourceChainReason, SourceChainStatus, VersionId


class ToolError(BondError):
    """A tool can't do what was asked; the message is meant for whoever called it."""


@dataclass(frozen=True)
class Problem:
    """Why a handle, a base or an edit can't be used, in the writer's terms."""

    message: str


@dataclass(frozen=True)
class EvidenceSpan:
    """A span that can be cited, by its handle: its version's id prefix and the span written out."""

    citation_handle: str
    workspace: str  # the workspace its version is in: this one, or one it links to
    document_names: list[str]  # the names its version is listed under there
    text: str  # exactly the text the handle cites
    source_chain_status: SourceChainStatus  # whether everything in it rests, hop by hop, on declared sources; trace_provenance() says how
    kinds: list[CitationKind]  # the kinds of the citations overlapping it


@dataclass(frozen=True, kw_only=True)
class SearchMatch(EvidenceSpan):
    """EvidenceSpan a search found: which phrase it matched, and where."""

    phrase: str  # the phrase it matched
    location_label: str  # page, heading path and line, or JSON path
    context: str  # the text around it, with the match marked ▸like this◂
    passage_handle: str | None  # the handle of the larger passage it sits in, if it is inside one


@dataclass(frozen=True)
class DocumentSummary:
    """A document the host lists: its name, its format, its title if the host gives one, and whether it is a
    source (evidence the host keeps) rather than a version Bond wrote."""

    document_name: str
    format: Format
    title: str | None
    is_source: bool


@dataclass(frozen=True)
class DocumentReadResult:
    """The version a document names: as it is, to read in full before citing it, or with its citations written
    in, to edit it; and the base a write or edit of it starts from."""

    workspace: str  # the workspace it is in: this one, or one it links to
    document_name: str
    format: Format
    text: str  # as it is; or, read with citations, with them written in (tags in text; $bond wrappers in JSON)
    version_handle: str  # the handle of the version read; pass it to write or edit
    evidence: list[EvidenceSpan] = field(default_factory=list)  # read with citations: what the tags' handles point at


@dataclass(frozen=True)
class CitationLink:
    """A citation a span rests on: its kind, and the spans it rests on in turn."""

    kind: CitationKind
    handles: list[str]  # what it rests on; none for a source or unsourced text


@dataclass(frozen=True)
class ProvenanceSpan:
    """One span in a chain of provenance, and what it rests on."""

    citation_handle: str  # for an unreachable span, its version's whole ref: nothing here can resolve a handle to it
    workspace: str | None  # the workspace its version is in; None if unreachable
    document_names: list[str]  # the names its version is listed under there
    text: str | None  # its text, cut short if long; None for a region of a page, or an unreachable span
    location_label: str  # page, heading path and line, or JSON path
    citations: list[CitationLink]  # none if nothing covers it
    uncovered: list[str]  # handles of the parts of it no citation covers
    # In neither this workspace nor any it links to (a link was removed, say), so nothing more is known of it here.
    unreachable: bool = False


@dataclass(frozen=True)
class SourceChainIssue:
    """Where a span's support falls short of declared sources, and why."""

    reason: SourceChainReason
    citation_handle: str


@dataclass(frozen=True)
class ProvenanceTrace:
    """Whether a span's support reaches declared sources, and what it rests on, nearest first."""

    status: SourceChainStatus
    issues: list[SourceChainIssue]
    spans: list[ProvenanceSpan]
    truncated: bool  # the limit cut the chain short: trace a handle where it stopped
    unreachable: list[VersionId]  # versions it rests on in neither this workspace nor any it links to


@dataclass(frozen=True)
class Edit:
    old: str  # must occur exactly once in the text, unless replace_all
    new: str
    replace_all: bool = False


@dataclass(frozen=True)
class WriteSuccess:
    """A write or an edit that went through."""

    version_handle: str  # the handle of the version written: the base for the next change
    source_chain_status: SourceChainStatus  # whether all of it rests on declared sources
    document_names: list[str]  # the names its host lists it under: how to read, search and cite it by name
    status: Literal["written"] = "written"


@dataclass(frozen=True)
class WriteRejected:
    """A write or an edit that was stopped, and nothing written: every issue, in the writer's terms."""

    issues: list[str]
    status: Literal["refused"] = "refused"


@dataclass(frozen=True)
class WriteValidationSuccess:
    """A dry run that found nothing to stop the write; nothing was written. The host may still refuse where it goes
    (a name taken, or changed since the base)."""

    status: Literal["checked"] = "checked"

WriteResult = WriteSuccess | WriteRejected | WriteValidationSuccess
