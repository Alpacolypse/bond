"""Bond for agents: the authoring tools over MCP, over whatever workspaces a deployment offers.

Run with: bond mcp (see bond.cli). Needs the `mcp` extra. It speaks MCP over stdio, so a client (Claude Code,
Claude Desktop, an agent harness) starts it.

The server only carries calls. It serves the workspaces it is given (bond.workspaces.WorkspaceProvider), looked up on
every call, with the policy it binds them to (AGENT_POLICY: every word covered, no `source`). The agent names the
workspace on every call and the server remembers none: it may restart, or serve several chats at once, so a call
means the same whenever it is made. The agent can't change what a workspace is bound to, nor reach a workspace it
wasn't offered except to read and cite one the workspace links to. Issues from a write come
back as the tool's result, for the agent to fix and retry; a call that can't be carried out at all (a workspace or
document that doesn't exist, a handle that names nothing) is a tool error with the reason. Anything else that goes
wrong is a crash, logged here and not explained to the agent.

Given the view's HTML (bond.mcp.view), the server is also an MCP App: write and edit render the document in the
chat, and `show_document(workspace, document)` lets the agent present one. A deployment adds tools, instructions and
app-only tools of its own (bond.local.grants adds grant mode and its picker).
"""

from __future__ import annotations

import functools
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations

from .. import authoring
from ..authoring import AGENT_POLICY
from ..authoring.operations import SUPPORT_LIMIT
from ..locators import WholeVersionLocator
from ..models import ContentRef, SourceChainStatus
from ..policies import CitationPolicy
from ..tools import TOOLS, instructions
from ..tools.context import open_workspace
from ..workspaces import WorkspaceProvider

if TYPE_CHECKING:
    from .view import ViewTools


@dataclass(frozen=True)
class MCPTool:
    """A bound callable and its MCP registration metadata, including deployment-specific tools."""

    fn: Callable[..., Awaitable[Any]]
    name: str
    annotations: ToolAnnotations
    description: str | None = None


@dataclass(frozen=True)
class DocumentShown:
    """A document shown to the person: its name and whether all of it rests on declared sources."""

    document_name: str
    source_chain_status: SourceChainStatus
    status: Literal["shown"] = "shown"


VIEWED = frozenset({"write_document", "edit_document"})


def create_server(
    workspaces: WorkspaceProvider, *, policy: CitationPolicy = AGENT_POLICY, view: str | None = None,
    tools: Sequence[MCPTool] = (), more: str = "", extend: Callable[[ViewTools], None] | None = None,
) -> MCPServer:
    """Serve the shared bond.tools catalog over MCP, optionally with the document view.

    Workspace access is resolved on every call. policy is chosen by the host and never exposed in tool
    arguments. tools and more add deployment-specific tools and instructions; extend adds app-only tools.
    """
    text = instructions(workspaces) + more
    authoring_tools = [
        MCPTool(
            reported(definition.bind(workspaces, policy=policy)), definition.name,
            ToolAnnotations(
                read_only_hint=definition.hints.read_only, destructive_hint=definition.hints.destructive,
                idempotent_hint=definition.hints.idempotent, open_world_hint=False,
            ),
            definition.description,
        )
        for definition in TOOLS
    ]
    if view is None:
        server = MCPServer("bond", instructions=text)
        for tool in [*authoring_tools, *tools]:
            server.add_tool(tool.fn, name=tool.name, description=tool.description, annotations=tool.annotations)
        return server

    from .view import READING, attach_view

    async def show_document(workspace: str, document_name: str) -> DocumentShown:
        """Show a document to the person in the chat, with citations they can follow to evidence.

        Use read_document to read it yourself; show_document presents it to the person.
        """
        bond = open_workspace(workspaces, workspace)
        found = await bond.find_document(document_name)
        if found is None:
            raise authoring.ToolError(f"there's no document named {document_name!r} in {workspace!r}")
        return DocumentShown(document_name, (await bond.check_source_chains(
            ContentRef(found.version_id, WholeVersionLocator()), max_references=SUPPORT_LIMIT,
        )).status)

    viewed = [t for t in authoring_tools if t.name in VIEWED] + [MCPTool(reported(show_document), "show_document", READING), *tools]
    apps, guard = attach_view(view, viewed, workspaces=workspaces, extend=extend)
    server = MCPServer("bond", instructions=text, extensions=[apps])
    for tool in authoring_tools:
        if tool.name not in VIEWED:
            server.add_tool(tool.fn, name=tool.name, description=tool.description, annotations=tool.annotations)
    server.middleware.append(guard)
    return server


def reported[**P, T](tool: Callable[P, Awaitable[T]]) -> Callable[P, Awaitable[T]]:
    """The tool, with its ToolErrors raised as MCP tool errors: the SDK shows the agent only those messages.

    A ToolError is something the agent asked for that can't be done, and its message says why. Any other
    error is the store or Bond failing, which the agent can't fix: the SDK logs it and reports a crash.
    """

    @functools.wraps(tool)
    async def reported(*args: P.args, **kwargs: P.kwargs) -> T:
        try:
            return await tool(*args, **kwargs)
        except authoring.ToolError as e:
            raise ToolError(e) from e

    return reported
