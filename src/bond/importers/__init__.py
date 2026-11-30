"""Producers' outputs, cited: for each producer, a function that turns what it returned into citations of the source
it read.

A producer's output is written like any other document, with bond.write_document and the citations its function
gives, under a policy that allows the kinds it uses (transcription, classification, assessment, description). An
agent's draft is written the same way. Who wrote a version is the host's to record, not Bond's.

Bond runs no producer that needs a network or credentials: whoever runs Reducto writes what it returned. It does
read a PDF's own text layer, which needs nothing but the PDF.

- text_layer: transcribe(pdf, version) reads a PDF's text layer with pypdf, and gives its output and citations.
- reducto: citations(parse, pdf) cites a Reducto parse; import_reducto adds a PDF and its parse together.
"""

from __future__ import annotations

from ..api import Bond
from ..models import BondError, Citation, Format, WriteResult


class OutputError(BondError):
    """A producer's output can't be read or cited as that producer's; nothing was written."""


def write_next(bond: Bond, document: str, output: bytes, format: Format, citations: list[Citation]) -> WriteResult:
    """Write a producer's output as document's next version (creating it if there is none): the same output for the
    same source changes nothing, and a new run or a new version of the source advances it."""
    existing = bond.find(document)
    return bond.write_document(document, output, citations, format=format,
                               base=existing.head if existing else None)


__all__ = ["OutputError", "write_next"]
