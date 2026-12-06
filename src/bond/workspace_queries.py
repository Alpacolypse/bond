"""Citation graph and listing queries within one workspace.

These operate on domain records; presentation and response schemas belong to transports.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .models import CitationCounts, CitationEdge, CitationKind, StoredCitation, VersionId

if TYPE_CHECKING:
    from .engine import Bond

_WHOLE_VERSION = {"type": "version"}


async def citing(bond: Bond, version: VersionId) -> list[StoredCitation]:
    """Citations, from any version listed here, with at least one support in version."""
    return [
        c
        for r in await bond._source.written_records()
        for c in r.citations
        if any(s.version_id == version for s in c.evidence_refs)
    ]


async def cited_elsewhere(bond: Bond) -> list[VersionId]:
    """Versions supports here point at that aren't listed here."""
    here = {d.version_id for d in await bond._source.list_documents()}
    found: dict[VersionId, None] = {}
    for r in await bond._source.written_records():
        for c in r.citations:
            for s in c.evidence_refs:
                if s.version_id not in here:
                    found.setdefault(s.version_id)
    return list(found)


async def citation_counts(bond: Bond) -> dict[VersionId, CitationCounts]:
    """Per version with citations, for the viewer."""
    return {
        r.version_info.id: CitationCounts(
            len(r.citations),
            sum(1 for c in r.citations if any(s.version_id == r.version_info.id for s in c.evidence_refs)),
            any(c.kind is CitationKind.SOURCE and c.subject.to_dict() == _WHOLE_VERSION for c in r.citations),
        )
        for r in await bond._source.list_records()
        if r.citations
    }


async def citation_edges(bond: Bond) -> list[CitationEdge]:
    """Supports between distinct versions, counted by citing version, cited version and kind. For the viewer."""
    found: dict[tuple[VersionId, VersionId, CitationKind], set[str]] = {}
    for r in await bond._source.written_records():
        for c in r.citations:
            for s in c.evidence_refs:
                if s.version_id != r.version_info.id:
                    found.setdefault((r.version_info.id, s.version_id, c.kind), set()).add(c.id)
    return [CitationEdge(a, b, kind, len(ids)) for (a, b, kind), ids in found.items()]


async def stored_citations(bond: Bond, version: VersionId) -> list[StoredCitation]:
    """Stored citations in ID order, without reading content; empty if unavailable."""
    owner = await bond._owner(version)
    return [] if owner is None else await owner._citations_here(version)
