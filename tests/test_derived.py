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

from bond import Format, derived, parsers
from bond.authoring import AuthoringTools
from bond.folder import FolderBackend
from bond.ids import hash_bytes
from bond.parsers import Malformed

TEXT = b"# Policy\n\nA needed repair still not made after at least 6 weeks of written notice.\n"


@pytest.fixture(autouse=True)
def fresh() -> Iterator[None]:
    derived.clear()
    yield
    derived.set_budget(derived.DEFAULT_BUDGET)
    derived.clear()


def counting_parses() -> tuple[list[Format], AbstractContextManager[object]]:
    calls: list[Format] = []
    parse = derived.parse

    def counted(format: Format, data: bytes) -> object:
        calls.append(format)
        return parse(format, data)

    return calls, patch.object(derived, "parse", counted)


async def test_engines_opened_one_after_another_parse_a_version_once(tmp_path: Path):
    (tmp_path / "policy.md").write_bytes(TEXT)
    calls, counting = counting_parses()
    with counting:
        for _ in range(3):
            assert await AuthoringTools(FolderBackend(tmp_path).open_workspace()).search_text("written notice")
    assert calls == [Format.MARKDOWN]


def test_a_version_the_host_no_longer_has_is_missing_whatever_was_derived_from_it():
    sha = hash_bytes(TEXT)
    assert not isinstance(derived.parsed(sha, Format.MARKDOWN, TEXT), Malformed)
    assert derived.parsed(sha, Format.MARKDOWN, None) is None


def test_bytes_that_dont_match_their_hash_are_malformed_and_kept_by_no_one():
    sha = hash_bytes(TEXT)
    wrong = derived.parsed(sha, Format.MARKDOWN, b"something else\n")
    assert isinstance(wrong, Malformed) and "content hash" in wrong.reason
    assert not isinstance(derived.parsed(sha, Format.MARKDOWN, TEXT), Malformed)


def test_the_budget_bounds_what_is_kept_and_the_oldest_go_first():
    one, two = TEXT, TEXT.replace(b"6 weeks", b"8 weeks")
    derived.set_budget(len(one))  # room for one of them
    calls, counting = counting_parses()
    with counting:
        derived.parsed(hash_bytes(one), Format.MARKDOWN, one)
        derived.parsed(hash_bytes(two), Format.MARKDOWN, two)  # the first makes way
        derived.parsed(hash_bytes(two), Format.MARKDOWN, two)  # kept
        derived.parsed(hash_bytes(one), Format.MARKDOWN, one)  # parsed again
    assert len(calls) == 3
    with pytest.raises(ValueError):
        derived.set_budget(-1)


async def test_search_normalizes_a_documents_text_once(tmp_path: Path):
    (tmp_path / "policy.md").write_bytes(TEXT)
    texts: list[str] = []
    normalize = parsers.normalize

    def counted(text: str, fold_case: bool = True) -> object:
        texts.append(text)
        return normalize(text, fold_case)

    with patch.object(parsers, "normalize", counted):
        for phrase in ("written notice", "repair", "6 weeks"):
            assert await AuthoringTools(FolderBackend(tmp_path).open_workspace()).search_text(phrase)
    content = TEXT.decode()
    assert texts.count(content) == 1  # the document, once; each phrase is normalized as it's searched
    assert len(texts) == 4
