"""Symbolic reasoning policy parsing and declaration coverage."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence

from ..locators import (
    TextLocator,
)
from .base import _WORD, Malformed, decode
from .text import TextDoc

_WORD_RUN = re.compile(r"\w+")


def _code_points(text: str) -> Callable[[int], int]:
    """The code point index of each UTF-16 offset in text: the parser counts UTF-16 units, as JavaScript does."""
    if all(ord(c) <= 0xFFFF for c in text):
        return lambda offset: offset
    index: dict[int, int] = {}
    units = 0
    for i, c in enumerate(text):
        index[units] = i
        units += 2 if ord(c) > 0xFFFF else 1
    index[units] = len(text)
    return index.__getitem__


def _srg_declarations(text: str) -> list[tuple[int, int, str]] | Malformed:
    """Each declaration's [start, end) in text and what it is (e.g. "predicate emergency"), as symbolic-reasoning's
    parser finds them; or why text isn't SRG. Only what the parser checks: whether every name an expression uses is
    declared is the compiler's question, and a policy part-way through being written may not answer it yet."""
    from symbolic_reasoning.compiler import ParseError, parse_srg

    try:
        parsed = parse_srg(text)
    except ParseError as e:
        at = f" at line {e.loc.start.line + 1}, column {e.loc.start.column + 1}" if e.loc is not None else ""
        return Malformed(f"invalid SRG: {e}{at}")
    except RecursionError:
        return Malformed("invalid SRG: it nests too deep to parse")
    at = _code_points(text)
    declarations: list[tuple[int, int, str]] = []
    for definition in parsed.definitions:
        d = definition.root
        start = at(d.loc.start.offset)
        # Named as the document names it: the keyword it starts with (as written, never the parser's type for it),
        # then its id.
        keyword = m.group() if (m := _WORD_RUN.match(text, start)) else ""
        name = " ".join(filter(None, [keyword, getattr(d, "id", None)]))
        declarations.append((start, at(d.loc.end.offset), name))
    return declarations


class SrgDoc(TextDoc):
    """A symbolic reasoning graph (.srg): a policy as predicates, outcomes, defines, citations and paths.

    Claim units are its declarations, each whole as the parser spans it (properties and comments inside included),
    and the text of each line between them (comments). A match's context is the declaration it is in.
    """

    name = "srg"

    @classmethod
    def from_bytes(cls, data: bytes) -> SrgDoc | Malformed:
        text = decode(data)
        if isinstance(text, Malformed):
            return text
        declarations = _srg_declarations(text)
        return declarations if isinstance(declarations, Malformed) else cls(text, declarations)

    def __init__(self, text: str, declarations: Sequence[tuple[int, int, str]]):
        super().__init__(text)
        units = [TextLocator(start, end) for start, end, _ in declarations]
        between = [0, *(x for start, end, _ in declarations for x in (start, end)), len(text)]
        for gap_start, gap_end in zip(between[::2], between[1::2], strict=True):
            for line in re.finditer(r"[^\r\n]+", text[gap_start:gap_end]):
                if (unit := line.group().strip()) and _WORD.search(unit):
                    start = gap_start + line.start() + line.group().index(unit)
                    units.append(TextLocator(start, start + len(unit)))
        self._units = sorted(units, key=lambda u: u.start)
        self._headings = [(self._line_of(start), 1, name) for start, _, name in declarations]
