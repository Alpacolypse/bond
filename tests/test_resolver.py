"""The resolver: batched point lookups, awaited. Bond reads what an operation needs, in one batch per kind of lookup
(and per level of a support walk), and lists the workspace only to list, search or look across it."""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Mapping, Sequence

from bond import Citation, CitationKind, Format, Ref, TextLocator, VersionLocator, api
from bond.authoring import Tools, Written
from bond.host import Document
from bond.models import Content, VersionId
from bond.sync import Bond
from conftest import Versioned


class Counting(Versioned):
    """A host that counts each lookup Bond makes of it, and how many ids each asked for."""

    def __init__(self) -> None:
        super().__init__()
        self.calls: Counter[str] = Counter()
        self.asked: Counter[str] = Counter()

    def _count(self, method: str, n: int = 0) -> None:
        self.calls[method] += 1
        self.asked[method] += n

    async def names(self) -> list[str]:
        self._count("names")
        return await super().names()

    async def documents(self, names: Sequence[str]) -> Mapping[str, Document]:
        self._count("documents", len(names))
        return await super().documents(names)

    async def contents(self, ids: Sequence[str]) -> Mapping[str, Content]:
        self._count("contents", len(ids))
        return await super().contents(ids)

    async def read(self, sha256s: Sequence[str]) -> Mapping[str, bytes]:
        self._count("read", len(sha256s))
        return await super().read(sha256s)

    async def manifests(self, versions: Sequence[VersionId]) -> Mapping[VersionId, bytes]:
        self._count("manifests", len(versions))
        return await super().manifests(versions)


def sources(bond: Bond, n: int) -> list[VersionId]:
    return [bond.ingest(f"source {i}", f"Fact number {i}.\n".encode(), format=Format.MARKDOWN).version
            for i in range(n)]


def quoting(versions: Sequence[VersionId]) -> tuple[str, list[Citation]]:
    """A note quoting each version's first word, one line each."""
    text, cited, at = "", [], 0
    for v in versions:
        line = "Fact\n"
        cited.append(Citation(CitationKind.QUOTE, TextLocator(at, at + 4), [Ref(v, TextLocator(0, 4))]))
        text, at = text + line, at + len(line)
    return text, cited


def test_a_write_reads_what_it_cites_in_one_batch():
    host = Counting()
    bond = host.bond()
    cited = sources(bond, 20)
    text, citations = quoting(cited)
    host.calls.clear()
    host.asked.clear()
    bond.write_document("note", text, citations, format=Format.MARKDOWN)
    assert host.calls["manifests"] <= 2 and host.calls["contents"] <= 2 and host.calls["read"] == 1, host.calls
    assert host.asked["read"] == 20  # the twenty sources' bytes, together, and no others
    # Which documents hold a cited version (to warn if it was superseded) is the one question that lists them: by
    # name, never by their bytes.
    assert host.calls["names"] <= 1


def test_a_support_walk_reads_one_batch_per_level():
    host = Counting()
    bond = host.bond()
    level = sources(bond, 10)
    for depth in range(3):  # three levels of notes, each quoting the one below
        text, citations = quoting(level)
        level = [bond.write_document(f"note {depth}", text, citations, format=Format.MARKDOWN).version]
    host.calls.clear()
    report = bond.check_support(Ref(level[0], VersionLocator()))
    assert report.status.value == "supported", report
    assert host.calls["names"] == 0
    assert host.calls["read"] <= 5, host.calls  # one per level, not one per version


def test_reading_one_document_asks_for_it_by_name():
    host = Counting()
    bond = host.bond()
    sources(bond, 5)
    host.calls.clear()
    assert bond.document("source 3").head is not None
    assert host.calls == Counter({"documents": 1})


def test_an_async_caller_awaits_bond_on_its_own_loop():
    host = Versioned()
    sources(host.bond(), 3)

    async def on_the_loop() -> None:
        bond = api.Bond(host, host.workspace, keep=host.keep)
        hits = await bond.search("Fact number 2")
        assert [h.documents for h in hits] == [["source 2"]]
        tools = Tools(bond)
        [hit] = await tools.search("Fact number 1")
        out = await tools.write("note", f'<bond:cite kind="quote" from="{hit.handle}">Fact number 1</bond:cite>')
        assert isinstance(out, Written), out
        # Two operations at once, each reading in its own view.
        one, two = await asyncio.gather(bond.document("note"), bond.search("Fact number 0"))
        assert one.head and [h.documents for h in two] == [["source 0"]]

    asyncio.run(on_the_loop())
