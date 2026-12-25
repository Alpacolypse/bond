"""JSON as a type: what json.loads returns, and what json.dumps writes.

Containers are read-only (Mapping, Sequence), so a dict[str, str] or a list[int] is JSON as it stands. JsonObject
is the dict a to_dict builds.

A number read from JSON keeps how it was written (Float, Int): 7.20 and 7.2 are the same number, but a quote of
one is not a quote of the other, so literal gives a number's text as the document has it.
"""

import json
from collections.abc import Mapping, Sequence

type JsonValue = None | bool | int | float | str | Sequence[JsonValue] | Mapping[str, JsonValue]
type JsonObject = dict[str, JsonValue]


class Float(float):
    """A JSON number with a fraction or exponent, and how it was written: 7.20, 1e3."""

    literal: str

    def __new__(cls, literal: str) -> "Float":
        number = super().__new__(cls, literal)
        number.literal = literal
        return number


class Int(int):
    """A JSON integer, and how it was written: -0 is 0 written otherwise."""

    literal: str

    def __new__(cls, literal: str) -> "Int":
        number = super().__new__(cls, literal)
        number.literal = literal
        return number


def literal(value: JsonValue) -> str:
    """A scalar's JSON text: a number as it was written, if it was read from JSON; otherwise as json.dumps writes it."""
    if isinstance(value, (Float, Int)):
        return value.literal
    return json.dumps(value, ensure_ascii=False)
