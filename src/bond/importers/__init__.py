"""Producers' outputs, cited: for each producer, a function that turns what it returned into citations of the source
it read.

A producer's output is written like any other document, with Bond.write_version and the citations its function
gives, under a policy that allows the kinds it uses (transcription, classification, assessment, description). An
agent's draft is written the same way. Who wrote a version is the host's to record, not Bond's.

Bond runs no producer that needs a network or credentials: whoever runs Reducto writes what it returned. It does
read a PDF's own text layer, which needs nothing but the PDF.

- text_layer: extract_text_with_citations(pdf, version) reads a PDF's text layer with pypdf, and gives its output and citations.
- reducto: build_citations(parse, pdf) cites a Reducto parse; import_parse saves a parse for an existing PDF version.
- build_json_citations(output, [JsonValueCitation(kind, pointer, supports), ...]) cites any JSON output by JSON Pointer, and the
  rest of it unsourced: a host's own producer needs nothing else of Bond's.
"""

from __future__ import annotations

from ..models import BondError


class InvalidImportOutput(BondError):
    """A producer's output can't be read or cited as that producer's; nothing was written."""


from .json_pointers import JsonValueCitation, build_json_citations  # noqa: E402  (it raises InvalidImportOutput)

__all__ = ["JsonValueCitation", "InvalidImportOutput", "build_json_citations"]
