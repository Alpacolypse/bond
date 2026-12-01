"""The workspaces example runs, and each case cites the policies it links to, and its determination verifies."""

from __future__ import annotations

import pytest
import workspaces

from conftest import local


async def test_the_example_builds_a_policies_workspace_and_a_workspace_per_case(tmp_path, capsys):
    assert await workspaces.main(["--root", str(tmp_path / "ws")]) == 0
    out = capsys.readouterr().out
    assert ("the agent wrote a determination, every word accounted for (partially_supported); verify: intact; "
            "its trace runs through case-001, policies") in out
    policies = local(tmp_path / "ws" / "policies")
    for name in workspaces.CASES:
        case = local(tmp_path / "ws" / name, readable_workspaces=[policies])
        assert case.workspace.name == name
        fax = workspaces.CASES[name][0]
        assert [d.name for d in await case.list_documents()] == ["determination", fax, f"{fax}.reducto"]
        determination = (await case.resolve_version_id("determination"))
        assert await case.verify_provenance(determination) == []
        case.set_readable_workspaces([])
        assert {i.code.value for i in await case.verify_provenance(determination)} == {"unreachable"}


async def test_the_example_rebuilds_only_its_own_workspaces(tmp_path):
    assert await workspaces.main(["--root", str(tmp_path / "ws")]) == 0
    with pytest.raises(SystemExit, match="not empty"):
        await workspaces.main(["--root", str(tmp_path / "ws")])
    assert await workspaces.main(["--root", str(tmp_path / "ws"), "--force"]) == 0
    (tmp_path / "other").mkdir()
    (tmp_path / "other" / "notes.txt").write_text("keep me")
    with pytest.raises(SystemExit, match="refusing to delete"):
        await workspaces.main(["--root", str(tmp_path / "other"), "--force"])
    assert (tmp_path / "other" / "notes.txt").exists()
