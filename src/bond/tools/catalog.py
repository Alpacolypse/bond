"""The six document tools exposed to agents in every framework."""

import json
from typing import Annotated, Literal

from pydantic import Field

from ..authoring import DocumentReadResult, DocumentSummary, Edit, ProvenanceTrace, SearchMatch, ToolError, WriteResult
from ..jsonvalue import JsonObject, JsonValue
from ..models import Format
from .context import ToolContext
from .definitions import ToolDefinition, ToolHints

type Draft = str | JsonObject | list[JsonValue]
WritableFormat = Literal["markdown", "json", "csv", "tsv", "srg"]
PositiveLimit = Annotated[int, Field(ge=1)]


async def list_documents(
    context: ToolContext, workspace: str, source_workspace: str | None = None,
) -> list[DocumentSummary]:
    """List documents in workspace, or in a readable linked source_workspace: each one's name, format, title if
    the host gives one, and is_source (evidence the host keeps, rather than a document written through Bond).

    PDF text is read through a separate transcription document.
    """
    return await context.tools(workspace).list_documents(source_workspace)


async def read_document(
    context: ToolContext, workspace: str, document_name: str, source_workspace: str | None = None,
    include_citation_markup: bool = False,
) -> DocumentReadResult:
    """Read a document in full and return its version_handle for the next write or edit.

    source_workspace selects a readable linked workspace. With include_citation_markup=true, return
    editable citation tags and their evidence. Otherwise return plain text; search_text finds handles
    for citing it. A PDF identifies transcription documents to read and cite instead.
    """
    return await context.tools(workspace).read_document(document_name, source_workspace, include_citation_markup)


async def search_text(
    context: ToolContext, workspace: str, phrases: list[str], document_name: str | None = None,
    within_handle: str | None = None, max_results_per_phrase_per_workspace: PositiveLimit = 20,
    source_workspace: str | None = None,
) -> list[SearchMatch]:
    """Find literal text with exact citation handles and structural source-chain status.

    Search workspace and its readable links. source_workspace selects one workspace; document_name
    selects one document. within_handle searches a span and cannot be combined with either selector.
    max_results_per_phrase_per_workspace caps each phrase in each workspace separately. Each match
    includes exact text, location_label, context, and a passage_handle for a larger citable span.
    """
    return await context.tools(workspace).search_text(
        phrases, document_name, within_handle, max_results_per_phrase_per_workspace, source_workspace,
    )


async def trace_provenance(
    context: ToolContext, workspace: str, citation_handle: str, max_display_spans: PositiveLimit = 30,
) -> ProvenanceTrace:
    """Trace a citation_handle to its evidence and report structural source-chain status.

    Return provenance spans, their citations and handles, uncovered content, and unavailable versions.
    max_display_spans bounds displayed spans; source-chain checking has its own 1,000-reference budget.
    When truncated, trace a handle from a displayed span to continue. Status measures citation structure,
    not factual truth, source authority, or whether paraphrases preserve meaning.
    """
    return await context.tools(workspace).trace_provenance(citation_handle, max_display_spans)


async def write_document(
    context: ToolContext, workspace: str, draft: Draft, document_name: str | None = None,
    base_version_handle: str | None = None, dry_run: bool = False, format: WritableFormat | None = None,
) -> WriteResult:
    """Write a whole draft with inline citations, or validate it with dry_run=true.

    A draft is text, or for JSON, the JSON object or array itself. document_name names a new document
    unless the backend assigns names. format selects its format; otherwise a JSON object or array, then
    its suffix, then Markdown, supplies it. To change a document, pass base_version_handle from a read
    or successful write. Status is written, refused with issues to fix, or checked for a successful dry
    run. A refused or checked result saves nothing.
    """
    text, fmt = _draft_text(draft, format)
    return await context.tools(workspace).write_document(document_name, text, base_version_handle, dry_run, fmt)


def _draft_text(draft: Draft, format: WritableFormat | None) -> tuple[str, Format | None]:
    """Normalize the JSON tool input for both direct saves and host-managed writes."""
    if not isinstance(draft, str):
        if format not in (None, "json"):
            raise ToolError(f"a draft given as a JSON object or array is JSON, not {format}: pass it as text")
        draft, format = json.dumps(draft, ensure_ascii=False), "json"
    return draft, Format(format) if format is not None else None


async def edit_document(
    context: ToolContext, workspace: str, edits: list[Edit], base_version_handle: str,
    document_name: str | None = None, dry_run: bool = False,
) -> WriteResult:
    """Apply ordered find-and-replace edits to a document read with include_citation_markup=true.

    Pass its version_handle as base_version_handle. Each edit's old text must occur exactly once
    unless replace_all=true. The base's document name is retained unless document_name supplies one.
    Every edit and the resulting document must validate before anything is saved.
    """
    return await context.tools(workspace).edit_document(document_name, edits, base_version_handle, dry_run)


_READING = ToolHints(read_only=True, destructive=False, idempotent=True)
_WRITING = ToolHints(read_only=False, destructive=False, idempotent=True)

TOOLS = (
    ToolDefinition("list_documents", list_documents, _READING),
    ToolDefinition("read_document", read_document, _READING),
    ToolDefinition("search_text", search_text, _READING),
    ToolDefinition("trace_provenance", trace_provenance, _READING),
    ToolDefinition("write_document", write_document, _WRITING),
    ToolDefinition("edit_document", edit_document, _WRITING),
)
