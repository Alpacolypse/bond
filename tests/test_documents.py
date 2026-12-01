"""Names: what a host lists under which name is the host's. Bond keeps no filing; a folder files writes itself, by
path, and refuses one that would replace a file the writer didn't start from."""

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from bond import (
    Citation,
    CitationKind,
    ContentRef,
    Format,
    UnknownDocumentName,
    UnknownVersionId,
    WholeVersionLocator,
    WriteError,
    inspection,
)
from bond import IssueCode as E
from conftest import folder, ingest, listed


def source():
    return [Citation(CitationKind.SOURCE, WholeVersionLocator(), [])]


async def test_a_folder_files_a_write_under_its_name_and_replaces_it_from_its_base(bond):
    v1 = await bond.write_version(b"One.", source(), format=Format.MARKDOWN, document_name="note")
    first = await listed(bond, "note")
    assert first.name == "note" and first.version_id == v1 and first.format is Format.MARKDOWN
    v2 = await bond.write_version(b"Two.", source(), format=Format.MARKDOWN, base_version_id=v1, document_name="note")
    assert (await bond.resolve_version_id("note")) == v2
    assert (folder(bond).root / "note").read_bytes() == b"Two."
    # The folder keeps no old bytes: what was listed before can no longer be read.
    assert not await inspection.readable(bond, v1)


async def test_a_folder_refuses_to_replace_what_the_writer_didnt_start_from(bond):
    v1 = await bond.write_version(b"One.", source(), format=Format.MARKDOWN, document_name="note")
    with pytest.raises(WriteError) as e:
        await bond.write_version(b"Two.", source(), format=Format.MARKDOWN, document_name="note")
    assert e.value.codes == [E.NAME_TAKEN]
    with pytest.raises(WriteError) as e:
        await bond.write_version(b"Two.", source(), format=Format.MARKDOWN, base_version_id=v1, document_name="missing")
    assert e.value.codes == [E.STALE_BASE]

    # Two writers start from v1; the second one to write is stale, and the file holds the first.
    a = await bond.write_version(b"A.", source(), format=Format.MARKDOWN, base_version_id=v1, document_name="note")
    with pytest.raises(WriteError) as e:
        await bond.write_version(b"B.", source(), format=Format.MARKDOWN, base_version_id=v1, document_name="note")
    assert e.value.codes == [E.STALE_BASE]
    assert (await bond.resolve_version_id("note")) == a


async def test_a_check_reports_the_hosts_issues_with_bonds_own(bond):
    # A folder checks where a write goes (bond.backend.WriteValidator), so a check, and a dry run, sees what put would refuse.
    await bond.write_version(b"One.", source(), format=Format.MARKDOWN, document_name="note")
    with pytest.raises(WriteError) as e:
        await bond.prepare_version(b"Uncited claim.", [], format=Format.MARKDOWN, document_name="note")
    assert sorted(c.value for c in e.value.codes) == ["name_taken", "uncovered_claim"]
    with pytest.raises(WriteError) as e:
        await bond.write_version(b"One.", source(), format=Format.MARKDOWN, document_name="  ")
    assert E.INVALID_NAME in e.value.codes
    # A folder keeps every write in a file, so it needs a name.
    with pytest.raises(WriteError) as e:
        await bond.prepare_version(b"One.", source(), format=Format.MARKDOWN)
    assert e.value.codes == [E.INVALID_NAME]


async def test_a_retried_write_is_a_no_op(bond):
    v1 = await bond.write_version(b"One.", source(), format=Format.MARKDOWN, document_name="note")
    v2 = await bond.write_version(b"Two.", source(), format=Format.MARKDOWN, base_version_id=v1, document_name="note")
    retry = await bond.write_version(b"Two.", source(), format=Format.MARKDOWN, base_version_id=v1, document_name="note")
    assert retry == v2


async def test_writers_racing_from_one_base_put_exactly_one_version(bond):
    # Each writer's checks pass; the folder's put admits the first, and refuses the rest.
    v1 = await bond.write_version(b"One.", source(), format=Format.MARKDOWN, document_name="note")
    writers = 8
    start = threading.Barrier(writers)

    async def write_version(i: int) -> WriteError | None:
        start.wait()
        try:
            await bond.write_version(f"Writer {i}.".encode(), source(), format=Format.MARKDOWN, base_version_id=v1, document_name="note")
        except WriteError as e:  # what a refused write raises: this test counts them
            return e
        return None

    with ThreadPoolExecutor(writers) as pool:
        outcomes = list(pool.map(lambda i: asyncio.run(write_version(i)), range(writers)))
    refusals = [e for e in outcomes if e is not None]
    assert len(refusals) == writers - 1 and all(e.codes == [E.STALE_BASE] for e in refusals)
    assert [d.name for d in await bond.list_documents()] == ["note"]


async def test_one_version_can_be_listed_under_many_names(bond):
    fax = await ingest(bond, "case_002/fax.md", b"Fax text.")
    again = await ingest(bond, "case_007/fax.md", b"Fax text.")
    assert again == fax
    assert await inspection.list_document_names(bond, fax) == ["case_002/fax.md", "case_007/fax.md"]


async def test_a_title_is_the_hosts(bond):
    await ingest(bond, "policy.md", b"A policy.")
    assert (await listed(bond, "policy.md")).title is None
    folder(bond).retitle("policy.md", "Policy")
    assert (await listed(bond, "policy.md")).title == "Policy"


async def test_search_reads_what_the_host_lists(bond):
    v1 = await ingest(bond, "policy.md", b"Six weeks of notice.")
    v2 = await ingest(bond, "policy.md", b"Eight weeks of notice.", replace=True)
    await ingest(bond, "other.md", b"Notice is optional.")
    assert [h.content_ref.version_id for h in await bond.search_text("weeks of notice")] == [v2]
    # A version the host no longer has (a folder keeps no old bytes) is gone.
    with pytest.raises(UnknownVersionId):
        await bond.search_text("weeks of notice", within=ContentRef(v1, WholeVersionLocator()))
    assert [h.document_names for h in await bond.search_text("notice", document_names=["other.md"])] == [["other.md"]]
    with pytest.raises(UnknownDocumentName):
        await bond.search_text("notice", document_names=["missing"])
