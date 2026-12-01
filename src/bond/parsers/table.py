"""CSV and TSV parsing, search, and cell coverage."""

from __future__ import annotations

import csv
import io
from collections.abc import Iterator, Sequence

from ..locators import (
    Locator,
    TableLocator,
    WholeVersionLocator,
    contains,
)
from ..normalize import Normalized
from ..search_types import CellContext, Match
from .base import (
    _BOM,
    _WORD,
    WHOLE,
    Malformed,
    _literal_matches,
    _scope_gaps,
    _snippet,
    _uncovered,
    _wrong_type,
    decode,
)


def read_rows(text: str, delimiter: str) -> list[list[str]] | Malformed:
    """A table's rows, read strictly; a leading UTF-8 byte-order mark is skipped, as spreadsheet exports write one."""
    body = text[1:] if text.startswith(_BOM) else text
    try:
        return [list(r) for r in csv.reader(io.StringIO(body, newline=""), delimiter=delimiter, strict=True)]
    except csv.Error as e:
        return Malformed(f"invalid {'TSV' if delimiter == chr(9) else 'CSV'}: {e}")


class CsvDoc:
    """A table: every row is data (nothing guesses at a header), and claim units are its non-empty cells.

    Cells are addressed by 0-based row and column and hold their decoded values: a quoted field's quotes
    and doubled quotes are syntax, not text. Rows may differ in length.
    """

    @classmethod
    def parse(cls, text: str, delimiter: str) -> CsvDoc | Malformed:
        rows = read_rows(text, delimiter)
        return rows if isinstance(rows, Malformed) else cls(text, rows, "tsv" if delimiter == "\t" else "csv")

    @classmethod
    def comma(cls, data: bytes) -> CsvDoc | Malformed:
        text = decode(data)
        return text if isinstance(text, Malformed) else cls.parse(text, ",")

    @classmethod
    def tab(cls, data: bytes) -> CsvDoc | Malformed:
        text = decode(data)
        return text if isinstance(text, Malformed) else cls.parse(text, "\t")

    def __init__(self, text: str, rows: Sequence[Sequence[str]], name: str):
        """A table: its text, the rows read_rows read from it, and its format's name for messages."""
        self.content = text
        self.rows = rows
        self._normalized: dict[str, Normalized] = {}  # what search has normalized, by text
        self.name = name
        self.width = max((len(r) for r in self.rows), default=0)

    def _cells(self) -> Iterator[tuple[int, int, str]]:
        for r, row in enumerate(self.rows):
            for c, value in enumerate(row):
                yield r, c, value

    def _cell(self, locator: TableLocator) -> str | None:
        if locator.row is None or locator.column is None or locator.row >= len(self.rows):
            return None
        row = self.rows[locator.row]
        return row[locator.column] if locator.column < len(row) else None

    def locator_problem(self, locator: Locator) -> str | None:
        if isinstance(locator, WholeVersionLocator):
            return None
        if not isinstance(locator, TableLocator):
            return _wrong_type(locator, self.name, "csv")
        if locator.row is not None and locator.row >= len(self.rows):
            return f"row {locator.row} does not exist (the table has {len(self.rows)} rows, indexed from 0)"
        if locator.column is not None and locator.column >= self.width:
            return f"column {locator.column} does not exist (the table has {self.width} columns, indexed from 0)"
        if locator.row is not None and locator.column is not None:
            value = self._cell(locator)
            if value is None:
                return f"row {locator.row} has no column {locator.column} (it has {len(self.rows[locator.row])} cells)"
            if (span := locator.span) is not None and span[1] > len(value):
                return (f"range [{span[0]}, {span[1]}) ends past the cell at row {locator.row}, column {locator.column} "
                        f"({len(value)} characters)")
        return None

    def read_text(self, locator: Locator) -> str | None:
        if isinstance(locator, WholeVersionLocator):
            return self.content
        if not isinstance(locator, TableLocator) or not locator.is_cell:
            return None  # a row or column is many values, like a JSON object
        value = self._cell(locator)
        if value is None or locator.span is None:
            return value
        return value[locator.span[0]:locator.span[1]]

    def claims(self) -> list[Locator]:
        return [TableLocator(r, c) for r, c, v in self._cells() if v != ""]

    def gaps(self, covered: list[Locator], within: Locator = WHOLE) -> list[Locator]:
        if any(isinstance(c, WholeVersionLocator) for c in covered):
            return []
        located = [c for c in covered if isinstance(c, TableLocator)]
        gaps: list[Locator] = []
        for r, c, value in self._cells():
            if value == "":
                continue
            cell = TableLocator(r, c)
            if any(contains(loc, cell) for loc in located if loc.span is None):  # the cell, its row or its column
                continue
            ranges = [span for loc in located if (loc.row, loc.column) == (r, c) and (span := loc.span) is not None]
            gaps += [TableLocator(r, c, gap) for gap in _uncovered(value, 0, len(value), ranges)] if ranges else (
                [cell] if _WORD.search(value) else [])
        return _scope_gaps(self, gaps, within)

    def coverage_units(self, within: Locator) -> list[Locator]:
        return self.gaps([], within)

    def search_text(self, pattern: str) -> list[Match]:
        out: list[Match] = []
        for r, c, value in self._cells():
            out += [Match(TableLocator(r, c, (a, b)), _snippet(value, a, b), CellContext(r, c))
                    for a, b in _literal_matches(pattern, value, self._normalized)]
        return out

    def where(self, locator: Locator) -> str:
        if not isinstance(locator, TableLocator):
            return ""
        parts = ([f"row {locator.row + 1}"] if locator.row is not None else []) + (
            [f"column {locator.column + 1}"] if locator.column is not None else [])
        return ", ".join(parts)

    def excerpt(self, locator: Locator, pad: int = 40) -> tuple[str, str, str]:
        if isinstance(locator, TableLocator) and (span := locator.span) is not None:
            value = self._cell(TableLocator(locator.row, locator.column)) or ""
            a, b = span
            return value[max(0, a - pad):a], value[a:b], value[b:b + pad]
        return "", self.read_text(locator) or "", ""

    def position(self, locator: Locator) -> tuple[float, ...]:
        if not isinstance(locator, TableLocator):
            return (-1,)
        span = locator.span or (-1, 0)
        return (-1 if locator.row is None else locator.row, -1 if locator.column is None else locator.column,
                span[0], -span[1])
