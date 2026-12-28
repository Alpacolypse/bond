"""Tool metadata, JSON schemas, validation, and binding without a transport dependency."""

import inspect
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import cached_property, partial, wraps
from typing import Any, cast, get_type_hints

from pydantic import TypeAdapter, ValidationError, validate_call
from pydantic.json_schema import JsonSchemaValue

from ..authoring import AGENT_POLICY, ToolError
from ..engine import Bond
from ..jsonvalue import JsonValue
from ..policies import CitationPolicy
from ..workspaces import FixedWorkspaces, WorkspaceProvider
from .context import ToolContext


@dataclass(frozen=True)
class ToolHints:
    """How a tool affects its workspace, independent of any agent framework."""

    read_only: bool
    destructive: bool
    idempotent: bool


@dataclass(frozen=True)
class ToolDefinition:
    """One agent tool, with host dependencies bound separately from JSON arguments."""

    name: str
    fn: Callable[..., Awaitable[Any]]
    hints: ToolHints

    @property
    def description(self) -> str:
        return inspect.getdoc(self.fn) or ""

    @property
    def input_schema(self) -> JsonSchemaValue:
        """The arguments the agent supplies; workspace providers and policies stay private."""
        agent_call: Any = partial(self.fn, None)
        return TypeAdapter[Any](agent_call).json_schema()

    @property
    def workspace_input_schema(self) -> JsonSchemaValue:
        """Arguments for bind_workspace, with both context and working workspace supplied by the host."""
        agent_call: Any = partial(self.fn, None, None)
        return TypeAdapter[Any](agent_call).json_schema()

    @cached_property
    def _output_adapter(self) -> TypeAdapter[Any]:
        return TypeAdapter(get_type_hints(self.fn)["return"])

    @property
    def output_schema(self) -> JsonSchemaValue:
        return self._output_adapter.json_schema(mode="serialization")

    def serialize_result(self, result: Any) -> JsonValue:
        """Convert a typed result to JSON-compatible data, including lists and write-result unions."""
        return cast(JsonValue, self._output_adapter.dump_python(result, mode="json", warnings="error"))

    def bind(
        self, workspaces: WorkspaceProvider, *, policy: CitationPolicy = AGENT_POLICY,
    ) -> Callable[..., Awaitable[Any]]:
        """Bind host dependencies and validate decoded JSON before executing a tool.

        Results retain their Python types; serialize_result prepares them for a framework's JSON response.
        Invalid arguments raise ToolError. Failures inside a backend retain their original exception.
        """
        return self._bind(ToolContext(workspaces, policy))

    def bind_workspace(
        self, bond: Bond, *, policy: CitationPolicy = AGENT_POLICY,
    ) -> Callable[..., Awaitable[Any]]:
        """Bind an already authorized workspace. Use workspace_input_schema for the agent.

        Create the binding for each request when access or the workspace snapshot can change.
        The workspace's existing readable links still apply.
        """
        name = bond.workspace.name
        return self._bind(ToolContext(FixedWorkspaces({name: bond}), policy), name)

    def _bind(self, context: ToolContext, *fixed: str) -> Callable[..., Awaitable[Any]]:
        fn = self.fn

        # Validate before starting the coroutine so backend ValidationError keeps its meaning.
        @wraps(fn)
        def start(*args: Any, **kwargs: Any) -> Awaitable[Any]:
            return fn(*args, **kwargs)

        bound = partial(fn, context, *fixed)
        validated = validate_call(partial(start, context, *fixed))

        @wraps(bound)
        async def tool(**arguments: Any) -> Any:
            try:
                pending = validated(**arguments)
            except ValidationError as error:
                # Pydantic's messages say what was expected without echoing the value given.
                problems = "; ".join(
                    f"{'.'.join(map(str, issue['loc'])) or 'arguments'}: {issue['msg']}"
                    for issue in error.errors(include_input=False, include_context=False, include_url=False)
                )
                raise ToolError(f"Invalid arguments: {problems}") from None
            return await pending

        tool.__name__ = self.name
        tool.__doc__ = self.description
        parameters = inspect.signature(bound).parameters
        tool.__annotations__ = {
            name: hint for name, hint in get_type_hints(fn).items() if name in parameters or name == "return"
        }
        return tool
