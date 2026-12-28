"""The shared agent tools for a host that chooses the workspace and publishes checked drafts."""

import inspect
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from enum import StrEnum
from functools import partial
from typing import Any, get_args

from pydantic import BaseModel, ConfigDict, ValidationError, create_model
from pydantic.json_schema import JsonSchemaValue

from ..authoring import (
    AGENT_POLICY,
    DocumentReadResult,
    DocumentSummary,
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
from .catalog import TOOLS, WritableFormat, _draft_text
from .definitions import ToolDefinition, ToolHints


@dataclass(frozen=True)
class PreparedWrite[Metadata]:
    """Host-only result. Check dry_run before publishing, and recheck the base at publication."""

    version: PreparedVersion
    metadata: Metadata
    dry_run: bool


def _write_model(
    tool: ToolDefinition, metadata: type[BaseModel] | None, formats: tuple[str, ...],
) -> type[BaseModel]:
    """Use the catalog's actual argument types and defaults, including nested edit validation."""
    signature = inspect.signature(partial(tool.fn, None, None))
    fields: dict[str, Any] = {
        name: (p.annotation, ... if p.default is inspect.Parameter.empty else p.default)
        for name, p in signature.parameters.items()
    }
    if tool.name == "write_document":
        if formats != get_args(WritableFormat):
            AllowedFormat = StrEnum("AllowedFormat", {value.upper(): value for value in formats})
            fields["format"] = (AllowedFormat | None, None)
        if metadata is not None:
            fields["metadata"] = (metadata, ...)
    return create_model(tool.name, __config__=ConfigDict(extra="forbid"), **fields)


type _ReadResult = DocumentReadResult | list[DocumentSummary] | list[SearchMatch] | ProvenanceTrace


@dataclass(frozen=True)
class WorkspaceTool[Metadata: BaseModel]:
    """Register once and supply the caller's authorized Bond instance on each invocation."""

    _tool: ToolDefinition
    _policy: CitationPolicy
    _formats: tuple[str, ...]
    _write: type[BaseModel] | None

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
    ) -> _ReadResult | WriteRejected | PreparedWrite[Metadata | None]:
        """Read normally or hand a checked write to the host. This method never publishes."""
        if self._write is None:
            return await self._tool.bind_workspace(bond, policy=self._policy)(**arguments)
        try:
            args = dict(self._write.model_validate(arguments))
        except ValidationError as error:
            # Custom validators can include the submitted value in their messages.
            problems = "; ".join(
                f"{'.'.join(map(str, issue['loc'])) or 'arguments'}: {issue['type']}"
                for issue in error.errors(include_input=False, include_context=False, include_url=False)
            )
            raise ToolError(f"Invalid arguments: {problems}") from None

        dry_run = args.pop("dry_run")
        metadata = args.pop("metadata", None)
        if self.name == "write_document":
            text, fmt = _draft_text(args.pop("draft"), args.pop("format"))
            result = await prepare_document(bond, draft=text, format=fmt, policy=self._policy, **args)
        else:
            result = await prepare_edit(bond, policy=self._policy, **args)
        if isinstance(result, WriteRejected):
            return result
        # An omitted format can come from the draft, document suffix or edit base.
        if result.format.value not in self._formats:
            raise ToolError(f"Cannot write {result.format.value} here. Allowed formats: {', '.join(self._formats)}")
        return PreparedWrite(result, metadata, dry_run)

    def serialize_result(self, result: Any) -> JsonValue:
        """Serialize reads and refusals. The host supplies its own response to a prepared write."""
        if isinstance(result, PreparedWrite):
            raise TypeError("PreparedWrite is for the host. Return the host's result to the agent.")
        return self._tool.serialize_result(result)


def workspace_tools[Metadata: BaseModel](
    *, policy: CitationPolicy = AGENT_POLICY, metadata: type[Metadata] | None = None,
    formats: Collection[WritableFormat] = get_args(WritableFormat),
) -> tuple[WorkspaceTool[Metadata], ...]:
    """Use the six tools with host-managed publication.

    Supplying a metadata model makes metadata required on write_document. Edits keep the existing
    metadata. The format restriction applies to every prepared output, including edits.
    """
    writable = get_args(WritableFormat)
    if not formats or not set(formats).issubset(writable):
        raise ValueError("formats must contain one or more writable formats")
    allowed = tuple(fmt for fmt in writable if fmt in formats)
    return tuple(
        WorkspaceTool(tool, policy, allowed, None if tool.hints.read_only else _write_model(tool, metadata, allowed))
        for tool in TOOLS
    )
