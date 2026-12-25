"""Host-owned workspace and policy binding for document tools."""

from dataclasses import dataclass

from ..authoring import AGENT_POLICY, AuthoringTools, ToolError
from ..engine import Bond
from ..policies import CitationPolicy
from ..workspaces import WorkspaceProvider


def open_workspace(workspaces: WorkspaceProvider, name: str) -> Bond:
    """Resolve access on each call and explain an unavailable workspace to the agent."""
    try:
        return workspaces.open_workspace(name)
    except KeyError:
        names = ", ".join(map(repr, workspaces.list_workspace_names())) or "none yet"
        raise ToolError(f"{name!r} isn't a workspace you can work in (you can in: {names})") from None


@dataclass(frozen=True)
class ToolContext:
    """Internal host dependencies; excluded from every agent input schema."""

    workspaces: WorkspaceProvider
    policy: CitationPolicy = AGENT_POLICY

    def tools(self, workspace: str) -> AuthoringTools:
        return AuthoringTools(open_workspace(self.workspaces, workspace), self.policy)
