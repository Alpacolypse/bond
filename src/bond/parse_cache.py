"""What Bond derives from a version's bytes and from its manifest, kept for every engine in the process.

A version's parse, and what search derives from it (its normalized text, kept on the parsed document), depends on
its bytes and format alone. Bytes are named by their sha256, so what one engine derived is right for every engine
and every workspace in the process, and never goes stale. Kept here, bounded by size, a host that opens an engine
per request starts warm instead of parsing every document again. The record a manifest holds is kept the same way,
by the manifest's sha256 and the ref it is kept under: a manifest holds no document text, and reading one with
thousands of citations costs as much as parsing its document.

Only what is derived is kept, never the bytes' availability: Bond still asks the host for a version's bytes each
time an engine first needs it, and a version whose bytes the host no longer has (a file edited or deleted, content
removed for retention) is reported missing, whatever was derived from it before. Bond is never a second copy of the
system of record. Bytes are checked against their sha256 before anything is derived from them: a host that returns
the wrong bytes gets a version Bond reports as malformed, and nothing derived from them is kept for others.
"""

from __future__ import annotations

import threading
from collections import OrderedDict

from .formats import parse
from .ids import hash_bytes
from .manifest import from_manifest
from .models import Format, VersionId, VersionRecord
from .parsers.base import Malformed, ParsedDoc

DEFAULT_BUDGET = 64 * 2**20
"""Bytes of source content whose parses are kept, by default, and bytes of manifests whose records are. What a parse
holds in memory is a small multiple of its source (its text, and once searched, its normalized text with a map back
to the raw text); a record, of its manifest."""

Parsed = ParsedDoc | Malformed


class _Kept[K, V]:
    """What was derived from bytes, by key, least recently used first, bounded by the size of those bytes."""

    def __init__(self, budget: int) -> None:
        self.budget = budget
        self._items: OrderedDict[K, tuple[V, int]] = OrderedDict()
        self._used = 0
        self._lock = threading.Lock()

    def get(self, key: K) -> V | None:
        with self._lock:
            item = self._items.get(key)
            if item is None:
                return None
            self._items.move_to_end(key)
            return item[0]

    def put(self, key: K, derived: V, size: int) -> None:
        with self._lock:
            if key in self._items:
                return
            self._items[key] = (derived, size)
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


_PARSES = _Kept[tuple[str, Format], Parsed](DEFAULT_BUDGET)  # by the bytes' sha256 and their format
_RECORDS = _Kept[tuple[str, VersionId], VersionRecord](DEFAULT_BUDGET)  # by the manifest's sha256 and its ref


def parsed(content_hash: str, format: Format, data: bytes | None) -> Parsed | None:
    """The parse of the version with these bytes and format, if the host still has them (data, as it gave them):
    kept from an earlier call in this process, or parsed now. None if the host doesn't have the bytes, whatever was
    kept. Bytes that don't hash to content_hash are malformed, and nothing derived from them is kept."""
    if data is None:
        return None
    key = (content_hash, format)
    if (found := _PARSES.get(key)) is not None:
        return found
    if hash_bytes(data) != content_hash:
        return Malformed("its bytes don't match its content hash")
    result = parse(format, data)
    _PARSES.put(key, result, len(data))
    return result


def record(manifest: bytes, version: VersionId) -> VersionRecord:
    """The record a manifest holds of the version its host keeps under this ref (manifest.from_manifest): kept from
    an earlier call in this process, or read now. The host is still asked for the manifest each time; only reading it
    is saved. Raises BondError as from_manifest does, and keeps nothing for a manifest it can't read."""
    key = (hash_bytes(manifest), version)
    if (found := _RECORDS.get(key)) is not None:
        return found
    result = from_manifest(manifest, version)
    _RECORDS.put(key, result, len(manifest))
    return result


def set_budget(budget: int) -> None:
    """Keep the parses of up to budget bytes of source content, and the records of up to budget bytes of manifests
    (0 keeps none); the least recently used go first."""
    if budget < 0:
        raise ValueError("a budget is a number of bytes, 0 or more")
    _PARSES.resize(budget)
    _RECORDS.resize(budget)


def clear() -> None:
    """Forget every kept parse and record."""
    _PARSES.clear()
    _RECORDS.clear()
