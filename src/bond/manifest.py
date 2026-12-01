"""The manifest: a version's record without its content, as a host keeps it beside the version's bytes.

A manifest holds its format number, a version's content hash, format and canonical citations, and the pin of every
version it cites: hashes, enums, positional locators and the host's refs, never text from a document. A version is
named by the ref its host keeps it under, so a manifest names no id of its own: it depends on the version alone,
and keeping one version twice gives the same bytes. Anyone can recompute every hash in it from the bytes it names
(bond.ids), so a manifest is checked, never trusted. docs/hosts.md specifies it.

A pin is what a ref named when it was cited: a source's content hash, or the sha256 of a written version's manifest,
which pins in turn everything that version cites. So a manifest commits to the whole chain beneath it, whatever the
host's refs are, and verify finds any ref that names something else now.

A source needs no manifest: its record follows from its bytes and format alone (source_record).
"""

from __future__ import annotations

import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from .ids import canonical, dumps, hash_bytes, supports
from .jsonvalue import JsonObject, JsonValue
from .locators import VersionLocator, locator_from_dict
from .models import (
    SELF,
    BondError,
    Citation,
    CitationKind,
    Format,
    Ref,
    StoredCitation,
    Version,
    VersionId,
)
from .parsers import Malformed, load_json

FORMAT = 3  # the manifest format this Bond writes and reads


@dataclass(frozen=True)
class Output:
    """A version Bond checked, for its host to keep: its bytes and format, its manifest, and what its writer said of
    where it goes.

    name and replaces are the writer's, passed on as given: Bond keeps no filing. A host that lists what is written
    under writers' names (bond.folder) uses them, and may refuse to put a version where it was asked; one that keeps
    every version as its own (an event log of artifacts) may ignore them."""

    data: bytes
    format: Format
    citations: tuple[Citation, ...]  # as written: supports inside the version are SelfRefs
    manifest: bytes  # what the host keeps beside the bytes, and gives back from Corpus.records
    name: str | None = None  # what the writer would call it
    replaces: VersionId | None = None  # the version the writer started from, if it changes one

    @property
    def content_hash(self) -> str:
        return hash_bytes(self.data)

    @property
    def digest(self) -> str:
        """The sha256 of the manifest: a content address for the whole version, which commits to its bytes, its
        citations and everything they rest on. A host whose refs are content addresses may use it as the ref."""
        return hash_bytes(self.manifest)


@dataclass(frozen=True)
class Record:
    """One version as Bond reads it: its row, its citations (supports inside it under its own ref), the pins of
    what it cites, and its own pin."""

    version: Version
    citations: list[StoredCitation]
    pins: Mapping[VersionId, str] = field(default_factory=dict)
    pin: str = ""  # what a citation of this version pins: its content hash (a source), or its manifest's sha256


def manifest(content_hash: str, format: Format, citations: Sequence[Citation], pins: Mapping[VersionId, str]) -> bytes:
    """A version's manifest: canonical JSON of its format number, content hash, format, citations and pins."""
    stored: list[JsonValue] = [
        {"id": cid, "kind": c.kind.value, "claim": c.claim.to_dict(),
         "supports": [[version, locator] for version, locator in supports(c)]}
        for cid, c in canonical(citations)
    ]
    value: JsonObject = {"bond_manifest": FORMAT, "content_hash": content_hash, "format": format.value,
                         "citations": stored, "pins": dict(sorted(pins.items()))}
    return dumps(value).encode()


def from_manifest(data: bytes, ref: VersionId) -> Record:
    """The record a manifest holds, of the version its host keeps under ref. Raises BondError for a manifest of a
    format this Bond doesn't read."""
    obj = _mapping(_load(data), "a manifest")
    if (number := obj.get("bond_manifest")) != FORMAT:
        raise BondError(f"a manifest of format {number!r}; this Bond reads format {FORMAT}")
    v = Version(ref, _text(obj, "content_hash"), Format(_text(obj, "format")))
    citations = []
    for raw in _items(obj.get("citations"), "citations"):
        c = _mapping(raw, "a citation")
        refs = []
        for pair in _items(c.get("supports"), "supports"):
            match pair:
                case [str(sv), Mapping() as locator]:
                    refs.append(Ref(ref if sv == SELF else VersionId(sv), locator_from_dict(locator)))
                case _:
                    raise BondError(f"a manifest holds {pair!r} where a support belongs; it is corrupt")
        citations.append(StoredCitation(
            id=_text(c, "id"), owner_version=ref, kind=CitationKind(_text(c, "kind")),
            claim=locator_from_dict(_mapping(c.get("claim"), "a locator")), supports=refs,
        ))
    pins = {VersionId(k): _pin(v) for k, v in _mapping(obj.get("pins"), "pins").items()}
    return Record(v, citations, pins, hash_bytes(data))


def source_record(ref: VersionId, content_hash: str, format: Format) -> Record:
    """The record of a source: its bytes (by their sha256) in its format, declared a source throughout. A host keeps
    nothing for a source but its bytes."""
    whole = [Citation(CitationKind.SOURCE, VersionLocator(), [])]
    [(cid, c)] = canonical(whole)
    return Record(Version(ref, content_hash, format),
                  [StoredCitation(cid, ref, c.kind, c.claim, [])], {}, content_hash)


def _pin(value: JsonValue) -> str:
    if not isinstance(value, str):
        raise BondError(f"a manifest holds {value!r} where a pin belongs; it is corrupt")
    return value


_last_time = datetime.min.replace(tzinfo=UTC)
_clock_lock = threading.Lock()


def now() -> str:
    """The time, as Bond records it (ISO 8601, UTC, microseconds), strictly later than the last call in this
    process, so things made in order by one process sort in that order."""
    global _last_time
    with _clock_lock:
        t = max(datetime.now(UTC), _last_time + timedelta(microseconds=1))
        _last_time = t
    return t.isoformat(timespec="microseconds")


def _load(data: bytes) -> JsonValue:
    loaded = load_json(data.decode("utf-8", errors="replace"))
    if isinstance(loaded, Malformed):
        raise BondError(f"{data[:60]!r} is not a manifest; it is corrupt")
    return loaded


def _text(obj: Mapping[str, JsonValue], field: str) -> str:
    value = obj.get(field)
    if not isinstance(value, str):
        raise BondError(f"a manifest holds {value!r} where text ({field}) belongs; it is corrupt")
    return value


def _mapping(value: JsonValue, what: str) -> Mapping[str, JsonValue]:
    if not isinstance(value, Mapping):
        raise BondError(f"a manifest holds {value!r} where {what} belongs; it is corrupt")
    return value


def _items(value: JsonValue, what: str) -> Sequence[JsonValue]:
    if not isinstance(value, Sequence) or isinstance(value, str):
        raise BondError(f"a manifest holds {value!r} where a list of {what} belongs; it is corrupt")
    return value
