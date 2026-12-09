"""Authoring: read and write documents with their citations written in, on top of the core.

A document is read as a draft with its citations written in (<bond:cite> tags in text; $bond wrappers and
tags in JSON; tags in CSV and TSV cells), and written back the same way; evidence is cited by handles that
name exact spans, in the workspace or a workspace it links to. AuthoringTools binds a workspace and a policy, for a host
to hand to an agent; every write goes through the core under that policy, so the core still enforces everything.
See docs/agents.md.
"""

from .models import (
    CitationLink,
    DocumentReadResult,
    DocumentSummary,
    Edit,
    EvidenceSpan,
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
from .operations import AGENT_KINDS, AGENT_POLICY, resolve_handle
from .tools import AuthoringTools

__all__ = [
    "AGENT_KINDS",
    "AGENT_POLICY",
    "ProvenanceTrace",
    "WriteValidationSuccess",
    "Edit",
    "EvidenceSpan",
    "ProvenanceSpan",
    "CitationLink",
    "DocumentSummary",
    "WriteResult",
    "DocumentReadResult",
    "WriteRejected",
    "SearchMatch",
    "SourceChainIssue",
    "ToolError",
    "AuthoringTools",
    "WriteSuccess",
    "resolve_handle",
]
