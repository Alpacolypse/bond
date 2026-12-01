"""Workspaces: worlds of their own, whose documents cite the workspaces they link to where they are.

A policies workspace holds an intake policy and a criteria summary that quotes it. Cases link to it and cite it, with
nothing copied; a removed link leaves what rests on it unreachable, never broken.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from bond import (
    Bond,
    Citation,
    CitationKind,
    Format,
    IssueCode,
    Ref,
    SupportStatus,
    TextLocator,
    VersionId,
    VersionLocator,
    WriteError,
    details,
)
from bond.authoring import Grounds, ToolError, Tools
from conftest import FIXTURES, ingest, local, rewrite_record, written

CRITERION = "A needed repair still not made after at least 6 weeks of written notice to the landlord."


@pytest.fixture
def spaces(tmp_path: Path) -> tuple[Bond, Bond, Bond]:
    """policies, case-001 and case-002: three workspaces, each a folder of its own."""
    return local(tmp_path / "policies"), local(tmp_path / "case-001"), local(tmp_path / "case-002")


@pytest.fixture
async def policies(spaces: tuple[Bond, Bond, Bond]) -> Bond:
    """The policy, and a criteria summary that quotes it."""
    policies = spaces[0]
    await ingest(policies, "policy/IP-112", FIXTURES / "policy_ip112.md")
    [hit] = await policies.search(CRITERION, documents=["policy/IP-112"])
    summary = f"Criterion 2: {CRITERION}"
    await policies.write_document(
        "criteria/IP-112",
        summary.encode(),
        [
        Citation(CitationKind.UNSOURCED, TextLocator(0, 11), []),
        Citation(CitationKind.QUOTE, TextLocator(13, len(summary)), [hit.ref]),
    ],
        format=Format.MARKDOWN,
    )
    return policies


async def criteria_summary(bond: Bond):
    return (await bond.document("criteria/IP-112")).ref


async def test_each_workspace_sees_only_its_own_documents(spaces, policies):
    _, case, other = spaces
    assert [d.name for d in await policies.documents()] == ["criteria/IP-112", "policy/IP-112"]
    assert await case.documents() == [] == await other.documents() and await case.search("written notice") == []
    assert case.workspace.name == "case-001" and case.workspace.id != policies.workspace.id
    assert case.links() == [] and case.reachable() == []


async def quote_the_criterion(case: Bond, summary: VersionId, name: str = "determination") -> VersionId:
    """A determination in case quoting the criterion where the criteria summary in policies has it."""
    quoted = Ref(summary, TextLocator(13, 13 + len(CRITERION)))
    return (await case.write_document(name, CRITERION.encode(), [Citation(CitationKind.QUOTE, TextLocator(0, len(CRITERION)),
                                                                    [quoted])], format=Format.MARKDOWN)).version


async def test_a_case_cites_a_linked_workspace_where_it_is(spaces, policies):
    _, case, _ = spaces
    case.set_links([policies])
    summary, policy = await criteria_summary(policies), (await policies.document("policy/IP-112")).ref
    determination = await quote_the_criterion(case, summary)
    assert [v.id for v in await details.versions(case)] == [determination]  # nothing was copied
    trace = await case.trace(Ref(determination, VersionLocator()))
    assert [n.version for n in trace.nodes] == [determination, summary, policy] and trace.unreachable == frozenset()
    assert (await case.check_support(Ref(determination, VersionLocator()))).status is SupportStatus.SUPPORTED
    assert await case.verify(determination) == []
    assert await details.owner(case, summary) is policies and (await details.names(case, summary))[0] == "criteria/IP-112"
    assert (await case.text(Ref(summary, VersionLocator()))).startswith("Criterion 2")


async def test_without_a_link_nothing_of_another_workspace_can_be_cited(spaces, policies):
    _, case, _ = spaces
    with pytest.raises(WriteError) as e:
        await quote_the_criterion(case, await criteria_summary(policies))
    assert IssueCode.UNKNOWN_VERSION in e.value.codes and await case.find("determination") is None


async def test_links_reach_what_linked_workspaces_link_to_and_loops_are_followed_once(spaces, policies):
    _, case, other = spaces
    other.set_links([policies])
    case.set_links([other])
    policies.set_links([case])  # a loop: Bond follows it once; a deployment's links (bond.local) never loop
    assert [b.workspace.name for b in case.reachable()] == ["case-002", "policies"]
    determination = await quote_the_criterion(case, await criteria_summary(policies))
    assert await case.verify(determination) == []


async def test_removing_a_link_leaves_what_rests_on_it_unreachable_not_broken(spaces, policies):
    _, case, _ = spaces
    case.set_links([policies])
    summary = await criteria_summary(policies)
    determination = await quote_the_criterion(case, summary)
    case.set_links([])
    whole = Ref(determination, VersionLocator())
    assert (await case.trace(whole)).unreachable == {summary}
    assert (await case.check_support(whole)).status is SupportStatus.UNKNOWN
    assert [(i.code, i.version) for i in await case.verify(determination)] == [(IssueCode.UNREACHABLE, summary)]
    case.set_links([policies])
    assert await case.verify(determination) == []


async def test_verify_checks_versions_in_linked_workspaces_too(spaces, policies):
    _, case, _ = spaces
    case.set_links([policies])
    summary = await criteria_summary(policies)
    determination = await quote_the_criterion(case, summary)

    def unquote(record):
        for c in record["citations"]:
            if c["kind"] == "quote":
                c["kind"] = "paraphrase"

    rewrite_record(policies, summary, unquote)
    assert (IssueCode.ID_MISMATCH, summary) in {(i.code, i.version) for i in await case.verify(determination)}


async def test_a_case_cites_the_version_it_read_though_the_linked_workspace_moves_on(spaces, policies):
    _, case, _ = spaces
    case.set_links([policies])
    summary = await criteria_summary(policies)
    determination = await quote_the_criterion(case, summary)
    revised = await policies.blob(summary) + b" Revised."
    await policies.write_document("criteria/IP-112", revised, [Citation(CitationKind.SOURCE, VersionLocator(), [])],
                                  format=Format.MARKDOWN, replaces=summary)
    # The policies folder keeps no old bytes: what the case cited can't be read, said so, never re-pointed.
    assert not await details.readable(case, summary)
    report = await case.check_support(Ref(determination, VersionLocator()))
    assert report.status is SupportStatus.UNKNOWN


# --- an agent in a workspace -------------------------------------------------------------


async def test_an_agent_reads_searches_and_cites_what_its_workspace_links_to(spaces, policies):
    _, case, other = spaces
    case.set_links([policies])
    tools = Tools(case)
    assert [d.document for d in await tools.documents(workspace="policies")] == ["criteria/IP-112", "policy/IP-112"]
    assert await tools.documents() == []
    assert (await tools.read("criteria/IP-112", workspace="policies")).workspace == "policies"
    hits = await tools.search("at least 6 weeks of written notice")
    assert {(h.workspace, tuple(h.documents)) for h in hits} == {
        ("policies", ("policy/IP-112",)), ("policies", ("criteria/IP-112",))}
    [hit] = await tools.search("at least 6 weeks of written notice", document="policy/IP-112", workspace="policies")
    draft = f'<bond:cite kind="quote" from="{hit.handle}">at least 6 weeks of written notice</bond:cite>\n'
    done = written(await tools.write("note", draft))
    assert done.support is SupportStatus.SUPPORTED
    assert [d.name for d in await case.documents()] == ["note"] and len(await policies.documents()) == 2  # writes stay here
    with pytest.raises(ToolError, match="doesn't link to 'case-002'.*'policies'"):
        await tools.documents(workspace="case-002")
    with pytest.raises(ToolError, match="no document is named 'nothing'"):
        await tools.read("nothing", workspace="policies")
    assert await other.documents() == []


async def test_trace_stops_at_an_unreachable_version_and_says_so(spaces, policies):
    _, case, _ = spaces
    case.set_links([policies])
    summary = await criteria_summary(policies)
    await quote_the_criterion(case, summary)
    case.set_links([])
    tools = Tools(case)
    [hit] = await tools.search("after at least 6 weeks")
    why = await tools.trace(hit.handle)
    assert why.unreachable == [summary] and why.status is SupportStatus.UNKNOWN
    assert why.spans[-1] == Grounds(summary, None, [], None, "", [], [], unreachable=True)
    assert [link.handles for link in why.spans[0].rests_on] == [[summary]]
    with pytest.raises(ToolError, match="rests on 1 version.*doesn't link to.*read"):
        await tools.read("determination", citations=True)
    assert CRITERION in (await tools.read("determination")).text


# --- across workspaces -------------------------------------------------------------------


async def test_a_host_asks_every_case_what_rests_on_one_span_of_a_policy(spaces, policies):
    """Cross-workspace queries need no mapping: a version's id is the same wherever it is read from."""
    _, case, other = spaces
    [hit] = await policies.search(CRITERION, documents=["policy/IP-112"])
    for bond, text in [(case, "Six weeks of written notice are documented."), (other, "Notice was given six weeks ago.")]:
        bond.set_links([policies])
        await bond.write_document(
            "determination",
            text.encode(),
            [
            Citation(CitationKind.PARAPHRASE, TextLocator(0, len(text)), [hit.ref]),
        ],
            format=Format.MARKDOWN,
        )
    citing = {bond.workspace.name: [c.owner_version for c in await bond.cited_by(hit.ref)] for bond in (case, other)}
    assert {name: len(found) for name, found in citing.items()} == {"case-001": 1, "case-002": 1}
    # The policies workspace sees its own summary resting on the span, and never the cases that do.
    assert [c.owner_version for c in await policies.cited_by(hit.ref)] == [await criteria_summary(policies)]
