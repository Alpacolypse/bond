"""PDF page geometry and region validation."""

from __future__ import annotations

import io

from ..locators import (
    Locator,
    PdfLocator,
    WholeVersionLocator,
)
from ..search_types import Match
from .base import WHOLE, Malformed, _wrong_type


class PdfDoc:
    """A PDF holds no text claims and is not searched; its text is in documents that transcribe it."""

    @classmethod
    def from_bytes(cls, data: bytes) -> PdfDoc | Malformed:
        from pypdf import PdfReader
        from pypdf.errors import PyPdfError

        if not data.startswith(b"%PDF-"):
            return Malformed("not a PDF: missing %PDF- header")
        try:
            page_count = len(PdfReader(io.BytesIO(data), strict=False).pages)
        except (PyPdfError, ValueError, KeyError, TypeError) as e:  # what pypdf raises for a damaged file
            return Malformed(f"unreadable PDF: {e}")
        if page_count == 0:
            return Malformed("PDF has no pages")
        return cls(page_count)

    def __init__(self, page_count: int):
        self.page_count = page_count

    def locator_problem(self, locator: Locator) -> str | None:
        if isinstance(locator, WholeVersionLocator):
            return None
        if not isinstance(locator, PdfLocator):
            return _wrong_type(locator, "pdf", "pdf")
        if locator.page >= self.page_count:
            return f"page {locator.page} does not exist (the PDF has {self.page_count} pages, indexed from 0)"
        return None

    def read_text(self, locator: Locator) -> str | None:
        return None

    def claims(self) -> list[Locator]:
        return []

    def gaps(self, covered: list[Locator], within: Locator = WHOLE) -> list[Locator]:
        return []

    def coverage_units(self, within: Locator) -> list[Locator]:
        if isinstance(within, PdfLocator):
            return [within]
        return [PdfLocator(page, (0.0, 0.0, 1.0, 1.0)) for page in range(self.page_count)]

    def search_text(self, pattern: str) -> list[Match]:
        return []

    def where(self, locator: Locator) -> str:
        return f"page {locator.page + 1}" if isinstance(locator, PdfLocator) else ""

    def position(self, locator: Locator) -> tuple[float, ...]:
        if isinstance(locator, PdfLocator):
            return (locator.page, locator.bbox[1], locator.bbox[0])
        return (-1,)

    def excerpt(self, locator: Locator, pad: int = 40) -> tuple[str, str, str]:
        return "", "", ""
