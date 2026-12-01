"""Markdown parsing and block-level citation coverage."""

from __future__ import annotations

import re

from markdown_it import MarkdownIt

from ..locators import (
    TextLocator,
)
from .base import Malformed, decode
from .text import TextDoc

_LEAD_MARKERS = re.compile(
    r"(?:[ \t]*>)*[ \t]*(?:(?:[-*+]|\d{1,9}[.)])[ \t]+(?:\[[ xX]\][ \t]+)?)?(?:#{1,6}(?=[ \t\r\n]|$))?"
)


_FRONT_MATTER = re.compile(r"\A---[ \t]*(?:\r\n|\r|\n).*?(?:\r\n|\r|\n)(?:---|\.\.\.)[ \t]*(?=\r\n|\r|\n|\Z)", re.S)


_md = MarkdownIt("commonmark").enable("table")


class MarkdownDoc(TextDoc):
    """All text is claim text. Claim units are blocks: paragraphs (including list item text),
    headings, code blocks, HTML blocks, table rows, front matter, and any other line holding text
    (e.g. a link reference definition).

    Only syntax is left out: block markers, list numbering, heading markers and fence lines.
    """

    name = "markdown"

    @classmethod
    def from_bytes(cls, data: bytes) -> MarkdownDoc | Malformed:
        text = decode(data)
        return text if isinstance(text, Malformed) else cls(text)

    def __init__(self, text: str):
        super().__init__(text)
        units: list[TextLocator] = []
        claimed: set[int] = set()  # lines inside a block, whether text or syntax

        def block(first: int, last: int, strip_markers: bool = False) -> None:
            if (unit := self._unit(first, last, strip_markers)) is not None:
                units.append(unit)
            claimed.update(range(first, last))

        source = text
        fm = _FRONT_MATTER.match(text)
        if fm:
            # Blank the front matter but keep its line breaks, so line numbers hold.
            blanked = "".join(c if c in "\r\n" else "" for c in fm.group(0))
            source = blanked + text[fm.end():]
            last = self._line_of(fm.end())
            block(1, last)  # between the delimiter lines
            claimed.update((0, last))
        tokens = _md.parse(source)

        for i, tok in enumerate(tokens):
            if not tok.map:
                continue
            first, last = tok.map
            if tok.type == "heading_open":
                self._headings.append((first, int(tok.tag[1:]), tokens[i + 1].content))
                block(first, last, strip_markers=True)
            elif tok.type == "paragraph_open":
                block(first, last, strip_markers=True)
            elif tok.type in ("tr_open", "code_block", "html_block"):
                block(first, last)
            elif tok.type == "fence":
                closed = last - 1 > first and self._line(last - 1).strip().startswith(tok.markup)
                block(first + 1, last - 1 if closed else last)
                claimed.update((first, last - 1))
            elif tok.type in ("hr", "table_open"):
                claimed.update(range(first, last))  # a rule, or a table's delimiter row

        for line in range(len(self.line_starts)):
            if line not in claimed:
                block(line, line + 1)
        self._units = sorted(units, key=lambda u: u.start)

    def _unit(self, first: int, last: int, strip_markers: bool) -> TextLocator | None:
        if first >= last:
            return None
        start, end = self._line_span(first, last)
        if strip_markers and (markers := _LEAD_MARKERS.match(self.content, start, end)):
            start = markers.end()
        while start < end and self.content[start].isspace():
            start += 1
        while end > start and self.content[end - 1].isspace():
            end -= 1
        return TextLocator(start, end) if end > start else None
