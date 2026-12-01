"""Naming changes must preserve evidence written before the public API rename."""

import json
from pathlib import Path

from bond import Citation, CitationKind, ContentRef, DraftRef, Format, TextLocator, VersionId
from bond.ids import citation_id, hash_bytes, ref_digest
from bond.manifest import from_manifest, manifest
from bond.models import PreparedVersion

BASELINE = json.loads((Path(__file__).parent / "fixtures" / "manifest_v3.json").read_text())


def test_pre_rename_manifest_citations_and_handles_are_unchanged():
    """A fixed vector from main exercises external references and same-version evidence."""
    source = VersionId("source-123")
    citations = [
        Citation(CitationKind.QUOTE, TextLocator(0, 5), [ContentRef(source, TextLocator(0, 5))]),
        Citation(CitationKind.PARAPHRASE, TextLocator(6, 10), [DraftRef(TextLocator(0, 5))]),
    ]
    data = manifest(hash_bytes(b"alpha beta"), Format.MARKDOWN, citations, {source: hash_bytes(b"alpha")})
    prepared = PreparedVersion(b"alpha beta", Format.MARKDOWN, data)
    assert data == BASELINE["manifest_bytes"].encode()
    assert prepared.manifest_hash == BASELINE["manifest_hash"]
    assert [citation_id(c) for c in citations] == BASELINE["citation_ids"]
    assert ref_digest(source)[:12] == BASELINE["handle_prefix"]

    stored = from_manifest(BASELINE["manifest_bytes"].encode(), VersionId("written-456"))
    assert stored.version_info.content_hash == hash_bytes(b"alpha beta")
    assert [c.as_written() for c in stored.citations] == citations
    assert stored.dependency_hashes == {source: hash_bytes(b"alpha")}
    assert stored.integrity_hash == prepared.manifest_hash
