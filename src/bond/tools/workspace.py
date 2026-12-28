"""The shared agent tools for a host that chooses the workspace and publishes checked drafts."""

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, get_args

from pydantic import BaseModel, ValidationError, create_model
from pydantic.json_schema import JsonSchemaValue

from ..authoring import (
    AGENT_POLICY,
    DocumentReadResult,
    DocumentSummary,
    Edit,
    ProvenanceTrace,
    SearchMatch,
    ToolError,
    WriteRejected,
    prepare_document,
    prepare_edit,
)
from ..engine import Bond
from ..jsonvalue import JsonValue
from ..models import PreparedVersion
from ..policies import CitationPolicy
from .catalog import TOOLS, Draft, WritableFormat, _draft_text
from .definitions import ToolDefinition, ToolHints

_WRITABLE = get_args(WritableFormat)


@dataclass(frozen=True)
class PreparedWrite:
    """Host-only result. Check dry_run before publishing, and recheck the base at publication."""

    version: PreparedVersion
    dry_run: bool


def _checked_write(
    result: PreparedVersion | WriteRejected, dry_run: bool, formats: Collection[WritableFormat],
) -> PreparedWrite | WriteRejected:
    if isinstance(result, WriteRejected):
        return result
    # The actual format may come from a JSON draft, the document suffix or the edit base.
    if result.format.value not in formats:
        raise ToolError(f"Cannot write {result.format.value} here. Allowed formats: {', '.join(formats)}")
    return PreparedWrite(result, dry_run)


class WriteDocumentArgs(BaseModel, extra="forbid"):
    """A complete document draft with optional inline citations."""

    draft: Draft
    document_name: str | None = None
    base_version_handle: str | None = None
    dry_run: bool = False
    format: WritableFormat | None = None

    async def prepare(
        self, bond: Bond, *, policy: CitationPolicy = AGENT_POLICY, formats: Collection[WritableFormat] = _WRITABLE,
    ) -> PreparedWrite | WriteRejected:
        """Check the draft using only Bond's fields. The host retains this validated request."""
        text, fmt = _draft_text(self.draft, self.format)
        result = await prepare_document(
            bond, self.document_name, text, self.base_version_handle, format=fmt, policy=policy,
        )
        return _checked_write(result, self.dry_run, formats)


class EditDocumentArgs(BaseModel, extra="forbid"):
    """Ordered replacements in a specific document version."""

    edits: list[Edit]
    base_version_handle: str
    document_name: str | None = None
    dry_run: bool = False

    async def prepare(
        self, bond: Bond, *, policy: CitationPolicy = AGENT_POLICY, formats: Collection[WritableFormat] = _WRITABLE,
    ) -> PreparedWrite | WriteRejected:
        """Apply the validated edits and check the resulting draft without publishing it."""
        result = await prepare_edit(bond, self.document_name, self.edits, self.base_version_handle, policy=policy)
        return _checked_write(result, self.dry_run, formats)


type _ReadResult = DocumentReadResult | list[DocumentSummary] | list[SearchMatch] | ProvenanceTrace


@dataclass(frozen=True)
class WorkspaceTool:
    """Register once and supply the caller's authorized Bond instance on each invocation."""

    _tool: ToolDefinition
    _policy: CitationPolicy
    _formats: tuple[WritableFormat, ...]
    _write: type[WriteDocumentArgs] | type[EditDocumentArgs] | None

    @property
    def name(self) -> str:
        return self._tool.name

    @property
    def hints(self) -> ToolHints:
        return self._tool.hints

    @property
    def description(self) -> str:
        if self.name == "write_document":
            return (
                "Submit a full draft with inline citations. To replace a document, pass its version_handle "
                "as base_version_handle. Use dry_run=true to validate without saving. "
                f"Writable formats: {', '.join(self._formats)}."
            )
        return self._tool.description

    @property
    def input_schema(self) -> JsonSchemaValue:
        if self._write is None:
            return self._tool.workspace_input_schema
        return self._write.model_json_schema()

    async def invoke(
        self, bond: Bond, arguments: Mapping[str, Any],
    ) -> _ReadResult | WriteRejected | PreparedWrite:
        """Read normally or hand a checked write to the host. This method never publishes."""
        if self._write is None:
            return await self._tool.bind_workspace(bond, policy=self._policy)(**arguments)
        try:
            args = self._write.model_validate(arguments)
        except ValidationError as error:
            # Custom validators can include the submitted value in their messages.
            problems = "; ".join(
                f"{'.'.join(map(str, issue['loc'])) or 'arguments'}: {issue['type']}"
                for issue in error.errors(include_input=False, include_context=False, include_url=False)
            )
            raise ToolError(f"Invalid arguments: {problems}") from None

        return await args.prepare(bond, policy=self._policy, formats=self._formats)

    def serialize_result(self, result: Any) -> JsonValue:
        """Serialize reads and refusals. The host supplies its own response to a prepared write."""
        if isinstance(result, PreparedWrite):
            raise TypeError("PreparedWrite is for the host. Return the host's result to the agent.")
        return self._tool.serialize_result(result)


def workspace_tools(
    *, policy: CitationPolicy = AGENT_POLICY, formats: Collection[WritableFormat] = _WRITABLE,
) -> tuple[WorkspaceTool, ...]:
    """Use the six standard tools with host-managed publication and optional format restrictions."""
    if not formats or not set(formats).issubset(_WRITABLE):
        raise ValueError("formats must contain one or more writable formats")
    allowed = tuple(fmt for fmt in _WRITABLE if fmt in formats)
    write_model = WriteDocumentArgs
    if allowed != _WRITABLE:
        # Advertise the same subset that argument validation accepts.
        AllowedFormat = StrEnum("AllowedFormat", {value.upper(): value for value in allowed})
        write_model = create_model("WriteDocumentArgs", __base__=WriteDocumentArgs, format=(AllowedFormat | None, None))
    models = {"write_document": write_model, "edit_document": EditDocumentArgs}
    return tuple(
        WorkspaceTool(tool, policy, allowed, None if tool.hints.read_only else models[tool.name]) for tool in TOOLS
    )
