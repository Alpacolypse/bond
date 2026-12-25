"""Manifests hold no content: what Bond keeps for versions and their citations is hashes, enums, numbers, positional
locators, whatever the documents say, and no file Bond names holds any text at all.
See docs/hosts.md, "The manifest".

Document names and titles are filing, and may hold anything a person types; a folder keeps them in .bond/documents.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

import pytest
import seed

from bond import Bond, CitationKind, ContentRef, Format, WholeVersionLocator, inspection
from bond.authoring import AGENT_POLICY, AuthoringTools
from bond.jsonvalue import JsonValue
from bond.locators import locator_from_dict
from conftest import folder, ingest, refused, transcribe, written

HASH = re.compile(r"[0-9a-f]{64}")

# Words from the documents that must never reach a record. Each has a letter outside 0-9a-f, so no hash can hold
# it by chance. The synthetic clients and reviewers of the fixtures and the seed, and an adversarial source's.
CANARIES = ["Jordan Avery", "Samuel Okafor", "Priya Natarajan", "Lena Okoro", "Elena Marsh", "Hannah Cho",
            "Tomas Reyes", "NWL-4471902", "Zelphine Quarrow", "CL-QX7731", "Wexmoor Tenants Union", "1961-04-17"]
WORDS = sorted({w.lower() for c in CANARIES for w in re.split(r"\s+", c) if len(w) >= 3} | {c.lower() for c in CANARIES})

# A source keyed by data, as customer JSON often is: the keys are as private as the values.
INTAKE = {"clients": {"CL-QX7731": {"name": "Zelphine Quarrow", "born": "1961-04-17", "member of": "Wexmoor Tenants Union"}}}
ROSTER = "Zelphine Quarrow,CL-QX7731\nWexmoor Tenants Union,1961-04-17\n"


@pytest.fixture(params=["001", "003"])
async def store(bond: Bond, request) -> Bond:
    """The demo store, plus adversarial sources and an agent's writes about them."""
    await seed.seed(bond, request.param)
    assert await transcribe(bond, f"fax_case_{request.param}")  # the fax's own text layer, too
    await ingest(bond, "intake/Zelphine Quarrow (CL-QX7731).json", json.dumps(INTAKE).encode(), format=Format.JSON)
    await ingest(bond, "roster/Wexmoor Tenants Union.csv", ROSTER.encode(), format=Format.CSV)
    await ingest(bond, 
        "notes/Zelphine Quarrow.md",
        b"# Zelphine Quarrow\n\nMet at Wexmoor Tenants Union on 1961-04-17 (CL-QX7731).\n",
        format=Format.MARKDOWN,
    )
    folder(bond).retitle("notes/Zelphine Quarrow.md", "Intake note: Zelphine Quarrow, CL-QX7731")

    tools = AuthoringTools(bond, AGENT_POLICY)

    async def handle(phrase: str, document: str) -> str:
        [hit] = await tools.search_text(phrase, document_name=document)
        return hit.citation_handle

    # The JSON source's handles name its values by keys that are data: /clients/CL-QX7731/name.
    name = await handle("Zelphine Quarrow", "intake/Zelphine Quarrow (CL-QX7731).json")
    union = await handle("Wexmoor Tenants Union", "intake/Zelphine Quarrow (CL-QX7731).json")
    assert "CL-QX7731" in name
    markdown = (f'<bond:cite kind="unsourced">Visit summary</bond:cite>\n\n'
                f'<bond:cite kind="quote" from="{name}">Zelphine Quarrow</bond:cite> '
                f'<bond:cite kind="paraphrase" from="{union} {await handle("Met at Wexmoor", "notes/Zelphine Quarrow.md")}">'
                f'was met at Wexmoor Tenants Union.</bond:cite>\n')
    written(await tools.write_document("summaries/Zelphine Quarrow.md", markdown))
    draft = {"CL-QX7731": {"Zelphine Quarrow": {"$bond": {"cite": {"kind": "quote", "from": name}},
                                                 "value": "Zelphine Quarrow"}}}
    written(await tools.write_document("summaries/CL-QX7731.json", json.dumps(draft), format=Format.JSON))
    table = (f"\"<bond:cite kind='quote' from='{await handle('Zelphine Quarrow', 'roster/Wexmoor Tenants Union.csv')}'/>"
             "Zelphine Quarrow\"\n")
    written(await tools.write_document("summaries/roster.csv", table, format=Format.CSV))
    return bond


def assert_closed_locator(d: Mapping[str, JsonValue]) -> None:
    """A stored locator: its type, and numbers. No keys, no text."""
    locator_from_dict(d)
    assert d["type"] in {"text", "json", "csv", "pdf", "version"}
    for key, value in d.items():
        if key == "type":
            continue
        values = value if isinstance(value, list) else [value]
        assert all(isinstance(n, (int, float)) and not isinstance(n, bool) for n in values), (key, value)


async def test_words_offered_as_tag_attributes_are_refused(store):
    tools = AuthoringTools(store, AGENT_POLICY)
    for draft in ['<bond:cite kind="unsourced" reason="Zelphine Quarrow\'s birth date">Born</bond:cite>\n',
                  '<bond:cite kind="unsourced" author="Dr. Lena Okoro">Noted</bond:cite>\n',
                  '<bond:cite kind="unsourced" producer="Zelphine Quarrow">Read</bond:cite>\n']:
        [issue] = refused(await tools.write_document("attempts/attr.md", draft))
        assert "which a tag doesn't take" in issue


def kept(bond: Bond, part: str) -> list[Any]:
    """Every file Bond keeps in one part of the folder's .bond (its manifests), as JSON."""
    return [json.loads(p.read_bytes()) for p in sorted((folder(bond).meta / part).iterdir())]


def test_no_file_bond_names_holds_text_from_any_document_or_name(store):
    # File names reach logs and listings that contents don't, so even names, which are filing, are hashed in them.
    for path in folder(store).meta.rglob("*"):
        if path.is_file() and path.name not in ("workspace.json", "names.json"):
            assert HASH.fullmatch(path.name.removesuffix(".json")), path



def test_every_record_value_is_a_hash_an_enum_a_number_or_a_registered_id(store):
    kinds, formats = {k.value for k in CitationKind}, {f.value for f in Format}
    records = kept(store, "manifests")
    assert records
    for r in records:
        assert set(r) == {"bond_manifest", "content_hash", "format", "citations", "dependencies"}, "a field this check doesn't cover"
        assert r["bond_manifest"] == 4
        assert HASH.fullmatch(r["content_hash"]) and r["format"] in formats
        # A folder's refs are hashes: what a pin names, and what it pinned.
        for ref, pin in r["dependencies"].items():
            assert set(pin) == {"kind", "hash"} and pin["kind"] in {"source", "derived"}
            assert HASH.fullmatch(ref) and HASH.fullmatch(pin["hash"])
        for c in r["citations"]:
            assert set(c) == {"id", "kind", "claim", "supports"}, "a field this check doesn't cover"
            assert HASH.fullmatch(c["id"]) and c["kind"] in kinds
            assert_closed_locator(c["claim"])
            for version, locator in c["supports"]:
                assert version == "self" or HASH.fullmatch(version)
                assert_closed_locator(locator)
        text = json.dumps(r, ensure_ascii=False).lower()
        assert not [w for w in WORDS if w in text], r


async def test_the_words_are_in_the_store_so_their_absence_from_records_means_something(store):
    filing = (folder(store).meta / "names.json").read_text(encoding="utf-8")
    assert "Zelphine Quarrow" in filing and "CL-QX7731" in filing  # document names and a title are the folder's
    # And the content itself is the agent's to read, through the version.
    [summary] = [d for d in await store.list_documents() if d.name == "summaries/CL-QX7731.json"]
    text = await store.read_text(ContentRef(summary.version_id, WholeVersionLocator()))
    assert text is not None and "CL-QX7731" in text
    [cited] = await store.list_citations(summary.version_id)
    assert await inspection.pointer(store, ContentRef(summary.version_id, cited.subject)) == "/CL-QX7731/Zelphine Quarrow"
    assert "CL-QX7731" in await inspection.pointer(store, cited.evidence_refs[0])
