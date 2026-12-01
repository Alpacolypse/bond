"""Parsed-document contracts and shared coverage/search helpers."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Protocol

from ..locators import (
    RANGED,
    Locator,
    WholeVersionLocator,
    contains,
    narrowed,
    overlaps,
    range_of,
)
from ..normalize import Normalized, find_all, normalize
from ..search_types import Match

WHOLE = WholeVersionLocator()  # the whole version: where gaps are looked for unless a caller narrows it


@dataclass(frozen=True)
class Malformed:
    """Content that is not well-formed in its format, and why."""

    reason: str


class ParsedDoc(Protocol):
    def locator_problem(self, locator: Locator) -> str | None:
        """None if the locator is valid in this document, else why it isn't."""

    def read_text(self, locator: Locator) -> str | None:
        """The text at a locator, if it addresses text."""

    def claims(self) -> list[Locator]:
        """Claim units: the parts of the document that must be cited."""

    def gaps(self, covered: list[Locator], within: Locator = WHOLE) -> list[Locator]:
        """Uncovered claim text inside within. Punctuation and syntax need no coverage."""

    def coverage_units(self, within: Locator) -> list[Locator]:
        """Content to inspect under format coverage rules, independent of declarations.

        Text formats omit syntax and punctuation-only content; PDF selections use geometry.
        These are not semantically detected factual claims.
        """

    def search_text(self, pattern: str) -> list[Match]:
        """Every match of a literal phrase, in document order."""

    def where(self, locator: Locator) -> str:
        """Where a locator is, as a reader would find it: a heading path and line, a JSON path, a page."""

    def excerpt(self, locator: Locator, pad: int = 40) -> tuple[str, str, str]:
        """(text before, text at, text after) a locator, up to pad characters each side; empty if no text."""

    def position(self, locator: Locator) -> tuple[float, ...]:
        """A sort key putting locators in reading order: the whole document first, then by where each starts."""


def decode(data: bytes) -> str | Malformed:
    """Bytes as UTF-8 text."""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as e:
        return Malformed(f"content is not valid UTF-8: {e}")


_BOM = "\N{ZERO WIDTH NO-BREAK SPACE}"  # a byte-order mark


def _wrong_type(locator: Locator, fmt: str, allowed: str) -> str:
    return f"{locator.type.value} locator is not valid in a {fmt} document (use {allowed})"


def _snippet(text: str, start: int, end: int, pad: int = 40) -> str:
    a, b = max(0, start - pad), min(len(text), end + pad)
    s = " ".join(text[a:b].split())
    return ("…" if a > 0 else "") + s + ("…" if b < len(text) else "")


def _literal_matches(pattern: str, text: str, kept: dict[str, Normalized]) -> list[tuple[int, int]]:
    """Where pattern occurs in text, forgiving what quote normalization folds. A document passes its own kept, so
    each text it searches is normalized once while the document lives (and a parsed document is shared and kept,
    see bond.parse_cache)."""
    normalized = kept.get(text)
    if normalized is None:
        normalized = kept[text] = normalize(text)
    return find_all(normalized, normalize(pattern).text)


_WORD = re.compile(r"\w")


def _uncovered(text: str, start: int, end: int, ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Parts of text[start:end] outside every range that hold a word character, trimmed of whitespace.

    Punctuation needs no citation; words and numbers do.
    """
    out: list[tuple[int, int]] = []
    pos = start
    for s, e in sorted(ranges) + [(end, end)]:
        s, e = min(max(s, start), end), min(e, end)
        if s > pos:
            a, b = pos, s
            while a < b and text[a].isspace():
                a += 1
            while b > a and text[b - 1].isspace():
                b -= 1
            if _WORD.search(text, a, b):
                out.append((a, b))
        pos = max(pos, e)
    return out


def _scope_gaps(doc: ParsedDoc, gaps: list[Locator], within: Locator) -> list[Locator]:
    """Clip leaf gaps to a valid scope, then recheck for words: a scope may select only punctuation
    from a gap that contains words elsewhere. JSON and table gaps are always individual leaves/cells."""
    if isinstance(within, WholeVersionLocator):
        return gaps
    result: list[Locator] = []
    for gap in gaps:
        if not overlaps(gap, within):
            continue
        if contains(within, gap):
            result.append(gap)
            continue
        # Overlapping without containing: within is a range of the same text, value or cell as the gap.
        if not isinstance(gap, RANGED) or not isinstance(within, RANGED):
            continue
        whole = (0, len(doc.read_text(gap) or ""))
        start, end = range_of(gap) or whole
        lo, hi = range_of(within) or whole
        clipped = narrowed(gap, max(start, lo), min(end, hi))
        if _WORD.search(doc.read_text(clipped) or ""):
            result.append(clipped)
    return result
