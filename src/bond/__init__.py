"""Bond: an engine that lets agents write documents citing exactly where every word came from, over versions a
host keeps (bond.backend; bond.folder is a host on a folder of files).

The names here are what a caller constructs or catches. Result types are in bond.models, lower-level reads in
bond.inspection, and the agent-facing tools in bond.authoring.
"""

from .engine import Bond
from .locators import JsonLocator, Locator, PdfLocator, TableLocator, TextLocator, WholeVersionLocator
from .models import (
    BondError,
    Citation,
    CitationKind,
    ContentRef,
    DraftRef,
    Format,
    IssueCode,
    SourceChainStatus,
    UnknownDocumentName,
    UnknownVersionId,
    UnreadableVersion,
    VersionId,
    WriteError,
)
from .policies import ALLOW_UNCOVERED_CONTENT, REQUIRE_CITATION_COVERAGE, CitationPolicy
from .snapshot import DerivedVersion, Source

__all__ = [
    "ALLOW_UNCOVERED_CONTENT",
    "REQUIRE_CITATION_COVERAGE",
    "Bond",
    "BondError",
    "Citation",
    "CitationKind",
    "UnreadableVersion",
    "TableLocator",
    "Format",
    "IssueCode",
    "JsonLocator",
    "Locator",
    "PdfLocator",
    "CitationPolicy",
    "ContentRef",
    "DerivedVersion",
    "DraftRef",
    "Source",
    "SourceChainStatus",
    "TextLocator",
    "UnknownDocumentName",
    "UnknownVersionId",
    "VersionId",
    "WholeVersionLocator",
    "WriteError",
]
