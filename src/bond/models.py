"""Plain data types passed in and out of the core API."""

from __future__ import annotations

from dataclasses import KW_ONLY, dataclass
from enum import Enum, StrEnum
from typing import NamedTuple, NewType

from .jsonvalue import JsonObject
from .locators import Locator
from .parsers import Context


class Format(Enum):
    MARKDOWN = "markdown"
    JSON = "json"
    CSV = "csv"  # comma-separated
    TSV = "tsv"  # tab-separated
    SRG = "srg"  # a symbolic reasoning graph: a policy as predicates, outcomes and paths
    PDF = "pdf"


class CitationKind(Enum):
    TRANSCRIPTION = "transcription"
    QUOTE = "quote"
    PARAPHRASE = "paraphrase"
    UNSOURCED = "unsourced"
    SOURCE = "source"
    CLASSIFICATION = "classification"
    ASSESSMENT = "assessment"
    DESCRIPTION = "description"


# A version's id: the ref its host keeps it under (an artifact ref, an object key, a content hash). A host never
# changes what a ref names: Bond's citations rest on refs, and pin what each named when it was cited.
VersionId = NewType("VersionId", str)

# How a support inside the version being written is hashed and written: its ref isn't known until its host keeps it.
SELF = "self"


@dataclass(frozen=True)
class Ref:
    """A locator in one stored version: what Bond stores, returns and reads by."""

    version: VersionId
    locator: Locator

    def to_dict(self) -> JsonObject:
        return {"version": self.version, "locator": self.locator.to_dict()}


@dataclass(frozen=True)
class SelfRef:
    """A locator in the version being written, in one of its own citations' supports.

    That version has no ref until its host keeps it, so no citation can name it by ref; once read back, SelfRef is
    a Ref to it.
    """

    locator: Locator


Support = Ref | SelfRef  # what a citation being written may rest on


@dataclass(frozen=True)
class Citation:
    kind: CitationKind
    claim: Locator  # part of the document being written
    supports: list[Support]  # what the claim rests on, in order


@dataclass(frozen=True)
class StoredCitation:
    """A citation as stored: what it was written as, plus its identity in the version that owns it."""

    id: str  # the hash of its kind, claim and supports, as written
    owner_version: VersionId
    kind: CitationKind
    claim: Locator
    supports: list[Ref]  # supports inside the owner point at owner_version

    def as_written(self) -> Citation:
        """The citation as it was written and hashed: supports inside its owner are SelfRefs again."""
        return Citation(
            self.kind, self.claim,
            [SelfRef(s.locator) if s.version == self.owner_version else s for s in self.supports],
        )

    def to_dict(self) -> JsonObject:
        return {
            "id": self.id, "owner_version": self.owner_version, "kind": self.kind.value,
            "claim": self.claim.to_dict(), "supports": [s.to_dict() for s in self.supports],
        }


@dataclass(frozen=True)
class Version:
    """A version: evidence, immutable, named by its host's ref. The host lists it under a name (see Document).

    Its bytes are read with Bond.text or Bond.blob, and its citations with Bond.citations.
    """

    id: VersionId  # the host's ref
    content_hash: str  # sha256 of its bytes
    format: Format

    def to_dict(self) -> JsonObject:
        # The viewer's JSON names a version's id "version", as everywhere else in ui/API.md.
        return {"version": self.id, "content_hash": self.content_hash, "format": self.format.value}


@dataclass(frozen=True)
class Document:
    """A document as its host lists it: a name for a version, and the version's ref and format.

    The host decides what the names are and what each one names (a file's path, an artifact's alias). Bond never
    changes either: it keeps no filing, so writing a version never moves a name. name is how agents and code address
    it, unique in its workspace; title, if the host has one, is how people read it.
    """

    name: str
    ref: VersionId
    format: Format
    title: str | None = None

    def to_dict(self) -> JsonObject:
        return {"name": self.name, "title": self.title, "ref": self.ref, "format": self.format.value}


@dataclass(frozen=True)
class Workspace:
    """A self-contained set of documents and their provenance: what an agent is opened on.

    Citations point at versions in the workspace, or in the workspaces it links to (a deployment's decision).
    The id is Bond's; the name is a label, unique among the workspaces of one store.
    """

    id: str
    name: str
    created_at: str

    def to_dict(self) -> JsonObject:
        return {"id": self.id, "name": self.name, "created_at": self.created_at}


class SupportStatus(StrEnum):
    """Reserved outcomes of Bond's built-in structural support check, computed rather than stored.

    Application-specific assessments should use their own enums, without redefining these meanings.
    """

    SUPPORTED = "supported"
    PARTIALLY_SUPPORTED = "partially_supported"
    UNSUPPORTED = "unsupported"
    UNKNOWN = "unknown"
    NOT_APPLICABLE = "not_applicable"


class SupportReason(StrEnum):
    UNDECLARED = "undeclared"
    UNSOURCED = "unsourced"
    UNREACHABLE = "unreachable"  # a version neither in the workspace nor in one it links to
    LIMIT = "limit"
    DEPTH_LIMIT = "depth_limit"
    CYCLE = "cycle"
    INVALID_REFERENCE = "invalid_reference"
    NO_REQUIRED_CONTENT = "no_required_content"


@dataclass(frozen=True)
class Declarations:
    """Declarations overlapping a selection, and exact gaps under format coverage rules.

    Citations retain their full subject spans. This report makes no recursive support judgment.
    PDF gaps describe uncovered geometry, not extracted text or detected factual assertions.
    """

    ref: Ref
    citations: tuple[StoredCitation, ...]
    undeclared: tuple[Ref, ...]

    def to_dict(self) -> JsonObject:
        return {"ref": self.ref.to_dict(), "citations": [c.to_dict() for c in self.citations],
                "undeclared": [r.to_dict() for r in self.undeclared]}


@dataclass(frozen=True)
class SupportRegion:
    ref: Ref
    status: SupportStatus

    def to_dict(self) -> JsonObject:
        return {"ref": self.ref.to_dict(), "status": self.status.value}


@dataclass(frozen=True)
class SupportIssue:
    ref: Ref
    reason: SupportReason
    path: tuple[Ref, ...]  # one ordered explanatory route, not necessarily the shortest

    def to_dict(self) -> JsonObject:
        return {"ref": self.ref.to_dict(), "reason": self.reason.value,
                "path": [r.to_dict() for r in self.path]}


@dataclass(frozen=True)
class SupportReport:
    """Structural support to declared sources, not entailment, authority, or an integrity recheck.

    Regions give disjoint coverage outcomes for the queried content; the exact subdivision may change.
    Unknown regions take precedence in the overall status. Results are recomputed for each query against
    the workspace's currently available evidence; no assessment is stored on a version.
    """

    ref: Ref
    status: SupportStatus
    regions: tuple[SupportRegion, ...]
    issues: tuple[SupportIssue, ...]

    def to_dict(self) -> JsonObject:
        return {"ref": self.ref.to_dict(), "status": self.status.value,
                "regions": [r.to_dict() for r in self.regions], "issues": [i.to_dict() for i in self.issues]}


@dataclass(frozen=True)
class Hit:
    ref: Ref  # the matched text itself
    workspace: str  # the name of the workspace the version is in: this one, or one it links to
    documents: list[str]  # names its host lists the version under there
    format: Format
    snippet: str
    context: Context  # display aids: line and headings, keys, or row and column
    declarations: Declarations

    @property
    def kinds(self) -> frozenset[CitationKind]:
        """All kinds overlapping the match; use declarations for coverage."""
        return frozenset(c.kind for c in self.declarations.citations)

    def to_dict(self) -> JsonObject:
        return {"ref": self.ref.to_dict(), "workspace": self.workspace, "documents": self.documents,
                "format": self.format.value, "snippet": self.snippet, "context": self.context.to_dict(),
                "kinds": sorted(k.value for k in self.kinds), "declarations": self.declarations.to_dict()}


@dataclass(frozen=True)
class WriteResult:
    version: VersionId  # the ref the host kept the version under


@dataclass(frozen=True)
class TranscriptionOf:
    """A version that transcribes another, and the names its host lists it under."""

    version: VersionId
    documents: list[str]

    def to_dict(self) -> JsonObject:
        return {"version": self.version, "documents": self.documents}


@dataclass(frozen=True)
class TraceEdge:
    """A citation linking a node of a trace to the next ones."""

    node: Ref  # the ref the citation's claim overlaps
    citation: StoredCitation  # its supports are the next nodes


@dataclass(frozen=True)
class Trace:
    """Provenance from root down to its sources, as a DAG: each distinct ref is one node."""

    root: Ref
    nodes: list[Ref]  # nearest first
    edges: list[TraceEdge]
    complete: bool  # False if node/depth limits omitted traversal; unreachable versions are reported separately
    # Versions of nodes in neither this workspace nor any it links to: nothing more is known of them here.
    unreachable: frozenset[VersionId] = frozenset()
    support: SupportReport | None = None  # whether root rests on declared sources: check_support of the same walk

    def edges_at(self, node: Ref) -> list[TraceEdge]:
        """The edges out of one node: none for an uncited node, one past max_depth, or an unreachable one."""
        return [e for e in self.edges if e.node == node]


# --- errors ------------------------------------------------------------------


class BondError(Exception):
    pass


class UnknownVersion(BondError):
    def __str__(self) -> str:
        return f"unknown version {self.args[0]!r}"


class UnknownDocument(BondError):
    def __str__(self) -> str:
        return f"unknown document {self.args[0]!r}"


class CorruptVersion(BondError):
    """A stored version's bytes can't be read as it: they are missing, or aren't well-formed in its format.

    verify() says what is wrong with every version, without raising.
    """

    def __init__(self, version: VersionId, reason: str):
        super().__init__(f"version {version[:12]}… can't be read: {reason}")
        self.version = version


class IssueCode(Enum):
    # Integrity: always checked, at write and by verify.
    INVALID_CONTENT = "invalid_content"  # content is not well-formed in its format
    BAD_LOCATOR = "bad_locator"  # malformed, or outside its document
    UNKNOWN_VERSION = "unknown_version"  # support points at a version that doesn't exist
    # Only from verify: a version rests on one in neither this workspace nor any it links to (a link was removed,
    # say), so that part can't be checked here. Not a failure: the id still commits to it.
    UNREACHABLE = "unreachable"
    INVALID_CITATION = "invalid_citation"  # kind validator rejected it; message says why
    QUOTE_MISMATCH = "quote_mismatch"  # QUOTE claim text differs from its support
    CIRCULAR_SUPPORT = "circular_support"  # citations in the document support each other in a loop
    # Policy: what the policy a version is checked against requires.
    UNCOVERED_CLAIM = "uncovered_claim"  # words no citation covers
    KIND_NOT_ALLOWED = "kind_not_allowed"  # a citation of a kind the policy doesn't allow
    # Names: never Bond's own checks. A host that lists what is written under the names writers give (bond.folder)
    # raises these from put when it won't put a version where it was asked.
    INVALID_NAME = "invalid_name"  # a name the host can't list a document under
    DOCUMENT_EXISTS = "document_exists"  # the name is taken, and the writer didn't say it replaces what is there
    STALE_BASE = "stale_base"  # the name has moved past the version the writer said it replaces
    # Stored data: only by verify.
    BLOB_MISSING = "blob_missing"  # a version's bytes are gone from its host
    BLOB_MISMATCH = "blob_mismatch"  # a version's bytes don't hash to its content hash
    ID_MISMATCH = "id_mismatch"  # a citation doesn't hash to its id
    PIN_MISMATCH = "pin_mismatch"  # what a support's ref names now isn't what it named when it was cited


@dataclass(frozen=True)
class Issue:
    """A problem found by a write, a check or verify: what is wrong, and where."""

    code: IssueCode
    message: str
    _: KW_ONLY
    citation_index: int | None = None  # the citation it is about, by its place in the citations written
    support_index: int | None = None  # for a problem with one of that citation's supports, which one
    cycle: tuple[int, ...] = ()  # for CIRCULAR_SUPPORT, the citations in the loop, in the order each rests on the next
    locator: Locator | None = None
    hint: str | None = None
    version: VersionId | None = None  # set by verify, which checks many versions; None for the one being written

    def __str__(self) -> str:
        version = f"{self.version[:12]}…: " if self.version else ""
        support = f", support {self.support_index}" if self.support_index is not None else ""
        where = f" (citation {self.citation_index}{support})" if self.citation_index is not None else ""
        hint = f" Hint: {self.hint}" if self.hint else ""
        return f"{version}[{self.code.value}]{where} {self.message}{hint}"


class WriteError(BondError):
    def __init__(self, errors: list[Issue]):
        self.errors = errors
        super().__init__(f"{len(errors)} error(s):\n" + "\n".join(f"  {e}" for e in errors))

    @property
    def codes(self) -> list[IssueCode]:
        return [e.code for e in self.errors]


@dataclass(frozen=True)
class CitationCounts:
    """Per version, for the viewer: how many citations, how many rest on the version itself, and whether a
    whole-version SOURCE covers it."""

    citations: int
    self_supported: int
    whole_source: bool


class CitationEdge(NamedTuple):
    """Citations of one kind from one version resting on another. For the viewer."""

    citing: VersionId
    cited: VersionId
    kind: CitationKind
    citations: int
