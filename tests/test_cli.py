"""bond view and bond mcp: which workspaces of the home they open, and that serving one never creates it."""

from __future__ import annotations

import pytest

from bond import Format
from bond.authoring import AuthoringTools
from bond.cli import _is_loopback, main, mcp_workspaces, parse, view_workspaces
from bond.local import LocalWorkspaceRegistry
from conftest import ingest, local


async def test_view_opens_a_workspace_in_the_home_without_creating_one(tmp_path, capsys):
    home = LocalWorkspaceRegistry(tmp_path / "home")
    assert main(["view", "--workspace", "store", "--home", str(home.root), "--no-browser"]) == 1
    assert "no workspace named 'store'" in capsys.readouterr().err
    assert home.list_workspace_names() == []
    home.create("store")
    bond = home.open_workspace("store")
    await ingest(bond, "fax", b"Fax.", format=Format.MARKDOWN)
    offered = view_workspaces(parse(["view", "--workspace", "store", "--home", str(home.root)]))
    assert offered.list_workspace_names() == ["store"] and [d.name for d in await offered.open_workspace("store").list_documents()] == ["fax"]


def test_the_cli_serves_local_workspaces_only(tmp_path):
    """A deployment on its own stores serves them from Python (bond.mcp.server, bond.http.server), not the CLI."""
    for argv in (["view", "--postgres", "postgresql://x"], ["mcp", "--postgres", "postgresql://x"],
                 ["view", "--workspace", str(tmp_path), "--s3-bucket", "b"]):
        with pytest.raises(SystemExit) as e:
            main(argv)
        assert e.value.code == 2, argv


def test_hosts():
    assert _is_loopback("127.0.0.1") and _is_loopback("localhost") and _is_loopback("::1")
    assert not _is_loopback("0.0.0.0") and not _is_loopback("example.com")


def test_a_local_workspace_is_named_after_its_directory(tmp_path):
    bond = local(tmp_path / "case-001")
    assert bond.workspace.name == "case-001"
    again = local(tmp_path / "case-001")
    assert again.workspace == bond.workspace


async def test_mcp_serves_a_workspace_linked_to_what_it_may_cite(tmp_path):
    home = LocalWorkspaceRegistry(tmp_path / "home")
    for name in ("policies", "case-001"):
        home.create(name)
    policies = home.open_workspace("policies")
    await ingest(policies, "policy", b"Six weeks.", format=Format.MARKDOWN)
    at_home = ["--home", str(home.root)]
    served = mcp_workspaces(parse(["mcp", "--workspace", "case-001", "--read-from", "policies", *at_home]))
    [name] = served.list_workspace_names()
    tools = AuthoringTools(served.open_workspace(name))
    assert (name, tools.bond.workspace.name, await tools.bond.list_documents()) == ("case-001", "case-001", [])
    assert [b.workspace.name for b in tools.bond.list_linked_workspaces()] == ["policies"]
    assert [d.document_name for d in await tools.list_documents("policies")] == ["policy"]
    [hit] = await tools.search_text("Six weeks")
    assert hit.workspace == "policies"
    served = mcp_workspaces(parse(["mcp", "--workspace", "case-001", *at_home]))
    assert served.open_workspace("case-001").list_linked_workspaces() == []


def test_mcp_needs_workspaces_that_exist(tmp_path, capsys):
    home = LocalWorkspaceRegistry(tmp_path / "home")
    assert main(["mcp", "--workspace", "nothing", "--home", str(home.root)]) == 1
    assert "bond mcp: no workspace named 'nothing'" in capsys.readouterr().err
    home.create("case")
    assert main(["mcp", "--workspace", "case", "--read-from", "nowhere", "--home", str(home.root)]) == 1
    assert "bond mcp: no workspace named 'nowhere'" in capsys.readouterr().err
    assert home.list_workspace_names() == ["case"]


def test_mcp_refuses_mixed_up_arguments(tmp_path, capsys):
    for argv, problem in (
        (["mcp"], "one of the arguments --workspace --configuration is required"),
    ):
        with pytest.raises(SystemExit) as e:
            parse(argv)
        assert e.value.code == 2 and problem in capsys.readouterr().err, argv


def test_view_offers_the_workspaces_named_or_else_the_whole_home(tmp_path, capsys):
    home = LocalWorkspaceRegistry(tmp_path / "home")
    for name in ("case-001", "case-003", "policies"):
        home.create(name)
    at_home = ["--home", str(home.root)]
    offered = view_workspaces(parse(["view", *at_home]))
    assert offered.list_workspace_names() == ["case-001", "case-003", "policies"]
    offered = view_workspaces(parse(["view", *at_home, "--workspace", "case-003", "--workspace", "policies"]))
    assert offered.list_workspace_names() == ["case-003", "policies"]
    assert main(["view", "--home", str(tmp_path / "empty"), "--no-browser"]) == 1
    assert "no workspaces in" in capsys.readouterr().err
    assert main(["view", *at_home, "--workspace", "case-002", "--no-browser"]) == 1
    assert "no workspace named 'case-002'" in capsys.readouterr().err
    assert not home.exists("case-002")
    assert main(["view", *at_home, "--replay", str(tmp_path / "missing.json"), "--no-browser"]) == 1
    assert "no replay at" in capsys.readouterr().err
