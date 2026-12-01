"""A JSON output, cited by JSON Pointer (bond.importers).

A producer whose output is JSON (a parse, an extraction) says which values rest on what, by pointer, and everything
else is unsourced:

    bond.write_version(output, build_json_citations(output, [
        JsonValueCitation(CitationKind.TRANSCRIPTION, "/blocks/0/content", [ContentRef(pdf, PdfLocator(0, box))]),
        JsonValueCitation(CitationKind.ASSESSMENT, "/blocks/0/confidence", ["/blocks/0/content"]),
    ]), format=Format.JSON, policy=...)

A support is a EvidenceRef (a ContentRef to another version) or a pointer into the output itself, for a value that rests on
another value of the same output (a confidence on the text it judges). Every non-empty value not inside a cited one
is cited UNSOURCED, so the output is written whole under a strict policy.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from ..locators import Locator, LocatorError, contains
from ..models import Citation, CitationKind, DraftRef, EvidenceRef
from ..parsers.base import Malformed
from ..parsers.json import JsonDoc
from . import InvalidImportOutput


@dataclass(frozen=True)
class JsonValueCitation:
    """The value at pointer, cited as kind, resting on supports: each a EvidenceRef, or a pointer into the same output."""

    kind: CitationKind
    pointer: str
    evidence_refs: Sequence[EvidenceRef | str] = field(default_factory=tuple)


def build_json_citations(output: bytes | str, cited: Iterable[JsonValueCitation]) -> list[Citation]:
    """The citations of a JSON output: each of cited, then UNSOURCED for every non-empty value not inside one.

    Raises InvalidImportOutput if the output isn't JSON or a pointer is malformed or names nothing in it."""
    doc = JsonDoc.from_bytes(output.encode() if isinstance(output, str) else output)
    if isinstance(doc, Malformed):
        raise InvalidImportOutput(f"not JSON: {doc.reason}")
    out = [Citation(c.kind, _at(doc, c.pointer),
                    [DraftRef(_at(doc, s)) if isinstance(s, str) else s for s in c.evidence_refs]) for c in cited]
    claimed = [c.subject for c in out]
    return out + [Citation(CitationKind.UNSOURCED, unit, []) for unit in doc.claims()
                  if not any(contains(subject, unit) for subject in claimed)]


def _at(doc: JsonDoc, pointer: str) -> Locator:
    try:
        locator = doc.locate(pointer)
    except LocatorError as e:
        raise InvalidImportOutput(f"{pointer!r} isn't a JSON Pointer: {e}") from None
    if locator is None:
        raise InvalidImportOutput(f"nothing at {pointer!r}")
    return locator
