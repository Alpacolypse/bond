"""A JSON output, cited by JSON Pointer (bond.importers).

A producer whose output is JSON (a parse, an extraction) says which values rest on what, by pointer, and everything
else is unsourced:

    bond.write_document(name, output, cite_json(output, [
        JsonCitation(CitationKind.TRANSCRIPTION, "/blocks/0/content", [Ref(pdf, PdfLocator(0, box))]),
        JsonCitation(CitationKind.ASSESSMENT, "/blocks/0/confidence", ["/blocks/0/content"]),
    ]), format=Format.JSON, policy=...)

A support is a Support (a Ref to another version) or a pointer into the output itself, for a value that rests on
another value of the same output (a confidence on the text it judges). Every non-empty value not inside a cited one
is cited UNSOURCED, so the output is written whole under a strict policy.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from ..locators import Locator, LocatorError, contains
from ..models import Citation, CitationKind, SelfRef, Support
from ..parsers import JsonDoc, Malformed
from . import OutputError


@dataclass(frozen=True)
class JsonCitation:
    """The value at pointer, cited as kind, resting on supports: each a Support, or a pointer into the same output."""

    kind: CitationKind
    pointer: str
    supports: Sequence[Support | str] = field(default_factory=tuple)


def cite_json(output: bytes | str, cited: Iterable[JsonCitation]) -> list[Citation]:
    """The citations of a JSON output: each of cited, then UNSOURCED for every non-empty value not inside one.

    Raises OutputError if the output isn't JSON or a pointer is malformed or names nothing in it."""
    doc = JsonDoc.from_bytes(output.encode() if isinstance(output, str) else output)
    if isinstance(doc, Malformed):
        raise OutputError(f"not JSON: {doc.reason}")
    out = [Citation(c.kind, _at(doc, c.pointer),
                    [SelfRef(_at(doc, s)) if isinstance(s, str) else s for s in c.supports]) for c in cited]
    claimed = [c.claim for c in out]
    return out + [Citation(CitationKind.UNSOURCED, unit, []) for unit in doc.claims()
                  if not any(contains(claim, unit) for claim in claimed)]


def _at(doc: JsonDoc, pointer: str) -> Locator:
    try:
        locator = doc.locate(pointer)
    except LocatorError as e:
        raise OutputError(f"{pointer!r} isn't a JSON Pointer: {e}") from None
    if locator is None:
        raise OutputError(f"nothing at {pointer!r}")
    return locator
