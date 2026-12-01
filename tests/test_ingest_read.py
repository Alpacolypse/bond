import pytest

from bond import BondError, CitationKind, Format, IssueCode, Ref, UnknownVersion, VersionLocator, WriteError, details
from conftest import FIXTURES, ingest, local


def whole(version):
    return Ref(version, VersionLocator())


async def test_read_returns_exact_content(bond):
    raw = "# Note\r\n\r\nCafé “quoted”﻿\n"
    ref = await ingest(bond, "note", raw.encode(), format=Format.MARKDOWN)
    assert await bond.text(whole(ref.version)) == raw
    assert await bond.blob(ref.version) == raw.encode()
    assert (await details.version(bond, ref.version)).format is Format.MARKDOWN
    assert (await bond.document("note")).ref == ref.version
    # An ingested file is a version that is a source throughout.
    [c] = await bond.citations(ref.version)
    assert (c.kind, c.claim, c.supports) == (CitationKind.SOURCE, VersionLocator(), [])


async def test_the_same_bytes_are_the_same_version_wherever_they_are_listed(bond):
    a = await ingest(bond, "policy", FIXTURES / "policy_ip112.md")
    b = await ingest(bond, "policy", (FIXTURES / "policy_ip112.md").read_bytes(), replace=True)
    c = await ingest(bond, "other name", str(FIXTURES / "policy_ip112.md"))
    assert a.version == b.version == c.version  # a folder's source is its sha256
    assert await details.names(bond, a.version) == ["other name", "policy"]
    assert len(await details.versions(bond)) == 1


async def test_ingesting_the_same_bytes_elsewhere_is_the_same_version(bond):
    first = await ingest(bond, "policy", FIXTURES / "policy_ip112.md")
    copy = await ingest(bond, "copy", FIXTURES / "policy_ip112.md")
    assert first.version == copy.version and await bond.verify(first.version) == []
    assert set((await bond.document("policy")).to_dict()) == {"name", "title", "ref", "format"}  # nothing about the file's path


async def test_format_inference(bond):
    async def fmt(r):
        return (await details.version(bond, r.version)).format

    assert await fmt(await ingest(bond, "fax", FIXTURES / "fax_case_001.pdf")) is Format.PDF
    assert await fmt(await ingest(bond, "pdf bytes", (FIXTURES / "fax_case_001.pdf").read_bytes())) is Format.PDF
    assert await fmt(await ingest(bond, "j", b'{"a": 1}')) is Format.JSON
    assert await fmt(await ingest(bond, "t", b"plain text")) is Format.MARKDOWN


async def test_adding_new_bytes_under_a_taken_name_must_say_it_replaces_it(bond):
    await ingest(bond, "note", b"draft one")
    with pytest.raises(BondError, match="already exists"):
        await ingest(bond, "note", b"draft two")
    v2 = await ingest(bond, "note", b"draft two", replace=True)
    assert (await bond.document("note")).ref == v2.version


async def test_a_pdf_has_no_text_of_its_own(bond):
    ref = await ingest(bond, "fax", FIXTURES / "fax_case_001.pdf")
    assert await bond.text(whole(ref.version)) is None
    assert await bond.blob(ref.version) == (FIXTURES / "fax_case_001.pdf").read_bytes()


async def test_malformed_sources_are_rejected(bond):
    for name, data, fmt in [("dup", b'{"a": 1, "a": 2}', Format.JSON), ("bin", b"\xff\xfe", Format.MARKDOWN),
                            ("pdf", b"%PDF-1.4 truncated", None)]:
        with pytest.raises(WriteError) as e:
            await ingest(bond, name, data, format=fmt)
        assert e.value.codes == [IssueCode.INVALID_CONTENT]
    assert await details.versions(bond) == []


async def test_unknown_version(bond):
    with pytest.raises(UnknownVersion):
        await bond.blob("0" * 64)
    with pytest.raises(UnknownVersion):
        await bond.citations("0" * 64)


async def test_store_persists_across_instances(tmp_path):

    b = local(tmp_path)
    ref = await ingest(b, "p", b"persist me")
    b = local(tmp_path)
    assert await b.text(whole(ref.version)) == "persist me"


async def test_ingest_takes_a_path_or_bytes(bond, tmp_path):
    table = tmp_path / "claims.csv"
    table.write_bytes(b"code,amount\nR300,1250.00\n")
    # A path's suffix names its format; bytes are sniffed, and tables are never sniffed, so name them.
    from_path = await ingest(bond, "claims", table)
    assert (await details.version(bond, from_path.version)).format is Format.CSV
    assert (await ingest(bond, "claims copy", table.read_bytes(), format=Format.CSV)).version == from_path.version
    # A folder names a source by its bytes alone, so the same bytes are one version, read in the format they were
    # first listed in: a host whose refs are content hashes can't tell two formats of one file apart.
    assert (await ingest(bond, "as text", table.read_bytes())).version == from_path.version
