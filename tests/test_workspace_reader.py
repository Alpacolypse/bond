"""The corpus: batched point lookups, awaited. Bond reads what an operation needs, in one batch per kind of lookup
(and per level of a support walk), and reads the catalog only to list, search or look across the workspace. A tool
call (bond.authoring) is one operation however many core calls it makes: it asks each thing of the host once."""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path

from bond import Bond, Citation, CitationKind, ContentRef, Format, SourceChainStatus, TextLocator, WholeVersionLocator
from bond.authoring import AuthoringTools, WriteSuccess, WriteValidationSuccess
from bond.backend import VersionContent
from bond.models import DocumentEntry, PreparedVersion, VersionId
from conftest import FIXTURES, Log, ingest, local


class Counting(Log):
    """A host that counts each lookup Bond makes of it, and how many refs each asked for."""

    def __init__(self) -> None:
        super().__init__()
        self.calls: Counter[str] = Counter()
        self.asked: Counter[str] = Counter()
        self.each: Counter[tuple[str, VersionId]] = Counter()  # how often each ref was asked for, by lookup

    def _count(self, method: str, version_ids: Sequence[VersionId] = ()) -> None:
        self.calls[method] += 1
        self.asked[method] += len(version_ids)
        self.each.update((method, v) for v in version_ids)

    def reset(self) -> None:
        self.calls.clear()
        self.asked.clear()
        self.each.clear()

    async def list_documents(self) -> Sequence[DocumentEntry]:
        self._count("catalog")
        return await super().list_documents()

    async def read_contents(self, version_ids: Sequence[VersionId]) -> Mapping[VersionId, VersionContent]:
        self._count("read", version_ids)
        return await super().read_contents(version_ids)

    async def read_manifests(self, version_ids: Sequence[VersionId]) -> Mapping[VersionId, bytes]:
        self._count("records", version_ids)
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


# --- a tool call is one operation ---------------------------------------------------------


def quote(handle: str, text: str) -> str:
    return f'<bond:cite kind="quote" from="{handle}">{text}</bond:cite>'


async def test_a_tool_call_asks_each_thing_of_the_host_once():
    host = Counting()
    bond = host.open_workspace()
    await sources(bond, 20)
    tools = AuthoringTools(bond)

    host.reset()
    hits = await tools.search_text(["Fact number", "number 1"])
    assert len(hits) == 31  # twenty, and 1 with 10 to 19: each with its support, passage, place and context
    assert host.calls["catalog"] == 1 and max(host.each.values()) == 1, (host.calls, host.each.most_common(3))

    draft = "\n\n".join(quote(h.citation_handle, h.text) for h in hits[:20])
    host.reset()
    assert isinstance(await tools.write_document("note", draft, dry_run=True), WriteValidationSuccess)
    assert host.calls["catalog"] == 1 and max(host.each.values()) == 1, (host.calls, host.each.most_common(3))

    host.reset()
    out = await tools.write_document("note", draft)
    assert isinstance(out, WriteSuccess) and out.source_chain_status is SourceChainStatus.COMPLETE, out
    # Once to check the draft, and once more after the host kept it: what the host has may have changed with it.
    assert host.calls["catalog"] == 2 and host.calls["put"] == 1 and max(host.each.values()) == 2, host.calls

    host.reset()
    trace = await tools.trace_provenance(out.version_handle)
    assert trace.status is SourceChainStatus.COMPLETE and len(trace.spans) == 21  # the note, and the twenty spans it quotes
    assert host.calls["catalog"] == 1 and max(host.each.values()) == 1, (host.calls, host.each.most_common(3))

    [name] = out.document_names
    host.reset()
    read = await tools.read_document(name, include_citation_markup=True)
    assert len(read.evidence) == 20
    assert host.calls["catalog"] == 1 and max(host.each.values()) == 1, (host.calls, host.each.most_common(3))


async def test_citing_a_handle_reads_the_bytes_of_what_it_cites_and_no_other():
    host = Counting()
    bond = host.open_workspace()
    await sources(bond, 20)
    tools = AuthoringTools(bond)
    [hit] = await tools.search_text("Fact number 7")
    host.reset()
    assert isinstance(await tools.write_document("note", quote(hit.citation_handle, hit.text), dry_run=True), WriteValidationSuccess)
    assert host.asked["read"] == 1 and host.calls["read"] == 1, host.calls  # not the nineteen it doesn't cite


async def test_search_reads_no_bytes_of_a_version_with_no_text_to_search():
    host = Counting()
    bond = host.open_workspace()
    pdf = await ingest(bond, "fax.pdf", FIXTURES / "fax_case_001.pdf")
    await sources(bond, 3)
    host.reset()
    assert len(await AuthoringTools(bond).search_text("Fact number")) == 3
    assert host.asked["read"] == 3 and ("read", pdf) not in host.each, host.each


async def test_a_tool_call_sees_what_the_host_has_after_its_own_write(tmp_path: Path):
    # A folder keeps one version per name: writing a note again replaces the bytes its earlier version had.
    tools = AuthoringTools(local(tmp_path / "case"))
    first = await tools.write_document("note.md", '<bond:cite kind="unsourced">An early thought.</bond:cite>')
    assert isinstance(first, WriteSuccess), first
    [hit] = await tools.search_text("early thought", document_name="note.md")
    again = await tools.write_document("note.md", quote(hit.citation_handle, "early thought"), first.version_handle)
    assert isinstance(again, WriteSuccess), again
    # What it quoted is gone with the write, so its support can't be known: the write's own check must not answer
    # from what the tool call read before the host kept it.
    assert again.source_chain_status is SourceChainStatus.UNRESOLVED
