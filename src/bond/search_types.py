"""Search matches and location context shared by models and parsers."""

from __future__ import annotations

from dataclasses import dataclass

from .jsonvalue import JsonObject
from .locators import Locator


@dataclass(frozen=True)
class LineContext:
    """Where a match in text is: its line, from 1, and the headings it sits under, outermost first."""

    line: int
    headings: tuple[str, ...]

    def to_dict(self) -> JsonObject:
        return {"line": self.line, "headings": list(self.headings)}


@dataclass(frozen=True)
class KeysContext:
    """Where a match in JSON is: the keys of the value it is in, from the root."""

    keys: tuple[str, ...]

    def to_dict(self) -> JsonObject:
        return {"keys": list(self.keys)}


@dataclass(frozen=True)
class CellContext:
    """Where a match in a table is: its cell's row and column, from 0."""

    row: int
    column: int

    def to_dict(self) -> JsonObject:
        return {"row": self.row, "column": self.column}


Context = LineContext | KeysContext | CellContext


@dataclass(frozen=True)
class Match:
    """A search match: the locator of the matched text, a display snippet, and where it is."""

    locator: Locator
    snippet: str
    context: Context
