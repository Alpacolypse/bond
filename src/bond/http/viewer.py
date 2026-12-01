"""Whole-workspace reads for the viewer, as the JSON shapes in ui/API.md.

Built on the core API: nothing here is a provenance rule. Display data (names,
formats, text, node ids) is added here, not by the core. Versions have no names
of their own; a version is shown under the first name its host lists it under.

Locators are shown as stored, except that a JSON value is named by its pointer
(shown), and a locator sent back in that form is positioned in its version
(located): Bond stores JSON locators as positional paths, which hold no keys.

A version in a workspace this one links to is shown like one of its own, with the name of the workspace it is
in. A version no reachable workspace holds (its link was removed, say) is shown as what it is: an id that
something here rests on, with nothing else known about it here.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import TypedDict

from .. import inspection, workspace_queries
from ..engine import Bond
from ..formats import spec
from ..inspection import covering_kinds
from ..jsonvalue import JsonObject, JsonValue
from ..locators import JsonLocator, Locator, LocatorError, WholeVersionLocator, locator_from_dict
from ..models import (
    CitationKind,
    ContentRef,
    SearchMatch,
    StoredCitation,
    Version,
    VersionId,
)

# A store with more versions than this is browsed document by document, not drawn whole.
GRAPH_LIMIT = 300


# --- the shapes of ui/API.md ---------------------------------------------------------


class RefView(TypedDict):
    version: str
    locator: JsonObject


class VersionSummary(TypedDict):
    version: str
    workspace: str  # the workspace it is in: this one, or one this one links to
    content_hash: str
    name: str
    title: str | None
    documents: list[str]
    format: str


class VersionDetail(VersionSummary):
    content: str | None


class GraphNode(TypedDict):
    """A VersionSummary with its citation counts; for an unreachable version, its id with nulls."""

    version: str
    workspace: str | None
    content_hash: str | None
    name: str
    title: str | None
    documents: list[str]
    format: str | None
    citation_count: int
    self_citation_count: int
    is_source: bool
    unreachable: bool


GraphEdge = TypedDict("GraphEdge", {"id": str, "from": str, "to": str, "count": int, "kinds": dict[str, int]})


class Graph(TypedDict):
    nodes: list[GraphNode]
    edges: list[GraphEdge]


class Neighborhood(Graph):
    center: str
    depth: int
    truncated: bool


class WorkspaceView(TypedDict):
    id: str
    name: str
    created_at: str


class Overview(TypedDict):
    workspace: WorkspaceView
    version_count: int
    document_count: int
    unreachable_count: int
    graph_limit: int


class DocumentRow(TypedDict):
    name: str
    title: str | None
    ref: str
    format: str


class DocumentsPage(TypedDict):
    total: int
    offset: int
    documents: list[DocumentRow]


class SupportView(TypedDict):
    version: str
    locator: JsonObject
    name: str
    format: str | None
    text: str | None
    unreachable: bool


class CitationView(TypedDict):
    id: str
    owner_version: str
    kind: str
    claim: JsonObject
    claim_text: str | None
    supports: list[SupportView]


class UnitView(TypedDict):
    locator: JsonObject
    kinds: list[str]
    text: str | None


class Annotations(TypedDict):
    units: list[UnitView]
    gaps: list[JsonObject]


class DeclaredCitation(TypedDict):
    id: str
    owner_version: str
    kind: str
    claim: JsonObject
    supports: list[RefView]


class DeclarationsView(TypedDict):
    ref: RefView
    citations: list[DeclaredCitation]
    undeclared: list[RefView]


class RegionView(TypedDict):
    ref: RefView
    status: str


class SupportIssueView(TypedDict):
    ref: RefView
    reason: str
    path: list[RefView]


class SupportReportView(TypedDict):
    ref: RefView
    status: str
    regions: list[RegionView]
    issues: list[SupportIssueView]


class TraceNode(TypedDict):
    id: str
    version: str
    name: str
    format: str | None
    locator: JsonObject
    kinds: list[str]
    text: str | None
    unreachable: bool


TraceEdgeView = TypedDict("TraceEdgeView", {"citation_id": str, "kind": str, "from": str, "to": list[str],
                                            "claim": JsonObject})


class TraceView(TypedDict):
    root: str
    nodes: list[TraceNode]
    edges: list[TraceEdgeView]


class SearchHitView(TypedDict):
    ref: RefView
    workspace: str
    documents: list[str]
    format: str
    snippet: str
    context: JsonObject
    kinds: list[str]
    declarations: DeclarationsView


class TextView(TypedDict):
    text: str | None


# --- reads -----------------------------------------------------------------------------------


class Summaries:
    """VersionSummary shapes, with the names each version is listed under read once.

    A version is shown under its home: the first name its host lists it under, in the workspace that holds it (this
    one, or one it links to).
    """

    def __init__(self, bond: Bond):
        self.bond = bond
        self._names: dict[VersionId, list[str]] = {}

    async def list_document_names(self, v: VersionId) -> list[str]:
        if v not in self._names:
            self._names[v] = await inspection.list_document_names(self.bond, v)
        return self._names[v]

    async def summary(self, version: Version) -> VersionSummary:
        names = await self.list_document_names(version.id)
        owner = await inspection.held_by(self.bond, version.id)
        home = await owner.find_document(names[0]) if names else None
        return {
            "version": version.id, "workspace": owner.workspace.name,
            "content_hash": version.content_hash, "format": version.format.value,
            "name": names[0] if names else version.id[:12],
            "title": home.title if home else None, "documents": names,
        }

    async def detail(self, version: Version) -> VersionDetail:
        """A version's summary, and its text if it has text of its own."""
        summary = await self.summary(version)
        text = await self.bond.read_text(ContentRef(version.id, WholeVersionLocator())) if spec(version.format).supports_text_queries else None
        return {**summary, "content": text}


def node(summary: VersionSummary, citation_count: int, self_citation_count: int, is_source: bool) -> GraphNode:
    """A version the workspace can read as a graph node."""
    return {**summary, "citation_count": citation_count, "self_citation_count": self_citation_count,
            "is_source": is_source, "unreachable": False}


def unreachable_node(v: VersionId) -> GraphNode:
    """A GraphNode for a version no reachable workspace holds: only its id is known here."""
    return {
        "version": v, "workspace": None, "content_hash": None, "name": v[:12], "title": None, "documents": [],
        "format": None, "citation_count": 0, "self_citation_count": 0, "is_source": False, "unreachable": True,
    }


async def read_node(bond: Bond, summaries: Summaries, v: VersionId, cited: list[StoredCitation]) -> GraphNode:
    """A graph node for a version bond can read, from the citations it was written with."""
    return node(await summaries.summary(await inspection.get_version(bond, v)), len(cited),
                sum(any(s.version_id == v for s in c.evidence_refs) for c in cited),
                any(c.kind is CitationKind.SOURCE and isinstance(c.subject, WholeVersionLocator) for c in cited))


async def shown(bond: Bond, ref: ContentRef) -> JsonObject:
    """A ref's locator as the viewer shows it: as stored, but a JSON value by its pointer.

    A JSON value in an unreachable version is shown by its stored position: only its version knows the keys."""
    locator = ref.locator
    if not isinstance(locator, JsonLocator) or await inspection.owner(bond, ref.version_id) is None:
        return locator.to_dict()
    d: JsonObject = {"type": "json", "pointer": await inspection.pointer(bond, ref)}
    if locator.span is not None:
        d["start"], d["end"] = locator.span
    return d


async def shown_ref(bond: Bond, ref: ContentRef) -> RefView:
    return {"version": ref.version_id, "locator": await shown(bond, ref)}


async def located(bond: Bond, version: VersionId, d: Mapping[str, JsonValue]) -> Locator:
    """A locator in version from the form shown gives; raises LocatorError or ValueError if it names nothing.

    A JSON value is named by its pointer only: a pointer from the wrong version fails, where a position would
    name some other value.
    """
    if d.get("type") != "json":
        return locator_from_dict(d)
    if extra := set(d) - {"type", "pointer", "start", "end"}:
        raise LocatorError(f"unexpected locator keys: {sorted(extra)}; a json value here is named by its "
                           '"pointer" (inspection.pointer translates a stored path)')
    pointer, start, end = d.get("pointer"), d.get("start"), d.get("end")
    if not isinstance(pointer, str):
        raise LocatorError('a json locator here names its value by "pointer", a JSON Pointer string')
    if start is None and end is None:
        return (await inspection.locate_pointer(bond, version, pointer)).locator
    if not (isinstance(start, int) and isinstance(end, int)):
        raise LocatorError(f"a json locator's range is two integers, start and end; got {start!r} and {end!r}")
    return (await inspection.locate_pointer(bond, version, pointer, (start, end))).locator


async def serialize_citations(bond: Bond, cited: list[StoredCitation]) -> list[CitationView]:
    """Citations with the text and version names a viewer shows beside them."""
    versions: dict[VersionId, Version | None] = {}
    names = Summaries(bond)

    async def version(v: VersionId) -> Version | None:
        if v not in versions:
            versions[v] = None if await inspection.owner(bond, v) is None else await inspection.get_version(bond, v)
        return versions[v]

    async def name(v: VersionId) -> str:
        listed = await names.list_document_names(v) if await version(v) else []
        return listed[0] if listed else v[:12]

    async def snippet(r: ContentRef) -> str | None:
        # A whole version's text is the document itself; viewers already have it.
        return None if isinstance(r.locator, WholeVersionLocator) or await version(r.version_id) is None else await bond.read_text(r)

    async def support(s: ContentRef) -> SupportView:
        stored = await version(s.version_id)
        return {"version": s.version_id, "locator": await shown(bond, s), "name": await name(s.version_id),
                "format": stored.format.value if stored else None, "text": await snippet(s), "unreachable": stored is None}

    return [
        {"id": c.id, "owner_version": c.version_id, "kind": c.kind.value,
         "claim": await shown(bond, ContentRef(c.version_id, c.subject)), "claim_text": await snippet(ContentRef(c.version_id, c.subject)),
         "supports": [await support(s) for s in c.evidence_refs]}
        for c in cited
    ]


async def graph(bond: Bond) -> Graph:
    """Every version as a node, with citations between versions aggregated into edges.

    Computed from citation rows alone, without parsing any version.
    """
    counts = await workspace_queries.citation_counts(bond)
    summaries = Summaries(bond)
    nodes = []
    for version in await inspection.versions(bond):
        c = counts.get(version.id)
        nodes.append(node(await summaries.summary(version), c.citations if c else 0, c.self_supported if c else 0,
                          c.whole_source if c else False))
    for v in await workspace_queries.cited_elsewhere(bond):  # cited here, held by a workspace this one links to or by none
        nodes.append(unreachable_node(v) if await inspection.owner(bond, v) is None else
                     await read_node(bond, summaries, v, await workspace_queries.stored_citations(bond, v)))
    edges: dict[tuple[str, str], GraphEdge] = {}
    for edge in await workspace_queries.citation_edges(bond):
        a, b = edge.citing, edge.cited
        e = edges.setdefault((a, b), {"id": f"{a}->{b}", "from": a, "to": b, "count": 0, "kinds": {}})
        e["count"] += edge.citations
        e["kinds"][edge.kind.value] = edge.citations
    return {"nodes": nodes, "edges": list(edges.values())}


async def overview(bond: Bond, graph_limit: int) -> Overview:
    """Which workspace this is and how big, so a viewer can choose between the whole graph and browsing
    documents. Only versions stored in the workspace itself are counted, besides the unreachable ones it cites."""
    ws = bond.workspace
    unreachable = [v for v in await workspace_queries.cited_elsewhere(bond) if await inspection.owner(bond, v) is None]
    return {"workspace": {"id": ws.id, "name": ws.name, "created_at": ws.created_at},
            "version_count": len(await inspection.versions(bond)), "document_count": len(await bond.list_documents()),
            "unreachable_count": len(unreachable), "graph_limit": graph_limit}


async def list_documents(bond: Bond, q: str = "", offset: int = 0, limit: int = 50) -> DocumentsPage:
    """A page of documents, by name, whose names or titles contain q (ignoring case), with how many match in all."""
    needle = q.casefold()
    matching = sorted(
        (d for d in await bond.list_documents() if needle in d.name.casefold() or needle in (d.title or "").casefold()),
        key=lambda d: d.name,
    )
    page: list[DocumentRow] = []
    for d in matching[offset:offset + limit]:
        page.append({
            "name": d.name, "title": d.title, "ref": d.version_id, "format": d.format.value,
        })
    return {"total": len(matching), "offset": offset, "documents": page}


async def neighborhood(
    bond: Bond, center: VersionId, depth: int = 2, limit: int = 200, fanout: int = 25,
) -> Neighborhood:
    """The versions within depth citation hops of center, either way, as a graph like graph()'s.

    Breadth first from center, through supports (what a version rests on, here
    or in a linked workspace) and citers in this workspace (what rests on it).
    Every version next to center is included, but
    each one further out brings at most fanout new ones, so a hub (a policy
    every summary cites) doesn't fill the graph with its other citers. At most
    limit versions in all, nearest first; truncated says some were left out.
    Edges are the citations between included versions.
    """
    await inspection.get_version(bond, center)  # UnknownVersion if there is none
    owned: dict[VersionId, list[StoredCitation]] = {}

    async def cited_by_v(v: VersionId) -> list[StoredCitation]:
        if v not in owned:
            owned[v] = await workspace_queries.stored_citations(bond, v)
        return owned[v]

    included, frontier, truncated = [center], [center], False
    seen = {center}
    for _ in range(depth):
        next_frontier = []
        for v in frontier:
            near = [s.version_id for c in await cited_by_v(v) for s in c.evidence_refs]
            near += [c.version_id for c in await workspace_queries.citing(bond, v)]
            brought = 0
            for n in dict.fromkeys(near):
                if n in seen:
                    continue
                if len(included) >= limit or (v != center and brought >= fanout):
                    truncated = True
                    break
                seen.add(n)
                included.append(n)
                next_frontier.append(n)
                brought += 1
        frontier = next_frontier

    summaries = Summaries(bond)
    nodes: list[GraphNode] = []
    edges: dict[tuple[str, str], GraphEdge] = {}
    for v in included:
        if await inspection.owner(bond, v) is None:
            nodes.append(unreachable_node(v))
            continue
        cited = await cited_by_v(v)
        nodes.append(await read_node(bond, summaries, v, cited))
        for c in cited:
            for to in dict.fromkeys(s.version_id for s in c.evidence_refs):
                if to == v or to not in seen:
                    continue
                e = edges.setdefault((v, to), {"id": f"{v}->{to}", "from": v, "to": to, "count": 0, "kinds": {}})
                e["count"] += 1
                e["kinds"][c.kind.value] = e["kinds"].get(c.kind.value, 0) + 1
    return {"center": center, "depth": depth, "truncated": truncated, "nodes": nodes, "edges": list(edges.values())}


async def claim_annotations(bond: Bond, version: VersionId) -> Annotations:
    """A version's claim units, each with the kinds of the citations covering it, and its gaps."""
    owned = await bond.list_citations(version)
    return {
        "units": [
            {"locator": await shown(bond, u), "kinds": _values(covering_kinds(owned, u.locator)), "text": await bond.read_text(u)}
            for u in await inspection.claim_units(bond, version)
        ],
        "gaps": [await shown(bond, g) for g in (await bond.get_citation_coverage(ContentRef(version, WholeVersionLocator()))).uncovered]
        if spec((await inspection.get_version(bond, version)).format).supports_text_queries else [],
    }


async def get_citation_coverage(bond: Bond, ref: ContentRef) -> DeclarationsView:
    """Direct declarations, with display locators (JSON Pointers rather than stored positions)."""
    p = await bond.get_citation_coverage(ref)
    return {"ref": await shown_ref(bond, ref), "undeclared": [await shown_ref(bond, r) for r in p.uncovered],
            "citations": [{"id": c.id, "owner_version": c.version_id, "kind": c.kind.value,
                           "claim": await shown(bond, ContentRef(c.version_id, c.subject)),
                           "supports": [await shown_ref(bond, r) for r in c.evidence_refs]}
                          for c in p.citations]}


async def search_hits(bond: Bond, hits: list[SearchMatch]) -> list[SearchHitView]:
    return [{"ref": await shown_ref(bond, h.content_ref), "workspace": h.workspace, "documents": h.document_names,
             "format": h.format.value,
             "snippet": h.snippet, "context": h.context.to_dict(), "kinds": _values(h.kinds),
             "declarations": await get_citation_coverage(bond, h.content_ref)} for h in hits]


async def check_source_chains(bond: Bond, ref: ContentRef, *, max_depth: int | None = None, limit: int = 1000) -> SupportReportView:
    report = await bond.check_source_chains(ref, max_depth=max_depth, max_references=limit)

    async def view(r: ContentRef) -> RefView:
        # A missing or invalid ancestor can't be shown by pointer: it is shown as stored.
        if await inspection.locator_problem(bond, r) is not None:
            return {"version": r.version_id, "locator": r.locator.to_dict()}
        return await shown_ref(bond, r)

    return {"ref": await view(ref), "status": report.status.value,
            "regions": [{"ref": await view(r.content_ref), "status": r.status.value} for r in report.regions],
            "issues": [{"ref": await view(i.content_ref), "reason": i.reason.value, "path": [await view(r) for r in i.path]}
                       for i in report.issues]}


async def trace_provenance(bond: Bond, ref: ContentRef, max_depth: int | None = None) -> TraceView:
    """bond.trace_provenance with node ids and each node's name, format, covering kinds and text; an unreachable node has
    only its id and locator."""
    t = await bond.trace_provenance(ref, max_depth)
    owned: dict[VersionId, list[StoredCitation]] = {}
    summaries = Summaries(bond)
    nodes: list[TraceNode] = []
    for r in t.nodes:
        v = r.version_id
        if v in t.unreachable:
            nodes.append({"id": await node_id(bond, r), "version": v, "name": v[:12], "format": None,
                          "locator": await shown(bond, r), "kinds": [], "text": None, "unreachable": True})
            continue
        if v not in owned:
            owned[v] = await bond.list_citations(v)
        version = await inspection.get_version(bond, v)
        listed = await summaries.list_document_names(v)
        nodes.append({
            "id": await node_id(bond, r), "version": v, "name": listed[0] if listed else v[:12],
            "format": version.format.value, "locator": await shown(bond, r),
            "kinds": _values(covering_kinds(owned[v], r.locator)), "text": await bond.read_text(r), "unreachable": False,
        })
    edges: list[TraceEdgeView] = [
        {"citation_id": e.citation.id, "kind": e.citation.kind.value, "from": await node_id(bond, e.node),
         "to": [await node_id(bond, s) for s in e.citation.evidence_refs],
         "claim": await shown(bond, ContentRef(e.citation.version_id, e.citation.subject))}
        for e in t.edges
    ]
    return {"root": await node_id(bond, t.root), "nodes": nodes, "edges": edges}


async def node_id(bond: Bond, ref: ContentRef) -> str:
    return f"{ref.version_id}:{json.dumps(await shown(bond, ref), sort_keys=True, separators=(',', ':'))}"


def _values(kinds: frozenset[CitationKind]) -> list[str]:
    return sorted(k.value for k in kinds)
