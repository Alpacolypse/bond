"""The resolver: batched point lookups. Bond reads what an operation needs, in one batch per kind of lookup (and per
level of a support walk), and lists the workspace only to list, search or look across it. An async host's resolver
is read through blocking(resolver, loop), with Bond run off the loop."""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Mapping, Sequence

import pytest

from bond import Bond, Citation, CitationKind, Format, Ref, TextLocator, VersionLocator
from bond.host import AsyncResolver, Document, blocking
from bond.models import Content, VersionId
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

    def names(self) -> list[str]:
        self._count("names")
        return super().names()

    def documents(self, names: Sequence[str]) -> Mapping[str, Document]:
        self._count("documents", len(names))
        return super().documents(names)

    def contents(self, ids: Sequence[str]) -> Mapping[str, Content]:
        self._count("contents", len(ids))
        return super().contents(ids)

    def read(self, sha256s: Sequence[str]) -> Mapping[str, bytes]:
        self._count("read", len(sha256s))
        return super().read(sha256s)

    def manifests(self, versions: Sequence[VersionId]) -> Mapping[VersionId, bytes]:
        self._count("manifests", len(versions))
        return super().manifests(versions)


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


class Remote:
    """An async host: the in-memory one, each lookup awaited as a network call would be."""

    def __init__(self, inner: Versioned):
        self.inner = inner

    async def names(self) -> list[str]:
        await asyncio.sleep(0)
        return self.inner.names()

    async def documents(self, names: Sequence[str]) -> Mapping[str, Document]:
        await asyncio.sleep(0)
        return self.inner.documents(names)

    async def contents(self, ids: Sequence[str]) -> Mapping[str, Content]:
        await asyncio.sleep(0)
        return self.inner.contents(ids)

    async def read(self, sha256s: Sequence[str]) -> Mapping[str, bytes]:
        await asyncio.sleep(0)
        return self.inner.read(sha256s)

    async def manifests(self, versions: Sequence[VersionId]) -> Mapping[VersionId, bytes]:
        await asyncio.sleep(0)
        return self.inner.manifests(versions)


def test_an_async_host_is_read_from_a_thread_off_its_loop():
    asyncio.run(_async_host())


async def _async_host() -> None:
    inner = Versioned()
    sources(inner.bond(), 3)
    remote: AsyncResolver = Remote(inner)
    bond = Bond(blocking(remote, asyncio.get_running_loop()), inner.workspace, keep=inner.keep)
    hits = await asyncio.to_thread(bond.search, "Fact number 2")
    assert [h.documents for h in hits] == [["source 2"]]
    text, citations = quoting([inner.docs["source 1"].head.id])
    note = await asyncio.to_thread(bond.write_document, "note", text, citations, format=Format.MARKDOWN)
    assert (await asyncio.to_thread(bond.document, "note")).head == note.version


def test_bond_called_on_the_hosts_loop_says_to_run_it_off_the_loop():
    async def on_the_loop() -> None:
        inner = Versioned()
        bond = Bond(blocking(Remote(inner), asyncio.get_running_loop()), inner.workspace, keep=inner.keep)
        with pytest.raises(RuntimeError, match="asyncio.to_thread"):
            bond.find("anything")

    asyncio.run(on_the_loop())
