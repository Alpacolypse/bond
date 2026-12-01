"""Compatibility imports; local registry implementation is in workspace_registry."""

from .workspace_registry import DECISIONS as DECISIONS
from .workspace_registry import ENV as ENV
from .workspace_registry import WORKSPACES as WORKSPACES
from .workspace_registry import LocalWorkspaceRegistry as LocalWorkspaceRegistry
from .workspace_registry import check_config as check_config
from .workspace_registry import check_name as check_name
from .workspace_registry import default_home as default_home
