"""Display coordinates across formats, versions and readable workspace boundaries."""

import json

import pytest

from bond import (
    ALLOW_UNCOVERED_CONTENT,
    ContentRef,
    Format,
    JsonLocator,
    PdfLocator,
    TableLocator,
    TextLocator,
    UnreadableVersion,
    VersionId,
    WholeVersionLocator,
    parse_cache,
)
from bond.locations import JsonLocation, PdfLocation, TableLocation, TextLocation, TextRange, WholeVersionLocation
from conftest import FIXTURES, Log, ingest


async def test_positions_resolve_in_the_exact_json_version_even_after_delisting():
    host = Log()
    bond = host.open_workspace()
    # A numeric key stays distinct from an index. Escapes and member order come from the stored JSON.
    data = json.dumps({"z": 42, "0": [{"a/b~": "😀x🦋y"}]}).encode()
    old = await ingest(bond, "note.json", data, format=Format.JSON)
    current = await ingest(bond, "note.json", b'{"z":42,"new":[{"field":"abcd"}]}', format=Format.JSON)
    host.listed = [current]
    loc = JsonLocator((1, 0, 0), (1, 3))
    before, after = ContentRef(old, loc), ContentRef(current, loc)
    root, member = ContentRef(old, JsonLocator()), ContentRef(old, JsonLocator((0,)))
    assert (await bond.resolve_locations([before]))[before] == JsonLocation(("0", 0, "a/b~"), TextRange(1, 3, "codepoint"))
    assert await bond.resolve_locations([before, after, root, member], offset_unit="utf16") == {
        before: JsonLocation(("0", 0, "a/b~"), TextRange(2, 5, "utf16")),
        after: JsonLocation(("new", 0, "field"), TextRange(1, 3, "utf16")),
        root: JsonLocation(()),
        member: JsonLocation(("z",)),
    }
    assert await bond.read_text(before) == "x🦋"


@pytest.mark.parametrize("fmt", [Format.MARKDOWN, Format.SRG])
async def test_whole_text_and_selections_use_the_requested_unit(log, fmt):
    text = "# 😀x🦋y"
    version = await ingest(log, "text", text.encode(), format=fmt)
    whole, x, tail = [ContentRef(version, loc) for loc in (WholeVersionLocator(), TextLocator(3, 4), TextLocator(4, 6))]
    assert await log.resolve_locations([whole, x, tail], offset_unit="utf16") == {
        whole: WholeVersionLocation(fmt, TextRange(0, 8, "utf16")),
        x: TextLocation(TextRange(4, 5, "utf16")),
        tail: TextLocation(TextRange(5, 8, "utf16")),
    }
    assert (await log.resolve_locations([x]))[x] == TextLocation(TextRange(3, 4, "codepoint"))


@pytest.mark.parametrize(("fmt", "sep"), [(Format.CSV, ","), (Format.TSV, "\t")])
async def test_table_ranges_are_relative_to_decoded_cells(log, fmt, sep):
    version = await ingest(log, "table", f'first{sep}"😀""x"\n'.encode(), format=fmt)
    row, col, cell, x = [
        ContentRef(version, loc) for loc in (
            TableLocator(row=0), TableLocator(column=1), TableLocator(0, 1), TableLocator(0, 1, (2, 3)),
        )
    ]
    assert await log.resolve_locations([row, col, cell, x], offset_unit="utf16") == {
        row: TableLocation(0, None), col: TableLocation(None, 1), cell: TableLocation(0, 1),
        x: TableLocation(0, 1, TextRange(3, 4, "utf16")),
    }


async def test_a_replaced_file_cannot_supply_coordinates_for_its_predecessor(bond):
    old = await ingest(bond, "file.md", b"one")
    current = await ingest(bond, "file.md", b"two", replace=True)
    before, after = (ContentRef(v, TextLocator(0, 3)) for v in (old, current))
    assert await bond.resolve_locations([before, after]) == {
        before: None, after: TextLocation(TextRange(0, 3, "codepoint")),
    }


async def test_preview_resolves_linked_pdf_and_reports_unavailable_versions():
    library = Log("books").open_workspace()
    pdf = await ingest(library, "book.pdf", FIXTURES / "fax_case_001.pdf", format=Format.PDF)
    writer = Log("notes").open_workspace([library])
    draft = await writer.prepare_version('{"a":1}', [], format=Format.JSON, policy=ALLOW_UNCOVERED_CONTENT)
    candidate = VersionId("pending")
    preview = await writer.preview(draft, candidate)
    box = (0.0, 0.1, 0.8, 1.0)
    region = ContentRef(pdf, PdfLocator(0, box))
    book = ContentRef(pdf, WholeVersionLocator())
    note = ContentRef(candidate, WholeVersionLocator())
    assert await preview.resolve_locations([region, book, note]) == {
        region: PdfLocation(0, box), book: WholeVersionLocation(Format.PDF), note: WholeVersionLocation(Format.JSON),
    }
    writer.set_readable_workspaces([])
    assert await preview.resolve_locations([region, note]) == {region: None, note: WholeVersionLocation(Format.JSON)}
    assert await writer.resolve_locations([note]) == {note: None}


async def test_many_ranges_use_one_batch_and_one_parse_lookup_per_version(log, monkeypatch):
    versions = [await ingest(log, str(i), ("😀a" * 100 + str(i)).encode(), format=Format.MARKDOWN) for i in range(3)]
    refs = [ContentRef(v, TextLocator(i, i + 1)) for i in range(200) for v in versions]
    reads, parses = [], []
    read = log.backend.read_contents
    parsed = parse_cache.parsed

    async def observe(ids):
        reads.append(list(ids))
        return await read(ids)

    def check(digest, fmt, data):
        parses.append(digest)
        return parsed(digest, fmt, data)

    monkeypatch.setattr(log.backend, "read_contents", observe)
    monkeypatch.setattr(parse_cache, "parsed", check)
    assert await log.resolve_locations([]) == {}
    locations = await log.resolve_locations(iter(refs + refs), offset_unit="utf16")
    assert list(locations) == refs
    assert locations[refs[-1]] == TextLocation(TextRange(299, 300, "utf16"))
    assert reads == [versions]
    assert len(parses) == len(set(parses)) == len(versions)


async def test_invalid_inputs_cannot_yield_plausible_coordinates(log):
    with pytest.raises(ValueError, match="offset_unit"):
        await log.resolve_locations([], offset_unit="bytes")
    version = await log.write_version("text", [], format=Format.MARKDOWN, policy=ALLOW_UNCOVERED_CONTENT)
    with pytest.raises(ValueError, match="past"):
        await log.resolve_locations([ContentRef(version, TextLocator(0, 10))])
    with pytest.raises(ValueError, match="not valid"):
        await log.resolve_locations([ContentRef(version, JsonLocator(()))])
    del log.backend.blobs[version]
    with pytest.raises(UnreadableVersion, match="missing"):
        await log.resolve_locations([ContentRef(version, WholeVersionLocator())])
