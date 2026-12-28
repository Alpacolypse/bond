"""The shared agent tools for a host that chooses the workspace and publishes checked drafts."""

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Any, get_args

from pydantic import BaseModel, StrictBool, ValidationError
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


class WriteDocumentArgs(BaseModel, extra="forbid"):
    """A complete document draft with optional inline citations."""

    draft: Draft
    document_name: str | None = None
    base_version_handle: str | None = None
    dry_run: StrictBool = False
    format: WritableFormat | None = None


class EditDocumentArgs(BaseModel, extra="forbid"):
    """Ordered replacements in a specific document version."""

    edits: list[Edit]
    base_version_handle: str
    document_name: str | None = None
    dry_run: StrictBool = False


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
        schema = self._write.model_json_schema()
        if self._write is WriteDocumentArgs and self._formats != _WRITABLE:
            schema["properties"]["format"] = {
                "anyOf": [{"type": "string", "enum": list(self._formats)}, {"type": "null"}], "default": None,
            }
        return schema

    async def invoke(
        self, bond: Bond, arguments: Mapping[str, Any] | WriteDocumentArgs | EditDocumentArgs,
    ) -> _ReadResult | WriteRejected | PreparedWrite:
        """Accept raw arguments or a validated write request. Only the host can publish a result."""
        if self._write is None:
            if not isinstance(arguments, Mapping):
                raise ToolError(f"Invalid arguments: {self.name} expects a mapping")
            return await self._tool.bind_workspace(bond, policy=self._policy)(**arguments)

        if isinstance(arguments, self._write):
            args = arguments
        else:
            try:
                args = self._write.model_validate(arguments)
            except ValidationError as error:
                problems = "; ".join(
                    f"{'.'.join(map(str, issue['loc'])) or 'arguments'}: {issue['type']}"
                    for issue in error.errors(include_input=False, include_context=False, include_url=False)
                )
                raise ToolError(f"Invalid arguments: {problems}") from None

        # Only pass Bond fields. The host retains any additional fields on the request.
        if isinstance(args, WriteDocumentArgs):
            if args.format is not None and args.format not in self._formats:
                raise ToolError(f"Invalid arguments: format must be one of {', '.join(self._formats)}")
            text, fmt = _draft_text(args.draft, args.format)
            result = await prepare_document(
                bond, args.document_name, text, args.base_version_handle, format=fmt, policy=self._policy,
            )
        else:
            result = await prepare_edit(
                bond, args.document_name, args.edits, args.base_version_handle, policy=self._policy,
            )
        if isinstance(result, WriteRejected):
            return result
        # A draft, document suffix or edit base can also determine the format.
        if result.format.value not in self._formats:
            raise ToolError(f"Cannot write {result.format.value} here. Allowed formats: {', '.join(self._formats)}")
        return PreparedWrite(result, args.dry_run)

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
    models = {"write_document": WriteDocumentArgs, "edit_document": EditDocumentArgs}
    return tuple(
        WorkspaceTool(tool, policy, allowed, None if tool.hints.read_only else models[tool.name]) for tool in TOOLS
    )
