"""Write plans: a write decided by plan_write, done by commit, in memory. See bond.plans."""

from __future__ import annotations

from dataclasses import replace

import pytest

from bond import (
    Citation,
    CitationKind,
    Format,
    IssueCode,
    Ref,
    TextLocator,
    VersionLocator,
    WriteError,
)
from bond.folder import Folder
from bond.plans import WritePlan
from bond.policies import ALLOW_GAPS
from conftest import folder, ingest, local

TEXT = "A note."
WHOLE = [Citation(CitationKind.SOURCE, VersionLocator(), [])]


async def test_planning_stores_nothing_and_commit_writes(bond):
    plan = await bond.plan_write("note", TEXT, WHOLE, format=Format.MARKDOWN)
    assert plan.output.name == "note" and plan.output.data == TEXT.encode()
    assert await bond.documents() == []
    result = await bond.commit(plan)
    assert (await bond.document("note")).ref == result.version == plan.output.digest  # a folder's ref


async def test_a_plan_is_refused_with_every_issue_a_write_would_have(bond):
    with pytest.raises(WriteError) as planned:
        await bond.plan_write("note", "Uncovered words.", [], format=Format.MARKDOWN)
    with pytest.raises(WriteError) as written:
        await bond.write_document("note", "Uncovered words.", [], format=Format.MARKDOWN)
    assert planned.value.codes == written.value.codes == [IssueCode.UNCOVERED_CLAIM]


async def test_committing_twice_is_harmless(bond):
    plan = await bond.plan_write("note", TEXT, WHOLE, format=Format.MARKDOWN)
    assert (await bond.commit(plan)).version == (await bond.commit(plan)).version
    assert [d.name for d in await bond.documents()] == ["note"]


async def test_a_plan_its_host_wont_put_where_asked_is_refused_and_keeps_nothing(bond):
    first = await bond.write_document("note", TEXT, WHOLE, format=Format.MARKDOWN)
    late = await bond.plan_write("note", "Mine.", WHOLE, format=Format.MARKDOWN, replaces=first.version)
    await bond.write_document("note", "Theirs.", WHOLE, format=Format.MARKDOWN, replaces=first.version)
    with pytest.raises(WriteError) as e:
        await bond.commit(late)
    assert e.value.codes == [IssueCode.STALE_BASE]
    assert await bond._source.record(late.output.digest) is None  # type: ignore[arg-type]


async def test_a_plan_commits_from_another_bond_of_its_workspace(bond):
    plan = await bond.plan_write("note", TEXT, WHOLE, format=Format.MARKDOWN)
    other = Folder(folder(bond).root).bond()  # another engine on the same folder
    result = await other.commit(plan)
    assert (await bond.document("note")).ref == result.version


async def test_only_a_plan_bonds_checks_made_is_committed(bond):
    """commit doesn't check a plan again, so a plan made by hand, which no check ever saw, is refused."""
    plan = await bond.plan_write("note", "Left uncovered.", [], format=Format.MARKDOWN, policy=ALLOW_GAPS)
    forged = WritePlan(plan.workspace, replace(plan.output, data=b"Something else."))
    with pytest.raises(ValueError, match="wasn't made by Bond's checks"):
        await bond.commit(forged)
    assert await bond.documents() == []


async def test_a_plan_commits_only_in_its_workspace(bond):
    plan = await bond.plan_write("note", TEXT, WHOLE, format=Format.MARKDOWN)
    elsewhere = local(folder(bond).root.parent / "elsewhere")
    with pytest.raises(ValueError, match="another workspace"):
        await elsewhere.commit(plan)


async def test_a_plan_may_cite_a_linked_workspace(bond):
    policies = local(folder(bond).root.parent / "policies")
    text = b"Six weeks of written notice."
    policy = (await ingest(policies, "policy.md", text)).version
    bond.set_links([policies])
    quoted = [Citation(CitationKind.QUOTE, TextLocator(0, len(text)), [Ref(policy, TextLocator(0, len(text)))])]
    await bond.commit(await bond.plan_write("summary", text, quoted, format=Format.MARKDOWN))
    assert [d.name for d in await bond.documents()] == ["summary"]  # cited where it is, not copied
