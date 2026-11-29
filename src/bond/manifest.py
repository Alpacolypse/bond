"""The manifest: a version's record without its content, as a host keeps it beside the version's bytes.

A manifest holds its format number, a version's id, content hash, format and canonical citations: hashes, enums,
positional locators and producer ids, never text from a document. It depends on the version alone, so keeping one
version twice gives the same bytes; when it was kept is the host's to say. Anyone can recompute every id from a
manifest and the bytes it names (bond.ids), so a manifest is checked, never trusted. docs/hosts.md specifies it.

A source needs no manifest kept for it: its only citation declares it a source throughout, so its record follows
from its bytes and format alone (source_record).
"""

from __future__ import annotations

import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from .ids import canonical, dumps, hash_bytes, supports, version_id
from .jsonvalue import JsonObject, JsonValue
from .locators import VersionLocator, locator_from_dict
from .models import SELF, BondError, Citation, CitationKind, Format, Ref, StoredCitation, Version, VersionId
from .parsers import Malformed, load_json

FORMAT = 1  # the manifest format this Bond writes and reads; a manifest without "bond_manifest" is format 1


@dataclass(frozen=True)
class NewVersion:
    """A checked version, ready to keep: its id, bytes and citations as written (supports inside it are SelfRefs)."""

    id: VersionId
    content_hash: str
    format: Format
    data: bytes
    citations: Sequence[Citation]


@dataclass(frozen=True)
class Record:
    """One version as a host keeps it: its row and its citations (supports inside it under its own id)."""

    version: Version  # its id is the id it was read under; its created_at, when the host kept it
    citations: list[StoredCitation]
    stored_id: VersionId  # the id the manifest itself names; another than version.id only if it was misfiled


def manifest(new: NewVersion) -> bytes:
    """A version's manifest: canonical JSON of its format number, id, content hash, format and citations."""
    citations: list[JsonValue] = [
        {"id": cid, "kind": c.kind.value, "claim": c.claim.to_dict(), "producer": c.producer,
         "supports": [[new.id if version == SELF else version, locator] for version, locator in supports(c)]}
        for cid, c in canonical(new.citations)
    ]
    value: JsonObject = {"bond_manifest": FORMAT, "id": new.id, "content_hash": new.content_hash,
                         "format": new.format.value, "citations": citations}
    return dumps(value).encode()


def from_manifest(data: bytes, created_at: str, version: VersionId | None = None) -> Record:
    """The record a manifest holds, kept by its host at created_at, read as version (by default, the id it names
    itself). Raises BondError for a manifest of a format this Bond doesn't read."""
    obj = _mapping(_load(data), "a manifest")
    if (number := obj.get("bond_manifest", FORMAT)) != FORMAT:
        raise BondError(f"a manifest of format {number!r}; this Bond reads format {FORMAT}")
    stored = VersionId(_text(obj, "id"))
    key = stored if version is None else version
    v = Version(key, _text(obj, "content_hash"), Format(_text(obj, "format")), created_at)
    citations = []
    for raw in _items(obj.get("citations"), "citations"):
        c = _mapping(raw, "a citation")
        refs = []
        for pair in _items(c.get("supports"), "supports"):
            match pair:
                case [str(sv), Mapping() as locator]:
                    refs.append(Ref(VersionId(sv), locator_from_dict(locator)))
                case _:
                    raise BondError(f"a manifest holds {pair!r} where a support belongs; it is corrupt")
        producer = c.get("producer")
        if producer is not None and not isinstance(producer, str):
            raise BondError(f"a manifest holds {producer!r} where a producer's id belongs; it is corrupt")
        citations.append(StoredCitation(
            id=_text(c, "id"), owner_version=key, kind=CitationKind(_text(c, "kind")),
            claim=locator_from_dict(_mapping(c.get("claim"), "a locator")), supports=refs, producer=producer,
        ))
    return Record(v, citations, stored)


def source_version(data: bytes, format: Format) -> NewVersion:
    """A source as a version: its bytes, declared a source throughout. Its id follows from its bytes and format
    alone, so a host needs to keep nothing beside a source's bytes for Bond to name and cite it."""
    whole = [Citation(CitationKind.SOURCE, VersionLocator(), [])]
    content_hash = hash_bytes(data)
    return NewVersion(version_id(content_hash, format, whole), content_hash, format, data, whole)


def source_record(data: bytes, format: Format, created_at: str) -> Record:
    """The record of a source with these bytes: what a host's resolver returns for a source it keeps no manifest
    for."""
    return from_manifest(manifest(source_version(data, format)), created_at)


def is_source(citations: Sequence[Citation]) -> bool:
    """Whether a version's citations declare it a source throughout, and nothing else."""
    return (len(citations) == 1 and citations[0].kind is CitationKind.SOURCE
            and isinstance(citations[0].claim, VersionLocator) and not citations[0].supports)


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
