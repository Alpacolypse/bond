"""Workspace- and policy-bound facade over document authoring operations."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from ..engine import Bond
from ..models import Format, PreparedVersion
from ..policies import CitationPolicy
from . import operations
from .models import DocumentReadResult, DocumentSummary, Edit, ProvenanceTrace, SearchMatch, WriteRejected, WriteResult


@dataclass(frozen=True)
class AuthoringTools:
    """The tools with a workspace and a policy bound, for a host to hand to an agent.

    The agent writes in bond's workspace only. It reads, searches and cites that workspace and the workspaces it
    links to (shared policies, public data), which bond carries and its deployment decides; it can never write
    to those.
    """

    bond: Bond
    policy: CitationPolicy = operations.AGENT_POLICY

    async def search_text(
        self,
        phrases: str | Sequence[str],
        document_name: str | None = None,
        within_handle: str | None = None,
        max_results_per_phrase_per_workspace: int = 20,
        source_workspace: str | None = None,
    ) -> list[SearchMatch]:
        return await operations.search_text(
            self.bond, phrases, document_name, within_handle, max_results_per_phrase_per_workspace, source_workspace
        )

    async def list_documents(self, source_workspace: str | None = None) -> list[DocumentSummary]:
        return await operations.list_documents(
            self.bond if source_workspace is None else operations.linked(self.bond, source_workspace)
        )

    async def read_document(
        self, document_name: str, source_workspace: str | None = None, include_citation_markup: bool = False
    ) -> DocumentReadResult:
        return await operations.read_document(
            self.bond if source_workspace is None else operations.linked(self.bond, source_workspace),
            document_name,
            include_citation_markup,
        )

    async def trace_provenance(self, citation_handle: str, max_display_spans: int = 30) -> ProvenanceTrace:
        return await operations.trace_provenance(self.bond, citation_handle, max_display_spans)

    async def prepare_document(
        self, document_name: str | None, draft: str, base_version_handle: str | None = None, *, format: Format | None = None
    ) -> PreparedVersion | WriteRejected:
        """Return checked content and manifest for a host to inspect or save."""
        return await operations.prepare_document(
            self.bond, document_name, draft, base_version_handle, policy=self.policy, format=format
        )

    async def prepare_edit(
        self, document_name: str | None, edits: Sequence[Edit], base_version_handle: str
    ) -> PreparedVersion | WriteRejected:
        """Prepare the complete result of an ordered edit without saving."""
        return await operations.prepare_edit(self.bond, document_name, edits, base_version_handle, policy=self.policy)

    async def write_document(
        self,
        document_name: str | None,
        draft: str,
        base_version_handle: str | None = None,
        dry_run: bool = False,
        format: Format | None = None,
    ) -> WriteResult:
        return await operations.write_document(
            self.bond, document_name, draft, base_version_handle, policy=self.policy, dry_run=dry_run, format=format
        )

    async def edit_document(
        self, document_name: str | None, edits: Sequence[Edit], base_version_handle: str, dry_run: bool = False
    ) -> WriteResult:
        return await operations.edit_document(
            self.bond, document_name, edits, base_version_handle, policy=self.policy, dry_run=dry_run
        )
