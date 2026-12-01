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

from collections.abc import Mapping, Sequence

from .ids import canonical, dumps, evidence_refs, hash_bytes
from .jsonvalue import JsonObject, JsonValue
from .locators import WholeVersionLocator, locator_from_dict
from .models import (
    SELF,
    BondError,
    Citation,
    CitationKind,
    ContentRef,
    Format,
    StoredCitation,
    Version,
    VersionId,
)
from .models import PreparedVersion as PreparedVersion
from .models import VersionRecord as VersionRecord
from .parsers import Malformed, load_json
from .timestamps import now as now

FORMAT = 3  # the manifest format this Bond writes and reads


def manifest(content_hash: str, format: Format, citations: Sequence[Citation], pins: Mapping[VersionId, str]) -> bytes:
    """A version's manifest: canonical JSON of its format number, content hash, format, citations and pins."""
    stored: list[JsonValue] = [
        {"id": cid, "kind": c.kind.value, "claim": c.subject.to_dict(),
         "supports": [[version, locator] for version, locator in evidence_refs(c)]}
        for cid, c in canonical(citations)
    ]
    value: JsonObject = {"bond_manifest": FORMAT, "content_hash": content_hash, "format": format.value,
                         "citations": stored, "pins": dict(sorted(pins.items()))}
    return dumps(value).encode()


def from_manifest(data: bytes, ref: VersionId) -> VersionRecord:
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
                    refs.append(ContentRef(ref if sv == SELF else VersionId(sv), locator_from_dict(locator)))
                case _:
                    raise BondError(f"a manifest holds {pair!r} where a support belongs; it is corrupt")
        citations.append(StoredCitation(
            id=_text(c, "id"), version_id=ref, kind=CitationKind(_text(c, "kind")),
            subject=locator_from_dict(_mapping(c.get("claim"), "a locator")), evidence_refs=refs,
        ))
    pins = {VersionId(k): _pin(v) for k, v in _mapping(obj.get("pins"), "pins").items()}
    return VersionRecord(v, citations, pins, hash_bytes(data))


def source_record(ref: VersionId, content_hash: str, format: Format) -> VersionRecord:
    """The record of a source: its bytes (by their sha256) in its format, declared a source throughout. A host keeps
    nothing for a source but its bytes."""
    whole = [Citation(CitationKind.SOURCE, WholeVersionLocator(), [])]
    [(cid, c)] = canonical(whole)
    return VersionRecord(Version(ref, content_hash, format),
                  [StoredCitation(cid, ref, c.kind, c.subject, [])], {}, content_hash)


def _pin(value: JsonValue) -> str:
    if not isinstance(value, str):
        raise BondError(f"a manifest holds {value!r} where a pin belongs; it is corrupt")
    return value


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
