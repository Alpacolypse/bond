"""WorkspaceProvider: worlds of their own, whose documents cite the workspaces they link to where they are.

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
    ContentRef,
    Format,
    IssueCode,
    SourceChainStatus,
    TextLocator,
    VersionId,
    WholeVersionLocator,
    WriteError,
    inspection,
)
from bond.authoring import AuthoringTools, ProvenanceSpan, ToolError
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
    [hit] = await policies.search_text(CRITERION, document_names=["policy/IP-112"])
    summary = f"Criterion 2: {CRITERION}"
    await policies.write_version(summary.encode(), [
        Citation(CitationKind.UNSOURCED, TextLocator(0, 11), []),
        Citation(CitationKind.QUOTE, TextLocator(13, len(summary)), [hit.content_ref]),
    ], format=Format.MARKDOWN, document_name="criteria/IP-112")
    return policies


async def criteria_summary(bond: Bond):
    return (await bond.resolve_version_id("criteria/IP-112"))


async def test_each_workspace_sees_only_its_own_documents(spaces, policies):
    _, case, other = spaces
    assert [d.name for d in await policies.list_documents()] == ["criteria/IP-112", "policy/IP-112"]
    assert await case.list_documents() == [] == await other.list_documents() and await case.search_text("written notice") == []
    assert case.workspace.name == "case-001" and case.workspace.id != policies.workspace.id
    assert case.list_linked_workspaces() == [] and case.list_readable_workspaces() == []


async def quote_the_criterion(case: Bond, summary: VersionId, name: str = "determination") -> VersionId:
    """A determination in case quoting the criterion where the criteria summary in policies has it."""
    quoted = ContentRef(summary, TextLocator(13, 13 + len(CRITERION)))
    return (await case.write_version(CRITERION.encode(), [Citation(CitationKind.QUOTE, TextLocator(0, len(CRITERION)),
                                                                    [quoted])], format=Format.MARKDOWN, document_name=name))


async def test_a_case_cites_a_linked_workspace_where_it_is(spaces, policies):
    _, case, _ = spaces
    case.set_readable_workspaces([policies])
    summary, policy = await criteria_summary(policies), (await policies.resolve_version_id("policy/IP-112"))
    determination = await quote_the_criterion(case, summary)
    assert [v.id for v in await inspection.versions(case)] == [determination]  # nothing was copied
    trace = await case.trace_provenance(ContentRef(determination, WholeVersionLocator()))
    assert [n.version_id for n in trace.nodes] == [determination, summary, policy] and trace.unreachable == frozenset()
    assert (await case.check_source_chains(ContentRef(determination, WholeVersionLocator()))).status is SourceChainStatus.COMPLETE
    assert await case.verify_provenance(determination) == []
    assert await inspection.owner(case, summary) is policies and (await inspection.list_document_names(case, summary))[0] == "criteria/IP-112"
    assert (await case.read_text(ContentRef(summary, WholeVersionLocator()))).startswith("Criterion 2")


async def test_without_a_link_nothing_of_another_workspace_can_be_cited(spaces, policies):
    _, case, _ = spaces
    with pytest.raises(WriteError) as e:
        await quote_the_criterion(case, await criteria_summary(policies))
    assert IssueCode.UNKNOWN_VERSION in e.value.codes and await case.find_document("determination") is None


async def test_links_reach_what_linked_workspaces_link_to_and_loops_are_followed_once(spaces, policies):
    _, case, other = spaces
    other.set_readable_workspaces([policies])
    case.set_readable_workspaces([other])
    policies.set_readable_workspaces([case])  # a loop: Bond follows it once; a deployment's links (bond.local) never loop
    assert [b.workspace.name for b in case.list_readable_workspaces()] == ["case-002", "policies"]
    determination = await quote_the_criterion(case, await criteria_summary(policies))
    assert await case.verify_provenance(determination) == []


async def test_removing_a_link_leaves_what_rests_on_it_unreachable_not_broken(spaces, policies):
    _, case, _ = spaces
    case.set_readable_workspaces([policies])
    summary = await criteria_summary(policies)
    determination = await quote_the_criterion(case, summary)
    case.set_readable_workspaces([])
    whole = ContentRef(determination, WholeVersionLocator())
    assert (await case.trace_provenance(whole)).unreachable == {summary}
    assert (await case.check_source_chains(whole)).status is SourceChainStatus.UNRESOLVED
    assert [(i.code, i.version_id) for i in await case.verify_provenance(determination)] == [(IssueCode.UNREACHABLE, summary)]
    case.set_readable_workspaces([policies])
    assert await case.verify_provenance(determination) == []


async def test_verify_checks_versions_in_linked_workspaces_too(spaces, policies):
    _, case, _ = spaces
    case.set_readable_workspaces([policies])
    summary = await criteria_summary(policies)
    determination = await quote_the_criterion(case, summary)

    def unquote(record):
        for c in record["citations"]:
            if c["kind"] == "quote":
                c["kind"] = "paraphrase"

    rewrite_record(policies, summary, unquote)
    assert (IssueCode.CITATION_ID_MISMATCH, summary) in {(i.code, i.version_id) for i in await case.verify_provenance(determination)}


async def test_a_case_cites_the_version_it_read_though_the_linked_workspace_moves_on(spaces, policies):
    _, case, _ = spaces
    case.set_readable_workspaces([policies])
    summary = await criteria_summary(policies)
    determination = await quote_the_criterion(case, summary)
    revised = await policies.read_bytes(summary) + b" Revised."
    await policies.write_version(
        revised,
        [Citation(CitationKind.SOURCE, WholeVersionLocator(), [])],
        format=Format.MARKDOWN,
        base_version_id=summary,
        document_name="criteria/IP-112",
    )
    # The policies folder keeps no old bytes: what the case cited can't be read, said so, never re-pointed.
    assert not await inspection.readable(case, summary)
    report = await case.check_source_chains(ContentRef(determination, WholeVersionLocator()))
    assert report.status is SourceChainStatus.UNRESOLVED


# --- an agent in a workspace -------------------------------------------------------------


async def test_an_agent_reads_searches_and_cites_what_its_workspace_links_to(spaces, policies):
    _, case, other = spaces
    case.set_readable_workspaces([policies])
    tools = AuthoringTools(case)
    assert [d.document_name for d in await tools.list_documents(source_workspace="policies")] == ["criteria/IP-112", "policy/IP-112"]
    assert await tools.list_documents() == []
    assert (await tools.read_document("criteria/IP-112", source_workspace="policies")).workspace == "policies"
    hits = await tools.search_text("at least 6 weeks of written notice")
    assert {(h.workspace, tuple(h.document_names)) for h in hits} == {
        ("policies", ("policy/IP-112",)), ("policies", ("criteria/IP-112",))}
    [hit] = await tools.search_text("at least 6 weeks of written notice", document_name="policy/IP-112", source_workspace="policies")
    draft = f'<bond:cite kind="quote" from="{hit.citation_handle}">at least 6 weeks of written notice</bond:cite>\n'
    done = written(await tools.write_document("note", draft))
    assert done.source_chain_status is SourceChainStatus.COMPLETE
    assert [d.name for d in await case.list_documents()] == ["note"] and len(await policies.list_documents()) == 2  # writes stay here
    with pytest.raises(ToolError, match="doesn't link to 'case-002'.*'policies'"):
        await tools.list_documents(source_workspace="case-002")
    with pytest.raises(ToolError, match="no document is named 'nothing'"):
        await tools.read_document("nothing", source_workspace="policies")
    assert await other.list_documents() == []


async def test_trace_stops_at_an_unreachable_version_and_says_so(spaces, policies):
    _, case, _ = spaces
    case.set_readable_workspaces([policies])
    summary = await criteria_summary(policies)
    await quote_the_criterion(case, summary)
    case.set_readable_workspaces([])
    tools = AuthoringTools(case)
    [hit] = await tools.search_text("after at least 6 weeks")
    why = await tools.trace_provenance(hit.citation_handle)
    assert why.unreachable == [summary] and why.status is SourceChainStatus.UNRESOLVED
    assert why.spans[-1] == ProvenanceSpan(summary, None, [], None, "", [], [], unreachable=True)
    assert [link.handles for link in why.spans[0].citations] == [[summary]]
    with pytest.raises(ToolError, match="rests on 1 version.*doesn't link to.*read"):
        await tools.read_document("determination", include_citation_markup=True)
    assert CRITERION in (await tools.read_document("determination")).text


# --- across workspaces -------------------------------------------------------------------


async def test_a_host_asks_every_case_what_rests_on_one_span_of_a_policy(spaces, policies):
    """Cross-workspace queries need no mapping: a version's id is the same wherever it is read from."""
    _, case, other = spaces
    [hit] = await policies.search_text(CRITERION, document_names=["policy/IP-112"])
    for bond, text in [(case, "Six weeks of written notice are documented."), (other, "Notice was given six weeks ago.")]:
        bond.set_readable_workspaces([policies])
        await bond.write_version(text.encode(), [
            Citation(CitationKind.PARAPHRASE, TextLocator(0, len(text)), [hit.content_ref]),
        ], format=Format.MARKDOWN, document_name="determination")
    citing = {bond.workspace.name: [c.version_id for c in await bond.find_citations_to(hit.content_ref)] for bond in (case, other)}
    assert {name: len(found) for name, found in citing.items()} == {"case-001": 1, "case-002": 1}
    # The policies workspace sees its own summary resting on the span, and never the cases that do.
    assert [c.version_id for c in await policies.find_citations_to(hit.content_ref)] == [await criteria_summary(policies)]
