"""A native immutable store plus Bond records is enough to reopen, verify and edit a workspace."""

from collections.abc import Mapping, Sequence
from dataclasses import replace
from unittest.mock import patch

import pytest

from bond import BondError, Citation, CitationKind, Format, Ref, TextLocator, VersionLocator, WriteError
from bond.artifacts import ArtifactChange, ArtifactHost, ArtifactIdentities, ArtifactRecord, Source
from bond.authoring import Tools, Written
from bond.ids import hash_bytes
from bond.models import Content, VersionId, Workspace

WS = Workspace("case", "Case", "2026-01-01")


class Store:
    def __init__(self):
        self.data: dict[str, bytes] = {}
        self.reads: list[list[str]] = []
        self.puts = 0

    async def read(self, refs: Sequence[str]) -> Mapping[str, bytes]:
        self.reads.append(list(refs))
        return {r: self.data[r] for r in refs if r in self.data}

    async def put(self, data: bytes, format: Format) -> str:
        self.puts += 1
        ref = "native:" + hash_bytes(data)
        self.data[ref] = data
        return ref


def sources(store: Store) -> list[Source]:
    store.data.update({"record:rev1": b"Six weeks of therapy.", "other:rev1": b"Other evidence."})
    return [Source("record", "record:rev1", Format.MARKDOWN), Source("other", "other:rev1", Format.MARKDOWN)]


async def note(host: ArtifactHost, document="note", base=None):
    bond = host.bond()
    [hit] = await bond.search("Six weeks", documents=["record"])
    return await bond.write_document(document, "Six weeks", [Citation(CitationKind.QUOTE, TextLocator(0, 9), [hit.ref])],
                                     base=base)


async def test_native_source_reads_are_lazy_and_batched():
    store = Store()
    host = ArtifactHost(WS, store, sources(store))
    assert await host.names() == ["record", "other"] and store.reads == []
    [doc] = (await host.documents(["record"])).values()
    assert store.reads == [["record:rev1"]]
    assert (await host.contents([doc.head.id]))[doc.head.id] == doc.head
    assert (await host.read([doc.head.sha256]))[doc.head.sha256] == b"Six weeks of therapy."
    assert store.reads == [["record:rev1"]]  # no inverse lookup scan after a named read


async def test_a_deferred_write_reopens_from_records_without_rehashing_other_sources():
    store = Store()
    selected = sources(store)
    host = ArtifactHost(WS, store, selected)
    result = await note(host)
    assert result.pending and result.advanced
    record = host.changes[0].record
    assert record.source_hashes == {"record:rev1": hash_bytes(store.data["record:rev1"])}
    assert ArtifactRecord.decode(record.encode()) == record
    store.reads.clear()
    reopened = ArtifactHost(WS, store, selected, [ArtifactRecord.decode(record.encode())])
    assert await reopened.bond().verify(result.version) == []
    assert "other:rev1" not in [r for batch in store.reads for r in batch]
    assert (await reopened.bond().check_support(Ref(result.version, VersionLocator()))).status.value == "supported"


async def test_agent_outcomes_say_the_filing_is_pending_and_edits_see_it():
    store = Store()
    host = ArtifactHost(WS, store, sources(store))
    tools = Tools(host.bond())
    [hit] = await tools.search("Six weeks", document="record")
    draft = f'<bond:cite kind="quote" from="{hit.handle}">Six weeks</bond:cite>'
    first = await tools.write("note", draft)
    assert isinstance(first, Written) and first.pending
    again = await tools.write("note", draft, first.base)
    assert isinstance(again, Written) and not again.advanced and again.pending
    assert len(host.changes) == 1
    assert (await tools.read("note")).text == "Six weeks"


async def test_publisher_checks_the_authoritative_base_and_failure_leaves_no_overlay():
    store = Store()
    selected = sources(store)
    journal: list[ArtifactRecord] = []

    async def publish(change: ArtifactChange):
        # A transactional store performs this check and append under its lock/transaction.
        if journal:
            raise WriteError([])
        journal.append(change.record)

    one = ArtifactHost(WS, store, selected, publish=publish)
    two = ArtifactHost(WS, store, selected, publish=publish)
    assert not (await note(one)).pending
    with pytest.raises(WriteError):
        await two.bond().write_document("note", "Different", [Citation(CitationKind.UNSOURCED, TextLocator(0, 9), [])])
    assert await two.bond().find("note") is None and two.changes == []
    assert len(journal) == 1


async def test_journal_order_resolves_concurrent_filings_and_outputs_never_become_sources():
    store = Store()
    selected = sources(store)
    one, two = ArtifactHost(WS, store, selected), ArtifactHost(WS, store, selected)
    first = await note(one)
    second = await two.bond().write_document("note", "Different", [Citation(CitationKind.UNSOURCED, TextLocator(0, 9), [])])
    records = [*one.records, *two.records]
    # A native artifact listing may include both outputs, even the one that lost filing.
    selected += [Source(r.content_ref, r.content_ref, Format.MARKDOWN) for r in records]
    replayed = ArtifactHost(WS, store, selected, records)
    assert replayed.lost == {"note": 1}
    assert (await replayed.bond().document("note")).head == first.version
    assert not await replayed.manifests([second.version])
    assert await replayed.names() == ["record", "other", "note"]


async def test_read_your_writes_stale_bases_retries_and_history():
    store = Store()
    host = ArtifactHost(WS, store, sources(store))
    first = await note(host)
    second = await host.bond().write_document("note", "Changed", [Citation(CitationKind.UNSOURCED, TextLocator(0, 7), [])],
                                              base=first.version)
    with pytest.raises(WriteError):
        await note(host, base=first.version)
    assert await host.bond().history("note") == [first.version, second.version]
    await host.bond().retitle("note", "Decision")
    reopened = ArtifactHost(WS, store, sources(store), host.records)
    assert (await reopened.bond().document("note")).title == "Decision"
    assert await reopened.bond().history("note") == [first.version, second.version]


async def test_record_bindings_do_not_grant_access_to_omitted_sources():
    store = Store()
    host = ArtifactHost(WS, store, sources(store))
    result = await note(host)
    record = host.records[0]
    isolated = ArtifactHost(WS, store, [], [record])
    store.reads.clear()
    issues = await isolated.bond().verify(result.version)
    assert issues
    assert "record:rev1" not in [r for batch in store.reads for r in batch]


async def test_schema_rejection_source_protection_and_dry_runs_store_nothing():
    store = Store()

    async def refuse(plan):
        raise WriteError([])

    host = ArtifactHost(WS, store, sources(store), validate_output=refuse)
    with pytest.raises(WriteError):
        await note(host)
    assert store.puts == 0 and host.changes == []
    bond = ArtifactHost(WS, store, sources(store)).bond()
    with pytest.raises(WriteError):
        await bond.ingest("record", b"Replacement", base=(await bond.document("record")).head)
    await bond.plan_write("draft", "Draft", [Citation(CitationKind.UNSOURCED, TextLocator(0, 5), [])])
    assert store.puts == 0


async def test_same_content_with_different_provenance_keeps_distinct_records():
    store = Store()
    host = ArtifactHost(WS, store, sources(store))
    first = await note(host)
    second = await host.bond().write_document("note", "Six weeks", [Citation(CitationKind.UNSOURCED, TextLocator(0, 9), [])],
                                              base=first.version)
    assert first.version != second.version
    assert host.records[0].content_ref == host.records[1].content_ref
    assert store.puts == 1 and not host.changes[1].new_content
    reopened = ArtifactHost(WS, store, sources(store), host.records)
    assert await reopened.bond().verify(first.version) == []
    assert await reopened.bond().verify(second.version) == []


async def test_missing_and_changed_native_content_are_reported():
    store = Store()
    selected = sources(store)
    host = ArtifactHost(WS, store, selected)
    result = await note(host)
    store.data["record:rev1"] = b"Tampered"
    reopened = ArtifactHost(WS, store, selected, records=host.records)
    assert await reopened.bond().verify(result.version)
    record = host.records[0]
    store.data.pop(record.content_ref)
    assert await ArtifactHost(WS, store, records=host.records).bond().verify(result.version)


async def test_native_failures_propagate_and_known_hashes_avoid_identity_reads():
    store = Store()
    selected = sources(store)
    selected = [replace(s, sha256=hash_bytes(store.data[s.ref])) for s in selected]
    host = ArtifactHost(WS, store, selected)
    await host.documents(["record", "other"])
    assert store.reads == []

    async def fail(refs: Sequence[str]) -> Mapping[str, bytes]:
        raise ConnectionError("unavailable")

    with patch.object(store, "read", fail), pytest.raises(ConnectionError):
        await host.bond().search("Six weeks")


def test_records_reject_disagreement_and_unknown_envelopes():
    with pytest.raises(BondError):
        ArtifactRecord("note", "ref", Content("a" * 64, Format.MARKDOWN, VersionId("b" * 64)), None)
    with pytest.raises(BondError):
        ArtifactRecord.decode(b'{"bond_artifact_record": 2}')
    with pytest.raises(ValueError):
        ArtifactHost(WS, Store(), [Source("same", "a", Format.JSON), Source("same", "b", Format.JSON)])


async def test_shared_identity_memo_preserves_warm_writes_without_granting_access():
    store = Store()
    selected = sources(store)
    memo = ArtifactIdentities()
    host = ArtifactHost(WS, store, selected, identities=memo)
    tools = Tools(host.bond())
    [hit] = await tools.search("Six weeks", document="record")
    draft = f'<bond:cite kind="quote" from="{hit.handle}">Six weeks</bond:cite>'
    assert isinstance(await tools.write("one", draft), Written)
    store.reads.clear()
    warm = ArtifactHost(WS, store, selected, host.records, identities=memo)
    assert isinstance(await Tools(warm.bond()).write("two", draft), Written)
    assert "other:rev1" not in [r for batch in store.reads for r in batch]
    hidden = ArtifactHost(WS, store, [], identities=memo)
    assert not await hidden.contents([hash_bytes(store.data["record:rev1"])])


def test_identity_memo_is_bounded_clearable_and_scoped_by_the_caller():
    memo = ArtifactIdentities(max_entries=1)
    memo.remember("one", "a")
    memo.remember("two", "b")
    assert memo.get("one") is None and memo.get("two") == "b"
    with pytest.raises(BondError):
        memo.remember("two", "changed")
    memo.clear()
    assert memo.get("two") is None
    assert ArtifactIdentities().get("two") is None
