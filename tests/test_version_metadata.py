from collections.abc import Sequence

import pytest

from bond import Bond, Citation, CitationKind, ContentRef, DraftRef, Format, SourceChainStatus, TextLocator
from bond.authoring import AuthoringTools
from bond.backend import VersionContent
from bond.inspection import Resolution, dependencies, get_version, resolve_citations
from bond.models import PreparedVersion, UnknownVersionId, UnreadableVersion, VersionId, VersionKind
from conftest import Log, ingest


class Classified(Log):
    def __init__(self):
        super().__init__()
        self.derived: set[VersionId] = set()
        self.hidden: set[VersionId] = set()
        self.lookups: list[tuple[str, Sequence[VersionId]]] = []

    async def save_version(self, prepared_version: PreparedVersion) -> VersionId:
        version = await super().save_version(prepared_version)
        self.derived.add(version)
        return version

    async def version_kinds(self, version_ids: Sequence[VersionId]):
        self.lookups.append(("kinds", version_ids))
        return {v: VersionKind.DERIVED if v in self.derived else VersionKind.SOURCE
                for v in version_ids if v in self.blobs and v not in self.hidden}

    async def read_manifests(self, version_ids: Sequence[VersionId]):
        self.lookups.append(("manifests", version_ids))
        return await super().read_manifests(version_ids)

    async def read_contents(self, version_ids: Sequence[VersionId]):
        self.lookups.append(("bytes", version_ids))
        return await super().read_contents(version_ids)


async def note(bond: Bond, *versions: VersionId) -> VersionId:
    first = TextLocator(0, 5)
    return await bond.write_version("alpha beta", [
        Citation(CitationKind.PARAPHRASE, first, [ContentRef(v, first) for v in versions]),
        Citation(CitationKind.PARAPHRASE, TextLocator(6, 10), [DraftRef(first)]),
    ], format=Format.MARKDOWN)


async def test_listing_uses_only_metadata_and_missing_manifest_never_becomes_a_source():
    host = Classified()
    bond = host.open_workspace()
    source = await ingest(bond, "alpha", b"alpha", format=Format.MARKDOWN)
    version = await note(bond, source)
    del host.stored[version]
    host.lookups.clear()
    assert [d.is_source for d in await AuthoringTools(bond).list_documents()] == [True, False]
    assert host.lookups == [("kinds", [source, version])]
    with pytest.raises(UnreadableVersion, match="manifest is missing"):
        await get_version(bond, version)
    assert host.lookups[-1] == ("manifests", [version])


async def test_omitted_version_does_not_fall_back_to_content():
    host = Classified()
    bond = host.open_workspace()
    source = await ingest(bond, "alpha", b"alpha", format=Format.MARKDOWN)
    host.hidden.add(source)
    host.lookups.clear()
    with pytest.raises(UnknownVersionId):
        await get_version(bond, source)
    assert host.lookups == [("kinds", [source])]
    with pytest.raises(UnreadableVersion, match="without a version kind"):
        await AuthoringTools(bond).list_documents()


async def test_resolve_in_batches_and_preserve_self_and_unreachable_evidence():
    host = Classified()
    originals = host.open_workspace()
    ids = [await ingest(originals, str(i), f"alpha {i}".encode(), format=Format.MARKDOWN) for i in range(3)]
    notes = Log("notes")
    linked = notes.open_workspace([originals])
    version = await note(linked, *ids)
    isolated = notes.open_workspace()
    pins = await dependencies(isolated, version)
    assert set(pins) == set(ids)
    assert all(pin.kind == VersionKind.SOURCE for pin in pins.values())
    external, internal = await resolve_citations(isolated, version)
    assert all(s.status == Resolution.UNREACHABLE and s.version is None for s in external.supports)
    assert internal.supports[0].pin is None
    assert internal.supports[0].version == await get_version(isolated, version)
    host.lookups.clear()
    external, _ = await resolve_citations(linked, version)
    assert [name for name, batch in host.lookups if set(batch) == set(ids)] == ["kinds", "bytes"]
    assert len(host.lookups) == 2
    assert {s.version.id for s in external.supports if s.version} == set(ids)
    host.blobs[ids[0]] = VersionContent(b"changed", Format.MARKDOWN)
    external, _ = await resolve_citations(linked, version)
    changed = next(s for s in external.supports if s.ref.version_id == ids[0])
    assert changed.status == Resolution.PIN_MISMATCH and changed.version is None
    assert changed.pin == pins[ids[0]]
    assert await dependencies(originals, ids[0]) == {}


async def test_retained_versions_resolve_with_authoritative_kinds_after_delisting():
    class Indexed(Classified):
        async def list_version_ids(self) -> list[VersionId]:
            return [v for v in self.blobs if v not in self.hidden]

    host = Indexed()
    bond = host.open_workspace()
    tools = AuthoringTools(bond)
    source = await ingest(bond, "alpha", b"alpha", format=Format.MARKDOWN)
    prior = await note(bond, source)
    handle = (await tools.read_document(prior[-12:])).version_handle
    current = await note(bond, prior)
    host.listed = [current]

    assert len(await tools.list_documents()) == 1
    assert (await tools.trace_provenance(handle)).status is SourceChainStatus.COMPLETE
    external, _ = await resolve_citations(bond, current)
    [support] = external.supports
    assert support.status is Resolution.RESOLVED
    assert support.version == await get_version(bond, prior)
    assert support.pin is not None and support.pin.kind is VersionKind.DERIVED

    del host.stored[prior]
    with pytest.raises(UnreadableVersion, match="manifest is missing"):
        await resolve_citations(bond, current)
