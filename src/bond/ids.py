"""Identity: the hashes that name bytes, citations and what a ref names.

A version is named by its host's ref. Bond hashes what it needs to check that a ref still names what it named:
a version's bytes (its content hash), each citation (over its kind, claim and supports), and a manifest, which
commits to its bytes, its citations and the pin of everything it cites (bond.manifest). These are provenance
rules, so they live in the core, never in a host: verify recomputes every hash from what the host returns.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence

from .jsonvalue import JsonObject, JsonValue
from .models import SELF, Citation, ContentRef, EvidenceRef

# Prefixed to the hashed forms of a citation and of a ref, so neither hash can be mistaken for another.
_CITATION_TAG = "bond.citation.v4\n"
_REF_TAG = "bond.ref.v1\n"


def hash_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def citation_id(c: Citation) -> str:
    """A citation's id: sha256 over its kind, claim and supports, as written.

    Its supports are a set: their order doesn't change the id. A support inside the version being written
    is hashed with version "self"; one in another version by that version's ref. Who wrote a citation isn't part
    of it: that is the host's record.
    """
    hashed: JsonObject = {"kind": c.kind.value, "claim": c.subject.to_dict(),
                          "supports": [[version, locator] for version, locator in evidence_refs(c)]}
    return hashlib.sha256((_CITATION_TAG + dumps(hashed)).encode()).hexdigest()


def ref_digest(ref: str) -> str:
    """A hash of a ref, as hex: how a handle names a version whatever its host's refs look like (a path, a URI)."""
    return hashlib.sha256((_REF_TAG + ref).encode()).hexdigest()


def canonical(citations: Sequence[Citation]) -> list[tuple[str, Citation]]:
    """A version's citations as stored: each once, with its id, in id order."""
    return sorted({citation_id(c): c for c in citations}.items())


def evidence_refs(c: Citation) -> list[tuple[str, JsonObject]]:
    """A citation's supports in their canonical order, as hashed and stored: (version or "self", locator dict)."""
    return sorted(((_support_version(s), s.locator.to_dict()) for s in c.evidence_refs), key=lambda s: dumps(list(s)))


def _support_version(s: EvidenceRef) -> str:
    """A support's version as hashed: inside the version being written, "self"."""
    return s.version_id if isinstance(s, ContentRef) else SELF


def dumps(v: JsonValue) -> str:
    """The canonical JSON form hashed and stored: sorted keys, no spaces."""
    return json.dumps(v, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
