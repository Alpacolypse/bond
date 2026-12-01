"""Format-specific parsers with a stable import surface.

Shared contracts live in base; each document format has its own implementation.
Search-result types are defined independently in bond.search_types.
"""

from ..search_types import CellContext, Context, KeysContext, LineContext, Match
from .base import Malformed, ParsedDoc, decode
from .json import MAX_JSON_DEPTH, MISSING, JsonDoc, Missing, load_json
from .markdown import MarkdownDoc
from .pdf import PdfDoc
from .srg import SrgDoc
from .table import CsvDoc, read_rows
from .text import TextDoc

__all__ = [
    "CellContext",
    "Context",
    "CsvDoc",
    "JsonDoc",
    "KeysContext",
    "LineContext",
    "MAX_JSON_DEPTH",
    "MISSING",
    "Malformed",
    "MarkdownDoc",
    "Match",
    "Missing",
    "ParsedDoc",
    "PdfDoc",
    "SrgDoc",
    "TextDoc",
    "decode",
    "load_json",
    "read_rows",
]
