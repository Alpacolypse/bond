"""Authoring: read and write documents with their citations written in, on top of the core.

A document is read as a draft with its citations written in (<bond:cite> tags in text; $bond wrappers and
tags in JSON; tags in CSV and TSV cells), and written back the same way; evidence is cited by handles that
name exact spans, in the workspace or a workspace it links to.

AuthoringTools binds the agent tools to a workspace and policy (docs/agents.md). Hosts can use
prepare_document and prepare_edit to inspect checked drafts before saving (docs/hosts.md).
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
from .operations import AGENT_KINDS, AGENT_POLICY, prepare_document, prepare_edit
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
    "prepare_document",
    "prepare_edit",
]
