"""Strict JSON decoding, positional value lookup, and citation coverage."""

from __future__ import annotations

import json
from enum import Enum

from ..jsonvalue import Float, Int, JsonValue, literal
from ..locators import (
    JsonLocator,
    Locator,
    LocatorError,
    WholeVersionLocator,
    format_pointer,
    parse_pointer,
)
from ..normalize import Normalized
from ..search_types import KeysContext, Match
from .base import _WORD, WHOLE, Malformed, _literal_matches, _scope_gaps, _snippet, _uncovered, _wrong_type, decode

MAX_JSON_DEPTH = 200


class _Rejected(Exception):
    """Raised inside json.loads by a hook, which has no other way to stop it."""


def _no_duplicate_keys(pairs: list[tuple[str, JsonValue]]) -> dict[str, JsonValue]:
    d: dict[str, JsonValue] = {}
    for k, v in pairs:
        if k in d:
            raise _Rejected(f"it has the key {k!r} twice in one object, so JSON pointers into it would be ambiguous")
        d[k] = v
    return d


def _reject_constant(name: str) -> None:
    raise _Rejected(f"{name} is not a JSON value")


def load_json(text: str) -> JsonValue | Malformed:
    """Strict JSON: no key twice in one object, no NaN or Infinity, and nested at most MAX_JSON_DEPTH deep.

    Numbers keep how they were written (jsonvalue.Float, Int)."""
    try:
        value: JsonValue = json.loads(text, object_pairs_hook=_no_duplicate_keys, parse_constant=_reject_constant,
                                      parse_float=Float, parse_int=Int)
    except json.JSONDecodeError as e:
        return Malformed(f"{e.msg} at line {e.lineno}, column {e.colno}")
    except _Rejected as e:
        return Malformed(str(e))
    except RecursionError:
        return Malformed(f"it nests more than {MAX_JSON_DEPTH} deep")
    if _depth(value) > MAX_JSON_DEPTH:
        return Malformed(f"it nests more than {MAX_JSON_DEPTH} deep")
    return value


def _depth(value: JsonValue) -> int:
    """How many objects and arrays deep value nests: [[]] is 2, a scalar 0."""
    deepest = 0
    stack: list[tuple[JsonValue, int]] = [(value, 1)]
    while stack:
        v, depth = stack.pop()
        if isinstance(v, dict):
            stack.extend((c, depth + 1) for c in v.values())
        elif isinstance(v, list):
            stack.extend((c, depth + 1) for c in v)
        else:
            continue
        deepest = max(deepest, depth)
    return deepest


class Missing(Enum):
    """What a JSON path that names no value names."""

    MISSING = "missing"


MISSING = Missing.MISSING


_Node = tuple[tuple[int, ...], tuple[str, ...], JsonValue]


class JsonDoc:
    """Claim units are non-null, non-empty leaf values, addressed by position (see JsonLocator).

    A value's position is its path of indexes from the root in this version's bytes. People and agents name
    values by JSON Pointer instead: locate turns a pointer into a locator and pointer turns one back, losslessly,
    because keys are unique and the bytes never change. Messages and display show pointers; what is stored and
    hashed is the path.
    """

    @classmethod
    def from_bytes(cls, data: bytes) -> JsonDoc | Malformed:
        text = decode(data)
        return text if isinstance(text, Malformed) else cls.parse(text)

    @classmethod
    def parse(cls, text: str) -> JsonDoc | Malformed:
        value = load_json(text)
        return Malformed(f"invalid JSON: {value.reason}") if isinstance(value, Malformed) else cls(text, value)

    def __init__(self, text: str, value: JsonValue):
        """A JSON document: its text, and the value load_json read from it."""
        self.content = text
        self.value = value
        self._normalized: dict[str, Normalized] = {}  # what search has normalized, by text
        # Every value in document order, containers before what they hold.
        self._nodes: list[_Node] = []
        stack: list[_Node] = [((), (), self.value)]
        while stack:
            path, tokens, v = stack.pop()
            self._nodes.append((path, tokens, v))
            if isinstance(v, dict):
                stack.extend((path + (i,), tokens + (k,), c) for i, (k, c) in reversed(list(enumerate(v.items()))))
            elif isinstance(v, list):
                stack.extend((path + (i,), tokens + (str(i),), c) for i, c in reversed(list(enumerate(v))))
        self._by_path = {path: (place, tokens, v) for place, (path, tokens, v) in enumerate(self._nodes)}
        self._by_tokens = {tokens: path for path, tokens, _ in self._nodes}

    def _leaves(self) -> list[tuple[tuple[int, ...], JsonValue]]:
        """(path, value) of every scalar in the document, in document order."""
        return [(path, v) for path, _, v in self._nodes if not isinstance(v, (dict, list))]

    def _value(self, locator: JsonLocator) -> JsonValue | Missing:
        node = self._by_path.get(locator.position_path)
        return MISSING if node is None else node[2]

    def locate(self, pointer: str, span: tuple[int, int] | None = None) -> JsonLocator | None:
        """The locator of the value a JSON Pointer names, optionally a range in it; None if it names nothing here.

        Raises LocatorError for a malformed pointer or range."""
        path = self._by_tokens.get(parse_pointer(pointer))
        return None if path is None else JsonLocator(path, span)

    def pointer(self, locator: JsonLocator) -> str:
        """The JSON Pointer of the value a locator names; raises LocatorError if it names nothing here."""
        node = self._by_path.get(locator.position_path)
        if node is None:
            raise LocatorError(f"json path {list(locator.position_path)} does not exist in the document")
        return format_pointer(node[1])

    def locator_problem(self, locator: Locator) -> str | None:
        if isinstance(locator, WholeVersionLocator):
            return None
        if not isinstance(locator, JsonLocator):
            return _wrong_type(locator, "json", "json")
        v = self._value(locator)
        if v is MISSING:
            return f"json path {list(locator.position_path)} does not exist in the document"
        if (span := locator.span) is not None:
            at = self.pointer(locator)
            if not isinstance(v, str):
                return f"a range needs a string value, but {at!r} is {type(v).__name__}"
            if span[1] > len(v):
                return f"range [{span[0]}, {span[1]}) ends past the string at {at!r} ({len(v)} characters)"
        return None

    def read_text(self, locator: Locator) -> str | None:
        if isinstance(locator, WholeVersionLocator):
            return self.content
        if not isinstance(locator, JsonLocator):
            return None
        v = self._value(locator)
        if isinstance(v, str):
            return v if locator.span is None else v[locator.span[0] : locator.span[1]]
        if v is MISSING or v is None or isinstance(v, (dict, list)):
            return None
        return literal(v)

    def claims(self) -> list[Locator]:
        return [JsonLocator(path) for path, v in self._leaves() if v is not None and v != ""]

    def gaps(self, covered: list[Locator], within: Locator = WHOLE) -> list[Locator]:
        if any(isinstance(c, WholeVersionLocator) for c in covered):
            return []
        located = [c for c in covered if isinstance(c, JsonLocator)]
        under = within.position_path if isinstance(within, JsonLocator) else ()
        gaps: list[Locator] = []
        for path, v in self._leaves():
            if v is None or v == "" or path[: len(under)] != under:  # empty, or outside the scope asked about
                continue
            # The whole value is cited, or an object or array holding it.
            if any(path[: len(c.position_path)] == c.position_path and (c.span is None or c.position_path != path) for c in located):
                continue
            ranges = [span for c in located if c.position_path == path and (span := c.span) is not None]
            if not ranges:  # nothing cites any of it: the gap is the whole value
                if not isinstance(v, str) or _WORD.search(v):
                    gaps.append(JsonLocator(path))
                continue
            if isinstance(v, str):
                gaps += [JsonLocator(path, gap) for gap in _uncovered(v, 0, len(v), ranges)]
        return _scope_gaps(self, gaps, within)

    def where(self, locator: Locator) -> str:
        if not isinstance(locator, JsonLocator) or locator.position_path not in self._by_path:
            return ""
        return self.pointer(locator)

    def position(self, locator: Locator) -> tuple[float, ...]:
        if not isinstance(locator, JsonLocator):
            return (-1,)
        span = locator.span or (0, -1)
        node = self._by_path.get(locator.position_path)
        return (-1 if node is None else node[0], span[0], -span[1])

    def excerpt(self, locator: Locator, pad: int = 40) -> tuple[str, str, str]:
        if isinstance(locator, JsonLocator) and (span := locator.span) is not None:
            value = self.read_text(JsonLocator(locator.position_path)) or ""
            s, e = span
            return value[max(0, s - pad):s], value[s:e], value[e:e + pad]
        return "", self.read_text(locator) or "", ""

    def coverage_units(self, within: Locator) -> list[Locator]:
        return self.gaps([], within)

    def search_text(self, pattern: str) -> list[Match]:
        out: list[Match] = []
        for path, v in self._leaves():
            if v is None:
                continue
            keys = KeysContext(self._by_path[path][1][:-1])
            if isinstance(v, str):
                out += [Match(JsonLocator(path, (s, e)), _snippet(v, s, e), keys)
                        for s, e in _literal_matches(pattern, v, self._normalized)]
            elif _literal_matches(pattern, text := literal(v), self._normalized) == [(0, len(text))]:
                # A number or boolean is indivisible: the phrase must be all of it, as the document writes it.
                out.append(Match(JsonLocator(path), text, keys))
        return out
