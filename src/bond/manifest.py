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

import re
from collections.abc import Mapping, Sequence
from enum import Enum

from .ids import canonical, dumps, evidence_refs, hash_bytes
from .jsonvalue import JsonObject, JsonValue
from .locators import Locator, LocatorError, LocatorType, WholeVersionLocator, locator_from_dict
from .models import (
    SELF,
    BondError,
    Citation,
    CitationKind,
    ContentRef,
    Dependency,
    Format,
    StoredCitation,
    Version,
    VersionId,
    VersionKind,
    VersionRecord,
)
from .parsers.base import Malformed
from .parsers.json import load_json

FORMAT = 4


class ManifestError(BondError):
    """The stored record cannot be interpreted."""


class UnsupportedManifestVersion(ManifestError):
    def __init__(self, version: int):
        self.version = version
        super().__init__(f"unsupported manifest format {version}, expected {FORMAT}")


class UnsupportedManifestFeature(ManifestError):
    def __init__(self, feature: str, value: str):
        self.feature, self.value = feature, value
        super().__init__(f"unsupported {feature} in manifest")


class MalformedManifest(ManifestError):
    """The bytes do not describe a well-formed manifest of a supported version."""


def manifest(content_hash: str, format: Format, citations: Sequence[Citation], pins: Mapping[VersionId, Dependency]) -> bytes:
    """A version's manifest: canonical JSON of its format number, content hash, format, citations and pins."""
    if any(not key or key == SELF for key in pins):
        raise MalformedManifest("external version IDs must be nonempty and cannot be 'self'")
    stored: list[JsonValue] = [
        {"id": cid, "kind": c.kind.value, "claim": c.subject.to_dict(),
         "supports": [[version, locator] for version, locator in evidence_refs(c)]}
        for cid, c in canonical(citations)
    ]
    value: JsonObject = {
        "bond_manifest": FORMAT,
        "content_hash": content_hash,
        "format": format.value,
        "citations": stored,
        "dependencies": {ref: {"kind": pin.kind.value, "hash": pin.digest} for ref, pin in pins.items()},
    }
    return dumps(value).encode()


def from_manifest(data: bytes, ref: VersionId) -> VersionRecord:
    """Decode without reserializing. The original bytes are always the identity input."""
    try:
        obj = _mapping(_load(data), "manifest")
        number = obj.get("bond_manifest")
        if isinstance(number, bool) or not isinstance(number, int):
            raise MalformedManifest("expected integer bond_manifest")
        if number != FORMAT:
            raise UnsupportedManifestVersion(number)
        return _read_v4(obj, ref, hash_bytes(data))
    except (ValueError, RecursionError, OverflowError):
        raise MalformedManifest("invalid manifest encoding or value") from None


def _read_v4(obj: Mapping[str, JsonValue], ref: VersionId, digest: str) -> VersionRecord:
    v = Version(ref, _digest(obj, "content_hash"), _enum(Format, obj, "format"))
    citations = []
    for raw in _items(obj.get("citations"), "citations"):
        c = _mapping(raw, "citation")
        refs = []
        for pair in _items(c.get("supports"), "supports"):
            match pair:
                case [str(sv), Mapping() as locator] if sv:
                    refs.append(ContentRef(ref if sv == SELF else VersionId(sv), _locator(locator)))
                case _:
                    raise MalformedManifest("invalid support")
        citations.append(StoredCitation(
            id=_digest(c, "id"), version_id=ref, kind=_enum(CitationKind, c, "kind"),
            subject=_locator(_mapping(c.get("claim"), "claim")), evidence_refs=refs,
        ))
    dependencies = {}
    for key, item in _mapping(obj.get("dependencies"), "dependencies").items():
        if not key or key == SELF:
            raise MalformedManifest("invalid external dependency")
        pin = _mapping(item, "dependency")
        dependencies[VersionId(key)] = Dependency(_enum(VersionKind, pin, "kind"), _digest(pin, "hash"))
    cited = {s.version_id for c in citations for s in c.evidence_refs if s.version_id != ref}
    if cited != dependencies.keys():
        raise MalformedManifest("dependencies must match external supports")
    return VersionRecord(v, citations, dependencies, integrity_hash=digest)


def _locator(obj: Mapping[str, JsonValue]) -> Locator:
    _enum(LocatorType, obj, "type")
    try:
        return locator_from_dict(obj)
    except LocatorError:
        raise MalformedManifest("invalid locator") from None


def _enum[T: Enum](cls: type[T], obj: Mapping[str, JsonValue], key: str) -> T:
    value = _text(obj, key)
    try:
        return cls(value)
    except ValueError:
        raise UnsupportedManifestFeature(cls.__name__, value) from None


def _digest(obj: Mapping[str, JsonValue], key: str) -> str:
    value = _text(obj, key)
    if not re.fullmatch("[a-f0-9]{64}", value):
        raise MalformedManifest(f"expected a SHA-256 digest in {key}")
    return value


def source_record(ref: VersionId, content_hash: str, format: Format) -> VersionRecord:
    """The record of a source: its bytes (by their sha256) in its format, declared a source throughout. A host keeps
    nothing for a source but its bytes."""
    whole = [Citation(CitationKind.SOURCE, WholeVersionLocator(), [])]
    [(cid, c)] = canonical(whole)
    return VersionRecord(Version(ref, content_hash, format),
                  [StoredCitation(cid, ref, c.kind, c.subject, [])], kind=VersionKind.SOURCE, integrity_hash=content_hash)


def _load(data: bytes) -> JsonValue:
    loaded = load_json(data.decode("utf-8"))
    if isinstance(loaded, Malformed):
        raise MalformedManifest("invalid JSON is not a manifest")
    return loaded


def _text(obj: Mapping[str, JsonValue], field: str) -> str:
    value = obj.get(field)
    if not isinstance(value, str):
        raise MalformedManifest(f"expected text in {field}")
    return value


def _mapping(value: JsonValue, what: str) -> Mapping[str, JsonValue]:
    if not isinstance(value, Mapping):
        raise MalformedManifest(f"expected an object for {what}")
    return value


def _items(value: JsonValue, what: str) -> Sequence[JsonValue]:
    if not isinstance(value, Sequence) or isinstance(value, str):
        raise MalformedManifest(f"expected a list of {what}")
    return value
