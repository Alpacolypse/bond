"""Canonical manifest serialization, citation IDs, and content hashes."""

import json
from pathlib import Path

import pytest

from bond import Citation, CitationKind, ContentRef, DraftRef, Format, IssueCode, TextLocator, VersionId
from bond.ids import citation_id, hash_bytes, ref_digest
from bond.manifest import (
    MalformedManifest,
    UnsupportedManifestFeature,
    UnsupportedManifestVersion,
    from_manifest,
    manifest,
)
from bond.models import Dependency, PreparedVersion, VersionKind

BASELINE = json.loads((Path(__file__).parent / "fixtures" / "manifest_v4.json").read_text())


def test_canonical_manifest_and_hashes_match_known_values():
    """A fixed vector exercises external references and same-version evidence."""
    source = VersionId("source-123")
    citations = [
        Citation(CitationKind.QUOTE, TextLocator(0, 5), [ContentRef(source, TextLocator(0, 5))]),
        Citation(CitationKind.PARAPHRASE, TextLocator(6, 10), [DraftRef(TextLocator(0, 5))]),
    ]
    data = manifest(hash_bytes(b"alpha beta"), Format.MARKDOWN, citations, {source: Dependency(VersionKind.SOURCE, hash_bytes(b"alpha"))})
    prepared = PreparedVersion(b"alpha beta", Format.MARKDOWN, data)
    assert data == BASELINE["manifest_bytes"].encode()
    assert prepared.manifest_hash == BASELINE["manifest_hash"]
    assert [citation_id(c) for c in citations] == BASELINE["citation_ids"]
    assert ref_digest(source)[:12] == BASELINE["handle_prefix"]

    stored = from_manifest(BASELINE["manifest_bytes"].encode(), VersionId("written-456"))
    assert stored.version_info.content_hash == hash_bytes(b"alpha beta")
    assert [c.as_written() for c in stored.citations] == citations
    assert stored.dependencies == {source: Dependency(VersionKind.SOURCE, hash_bytes(b"alpha"))}
    assert stored.integrity_hash == prepared.manifest_hash


def test_schema_covers_the_shared_wire_example():
    import jsonschema

    schema = json.loads((Path(__file__).parents[1] / "spec" / "manifest-v4.schema.json").read_bytes())
    jsonschema.Draft202012Validator.check_schema(schema)
    jsonschema.validate(BASELINE["manifest"], schema)
    assert json.loads(BASELINE["manifest_bytes"]) == BASELINE["manifest"]


def test_extensions_do_not_change_interpretation_or_get_stripped_before_hashing():
    original = BASELINE["manifest_bytes"].encode()
    extended = b'{"metadata":true,' + original[1:]
    ref = VersionId("note")
    assert from_manifest(original, ref).citations == from_manifest(extended, ref).citations
    assert from_manifest(extended, ref).integrity_hash == hash_bytes(extended) != hash_bytes(original)


@pytest.mark.parametrize("number", [3, 5])
def test_version_is_independent_of_library_release(number):
    with pytest.raises(UnsupportedManifestVersion) as exc:
        from_manifest(json.dumps({"bond_manifest": number}).encode(), VersionId("note"))
    assert exc.value.version == number


@pytest.mark.parametrize(("old", "new", "error"), [
    ('"quote"', '"new-kind"', UnsupportedManifestFeature),
    ('"text"', '"new-locator"', UnsupportedManifestFeature),
    ('"source"', '"unknown"', UnsupportedManifestFeature),
    ('"markdown"', '"new-format"', UnsupportedManifestFeature),
    ('"start":0', '"start":-1', MalformedManifest),
    ('"content_hash":"', '"content_hash":"x', MalformedManifest),
    ('"bond_manifest":4', '"bond_manifest":true', MalformedManifest),
    ('"bond_manifest":4', '"bond_manifest":4,"bond_manifest":4', MalformedManifest),
    ('"source-123":', '"wrong-ref":', MalformedManifest),
])
def test_refuse_unreadable_manifests(old, new, error):
    data = BASELINE["manifest_bytes"].replace(old, new)
    with pytest.raises(error):
        from_manifest(data.encode(), VersionId("note"))


def test_reject_reserved_ids():
    with pytest.raises(MalformedManifest, match="external version IDs"):
        manifest("0" * 64, Format.JSON, [], {VersionId("self"): Dependency(VersionKind.SOURCE, "0" * 64)})


def test_invalid_encoding_never_echoes_input():
    with pytest.raises(MalformedManifest) as exc:
        from_manifest(b'{"private":"\xff"}', VersionId("note"))
    assert "private" not in str(exc.value)


async def test_kind_is_part_of_the_pin_even_when_the_digest_is_unchanged():
    from conftest import Log, ingest

    host = Log()
    bond = host.open_workspace()
    original = await ingest(bond, "source", b"alpha", format=Format.MARKDOWN)
    version = original
    for kind in [VersionKind.SOURCE, VersionKind.DERIVED]:
        claim = TextLocator(0, 5)
        citation = Citation(CitationKind.QUOTE, claim, [ContentRef(version, claim)])
        next_version = await bond.write_version("alpha", [citation], format=Format.MARKDOWN)
        record = from_manifest(host.stored[next_version], next_version)
        assert record.dependencies[version].kind == kind
        version = next_version
    assert await bond.verify_provenance(version) == []
    host.stored[version] = host.stored[version].replace(b'"derived"', b'"source"')
    assert [issue.code for issue in await bond.verify_provenance(version)] == [IssueCode.PIN_MISMATCH]


def test_shared_locator_vectors():
    vectors = json.loads((Path(__file__).parent / "fixtures" / "manifest_v4_locators.json").read_bytes())
    obj = json.loads(BASELINE["manifest_bytes"])
    for status, locators in vectors.items():
        for locator in locators:
            obj["citations"][0]["claim"] = locator
            data = json.dumps(obj).encode()
            if status == "valid":
                record = from_manifest(data, VersionId("note"))
                assert record.citations[0].subject.to_dict() == locator
            else:
                error = {"malformed": MalformedManifest, "unsupported_feature": UnsupportedManifestFeature}[status]
                with pytest.raises(error):
                    from_manifest(data, VersionId("note"))
