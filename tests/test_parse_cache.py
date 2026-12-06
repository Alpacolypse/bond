"""What Bond derives from bytes is kept for every engine in the process, and never outlives the host's bytes.

A version's parse, and the normalized text search derives from it, depend on its bytes alone: an engine opened
per request starts warm. But Bond asks the host for the bytes every time, so content the host no longer has is
missing whatever was derived from it, and bytes that don't match their hash are malformed and kept by no one.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import AbstractContextManager
from pathlib import Path
from unittest.mock import patch

import pytest

from bond import BondError, Format, VersionId, parse_cache
from bond.authoring import AuthoringTools, WriteSuccess
from bond.folder import FolderBackend
from bond.ids import hash_bytes
from bond.parsers import base as parser_base
from bond.parsers.base import Malformed

TEXT = b"# Policy\n\nA needed repair still not made after at least 6 weeks of written notice.\n"


@pytest.fixture(autouse=True)
def fresh() -> Iterator[None]:
    parse_cache.clear()
    yield
    parse_cache.set_budget(parse_cache.DEFAULT_BUDGET)
    parse_cache.clear()


def counting_parses() -> tuple[list[Format], AbstractContextManager[object]]:
    calls: list[Format] = []
    parse = parse_cache.parse

    def counted(format: Format, data: bytes) -> object:
        calls.append(format)
        return parse(format, data)

    return calls, patch.object(parse_cache, "parse", counted)


async def test_engines_opened_one_after_another_parse_a_version_once(tmp_path: Path):
    (tmp_path / "policy.md").write_bytes(TEXT)
    calls, counting = counting_parses()
    with counting:
        for _ in range(3):
            assert await AuthoringTools(FolderBackend(tmp_path).open_workspace()).search_text("written notice")
    assert calls == [Format.MARKDOWN]


async def test_engines_opened_one_after_another_read_a_manifest_once(tmp_path: Path):
    (tmp_path / "policy.md").write_bytes(TEXT)
    reads: list[str] = []
    from_manifest = parse_cache.from_manifest

    def counted(data: bytes, ref: VersionId) -> object:
        reads.append(ref)
        return from_manifest(data, ref)

    with patch.object(parse_cache, "from_manifest", counted):
        tools = AuthoringTools(FolderBackend(tmp_path).open_workspace())
        [hit] = await tools.search_text("written notice")
        out = await tools.write_document("note.md", f'<bond:cite kind="quote" from="{hit.citation_handle}">written notice</bond:cite>')
        assert isinstance(out, WriteSuccess), out
        for _ in range(3):  # each lists the note's citations, from its manifest
            again = AuthoringTools(FolderBackend(tmp_path).open_workspace())
            assert (await again.trace_provenance(out.version_handle)).spans
    assert len(reads) == 1, reads


def test_a_manifest_that_cant_be_read_is_refused_each_time_and_nothing_is_kept_for_it():
    for _ in range(2):
        with pytest.raises(BondError, match="not a manifest"):
            parse_cache.record(b"not json", VersionId("ref"))


def test_a_version_the_host_no_longer_has_is_missing_whatever_was_derived_from_it():
    sha = hash_bytes(TEXT)
    assert not isinstance(parse_cache.parsed(sha, Format.MARKDOWN, TEXT), Malformed)
    assert parse_cache.parsed(sha, Format.MARKDOWN, None) is None


def test_bytes_that_dont_match_their_hash_are_malformed_and_kept_by_no_one():
    sha = hash_bytes(TEXT)
    wrong = parse_cache.parsed(sha, Format.MARKDOWN, b"something else\n")
    assert isinstance(wrong, Malformed) and "content hash" in wrong.reason
    assert not isinstance(parse_cache.parsed(sha, Format.MARKDOWN, TEXT), Malformed)


def test_the_budget_bounds_what_is_kept_and_the_oldest_go_first():
    one, two = TEXT, TEXT.replace(b"6 weeks", b"8 weeks")
    parse_cache.set_budget(len(one))  # room for one of them
    calls, counting = counting_parses()
    with counting:
        parse_cache.parsed(hash_bytes(one), Format.MARKDOWN, one)
        parse_cache.parsed(hash_bytes(two), Format.MARKDOWN, two)  # the first makes way
        parse_cache.parsed(hash_bytes(two), Format.MARKDOWN, two)  # kept
        parse_cache.parsed(hash_bytes(one), Format.MARKDOWN, one)  # parsed again
    assert len(calls) == 3
    with pytest.raises(ValueError):
        parse_cache.set_budget(-1)


async def test_search_normalizes_a_documents_text_once(tmp_path: Path):
    (tmp_path / "policy.md").write_bytes(TEXT)
    texts: list[str] = []
    normalize = parser_base.normalize

    def counted(text: str, fold_case: bool = True) -> object:
        texts.append(text)
        return normalize(text, fold_case)

    with patch.object(parser_base, "normalize", counted):
        for phrase in ("written notice", "repair", "6 weeks"):
            assert await AuthoringTools(FolderBackend(tmp_path).open_workspace()).search_text(phrase)
    content = TEXT.decode()
    assert texts.count(content) == 1  # the document, once; each phrase is normalized as it's searched
    assert len(texts) == 4
