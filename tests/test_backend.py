"""Bond on a host with no filing: an event log of immutable artifacts under refs that aren't hashes Bond made (Log,
the shape of an agent platform's stem). Bond asks nothing of such a host but its catalog, reads, records and put."""

from __future__ import annotations

import pytest

from bond import (
    Citation,
    CitationKind,
    ContentRef,
    Format,
    IssueCode,
    SourceChainStatus,
    TextLocator,
    WholeVersionLocator,
)
from bond.authoring import AuthoringTools, ToolError
from bond.backend import VersionContent
from bond.models import PreparedVersion, VersionId
from conftest import Log, ingest, written

POLICY = b"Repairs are due within 6 weeks of written notice.\n"


class Recording(Log):
    """A Log that keeps every output put hands it, as a host that records who wrote what beside each would."""

    def __init__(self) -> None:
        super().__init__()
        self.puts: list[PreparedVersion] = []

    async def save_version(self, prepared_version: PreparedVersion) -> VersionId:
        self.puts.append(prepared_version)
        return await super().save_version(prepared_version)


async def test_an_agent_works_on_a_host_whose_refs_are_its_own():
    host = Recording()
    bond = host.open_workspace()
    policy = (await ingest(bond, "policy", POLICY, format=Format.MARKDOWN))
    assert policy.startswith("log://")  # the host's ref, nothing Bond made
    tools = AuthoringTools(bond)
    [hit] = await tools.search_text("6 weeks of written notice")
    out = written(await tools.write_document(None, f'<bond:cite kind="quote" from="{hit.citation_handle}">6 weeks of written '
                                          "notice</bond:cite>\n"))  # no name: this host names what it keeps
    assert out.source_chain_status is SourceChainStatus.COMPLETE
    [put] = host.puts
    assert (put.document_name, put.base_version_id) == (None, None)
    [summary] = [d for d in await bond.list_documents() if d.version_id != policy]
    assert out.document_names == [summary.name] == [summary.version_id[-12:]]  # the outcome says what the host named it
    assert await bond.verify_provenance(summary.version_id) == []
    trace = await bond.trace_provenance(ContentRef(summary.version_id, WholeVersionLocator()))
    assert {n.version_id for n in trace.nodes} == {summary.version_id, policy}


async def test_writes_from_one_base_are_both_kept_and_nothing_moves():
    # No filing, so no race: each write is its own version, and what to make of two is the host's (or a person's).
    bond = Log().open_workspace()
    policy = (await ingest(bond, "policy", POLICY, format=Format.MARKDOWN))
    tools = AuthoringTools(bond)
    [hit] = await tools.search_text("6 weeks")
    first = written(await tools.write_document("summary", f'<bond:cite kind="quote" from="{hit.citation_handle}">6 weeks</bond:cite>\n'))
    [summary] = [d for d in await bond.list_documents() if d.version_id != policy]
    reading = await tools.read_document(summary.name, include_citation_markup=True)  # by the name the host gave it
    assert reading.version_handle == first.version_handle
    a = written(await tools.write_document("summary", reading.text.replace(
        "\n", ' <bond:cite kind="unsourced">(A)</bond:cite>\n'), first.version_handle))
    b = written(await tools.write_document("summary", reading.text.replace(
        "\n", ' <bond:cite kind="unsourced">(B)</bond:cite>\n'), first.version_handle))
    assert len({first.version_handle, a.version_handle, b.version_handle}) == 3
    assert len(await bond.list_documents()) == 4  # the policy and three summaries, all listed, none replaced


async def test_the_same_write_twice_is_the_same_version():
    # A host that replays a step (a task re-run from the top) gets the same output, and may keep it once.
    host = Recording()
    bond = host.open_workspace()
    cited = [Citation(CitationKind.UNSOURCED, TextLocator(0, 7), [])]
    one = await bond.write_version("A note.", cited, format=Format.MARKDOWN)
    two = await bond.write_version("A note.", cited, format=Format.MARKDOWN)
    assert one == two and host.puts[0] == host.puts[1]
    assert len(await bond.list_documents()) == 1


async def test_a_ref_that_names_something_else_now_is_caught_by_what_cites_it():
    host = Log()
    bond = host.open_workspace()
    policy = (await ingest(bond, "policy", POLICY, format=Format.MARKDOWN))
    quoted = [Citation(CitationKind.QUOTE, TextLocator(0, 7), [ContentRef(policy, TextLocator(0, 7))])]
    note = (await bond.write_version("Repairs", quoted, format=Format.MARKDOWN))
    assert await bond.verify_provenance(note) == []
    host.blobs[policy] = VersionContent(b"Repairs are optional.\n", Format.MARKDOWN)  # what no host may do
    assert [(i.code, i.version_id) for i in await bond.verify_provenance(note)] == [(IssueCode.PIN_MISMATCH, note)]


class IndexedLog(Log):
    """The document list can change independently of the immutable log."""

    def __init__(self) -> None:
        super().__init__("history")
        self.lookups = 0

    async def list_version_ids(self) -> list[VersionId]:
        self.lookups += 1
        return list(self.blobs)


async def test_retained_versions_keep_their_handles_without_becoming_search_results():
    host = IndexedLog()
    bond = host.open_workspace()
    tools = AuthoringTools(bond)
    await ingest(bond, "policy", POLICY, format=Format.MARKDOWN)
    [hit] = await tools.search_text("6 weeks")
    quote = f'<bond:cite kind="quote" from="{hit.citation_handle}">6 weeks</bond:cite>'
    first = written(await tools.write_document(None, quote))
    second = written(await tools.write_document(None, '<bond:cite kind="unsourced">6 weeks</bond:cite>'))
    assert first.version_handle != second.version_handle
    host.listed = host.listed[-1:]  # only the new provenance for the same text is discoverable
    assert len(await tools.search_text("6 weeks")) == 1
    assert (await tools.trace_provenance(first.version_handle)).status is SourceChainStatus.COMPLETE
    assert (await tools.trace_provenance(second.version_handle)).status is SourceChainStatus.INCOMPLETE
    host.lookups = 0
    retry = written(await tools.write_document(None, quote, first.version_handle))
    assert retry.version_handle == first.version_handle
    assert host.lookups == 1  # both the base and the source were resolved in the same operation


async def test_retained_handle_requires_a_readable_workspace_and_current_access():
    host = IndexedLog()
    linked = host.open_workspace()
    await ingest(linked, "policy", POLICY, format=Format.MARKDOWN)
    [hit] = await AuthoringTools(linked).search_text("6 weeks")
    host.listed.clear()
    with pytest.raises(ToolError, match="names nothing"):
        await AuthoringTools(Log().open_workspace()).trace_provenance(hit.citation_handle)
    tools = AuthoringTools(Log().open_workspace([linked]))
    assert (await tools.trace_provenance(hit.citation_handle)).status is SourceChainStatus.COMPLETE
    host.blobs.clear()
    with pytest.raises(ToolError, match="names nothing"):
        await tools.trace_provenance(hit.citation_handle)
