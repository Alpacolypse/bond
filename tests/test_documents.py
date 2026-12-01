"""Names: what a host lists under which name is the host's. Bond keeps no filing; a folder files writes itself, by
path, and refuses one that would replace a file the writer didn't start from."""

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from bond import (
    Citation,
    CitationKind,
    Format,
    Ref,
    UnknownDocument,
    UnknownVersion,
    VersionLocator,
    WriteError,
    details,
)
from bond import IssueCode as E
from conftest import folder, ingest


def source():
    return [Citation(CitationKind.SOURCE, VersionLocator(), [])]


async def test_a_folder_files_a_write_under_its_name_and_replaces_it_from_its_base(bond):
    v1 = await bond.write_document("note", b"One.", source(), format=Format.MARKDOWN)
    first = await bond.document("note")
    assert first.name == "note" and first.ref == v1.version and first.format is Format.MARKDOWN
    v2 = await bond.write_document("note", b"Two.", source(), format=Format.MARKDOWN, replaces=v1.version)
    assert (await bond.document("note")).ref == v2.version
    assert (folder(bond).root / "note").read_bytes() == b"Two."
    # The folder keeps no old bytes: what was listed before can no longer be read.
    assert not await details.readable(bond, v1.version)


async def test_a_folder_refuses_to_replace_what_the_writer_didnt_start_from(bond):
    v1 = await bond.write_document("note", b"One.", source(), format=Format.MARKDOWN)
    with pytest.raises(WriteError) as e:
        await bond.write_document("note", b"Two.", source(), format=Format.MARKDOWN)
    assert e.value.codes == [E.DOCUMENT_EXISTS]
    with pytest.raises(WriteError) as e:
        await bond.write_document("missing", b"Two.", source(), format=Format.MARKDOWN, replaces=v1.version)
    assert e.value.codes == [E.STALE_BASE]

    # Two writers start from v1; the second one to write is stale, and the file holds the first.
    a = await bond.write_document("note", b"A.", source(), format=Format.MARKDOWN, replaces=v1.version)
    with pytest.raises(WriteError) as e:
        await bond.write_document("note", b"B.", source(), format=Format.MARKDOWN, replaces=v1.version)
    assert e.value.codes == [E.STALE_BASE]
    assert (await bond.document("note")).ref == a.version


async def test_bond_checks_no_name_but_a_blank_one(bond):
    # Bond's checks know nothing of what a name holds: planning finds only the content's issues.
    await bond.write_document("note", b"One.", source(), format=Format.MARKDOWN)
    with pytest.raises(WriteError) as e:
        await bond.plan_write("note", b"Uncited claim.", [], format=Format.MARKDOWN)
    assert e.value.codes == [E.UNCOVERED_CLAIM]
    with pytest.raises(WriteError) as e:
        await bond.write_document("  ", b"One.", source(), format=Format.MARKDOWN)
    assert e.value.codes == [E.INVALID_NAME]
    # A folder keeps every write in a file, so it needs a name.
    with pytest.raises(WriteError) as e:
        await bond.write_document(None, b"One.", source(), format=Format.MARKDOWN)
    assert e.value.codes == [E.INVALID_NAME]


async def test_a_retried_write_is_a_no_op(bond):
    v1 = await bond.write_document("note", b"One.", source(), format=Format.MARKDOWN)
    v2 = await bond.write_document("note", b"Two.", source(), format=Format.MARKDOWN, replaces=v1.version)
    retry = await bond.write_document("note", b"Two.", source(), format=Format.MARKDOWN, replaces=v1.version)
    assert retry.version == v2.version


async def test_writers_racing_from_one_base_put_exactly_one_version(bond):
    # Each writer's checks pass; the folder's put admits the first, and refuses the rest.
    v1 = await bond.write_document("note", b"One.", source(), format=Format.MARKDOWN)
    writers = 8
    start = threading.Barrier(writers)

    async def write(i: int) -> WriteError | None:
        start.wait()
        try:
            await bond.write_document("note", f"Writer {i}.".encode(), source(), format=Format.MARKDOWN,
                                      replaces=v1.version)
        except WriteError as e:  # what a refused write raises: this test counts them
            return e
        return None

    with ThreadPoolExecutor(writers) as pool:
        outcomes = list(pool.map(lambda i: asyncio.run(write(i)), range(writers)))
    refusals = [e for e in outcomes if e is not None]
    assert len(refusals) == writers - 1 and all(e.codes == [E.STALE_BASE] for e in refusals)
    assert [d.name for d in await bond.documents()] == ["note"]


async def test_one_version_can_be_listed_under_many_names(bond):
    fax = await ingest(bond, "case_002/fax.md", b"Fax text.")
    again = await ingest(bond, "case_007/fax.md", b"Fax text.")
    assert again.version == fax.version
    assert await details.names(bond, fax.version) == ["case_002/fax.md", "case_007/fax.md"]


async def test_a_title_is_the_hosts(bond):
    await ingest(bond, "policy.md", b"A policy.")
    assert (await bond.document("policy.md")).title is None
    folder(bond).retitle("policy.md", "Policy")
    assert (await bond.document("policy.md")).title == "Policy"


async def test_search_reads_what_the_host_lists(bond):
    v1 = await ingest(bond, "policy.md", b"Six weeks of notice.")
    v2 = await ingest(bond, "policy.md", b"Eight weeks of notice.", replace=True)
    await ingest(bond, "other.md", b"Notice is optional.")
    assert [h.ref.version for h in await bond.search("weeks of notice")] == [v2.version]
    # A version the host no longer has (a folder keeps no old bytes) is gone.
    with pytest.raises(UnknownVersion):
        await bond.search("weeks of notice", within=Ref(v1.version, VersionLocator()))
    assert [h.documents for h in await bond.search("notice", documents=["other.md"])] == [["other.md"]]
    with pytest.raises(UnknownDocument):
        await bond.search("notice", documents=["missing"])
