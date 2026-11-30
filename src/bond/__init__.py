"""Bond: an engine that lets agents write documents citing exactly where every word came from, over documents a
host keeps (bond.host; bond.folder is a host on a folder of files).

The names here are what a caller constructs or catches. Result types are in bond.models, lower-level reads in
bond.details, and the agent-facing tools in bond.authoring.
"""

from .api import Bond
from .locators import CsvLocator, JsonLocator, Locator, PdfLocator, TextLocator, VersionLocator
from .models import (
    BondError,
    Citation,
    CitationKind,
    CorruptVersion,
    Format,
    IssueCode,
    Ref,
    SelfRef,
    SupportStatus,
    UnknownDocument,
    UnknownVersion,
    VersionId,
    WriteError,
)
from .policies import ALLOW_GAPS, STRICT, Policy

__all__ = [
    "ALLOW_GAPS",
    "STRICT",
    "Bond",
    "BondError",
    "Citation",
    "CitationKind",
    "CorruptVersion",
    "CsvLocator",
    "Format",
    "IssueCode",
    "JsonLocator",
    "Locator",
    "PdfLocator",
    "Policy",
    "Ref",
    "SelfRef",
    "SupportStatus",
    "TextLocator",
    "UnknownDocument",
    "UnknownVersion",
    "VersionId",
    "VersionLocator",
    "WriteError",
]
