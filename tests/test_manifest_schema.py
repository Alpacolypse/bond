"""Validate v4 documents against the standalone schema without network access."""

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from jsonschema.protocols import Validator
from referencing import Registry, Resource

SCHEMA = Path(__file__).parents[1] / "spec" / "manifest-v4.schema.json"
SCHEMA_ID = "https://raw.githubusercontent.com/Alpacolypse/bond/manifest-v4/spec/manifest-v4.schema.json"
VECTOR = json.loads((Path(__file__).parent / "fixtures" / "manifest_v4.json").read_bytes())


@pytest.fixture(scope="module")
def validator() -> Validator:
    schema = json.loads(SCHEMA.read_bytes())
    # A host can reference Bond by its published ID with only a local copy registered.
    registry = Registry().with_resource(schema["$id"], Resource.from_contents(schema))
    return Draft202012Validator({"$ref": SCHEMA_ID}, registry=registry)


def test_claim_and_support_locators_are_independent(validator):
    manifest = json.loads(VECTOR["manifest_bytes"])
    validator.validate(manifest)
    citation = manifest["citations"][0]
    assert manifest["format"] == "markdown" and citation["claim"]["type"] == "text"
    citation["kind"] = "transcription"
    support = citation["supports"][0]
    for locator in [
        {"type": "pdf", "page": 0, "bbox": [0, 0.2, 0.3, 1]},
        {"type": "json", "path": [0, 1], "start": 0, "end": 2},
        {"type": "csv", "row": 0},
        {"type": "csv", "column": 2},
        {"type": "csv", "row": 1, "column": 0, "start": 1, "end": 2},
        {"type": "version"},
    ]:
        support[1] = locator
        validator.validate(manifest)
        support[1] = {**locator, "extra": True}
        assert not validator.is_valid(manifest)


def test_reject_invalid_locator_shapes(validator):
    manifest = json.loads(VECTOR["manifest_bytes"])
    for locator in [
        {},
        {"type": "unknown"},
        {"type": "version", "start": 1},
        {"type": "text", "start": 0},
        {"type": "text", "start": -1, "end": 1},
        {"type": "json", "path": [False]},
        {"type": "json", "path": [], "end": 2},
        {"type": "csv"},
        {"type": "csv", "row": 0, "start": 0, "end": 1},
        {"type": "pdf", "page": 0, "bbox": [0, 0, 1]},
        {"type": "pdf", "page": 0, "bbox": [0, 0, 1, 2]},
    ]:
        manifest["citations"][0]["claim"] = locator
        assert not validator.is_valid(manifest), locator


def test_pin_and_citation_constraints(validator):
    manifest = json.loads(VECTOR["manifest_bytes"])
    pins = manifest["dependencies"]
    pin = pins["source-123"]
    pin["kind"] = "derived"
    pin["extension"] = True
    validator.validate(manifest)
    assert not validator.is_valid({**manifest, "dependencies": {"self": pin}})
    assert not validator.is_valid({**manifest, "dependencies": {"": pin}})
    for invalid in [{"kind": "source"}, {"hash": pin["hash"]}, {**pin, "kind": "unknown"}, {**pin, "hash": "bad"}]:
        assert not validator.is_valid({**manifest, "dependencies": {"source-123": invalid}})
    manifest["citations"][0]["supports"][0].append(1)
    assert not validator.is_valid(manifest)
