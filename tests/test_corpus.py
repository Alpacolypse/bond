"""Bond on a host with no filing: an event log of immutable artifacts under refs that aren't hashes Bond made (Log,
the shape of an agent platform's stem). Bond asks nothing of such a host but its catalog, reads, records and put."""

from __future__ import annotations

from bond import Citation, CitationKind, Format, IssueCode, Ref, SupportStatus, TextLocator, VersionLocator
from bond.authoring import Tools
from bond.host import Blob
from bond.manifest import Output
from bond.models import VersionId
from conftest import Log, ingest, written

POLICY = b"Repairs are due within 6 weeks of written notice.\n"


class Recording(Log):
    """A Log that keeps every output put hands it, as a host that records who wrote what beside each would."""

    def __init__(self) -> None:
        super().__init__()
        self.puts: list[Output] = []

    async def put(self, output: Output) -> VersionId:
        self.puts.append(output)
        return await super().put(output)


async def test_an_agent_works_on_a_host_whose_refs_are_its_own():
    host = Recording()
    bond = host.bond()
    policy = (await ingest(bond, "policy", POLICY, format=Format.MARKDOWN)).version
    assert policy.startswith("log://")  # the host's ref, nothing Bond made
    tools = Tools(bond)
    [hit] = await tools.search("6 weeks of written notice")
    out = written(await tools.write("summary", f'<bond:cite kind="quote" from="{hit.handle}">6 weeks of written '
                                               "notice</bond:cite>\n"))
    assert out.support is SupportStatus.SUPPORTED
    [put] = host.puts
    assert (put.name, put.replaces) == ("summary", None)  # the writer's words, passed on; this host ignores them
    [summary] = [d for d in await bond.documents() if d.ref != policy]
    assert summary.name == summary.ref[-12:]  # the host names it, not the writer
    assert await bond.verify(summary.ref) == []
    trace = await bond.trace(Ref(summary.ref, VersionLocator()))
    assert {n.version for n in trace.nodes} == {summary.ref, policy}


async def test_writes_from_one_base_are_both_kept_and_nothing_moves():
    # No filing, so no race: each write is its own version, and what to make of two is the host's (or a person's).
    bond = Log().bond()
    policy = (await ingest(bond, "policy", POLICY, format=Format.MARKDOWN)).version
    tools = Tools(bond)
    [hit] = await tools.search("6 weeks")
    first = written(await tools.write("summary", f'<bond:cite kind="quote" from="{hit.handle}">6 weeks</bond:cite>\n'))
    [summary] = [d for d in await bond.documents() if d.ref != policy]
    reading = await tools.read(summary.name, citations=True)  # by the name the host gave it
    assert reading.base == first.base
    a = written(await tools.write("summary", reading.text.replace(
        "\n", ' <bond:cite kind="unsourced">(A)</bond:cite>\n'), first.base))
    b = written(await tools.write("summary", reading.text.replace(
        "\n", ' <bond:cite kind="unsourced">(B)</bond:cite>\n'), first.base))
    assert len({first.base, a.base, b.base}) == 3
    assert len(await bond.documents()) == 4  # the policy and three summaries, all listed, none replaced


async def test_the_same_write_twice_is_the_same_version():
    # A host that replays a step (a task re-run from the top) gets the same output, and may keep it once.
    host = Recording()
    bond = host.bond()
    cited = [Citation(CitationKind.UNSOURCED, TextLocator(0, 7), [])]
    one = await bond.write_document(None, "A note.", cited, format=Format.MARKDOWN)
    two = await bond.write_document(None, "A note.", cited, format=Format.MARKDOWN)
    assert one.version == two.version and host.puts[0] == host.puts[1]
    assert len(await bond.documents()) == 1


async def test_a_ref_that_names_something_else_now_is_caught_by_what_cites_it():
    host = Log()
    bond = host.bond()
    policy = (await ingest(bond, "policy", POLICY, format=Format.MARKDOWN)).version
    quoted = [Citation(CitationKind.QUOTE, TextLocator(0, 7), [Ref(policy, TextLocator(0, 7))])]
    note = (await bond.write_document(None, "Repairs", quoted, format=Format.MARKDOWN)).version
    assert await bond.verify(note) == []
    host.blobs[policy] = Blob(b"Repairs are optional.\n", Format.MARKDOWN)  # what no host may do
    assert [(i.code, i.version) for i in await bond.verify(note)] == [(IssueCode.PIN_MISMATCH, note)]
