"""The Bond home and the commands people use on it: bond create-workspace, add, link, grant and workspaces, and bond mcp by name."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from bond import BondError
from bond.cli import main, mcp_workspaces, parse
from bond.local import DECISIONS, ENV, LocalWorkspaceRegistry, default_home
from conftest import FIXTURES, listed


@pytest.fixture
def home(tmp_path) -> LocalWorkspaceRegistry:
    """An empty home, which commands are pointed at with --home (as BOND_HOME would)."""
    return LocalWorkspaceRegistry(tmp_path / "home")


def run(home: LocalWorkspaceRegistry, *argv: str) -> int:
    """Run a bond command against home, as a person does: on a thread of its own, with no event loop running (the
    command runs one)."""
    command, *rest = argv
    with ThreadPoolExecutor(1) as pool:
        return pool.submit(main, [command, *rest, "--home", str(home.root)]).result()


def files(tmp_path: Path, **contents: str) -> dict[str, Path]:
    """Files to add, by name, in a folder of their own (outside the home, as people's files are)."""
    folder = tmp_path / "Downloads"
    folder.mkdir(exist_ok=True)
    for name, text in contents.items():
        (folder / name.replace("_", ".")).write_bytes(text.encode())  # exactly these bytes, on Windows too
    return {name.replace("_", "."): folder / name.replace("_", ".") for name in contents}


def test_bond_home_is_the_platform_app_data_unless_moved(tmp_path):
    assert default_home({ENV: str(tmp_path / "elsewhere")}, "linux") == tmp_path / "elsewhere"
    assert default_home({}, "darwin") == Path.home() / "Library" / "Application Support" / "Bond"
    assert default_home({"LOCALAPPDATA": str(tmp_path / "local")}, "win32") == tmp_path / "local" / "Bond"
    assert default_home({"XDG_DATA_HOME": str(tmp_path / "data")}, "linux") == tmp_path / "data" / "bond"
    assert default_home({}, "linux") == Path.home() / ".local" / "share" / "bond"


async def test_a_workspace_is_a_folder_named_in_the_home(home, tmp_path):
    for name in ("smith", "Smith, J (2026)"):
        home.create(name)
    assert home.list_workspace_names() == sorted(["smith", "Smith, J (2026)"])
    assert (home.root / "workspaces" / "smith").is_dir() and (home.root / "home.db").is_file()
    mine = tmp_path / "My cases" / "Jones"
    assert home.create("jones", mine) == mine.resolve()  # a folder the person already keeps their files in
    (mine / "intake.md").write_text("Ceiling leak.\n")
    assert [d.name for d in await home.open_workspace("jones").list_documents()] == ["intake.md"]
    for bad in ("", "   "):
        with pytest.raises(BondError, match="blank"):
            home.create(bad)
    for bad in ("cases/jones", ".hidden", ".."):  # a name the home would make a folder of must be a plain one
        with pytest.raises(BondError, match="can't name a folder"):
            home.create(bad)


def test_new_makes_a_workspace_named_as_given_and_never_twice(home, capsys):
    assert run(home, "create-workspace", "smith") == 0
    assert home.list_workspace_names() == ["smith"]
    bond = home.open_workspace("smith")
    assert bond.workspace.name == "smith"
    assert run(home, "create-workspace", "smith") == 1
    assert "already a workspace named 'smith'" in capsys.readouterr().err


async def test_add_copies_files_in_as_sources_named_after_them_with_where_they_came_from(home, tmp_path, capsys):
    run(home, "create-workspace", "smith")
    given = files(tmp_path, fax_md="# Fax\n\nCeiling leak for six weeks.\n", notes_md="Letters twice weekly.\n")
    assert run(home, "add-sources", "smith", str(given["fax.md"]), str(given["notes.md"])) == 0
    assert "added" in capsys.readouterr().out
    given["fax.md"].write_text("Changed after it was added.", encoding="utf-8")  # the copy in Bond stays as added
    bond = home.open_workspace("smith")
    assert [d.name for d in await bond.list_documents()] == ["fax.md", "notes.md"]
    fax = await bond.find_document("fax.md")
    assert fax is not None and await bond.read_bytes(fax.version_id) == b"# Fax\n\nCeiling leak for six weeks.\n"
    assert str(given["fax.md"].parent) not in str(await listed(bond, "fax.md"))  # where it was on disk isn't kept


async def test_add_refuses_a_taken_name_unless_told_how_to_treat_it(home, tmp_path, capsys):
    run(home, "create-workspace", "smith")
    first = files(tmp_path, fax_md="First fax.\n")["fax.md"]
    assert run(home, "add-sources", "smith", str(first)) == 0
    assert run(home, "add-sources", "smith", str(first)) == 1
    assert "already has a document named 'fax.md'" in capsys.readouterr().err
    first.write_text("Second fax.\n", encoding="utf-8")
    assert run(home, "add-sources", "smith", str(first), "--as", "fax-2.md") == 0
    assert run(home, "add-sources", "smith", str(first), "--replace-existing") == 0
    assert run(home, "add-sources", "smith", str(first), "--replace-existing") == 0  # the same bytes again: nothing new
    assert "nothing added" in capsys.readouterr().out
    bond = home.open_workspace("smith")
    assert [d.name for d in await bond.list_documents()] == ["fax-2.md", "fax.md"]
    assert await bond.read_bytes(await bond.resolve_version_id("fax.md")) == first.read_bytes()  # as written, whatever the line endings


async def test_add_checks_every_file_before_adding_any(home, tmp_path, capsys):
    run(home, "create-workspace", "smith")
    given = files(tmp_path, fax_md="Fax.\n", letter_docx="not really a docx")
    assert run(home, "add-sources", "smith", str(given["fax.md"]), str(given["letter.docx"])) == 1
    assert "Bond can't read letter.docx" in capsys.readouterr().err
    assert run(home, "add-sources", "smith", str(given["fax.md"]), str(tmp_path / "missing.md")) == 1
    assert "not a file" in capsys.readouterr().err
    assert run(home, "add-sources", "smith", str(given["fax.md"]), str(given["fax.md"]), "--as", "x.md") == 1
    assert "--as names one file" in capsys.readouterr().err
    bond = home.open_workspace("smith")
    assert await bond.list_documents() == []


def test_add_needs_a_workspace_that_exists(home, tmp_path, capsys):
    fax = files(tmp_path, fax_md="Fax.\n")["fax.md"]
    assert run(home, "add-sources", "jones", str(fax)) == 1
    err = capsys.readouterr().err
    assert "no workspace named 'jones'" in err and "create it with: bond create-workspace jones" in err
    assert not home.exists("jones")


def test_add_says_a_pdf_cant_be_cited_until_transcribed(home, tmp_path, capsys):
    run(home, "create-workspace", "smith")
    pdf = Path(__file__).parent.parent / "fixtures" / "fax_case_001.pdf"
    assert run(home, "add-sources", "smith", str(pdf)) == 0
    out = capsys.readouterr().out
    assert "Bond reads PDF text through a transcription: add one before searching or citing its text" in out
    assert "transcribe it with: bond transcribe" in out


def test_links_are_kept_in_the_home_and_need_both_workspaces(home, capsys):
    run(home, "create-workspace", "smith"), run(home, "create-workspace", "criteria")
    assert run(home, "link-workspace", "smith", "--read-from", "nowhere") == 1
    assert "no workspace named 'nowhere'" in capsys.readouterr().err
    assert run(home, "link-workspace", "smith", "--read-from", "smith") == 1
    assert run(home, "link-workspace", "smith", "--read-from", "criteria") == 0
    assert run(home, "link-workspace", "smith", "--read-from", "criteria") == 0  # again: already linked
    assert home.list_linked_workspace_names("smith") == ["criteria"] and home.list_linked_workspace_names("criteria") == []
    assert LocalWorkspaceRegistry(home.root).list_linked_workspace_names("smith") == ["criteria"] and (home.root / DECISIONS).is_file()  # kept on disk
    capsys.readouterr()
    assert run(home, "workspaces") == 0
    assert capsys.readouterr().out == "criteria\nsmith  (links to: criteria)\n"
    assert run(home, "unlink-workspace", "smith", "--read-from", "criteria") == 0
    assert home.list_linked_workspace_names("smith") == []


def test_links_never_loop(home, capsys):
    for name in ("smith", "criteria", "public"):
        run(home, "create-workspace", name)
    run(home, "link-workspace", "smith", "--read-from", "criteria")
    run(home, "link-workspace", "criteria", "--read-from", "public")
    assert home.reaches("smith", "public") and not home.reaches("public", "smith")
    capsys.readouterr()
    assert run(home, "link-workspace", "public", "--read-from", "smith") == 1
    assert "'smith' already links to 'public', directly or through others; links can't loop" in capsys.readouterr().err
    assert home.list_linked_workspace_names("public") == []


async def test_mcp_serves_workspaces_by_name_with_what_they_link_to(home, tmp_path):
    for name in ("smith", "jones", "criteria"):
        run(home, "create-workspace", name)
    run(home, "add-sources", "criteria", str(files(tmp_path, mp112_md="Six weeks of written notice.\n")["mp112.md"]))
    run(home, "link-workspace", "smith", "--read-from", "criteria")
    served = mcp_workspaces(parse(["mcp", "--workspace", "smith", "--workspace", "jones", "--home", str(home.root)]))
    assert served.list_workspace_names() == ["smith", "jones"]
    [criteria] = served.open_workspace("smith").list_linked_workspaces()
    assert criteria.workspace.name == "criteria" and served.open_workspace("jones").list_linked_workspaces() == []
    assert [d.name for d in await criteria.list_documents()] == ["mp112.md"]
    run(home, "link-workspace", "jones", "--read-from", "criteria")  # a link made while serving counts from the next call
    assert [b.workspace.name for b in served.open_workspace("jones").list_linked_workspaces()] == ["criteria"]


def test_mcp_never_creates_a_workspace_by_name(home, capsys):
    assert run(home, "mcp", "--workspace", "smith") == 1
    assert "no workspace named 'smith'" in capsys.readouterr().err
    assert home.list_workspace_names() == []


def test_mcp_opens_a_workspace_once_however_often_it_is_named(home, tmp_path):
    run(home, "create-workspace", "smith")
    served = mcp_workspaces(parse(["mcp", "--workspace", "smith", "--read-from", "smith", "--home", str(home.root)]))
    assert served.open_workspace("smith").list_linked_workspaces() == []  # never linked to itself
    with pytest.raises(BondError, match="two workspaces given are named 'smith'"):
        mcp_workspaces(parse(["mcp", "--workspace", "smith", "--workspace", "smith", "--home", str(home.root)]))


def test_bond_grant_lets_a_configuration_work_in_a_workspace_until_revoked(home, capsys):
    run(home, "create-workspace", "smith")
    assert run(home, "grant", "nowhere", "--configuration", "desktop") == 1
    assert "no workspace named 'nowhere'" in capsys.readouterr().err
    assert run(home, "grant", "smith", "--configuration", "desktop") == 0
    capsys.readouterr()
    assert run(home, "workspaces") == 0 and capsys.readouterr().out == "smith  (granted to: desktop)\n"
    served = mcp_workspaces(parse(["mcp", "--configuration", "desktop", "--home", str(home.root)]))
    assert served.list_workspace_names() == ["smith"] and served.open_workspace("smith").workspace.name == "smith"
    served = mcp_workspaces(parse(["mcp", "--configuration", "claude-code", "--home", str(home.root)]))
    assert served.list_workspace_names() == []
    assert run(home, "revoke", "smith", "--configuration", "desktop") == 0
    assert home.granted("desktop") == [] and home.grantees("smith") == []

def test_grant_mode_takes_its_workspaces_from_grants_alone(home, capsys):
    with pytest.raises(SystemExit):
        parse(["mcp", "--configuration", "desktop", "--workspace", "smith"])
    with pytest.raises(SystemExit):
        parse(["mcp", "--configuration", "desktop", "--read-from", "./policies"])
    assert "--read-from goes with --workspace" in capsys.readouterr().err


async def test_bond_transcribe_reads_a_pdfs_text_layer_or_writes_a_producers_output(home, capsys):
    run(home, "create-workspace", "smith")
    run(home, "add-sources", "smith", str(FIXTURES / "fax_case_001.pdf"))
    capsys.readouterr()
    assert run(home, "transcribe", "smith", "fax_case_001.pdf") == 0
    assert run(home, "transcribe", "smith", "fax_case_001.pdf") == 0
    assert capsys.readouterr().out.splitlines() == [
        "transcribed 'fax_case_001.pdf' as 'fax_case_001.pdf.pypdf'",
        "'fax_case_001.pdf.pypdf' already is this transcription; nothing written"]
    assert run(home, "transcribe", "smith", "fax_case_001.pdf", "--producer", "reducto") == 1
    assert "Bond doesn't run Reducto: run it, and write its parse with --producer reducto --producer-output-file FILE" in capsys.readouterr().err
    assert run(home, "transcribe", "smith", "fax_case_001.pdf", "--producer", "reducto", "--producer-output-file",
               str(FIXTURES / "fax_case_001.reducto.json")) == 0
    assert run(home, "transcribe", "smith", "fax_case_001.pdf", "--producer", "acme") == 1
    assert "Bond knows producers pypdf and reducto, not 'acme'" in capsys.readouterr().err
    assert run(home, "transcribe", "smith", "fax_case_001.pdf", "--producer-output-file", str(FIXTURES / "fax_case_001.reducto.json")) == 1
    assert "name the producer with --producer" in capsys.readouterr().err
    assert run(home, "transcribe", "smith", "fax_case_001.pdf.pypdf") == 1
    assert "which has text of its own" in capsys.readouterr().err
    smith = home.open_workspace("smith")
    assert [d.name for d in await smith.list_documents()] == [
        "fax_case_001.pdf", "fax_case_001.pdf.pypdf", "fax_case_001.pdf.reducto"]
