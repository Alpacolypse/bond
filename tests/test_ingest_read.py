from dataclasses import asdict

import pytest

from bond import (
    BondError,
    CitationKind,
    ContentRef,
    Format,
    IssueCode,
    UnknownVersionId,
    WholeVersionLocator,
    WriteError,
    inspection,
)
from conftest import FIXTURES, ingest, listed, local


def whole(version):
    return ContentRef(version, WholeVersionLocator())


async def test_read_returns_exact_content(bond):
    raw = "# Note\r\n\r\nCafé “quoted”﻿\n"
    ref = await ingest(bond, "note", raw.encode(), format=Format.MARKDOWN)
    assert await bond.read_text(whole(ref)) == raw
    assert await bond.read_bytes(ref) == raw.encode()
    assert (await inspection.get_version(bond, ref)).format is Format.MARKDOWN
    assert (await bond.resolve_version_id("note")) == ref
    # An ingested file is a version that is a source throughout.
    [c] = await bond.list_citations(ref)
    assert (c.kind, c.subject, c.evidence_refs) == (CitationKind.SOURCE, WholeVersionLocator(), [])


async def test_the_same_bytes_are_the_same_version_wherever_they_are_listed(bond):
    a = await ingest(bond, "policy", FIXTURES / "policy_ip112.md")
    b = await ingest(bond, "policy", (FIXTURES / "policy_ip112.md").read_bytes(), replace=True)
    c = await ingest(bond, "other name", str(FIXTURES / "policy_ip112.md"))
    assert a == b == c  # a folder's source is its sha256
    assert await inspection.list_document_names(bond, a) == ["other name", "policy"]
    assert len(await inspection.versions(bond)) == 1


async def test_ingesting_the_same_bytes_elsewhere_is_the_same_version(bond):
    first = await ingest(bond, "policy", FIXTURES / "policy_ip112.md")
    copy = await ingest(bond, "copy", FIXTURES / "policy_ip112.md")
    assert first == copy and await bond.verify_provenance(first) == []
    assert set(asdict(await listed(bond, "policy"))) == {"name", "title", "version_id", "format"}  # nothing about the file's path


async def test_format_inference(bond):
    async def fmt(r):
        return (await inspection.get_version(bond, r)).format

    assert await fmt(await ingest(bond, "fax", FIXTURES / "fax_case_001.pdf")) is Format.PDF
    assert await fmt(await ingest(bond, "pdf bytes", (FIXTURES / "fax_case_001.pdf").read_bytes())) is Format.PDF
    assert await fmt(await ingest(bond, "j", b'{"a": 1}')) is Format.JSON
    assert await fmt(await ingest(bond, "t", b"plain text")) is Format.MARKDOWN


async def test_adding_new_bytes_under_a_taken_name_must_say_it_replaces_it(bond):
    await ingest(bond, "note", b"draft one")
    with pytest.raises(BondError, match="already exists"):
        await ingest(bond, "note", b"draft two")
    v2 = await ingest(bond, "note", b"draft two", replace=True)
    assert (await bond.resolve_version_id("note")) == v2


async def test_a_pdf_has_no_text_of_its_own(bond):
    ref = await ingest(bond, "fax", FIXTURES / "fax_case_001.pdf")
    assert await bond.read_text(whole(ref)) is None
    assert await bond.read_bytes(ref) == (FIXTURES / "fax_case_001.pdf").read_bytes()


async def test_malformed_sources_are_rejected(bond):
    for name, data, fmt in [("dup", b'{"a": 1, "a": 2}', Format.JSON), ("bin", b"\xff\xfe", Format.MARKDOWN),
                            ("pdf", b"%PDF-1.4 truncated", None)]:
        with pytest.raises(WriteError) as e:
            await ingest(bond, name, data, format=fmt)
        assert e.value.codes == [IssueCode.INVALID_CONTENT]
    assert await inspection.versions(bond) == []


async def test_unknown_version(bond):
    with pytest.raises(UnknownVersionId):
        await bond.read_bytes("0" * 64)
    with pytest.raises(UnknownVersionId):
        await bond.list_citations("0" * 64)


async def test_store_persists_across_instances(tmp_path):

    b = local(tmp_path)
    ref = await ingest(b, "p", b"persist me")
    b = local(tmp_path)
    assert await b.read_text(whole(ref)) == "persist me"


async def test_ingest_takes_a_path_or_bytes(bond, tmp_path):
    table = tmp_path / "claims.csv"
    table.write_bytes(b"code,amount\nR300,1250.00\n")
    # A path's suffix names its format; bytes are sniffed, and tables are never sniffed, so name them.
    from_path = await ingest(bond, "claims", table)
    assert (await inspection.get_version(bond, from_path)).format is Format.CSV
    assert (await ingest(bond, "claims copy", table.read_bytes(), format=Format.CSV)) == from_path
    # A folder names a source by its bytes alone, so the same bytes are one version, read in the format they were
    # first listed in: a host whose refs are content hashes can't tell two formats of one file apart.
    assert (await ingest(bond, "as text", table.read_bytes())) == from_path
