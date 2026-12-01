"""The corpus: batched point lookups, awaited. Bond reads what an operation needs, in one batch per kind of lookup
(and per level of a support walk), and reads the catalog only to list, search or look across the workspace."""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Mapping, Sequence

from bond import Bond, Citation, CitationKind, ContentRef, Format, TextLocator, WholeVersionLocator
from bond.authoring import AuthoringTools, WriteSuccess
from bond.host import VersionContent
from bond.manifest import PreparedVersion
from bond.models import DocumentEntry, VersionId
from conftest import Log, ingest


class Counting(Log):
    """A host that counts each lookup Bond makes of it, and how many refs each asked for."""

    def __init__(self) -> None:
        super().__init__()
        self.calls: Counter[str] = Counter()
        self.asked: Counter[str] = Counter()

    def _count(self, method: str, n: int = 0) -> None:
        self.calls[method] += 1
        self.asked[method] += n

    async def list_documents(self) -> Sequence[DocumentEntry]:
        self._count("catalog")
        return await super().list_documents()

    async def read_contents(self, version_ids: Sequence[VersionId]) -> Mapping[VersionId, VersionContent]:
        self._count("read", len(version_ids))
        return await super().read_contents(version_ids)

    async def read_manifests(self, version_ids: Sequence[VersionId]) -> Mapping[VersionId, bytes]:
        self._count("records", len(version_ids))
        return await super().read_manifests(version_ids)

    async def save_version(self, prepared_version: PreparedVersion) -> VersionId:
        self._count("put")
        return await super().save_version(prepared_version)


async def sources(bond: Bond, n: int) -> list[VersionId]:
    return [(await ingest(bond, f"source {i}", f"Fact number {i}.\n".encode(), format=Format.MARKDOWN))
            for i in range(n)]


def quoting(versions: Sequence[VersionId]) -> tuple[str, list[Citation]]:
    """A note quoting each version's first word, one line each."""
    text, cited, at = "", [], 0
    for v in versions:
        line = "Fact\n"
        cited.append(Citation(CitationKind.QUOTE, TextLocator(at, at + 4), [ContentRef(v, TextLocator(0, 4))]))
        text, at = text + line, at + len(line)
    return text, cited


async def test_a_write_reads_what_it_cites_in_one_batch():
    host = Counting()
    bond = host.open_workspace()
    cited = await sources(bond, 20)
    text, citations = quoting(cited)
    host.calls.clear()
    host.asked.clear()
    await bond.write_version(text, citations, format=Format.MARKDOWN, document_name="note")
    assert host.calls["records"] == 1 and host.calls["read"] == 1 and host.calls["put"] == 1, host.calls
    assert host.asked["read"] == 20  # the twenty sources' bytes, together, and no others
    assert host.calls["catalog"] == 0  # a write never lists the workspace: Bond files nothing


async def test_a_support_walk_reads_one_batch_per_level():
    host = Counting()
    bond = host.open_workspace()
    level = await sources(bond, 10)
    for depth in range(3):  # three levels of notes, each quoting the one below
        text, citations = quoting(level)
        level = [(await bond.write_version(text, citations, format=Format.MARKDOWN, document_name=f"note {depth}"))]
    host.calls.clear()
    report = await bond.check_source_chains(ContentRef(level[0], WholeVersionLocator()))
    assert report.status.value == "supported", report
    assert host.calls["catalog"] == 0
    assert host.calls["read"] <= 5, host.calls  # one per level, not one per version


async def test_finding_a_document_reads_the_catalog_once_and_no_bytes():
    host = Counting()
    bond = host.open_workspace()
    cited = await sources(bond, 5)
    host.calls.clear()
    assert (await bond.resolve_version_id(cited[3][-12:])) == cited[3]
    assert host.calls == Counter({"catalog": 1})


async def test_concurrent_operations_each_read_in_their_own_view():
    host = Log()
    cited = await sources(host.open_workspace(), 3)
    bond = host.open_workspace()
    hits = await bond.search_text("Fact number 2")
    assert [h.document_names for h in hits] == [[cited[2][-12:]]]
    tools = AuthoringTools(bond)
    [hit] = await tools.search_text("Fact number 1")
    out = await tools.write_document("note", f'<bond:cite kind="quote" from="{hit.citation_handle}">Fact number 1</bond:cite>')
    assert isinstance(out, WriteSuccess), out
    one, two = await asyncio.gather(bond.list_documents(), bond.search_text("Fact number 0"))
    assert len(one) == 4 and [h.document_names for h in two] == [[cited[0][-12:]]]
