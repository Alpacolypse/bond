from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

import case_001
from bond import Bond, Citation, Format, VersionId, WriteError
from bond.api import Links
from bond.authoring import Outcome, Refused, Written
from bond.folder import Folder
from bond.ids import dumps, hash_bytes, version_id
from bond.manifest import NewVersion, manifest, source_version
from bond.models import Issue
from bond.parsers import JsonDoc, Malformed
from bond.plans import FilingChange, WritePlan

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"


def local(root: Path, links: Links = ()) -> Bond:
    """A workspace on the folder at root, made if missing."""
    root.mkdir(parents=True, exist_ok=True)
    return Folder(root).bond(links)


def folder(bond: Bond) -> Folder:
    """The folder a workspace is, for tests that reach behind the engine."""
    resolver = bond._source.resolver
    assert isinstance(resolver, Folder)
    return resolver


@pytest.fixture
def bond(tmp_path: Path) -> Bond:
    return local(tmp_path / "case")


@pytest.fixture
def case(bond: Bond) -> dict[str, VersionId]:
    """Case 001 sources ingested and the fax's OCR output imported: document -> version."""
    return case_001.ingest(bond)


def manifest_path(bond: Bond, version: VersionId) -> Path:
    """Where a version's manifest is in its folder; written first for a source Bond keeps none for yet."""
    path = folder(bond).meta / "manifests" / f"{version}.json"
    if not path.is_file():
        v = bond._version(version)
        path.write_bytes(manifest(source_version(bond.blob(version), v.format), v.created_at))
    return path


def rewrite_record(bond: Bond, version: VersionId, change: Callable[[dict[str, Any]], None]) -> None:
    """Change a version's manifest (its JSON, as bond.manifest writes it) behind Bond's back."""
    path = manifest_path(bond, version)
    record = json.loads(path.read_bytes())
    change(record)
    path.write_bytes(dumps(record).encode())


def store_unchecked(bond: Bond, content: str, citations: list[Citation], document: str) -> VersionId:
    """Keep a version the way another code path might: with a valid id, but none of Bond's checks."""
    data = content.encode()
    version = version_id(hash_bytes(data), Format.MARKDOWN, citations)
    new = NewVersion(version, hash_bytes(data), Format.MARKDOWN, data, citations)
    folder(bond).keep(WritePlan(bond.workspace.id, new, FilingChange(document, version, None)))
    return version


def planned_issues(bond: Bond, document: str, content: str | bytes, citations: list[Citation],
                   **kwargs: Any) -> list[Issue]:
    """Every issue a write would be refused for, filing included, found by planning it: nothing is stored."""
    try:
        bond.plan_write(document, content, citations, **kwargs)
    except WriteError as e:
        return e.errors
    return []


def written(out: Outcome) -> Written:
    """A write or edit's outcome, which must be that it went through."""
    assert isinstance(out, Written), out
    return out


def refused(out: Outcome) -> list[str]:
    """The issues a write or edit was refused for; it must have been refused."""
    assert isinstance(out, Refused), out
    return out.issues


def json_doc(text: str) -> JsonDoc:
    """A JSON document the test knows is well-formed."""
    doc = JsonDoc.parse(text)
    assert not isinstance(doc, Malformed), doc
    return doc
