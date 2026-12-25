"""WorkspaceProvider: a shared policies workspace, and one workspace per case that links to it.

1. policies holds the legal aid office's intake policies, and a criteria summary of IP-112 that quotes the policy.
2. Each case is a workspace of its own, holding its fax and the fax's OCR, and linked to policies: its
   documents can cite the policies where they are, with nothing copied. A version's id is the same wherever it
   is read from, so the policy every case cites is one version, in one place.
3. An agent in each case, handed the authoring tools, searches the case and the policies it links to, and
   writes an intake decision quoting the fax and the policy. Tracing it runs from the case into policies.
4. The host, who may open every case, asks each what rests on the policy's six-week criterion.

Each workspace is a folder under --root: its files are its documents, the agents' decisions among them.

Run with: uv run python examples/workspaces.py [--root .bond-workspaces] [--force]
then:     uv run bond create-workspace case-001 --folder .bond-workspaces/case-001 && uv run bond view --workspace case-001
"""

from __future__ import annotations

import argparse
import asyncio
import shutil
import sys
from pathlib import Path

from bond import Bond, ContentRef, Format, SourceChainStatus, VersionId, WholeVersionLocator, inspection
from bond.authoring import AuthoringTools, WriteSuccess
from bond.folder import FolderBackend
from bond.importers.reducto import import_parse
from bond.sources import add_source

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
CRITERION_TEXT = "A needed repair still not made after at least 6 weeks of written notice to the landlord."
CRITERION = "at least 6 weeks of written notice"

# Each case: its fax, what its OCR says about written notice, and the decision's verdict.
CASES = {
    "case-001": ("fax_case_001", "Sent 6 weeks of written notice", "meets"),
    "case-003": ("fax_case_003", "2 weeks of written notice", "does not yet meet"),
}


async def build_policies(root: Path) -> Bond:
    """The policies workspace: two policies, and a criteria summary that quotes IP-112."""
    policies = FolderBackend(_made(root / "policies")).open_workspace()
    await add_source(policies, "policy/IP-112", FIXTURES / "policy_ip112.md")
    await add_source(policies, "policy/IP-140", FIXTURES / "policy_ip140.md")
    tools = AuthoringTools(policies)
    [hit] = await tools.search_text(CRITERION_TEXT, document_name="policy/IP-112")
    draft = (f'<bond:cite kind="unsourced">IP-112, criterion 2:</bond:cite> '
             f'<bond:cite kind="quote" from="{hit.citation_handle}">{CRITERION_TEXT}</bond:cite>\n')
    written = await tools.write_document("criteria/IP-112", draft)
    assert isinstance(written, WriteSuccess), written
    return policies


async def build_case(root: Path, name: str, policies: Bond) -> tuple[Bond, VersionId]:
    """A case's workspace, linked to policies, and an agent's determination in it; the determination's version."""
    fax, notice, verdict = CASES[name]
    case = FolderBackend(_made(root / name)).open_workspace(readable_workspaces=[policies])
    pdf = await add_source(case, fax, FIXTURES / f"{fax}.pdf", format=Format.PDF)
    await import_parse(case, pdf, (FIXTURES / f"{fax}.reducto.json").read_bytes(), f"{fax}.reducto")
    tools = AuthoringTools(case)

    # Every match comes back with its support status; an OCR parse also holds unsourced copies of its text.
    [fact] = [h for h in await tools.search_text(notice, document_name=f"{fax}.reducto") if h.source_chain_status is SourceChainStatus.COMPLETE]
    # The policy is searched where it is, in policies, and cited from the case as it is.
    [rule] = await tools.search_text(CRITERION, document_name="policy/IP-112", source_workspace="policies")
    draft = (f'# <bond:cite kind="unsourced">Determination</bond:cite>\n\n'
             f'<bond:cite kind="quote" from="{fact.citation_handle}">{notice}</bond:cite>: '
             f'<bond:cite kind="unsourced">this {verdict} the requirement of</bond:cite> '
             f'<bond:cite kind="quote" from="{rule.citation_handle}">{CRITERION}</bond:cite>.\n')
    written = await tools.write_document("determination", draft)
    assert isinstance(written, WriteSuccess), written
    version = await case.resolve_version_id("determination")
    issues = await case.verify_provenance(version)
    reached = sorted({b.workspace.name for n in (await case.trace_provenance(ContentRef(version, WholeVersionLocator()))).nodes
                      if (b := await inspection.owner(case, n.version_id)) is not None})
    print(f"  the agent wrote a determination, every word accounted for ({written.source_chain_status}); "
          f"verify: {issues or 'intact'}; its trace runs through {', '.join(reached)}")
    return case, version


async def ask_every_case(policies: Bond, cases: dict[str, Bond]) -> dict[str, list[str]]:
    """What rests on the six-week criterion of IP-112, in every case: the same version id everywhere."""
    [span] = await policies.search_text(CRITERION, document_names=["policy/IP-112"])
    found = {}
    for name, case in cases.items():
        found[name] = sorted({n for c in await case.find_citations_to(span.content_ref) for n in await inspection.list_document_names(case, c.version_id)})
    return found


def _made(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    return folder


async def build(root: Path) -> dict[str, list[str]]:
    print("policies")
    policies = await build_policies(root)
    print(f"  {', '.join(d.name for d in await policies.list_documents())}")
    cases: dict[str, Bond] = {}
    for name in CASES:
        print(name)
        cases[name], _ = await build_case(root, name, policies)
    found = await ask_every_case(policies, cases)
    policy = await policies.resolve_version_id("policy/IP-112")
    print(f"\nthe host asks every case what rests on {CRITERION!r} (IP-112, version {policy[:12]}…):")
    for name, documents in found.items():
        print(f"  {name}: {', '.join(documents)}")
    return found


def prepare(root: Path, force: bool) -> None:
    if root.exists() and any(root.iterdir()):
        if not force:
            raise SystemExit(f"{root} is not empty; pass --force to replace it")
        workspaces = {"policies", *CASES}
        if not {p.name for p in root.iterdir()} <= workspaces or not all((root / w / ".bond").is_dir()
                                                                          for w in workspaces if (root / w).exists()):
            raise SystemExit(f"{root} holds more than this example's workspaces; refusing to delete it")
        shutil.rmtree(root)


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path(".bond-workspaces"),
                        help="directory to build the workspaces in (default: .bond-workspaces)")
    parser.add_argument("--force", action="store_true", help="replace the workspaces a previous run built there")
    args = parser.parse_args(argv)
    prepare(args.root, args.force)
    await build(args.root)
    print(f"\nview one with: uv run bond create-workspace case-001 --folder {args.root / 'case-001'} && "
          "uv run bond view --workspace case-001")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
