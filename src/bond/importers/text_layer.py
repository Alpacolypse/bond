"""A PDF's own text layer, read with pypdf, as its transcription (bond.importers).

A PDF made from a document (a report, a letter, an export) carries its text; pypdf reads it with nothing but the
PDF's bytes: no network, no vendor, nothing leaves the machine. A scan or a fax is a picture of pages with no text
layer, so it has nothing to read here and needs an OCR transcriber; transcribe refuses one rather than giving an
empty transcription.

The output is Bond's own JSON, one entry per page:

    {"transcriber": "pypdf", "version": "6.4.0", "pages": [{"page": 1, "text": "..."}, ...]}

Each page's text is a TRANSCRIPTION of the whole of that page. pypdf gives text in reading order but no box for
each line, so the region is the page, which certainly holds it, rather than a box that might not. Everything else
(the transcriber and its version, page numbers) is UNSOURCED. The version is pypdf's, so a newer pypdf that reads a
page differently writes the transcription's next version, and one that reads it the same still does: the output
says which pypdf read it.
"""

from __future__ import annotations

import io
import json
from collections.abc import Mapping

from ..jsonvalue import JsonValue
from ..locators import JsonLocator, PdfLocator
from ..models import Citation, CitationKind, ContentRef, VersionId
from ..parsers.base import Malformed
from ..parsers.json import JsonDoc
from . import InvalidImportOutput

PRODUCER = "pypdf"  # the transcriber its output names
WHOLE_PAGE = (0.0, 0.0, 1.0, 1.0)


def extract_text_with_citations(pdf: bytes, version: VersionId) -> tuple[bytes, list[Citation]]:
    """Read a PDF's text layer: the output to write, and its citations of the PDF at version. Raises InvalidImportOutput
    for a PDF pypdf can't read, or one with no text layer (a scan or a fax)."""
    import pypdf
    from pypdf.errors import PyPdfError

    try:
        reader = pypdf.PdfReader(io.BytesIO(pdf), strict=False)
        texts = [page.extract_text() or "" for page in reader.pages]
    except (PyPdfError, ValueError, KeyError, TypeError) as e:  # what pypdf raises for a damaged file
        raise InvalidImportOutput(f"pypdf couldn't read the PDF: {e}") from None
    if not any(text.strip() for text in texts):
        raise InvalidImportOutput("the PDF has no text layer to read (a scan or a fax is a picture of its pages); "
                          "transcribe it with an OCR transcriber")
    pages = [{"page": n, "text": text} for n, text in enumerate(texts, 1)]
    output = {"transcriber": PRODUCER, "version": pypdf.__version__, "pages": pages}
    data = (json.dumps(output, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    return data, build_citations(data, version)


def build_citations(output: bytes, pdf: VersionId) -> list[Citation]:
    """The citations of a text-layer output of the PDF at version pdf. Raises InvalidImportOutput if it isn't one."""
    parsed = JsonDoc.from_bytes(output)
    if isinstance(parsed, Malformed):
        raise InvalidImportOutput(f"not {PRODUCER} output: {parsed.reason}")
    try:
        return _citations(parsed, pdf)
    except ValueError as e:
        raise InvalidImportOutput(str(e)) from None


def _citations(output: JsonDoc, pdf: VersionId) -> list[Citation]:
    doc = _object(output.value, "the output")
    if doc.get("transcriber") != PRODUCER:
        raise ValueError(f"not {PRODUCER} output: its transcriber should be {PRODUCER!r}")
    cited = [Citation(CitationKind.UNSOURCED, JsonLocator((n,)), []) for n, key in enumerate(doc) if key != "pages"]
    pages = doc.get("pages")
    if not isinstance(pages, list):
        raise ValueError(f"not {PRODUCER} output: pages should be an array")
    pages_at = (list(doc).index("pages"),)
    for i, value in enumerate(pages):
        at, page = pages_at + (i,), _object(value, f"page entry {i}")
        number, text = page.get("page"), page.get("text")
        if not isinstance(number, int) or isinstance(number, bool) or number < 1 or not isinstance(text, str):
            raise ValueError(f"not {PRODUCER} output: page entry {i} should have a page number from 1 and text")
        for n, key in enumerate(page):
            if key != "text":
                cited.append(Citation(CitationKind.UNSOURCED, JsonLocator(at + (n,)), []))
            elif text.strip():  # an empty page has no text to read
                cited.append(Citation(CitationKind.TRANSCRIPTION, JsonLocator(at + (n,)),
                                      [ContentRef(pdf, PdfLocator(number - 1, WHOLE_PAGE))]))
    return cited


def _object(value: JsonValue, what: str) -> Mapping[str, JsonValue]:
    if not isinstance(value, dict):
        raise ValueError(f"not {PRODUCER} output: {what} should be an object")
    return value
