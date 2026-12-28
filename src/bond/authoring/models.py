"""Input and result data for document authoring tools, independent of tool execution."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from pydantic import ConfigDict, StrictBool, with_config

from ..models import BondError, CitationKind, Format, SourceChainReason, SourceChainStatus, VersionId


class ToolError(BondError):
    """A tool can't do what was asked; the message is meant for whoever called it."""


# Field docstrings become descriptions in the tools' JSON schemas, so an agent reads what each field means.
_documented = with_config(ConfigDict(use_attribute_docstrings=True))


@dataclass(frozen=True)
class Problem:
    """Why a handle, a base or an edit can't be used, in the writer's terms."""

    message: str


@_documented
@dataclass(frozen=True)
class EvidenceSpan:
    """A span that can be cited, by its handle: its version's id prefix and the span written out."""

    citation_handle: str
    """The handle to cite it by."""
    workspace: str
    """The workspace its version is in: this one, or one it links to."""
    document_names: list[str]
    """The names its version is listed under there."""
    text: str
    """Exactly the text the handle cites."""
    source_chain_status: SourceChainStatus
    """Whether everything in it rests, hop by hop, on declared sources; trace_provenance() says how."""
    kinds: list[CitationKind]
    """The kinds of the citations overlapping it."""


@_documented
@dataclass(frozen=True, kw_only=True)
class SearchMatch(EvidenceSpan):
    """EvidenceSpan a search found: which phrase it matched, and where."""

    phrase: str
    """The phrase it matched."""
    location_label: str
    """Page, heading path and line, or JSON path."""
    context: str
    """The text around it, with the match marked ▸like this◂."""
    passage_handle: str | None
    """The handle of the larger passage it sits in, if it is inside one."""


@_documented
@dataclass(frozen=True)
class DocumentSummary:
    """A document the host lists: its name, its format, its title if the host gives one, and whether it is a
    source (evidence the host keeps) rather than a version Bond wrote."""

    document_name: str
    format: Format
    title: str | None
    is_source: bool


@_documented
@dataclass(frozen=True)
class DocumentReadResult:
    """The version a document names: as it is, to read in full before citing it, or with its citations written
    in, to edit it; and the base a write or edit of it starts from."""

    workspace: str
    """The workspace it is in: this one, or one it links to."""
    document_name: str
    format: Format
    text: str
    """As it is; or, read with citations, with them written in (tags in text; $bond wrappers in JSON)."""
    version_handle: str
    """The handle of the version read; pass it to write or edit."""
    evidence: list[EvidenceSpan] = field(default_factory=list)
    """Read with citations: what the tags' handles point at."""


@_documented
@dataclass(frozen=True)
class CitationLink:
    """A citation a span rests on: its kind, and the spans it rests on in turn."""

    kind: CitationKind
    handles: list[str]
    """What it rests on; empty for a source or unsourced text."""


@_documented
@dataclass(frozen=True)
class ProvenanceSpan:
    """One span in a chain of provenance, and what it rests on."""

    citation_handle: str
    """For an unreachable span, its version's whole ref: nothing here can resolve a handle to it."""
    workspace: str | None
    """The workspace its version is in; None if unreachable."""
    document_names: list[str]
    """The names its version is listed under there."""
    text: str | None
    """Its text, cut short if long; None for a region of a page, or an unreachable span."""
    location_label: str
    """Page, heading path and line, or JSON path."""
    citations: list[CitationLink]
    """Empty if nothing covers it."""
    uncovered: list[str]
    """Handles of the parts of it no citation covers."""
    unreachable: bool = False
    """In neither this workspace nor any it links to (a link was removed, say), so nothing more is known of it here."""


@_documented
@dataclass(frozen=True)
class SourceChainIssue:
    """Where a span's support falls short of declared sources, and why."""

    reason: SourceChainReason
    citation_handle: str


@_documented
@dataclass(frozen=True)
class ProvenanceTrace:
    """Whether a span's support reaches declared sources, and what it rests on, nearest first."""

    status: SourceChainStatus
    issues: list[SourceChainIssue]
    spans: list[ProvenanceSpan]
    truncated: bool
    """The limit cut the chain short: trace a handle where it stopped."""
    unreachable: list[VersionId]
    """Versions it rests on in neither this workspace nor any it links to."""


@with_config(ConfigDict(use_attribute_docstrings=True, extra="forbid"))
@dataclass(frozen=True)
class Edit:
    """One find-and-replace in a document's draft, with its citations as tags."""

    old: str
    """The text to replace, exactly as the draft has it; it must occur exactly once, unless replace_all."""
    new: str
    """The text to put in its place."""
    replace_all: StrictBool = False
    """Replace every occurrence of old instead of exactly one."""


@_documented
@dataclass(frozen=True)
class WriteSuccess:
    """A write or an edit that went through."""

    version_handle: str
    """The handle of the version written: the base for the next change."""
    source_chain_status: SourceChainStatus
    """Whether all of it rests on declared sources."""
    document_names: list[str]
    """Current document names. A replay of a retained historical version may have none. Use its version_handle then."""
    status: Literal["written"] = "written"


@_documented
@dataclass(frozen=True)
class WriteRejected:
    """A write or an edit that was stopped, and nothing written: every issue, in the writer's terms."""

    issues: list[str]
    status: Literal["refused"] = "refused"


@_documented
@dataclass(frozen=True)
class WriteValidationSuccess:
    """A dry run that found nothing to stop the write; nothing was written. The host may still refuse where it goes
    (a name taken, or changed since the base)."""

    status: Literal["checked"] = "checked"


WriteResult = WriteSuccess | WriteRejected | WriteValidationSuccess
