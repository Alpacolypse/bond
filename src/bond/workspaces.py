"""The workspaces a deployment offers: which ones there are to work in, by name.

A Bond is one workspace. Something above it decides which workspaces an API offers (so who can reach them) and which
each links to, so its citations can rest on theirs (Bond.set_readable_workspaces). That is a deployment's decision, and WorkspaceProvider
is how it hands the first part to an API; each Bond it opens carries its own links. bond.local's GrantedWorkspaces is
one deployment's answer, read from the Bond home; FixedWorkspaces is the plain one, for workspaces a program opened itself
(local directories, Postgres, anything else).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol

from .engine import Bond


class WorkspaceProvider(Protocol):
    """The workspaces offered, read on every call: what is offered may change while an API serves them."""

    def list_workspace_names(self) -> list[str]:
        """The workspaces offered now, to work in, by name."""
        ...

    def open_workspace(self, name: str) -> Bond:
        """One of list_workspace_names(), opened, with its links; raises KeyError for any other name."""
        ...


@dataclass(frozen=True)
class FixedWorkspaces:
    """Workspaces a program opened (with their links), by name. The program owns every Bond."""

    workspaces: Mapping[str, Bond]

    def list_workspace_names(self) -> list[str]:
        return list(self.workspaces)

    def open_workspace(self, name: str) -> Bond:
        return self.workspaces[name]
