"""What Bond derives from a version's bytes, kept for every engine in the process.

A version's parse, and what search derives from it (its normalized text, kept on the parsed document), depends on
its bytes and format alone. Bytes are named by their sha256, so what one engine derived is right for every engine
and every workspace in the process, and never goes stale. Kept here, bounded by size, a host that opens an engine
per request starts warm instead of parsing every document again.

Only what is derived is kept, never the bytes' availability: Bond still asks the host for a version's bytes each
time an engine first needs it, and a version whose bytes the host no longer has (a file edited or deleted, content
removed for retention) is reported missing, whatever was derived from it before. Bond is never a second copy of the
system of record. Bytes are checked against their sha256 before anything is derived from them: a host that returns
the wrong bytes gets a version Bond reports as malformed, and nothing derived from them is kept for others.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Callable

from .formats import parse
from .ids import hash_bytes
from .models import Format
from .parsers import Malformed, ParsedDoc

DEFAULT_BUDGET = 64 * 2**20
"""Bytes of source content whose parses are kept, by default. What a parse holds in memory is a small multiple of
its source (its text, and once searched, its normalized text with a map back to the raw text)."""

Parsed = ParsedDoc | Malformed


class _Kept:
    """Parses by (sha256, format), least recently used first, bounded by the size of the bytes they came from."""

    def __init__(self, budget: int) -> None:
        self.budget = budget
        self._items: OrderedDict[tuple[str, Format], tuple[Parsed, int]] = OrderedDict()
        self._used = 0
        self._lock = threading.Lock()

    def get(self, key: tuple[str, Format]) -> Parsed | None:
        with self._lock:
            item = self._items.get(key)
            if item is None:
                return None
            self._items.move_to_end(key)
            return item[0]

    def put(self, key: tuple[str, Format], parsed: Parsed, size: int) -> None:
        with self._lock:
            if key in self._items:
                return
            self._items[key] = (parsed, size)
            self._used += size
            self._evict()

    def resize(self, budget: int) -> None:
        with self._lock:
            self.budget = budget
            self._evict()

    def _evict(self) -> None:
        while self._used > self.budget and self._items:
            _, (_, size) = self._items.popitem(last=False)
            self._used -= size

    def clear(self) -> None:
        with self._lock:
            self._items.clear()
            self._used = 0


_KEPT = _Kept(DEFAULT_BUDGET)


def parsed(content_hash: str, format: Format, read: Callable[[], bytes | None]) -> Parsed | None:
    """The parse of the version with these bytes and format, if the host still has them (read() gives them): kept
    from an earlier call in this process, or parsed now. None if the host doesn't have the bytes, whatever was kept.
    Bytes that don't hash to content_hash are malformed, and nothing derived from them is kept."""
    data = read()
    if data is None:
        return None
    key = (content_hash, format)
    if (found := _KEPT.get(key)) is not None:
        return found
    if hash_bytes(data) != content_hash:
        return Malformed("its bytes don't match its content hash")
    result = parse(format, data)
    _KEPT.put(key, result, len(data))
    return result


def set_budget(budget: int) -> None:
    """Keep the parses of up to budget bytes of source content (0 keeps none); the least recently used go first."""
    if budget < 0:
        raise ValueError("a budget is a number of bytes, 0 or more")
    _KEPT.resize(budget)


def clear() -> None:
    """Forget every kept parse."""
    _KEPT.clear()
