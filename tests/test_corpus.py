"""Bond on a host with no filing: an event log of immutable artifacts under refs that aren't hashes Bond made (Log,
the shape of an agent platform's stem). Bond asks nothing of such a host but its catalog, reads, records and put."""

from __future__ import annotations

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
from bond.authoring import AuthoringTools
from bond.host import VersionContent
from bond.manifest import PreparedVersion
from bond.models import VersionId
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
