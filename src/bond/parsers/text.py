"""Character-addressed text shared by Markdown and symbolic reasoning policies."""

from __future__ import annotations

import re

from ..locators import (
    Locator,
    TextLocator,
    WholeVersionLocator,
)
from ..normalize import Normalized
from ..search_types import LineContext, Match
from .base import WHOLE, _literal_matches, _scope_gaps, _snippet, _uncovered, _wrong_type

_LINE_BREAK = re.compile(r"\r\n|\r|\n")


class TextDoc:
    """Text addressed by character ranges, whose claim units a subclass finds: what Markdown and SRG share.

    A subclass sets self._units (claim units, in order) and self._headings ((line, level, text) for each
    heading a match's context names, in order), after calling super().__init__.
    """

    name = "text"  # how messages name the format

    def __init__(self, text: str):
        self.content = text
        self.line_starts = [0] + [m.end() for m in _LINE_BREAK.finditer(text)]
        self._normalized: dict[str, Normalized] = {}  # what search has normalized, by text
        self._units: list[TextLocator] = []
        self._headings: list[tuple[int, int, str]] = []

    def _line_span(self, first: int, last: int) -> tuple[int, int]:
        start = self.line_starts[first]
        end = self.line_starts[last] if last < len(self.line_starts) else len(self.content)
        return start, end

    def _line(self, line: int) -> str:
        start, end = self._line_span(line, line + 1)
        return self.content[start:end]

    def locator_problem(self, locator: Locator) -> str | None:
        if isinstance(locator, WholeVersionLocator):
            return None
        if not isinstance(locator, TextLocator):
            return _wrong_type(locator, self.name, "text")
        if locator.end > len(self.content):
            return f"range [{locator.start}, {locator.end}) ends past the document ({len(self.content)} characters)"
        return None

    def read_text(self, locator: Locator) -> str | None:
        if isinstance(locator, TextLocator):
            return self.content[locator.start : locator.end]
        if isinstance(locator, WholeVersionLocator):
            return self.content
        return None

    def claims(self) -> list[Locator]:
        return list(self._units)

    def position(self, locator: Locator) -> tuple[float, ...]:
        if isinstance(locator, TextLocator):
            return (locator.start, -locator.end)
        return (-1,)

    def gaps(self, covered: list[Locator], within: Locator = WHOLE) -> list[Locator]:
        if any(isinstance(c, WholeVersionLocator) for c in covered):
            return []
        ranges = [(c.start, c.end) for c in covered if isinstance(c, TextLocator)]
        return _scope_gaps(self, [
            TextLocator(s, e)
            for unit in self._units
            for s, e in _uncovered(self.content, unit.start, unit.end, ranges)
        ], within)

    def coverage_units(self, within: Locator) -> list[Locator]:
        return self.gaps([], within)

    def search_text(self, pattern: str) -> list[Match]:
        return [
            Match(TextLocator(s, e), _snippet(self.content, s, e), self._context(s))
            for s, e in _literal_matches(pattern, self.content, self._normalized)
        ]

    def where(self, locator: Locator) -> str:
        if not isinstance(locator, TextLocator):
            return ""
        context = self._context(locator.start)
        headings = " › ".join(context.headings)
        return f"{headings} · line {context.line}" if headings else f"line {context.line}"

    def excerpt(self, locator: Locator, pad: int = 40) -> tuple[str, str, str]:
        if isinstance(locator, WholeVersionLocator):
            return "", self.content, ""
        if not isinstance(locator, TextLocator):
            return "", "", ""
        s, e = locator.start, locator.end
        return self.content[max(0, s - pad):s], self.content[s:e], self.content[e:e + pad]

    def _context(self, offset: int) -> LineContext:
        line = self._line_of(offset)
        path: list[tuple[int, str]] = []
        for hline, level, text in self._headings:
            if hline > line:
                break
            while path and path[-1][0] >= level:
                path.pop()
            path.append((level, text))
        return LineContext(line + 1, tuple(t for _, t in path))

    def _line_of(self, offset: int) -> int:
        lo, hi = 0, len(self.line_starts) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self.line_starts[mid] <= offset:
                lo = mid
            else:
                hi = mid - 1
        return lo
