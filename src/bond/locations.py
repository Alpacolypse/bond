"""Display coordinates for Bond references. Only locators belong in manifests."""

from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass
from typing import Literal

from .locators import BBox, JsonLocator, Locator, PdfLocator, Span, TableLocator, TextLocator, WholeVersionLocator
from .models import Format
from .parsers.base import WHOLE, ParsedDoc
from .parsers.json import JsonDoc

type OffsetUnit = Literal["codepoint", "utf16"]


@dataclass(frozen=True)
class TextRange:
    """A half-open range [start, end) in the indicated unit."""

    start: int
    end: int
    unit: OffsetUnit


@dataclass(frozen=True)
class TextLocation:
    span: TextRange


@dataclass(frozen=True)
class JsonLocation:
    """Object keys are strings, array indices are integers. A span is local to the decoded string."""

    path: tuple[str | int, ...]
    span: TextRange | None = None


@dataclass(frozen=True)
class TableLocation:
    """Zero-based row, column or cell. A span is local to the decoded cell."""

    row: int | None
    column: int | None
    span: TextRange | None = None


@dataclass(frozen=True)
class PdfLocation:
    """Zero-based page and normalized box measured from the top left."""

    page_index: int
    bbox: BBox


@dataclass(frozen=True)
class WholeVersionLocation:
    """The whole version, including its full text range for Markdown and SRG."""

    format: Format
    span: TextRange | None = None


type Location = TextLocation | JsonLocation | TableLocation | PdfLocation | WholeVersionLocation


class _Resolver:
    """Share text indexes across references in one batch. No document state escapes the call."""

    def __init__(self, unit: OffsetUnit):
        if unit not in ("codepoint", "utf16"):
            raise ValueError("offset_unit must be 'codepoint' or 'utf16'")
        self.unit = unit
        self._astral: dict[str, list[int]] = {}

    def _range(self, text: str, span: Span) -> TextRange:
        start, end = span
        if self.unit == "utf16" and not text.isascii():
            # Only code points above the BMP occupy two UTF-16 code units.
            if text not in self._astral:
                self._astral[text] = [i for i, char in enumerate(text) if ord(char) > 0xFFFF]
            extra = self._astral[text]
            start += bisect_left(extra, start)
            end += bisect_left(extra, end)
        return TextRange(start, end, self.unit)

    def resolve(self, doc: ParsedDoc, fmt: Format, locator: Locator) -> Location:
        if problem := doc.locator_problem(locator):
            raise ValueError(problem)
        if isinstance(locator, WholeVersionLocator):
            if fmt in (Format.MARKDOWN, Format.SRG):
                text = doc.read_text(WHOLE)
                assert text is not None
                return WholeVersionLocation(fmt, self._range(text, (0, len(text))))
            return WholeVersionLocation(fmt)
        if isinstance(locator, PdfLocator):
            return PdfLocation(locator.page, locator.bbox)
        if isinstance(locator, TextLocator):
            text = doc.read_text(WHOLE)
            assert text is not None
            return TextLocation(self._range(text, (locator.start, locator.end)))
        if isinstance(locator, JsonLocator):
            assert isinstance(doc, JsonDoc)
            path = doc.named_path(locator)
            if locator.span is None:
                return JsonLocation(path)
            value = doc.read_text(JsonLocator(locator.position_path))
            assert value is not None
            return JsonLocation(path, self._range(value, locator.span))
        if locator.span is None:
            return TableLocation(locator.row, locator.column)
        cell = doc.read_text(TableLocator(locator.row, locator.column))
        assert cell is not None
        return TableLocation(locator.row, locator.column, self._range(cell, locator.span))
