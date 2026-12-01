"""Lower-level reads over one workspace, for tools built on the core: version records, the names a version is
listed under, where a span is and the text around it, a version's claim units, and JSON Pointers.

The viewer and the authoring layer use these to show evidence to people and agents; most callers of Bond never
need them.
"""

from __future__ import annotations

from .api import Bond
from .locators import JsonLocator, Locator, Span, overlaps
from .models import (
    CitationCounts,
    CitationEdge,
    CitationKind,
    ContentRef,
    Format,
    StoredCitation,
    Version,
    VersionId,
)
from .parsers import JsonDoc, Malformed


async def get_version(bond: Bond, version: VersionId) -> Version:
    """A version's record (its format and content hash), here or in a workspace this one links to;
    raises UnknownVersionId if none."""
    return await bond._version(version)


async def versions(bond: Bond) -> list[Version]:
    """Every version the workspace's host lists, in its order, each once."""
    return await bond._source.versions()


async def refs(bond: Bond) -> list[VersionId]:
    """Every version bond can name: those its host lists and those they cite, here and in the workspaces it links
    to, each once. What a handle can resolve to."""
    found: dict[VersionId, None] = {}
    for b in [bond, *bond.list_readable_workspaces()]:
        for v in await b._source.versions():
            found.setdefault(v.id)
        for v in await b._source.outside():
            found.setdefault(v)
    return list(found)


async def owner(bond: Bond, version: VersionId) -> Bond | None:
    """The workspace a version is read from: bond itself, or the nearest it links to (directly or not) that holds
    it; None if none does."""
    return await bond._owner(version)


async def held_by(bond: Bond, version: VersionId) -> Bond:
    """The workspace a version is read from (see owner); raises UnknownVersionId if none reachable holds it."""
    return await bond._held(version)


async def list_document_names(bond: Bond, version: VersionId) -> list[str]:
    """The names a version is listed under, in the workspace it is read from (see owner)."""
    return await (await bond._held(version))._source.list_document_names(version)


async def locator_problem(bond: Bond, ref: ContentRef) -> str | None:
    """Why a reference names nothing here: its version is in neither the workspace nor any it links to, or its
    locator isn't valid in it. None if it names something."""
    if await bond._owner(ref.version_id) is None:
        return f"version {ref.version_id[:12]}… isn't in this workspace or any it links to"
    return await bond._locator_problem(ref)


async def readable(bond: Bond, version: VersionId) -> bool:
    """Whether a version's bytes are where its host keeps them, hash to its content hash and are well-formed: what
    reading its text needs. False for one changed or removed behind Bond's back."""
    return not isinstance(await bond._loaded(version), Malformed)


async def describe_location(bond: Bond, ref: ContentRef) -> str:
    """Where a reference is, as a reader would find it: a heading path and line, a JSON path, a page.

    Computed by the format's parser; raises ValueError if the locator isn't valid.
    """
    await bond._check_ref(ref)
    return (await bond._doc(ref.version_id)).where(ref.locator)


async def excerpt(bond: Bond, ref: ContentRef, pad: int = 40) -> tuple[str, str, str]:
    """(text before, text at, text after) a reference, up to pad characters each side; empty if it has no text."""
    await bond._check_ref(ref)
    return (await bond._doc(ref.version_id)).excerpt(ref.locator, pad)


async def claim_units(bond: Bond, version: VersionId) -> list[ContentRef]:
    """A version's claim units in document order: the blocks whose words coverage requires citations for.

    Computed by the format's parser; empty for PDFs.
    """
    return [ContentRef(version, unit) for unit in (await bond._doc(version)).claims()]


async def json_doc(bond: Bond, version: VersionId) -> JsonDoc | None:
    """A stored JSON version, parsed, to translate between JSON Pointers and locators in it; None for another
    format. Raises UnknownVersionId if there is no such version."""
    if (await bond._version(version)).format is not Format.JSON:
        return None
    doc = await bond._doc(version)
    return doc if isinstance(doc, JsonDoc) else None


async def locate_pointer(bond: Bond, version: VersionId, pointer: str, span: Span | None = None) -> ContentRef:
    """The reference to the value a JSON Pointer names in a JSON version, optionally a range in it.

    Bond stores JSON locators as positional paths, which hold no keys; this is how a caller who names a value
    by pointer gets one. Raises ValueError if the version isn't JSON or the pointer names nothing in it.
    """
    doc = await json_doc(bond, version)
    if doc is None:
        raise ValueError(f"version {version[:12]}… is {(await bond._version(version)).format.value}, not json")
    located = doc.locate(pointer, span)
    if located is None:
        raise ValueError(f"json pointer {pointer!r} does not exist in version {version[:12]}…")
    return ContentRef(version, located)


async def pointer(bond: Bond, ref: ContentRef) -> str:
    """The JSON Pointer of the value a JSON reference names; the inverse of locate_pointer.

    Raises ValueError if the reference isn't a JSON locator naming a value in its version.
    """
    doc = await json_doc(bond, ref.version_id)
    if doc is None or not isinstance(ref.locator, JsonLocator):
        raise ValueError(f"a {ref.locator.type.value} locator has no JSON Pointer")
    return doc.pointer(ref.locator)


def covering_kinds(citations: list[StoredCitation], locator: Locator) -> frozenset[CitationKind]:
    """Kinds of the citations, all owned by one version, whose claims overlap a locator in it."""
    return frozenset(c.kind for c in citations if overlaps(c.subject, locator))


# --- whole-workspace reads, for the viewer --------------------------------------------------------


async def stored_citations(bond: Bond, version: VersionId) -> list[StoredCitation]:
    """The citations a version was written with, wherever bond reads it from, in id order and without reading its
    bytes; none if it is unreachable. Bond.list_citations gives them in reading order."""
    owner = await bond._owner(version)
    return [] if owner is None else await owner._citations_here(version)


async def citing(bond: Bond, version: VersionId) -> list[StoredCitation]:
    """Citations in bond's workspace with at least one support in version, whatever span it is."""
    return await bond._source.supported_by(version)


async def cited_elsewhere(bond: Bond) -> list[VersionId]:
    """Versions citations in bond's workspace rest on that aren't stored in it: in workspaces it links to, or
    unreachable (see owner)."""
    return await bond._source.outside()


async def citation_counts(bond: Bond) -> dict[VersionId, CitationCounts]:
    """Per version of bond's workspace with citations: how many, how many rest on itself, and whether a
    whole-version SOURCE covers it."""
    return await bond._source.counts()


async def citation_edges(bond: Bond) -> list[CitationEdge]:
    """Supports between distinct versions, counted by citing version, cited version and kind."""
    return await bond._source.edges()
