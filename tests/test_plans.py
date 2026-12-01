"""Write plans: a write decided by plan_write (and plan_ingest), done by commit, in memory. See bond.plans."""

from __future__ import annotations

from dataclasses import replace

import pytest

from bond import (
    BondError,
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
from bond.models import Content
from bond.plans import WritePlan
from bond.policies import ALLOW_GAPS
from conftest import folder, local

TEXT = "A note."
WHOLE = [Citation(CitationKind.SOURCE, VersionLocator(), [])]


async def test_planning_stores_nothing_and_commit_writes(bond):
    plan = await bond.plan_write("note", TEXT, WHOLE, format=Format.MARKDOWN)
    assert plan.version is not None
    assert await bond.documents() == [] and await bond._source.record(plan.version) is None
    result = await bond.commit(plan)
    assert result.advanced and result.version == plan.version and (await bond.document("note")).head == plan.version


async def test_a_plan_is_refused_with_every_issue_a_write_would_have(bond):
    with pytest.raises(WriteError) as planned:
        await bond.plan_write("note", "Uncovered words.", [], format=Format.MARKDOWN)
    with pytest.raises(WriteError) as written:
        await bond.write_document("note", "Uncovered words.", [], format=Format.MARKDOWN)
    assert planned.value.codes == written.value.codes == [IssueCode.UNCOVERED_CLAIM]


async def test_committing_twice_is_harmless(bond):
    plan = await bond.plan_write("note", TEXT, WHOLE, format=Format.MARKDOWN)
    assert (await bond.commit(plan)).advanced
    assert not (await bond.commit(plan)).advanced and len(await bond.history("note")) == 1


async def test_a_plan_whose_document_moved_is_refused_and_files_nothing(bond):
    first = await bond.write_document("note", TEXT, WHOLE, format=Format.MARKDOWN)
    late = await bond.plan_write("note", "Mine.", WHOLE, format=Format.MARKDOWN, base=first.version)
    await bond.write_document("note", "Theirs.", WHOLE, format=Format.MARKDOWN, base=first.version)
    with pytest.raises(WriteError) as e:
        await bond.commit(late)
    assert e.value.codes == [IssueCode.STALE_BASE]
    assert late.version is not None and await bond._source.record(late.version) is None


async def test_a_plan_commits_from_another_bond_of_its_workspace(bond):
    plan = await bond.plan_write("note", TEXT, WHOLE, format=Format.MARKDOWN, title="A note")
    other = Folder(folder(bond).root).bond()  # another engine on the same folder
    assert (await other.commit(plan)).advanced
    assert (await bond.document("note")).head == plan.version and (await bond.document("note")).title == "A note"


async def test_only_a_plan_bonds_checks_made_is_committed(bond):
    """commit doesn't check a plan again, so a plan made by hand, which no check ever saw, is refused."""
    plan = await bond.plan_write("note", "Left uncovered.", [], format=Format.MARKDOWN, policy=ALLOW_GAPS)
    forged = WritePlan(plan.workspace, plan.new, plan.filing)
    with pytest.raises(ValueError, match="wasn't made by Bond's checks"):
        await bond.commit(forged)
    assert await bond.documents() == []


async def test_a_changed_plan_that_doesnt_hash_to_its_ids_is_refused(bond):
    source = (await bond.ingest("src", b"Six weeks of notice.", format=Format.MARKDOWN)).version
    cited = [Citation(CitationKind.QUOTE, TextLocator(0, 9), [(await bond.search("Six weeks", documents=["src"]))[0].ref])]
    plan = await bond.plan_write("note", "Six weeks", cited, format=Format.MARKDOWN)
    assert plan.new is not None
    paraphrased = [replace(cited[0], kind=CitationKind.PARAPHRASE)]  # what the id doesn't commit to
    with pytest.raises(BondError, match="doesn't hash to its id"):
        await bond.commit(replace(plan, new=replace(plan.new, citations=paraphrased)))
    with pytest.raises(BondError, match="but holds"):
        await bond.commit(replace(plan, filing=replace(plan.filing, content=Content(source, Format.MARKDOWN))))
    assert [d.name for d in await bond.documents()] == ["src"]


async def test_a_plan_commits_only_in_its_workspace(bond):
    plan = await bond.plan_write("note", TEXT, WHOLE, format=Format.MARKDOWN)
    elsewhere = local(folder(bond).root.parent / "elsewhere")
    with pytest.raises(ValueError, match="another workspace"):
        await elsewhere.commit(plan)


async def test_ingesting_what_is_stored_plans_only_its_filing(bond):
    v = (await bond.ingest("a", b"Same bytes.", format=Format.MARKDOWN)).version
    plan = await bond.plan_ingest("b", b"Same bytes.", format=Format.MARKDOWN)
    assert plan.new is None and plan.version == v
    assert (await bond.commit(plan)).advanced and [d.name for d in await bond.documents()] == ["a", "b"]


async def test_a_plan_may_cite_a_linked_workspace(bond):
    policies = local(folder(bond).root.parent / "policies")
    text = b"Six weeks of written notice."
    policy = (await policies.ingest("policy", text, format=Format.MARKDOWN)).version
    bond.set_links([policies])
    quoted = [Citation(CitationKind.QUOTE, TextLocator(0, len(text)), [Ref(policy, TextLocator(0, len(text)))])]
    assert (await bond.commit(await bond.plan_write("summary", text, quoted, format=Format.MARKDOWN))).advanced
    assert [d.name for d in await bond.documents()] == ["summary"]  # cited where it is, not copied


async def test_committing_a_plan_again_keeps_a_title_given_since(bond):
    plan = await bond.plan_write("note", TEXT, WHOLE, format=Format.MARKDOWN, title="A")
    await bond.commit(plan)
    await bond.retitle("note", "B")
    assert not (await bond.commit(plan)).advanced
    assert (await bond.document("note")).title == "B"


async def test_committing_a_plan_again_titles_it_if_its_title_never_landed(bond):
    plan = await bond.plan_write("note", TEXT, WHOLE, format=Format.MARKDOWN, title="A")
    await bond.commit(replace(plan, filing=replace(plan.filing, title=None)))  # as if it stopped before titling
    assert (await bond.commit(plan)).advanced is False and (await bond.document("note")).title == "A"


async def test_relabelling_the_head_applies_its_title(bond):
    v = (await bond.write_document("note", TEXT, WHOLE, format=Format.MARKDOWN, title="A")).version
    await bond.retitle("note", "B")
    await bond.write_document("note", TEXT, WHOLE, format=Format.MARKDOWN, base=v, title="C")
    assert (await bond.document("note")).title == "C"
