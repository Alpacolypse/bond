"""Bounded structural support checks. CitationCoverage and graph reachability are not semantic evidence quality."""

from __future__ import annotations

from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from itertools import pairwise
from typing import Protocol

from .locators import RANGED, JsonLocator, Locator, PdfLocator, TableLocator, contains, narrowed, overlaps, range_of
from .models import (
    CitationKind,
    ContentRef,
    ProvenanceTraceEdge,
    SourceChainIssue,
    SourceChainReason,
    SourceChainRegion,
    SourceChainReport,
    SourceChainStatus,
    StoredCitation,
    VersionId,
)
from .parsers.base import ParsedDoc


class Graph(Protocol):
    """What a support check reads: a workspace's versions, parsed, and the citations they were written with."""

    async def parsed(self, version: VersionId) -> ParsedDoc | None:
        """A version, parsed; None if it is in neither the workspace nor any it links to."""
        ...

    async def list_citations(self, version_id: VersionId) -> list[StoredCitation]:
        """The citations a version the workspace can read was written with."""
        ...

    async def prefetch(self, versions: Sequence[VersionId]) -> None:
        """Read what these versions need in one batch, before the walk looks at them one by one."""
        ...


S = SourceChainStatus
R = SourceChainReason


def partition(doc: ParsedDoc, within: Locator, claims: list[Locator]) -> list[Locator]:
    """Disjoint inspectable regions at declaration boundaries. No semantic subdivision is inferred."""
    result: list[Locator] = []
    for unit in doc.coverage_units(within):
        relevant = [c for c in claims if overlaps(c, unit)]
        if isinstance(unit, PdfLocator):
            x0, y0, x1, y1 = unit.bbox
            xs, ys = {x0, x1}, {y0, y1}
            for c in relevant:
                if isinstance(c, PdfLocator):
                    xs.update(x for x in (c.bbox[0], c.bbox[2]) if x0 < x < x1)
                    ys.update(y for y in (c.bbox[1], c.bbox[3]) if y0 < y < y1)
            xx, yy = sorted(xs), sorted(ys)
            result.extend(PdfLocator(unit.page, (a, c, b, d))
                          for a, b in pairwise(xx) for c, d in pairwise(yy))
            continue
        if not isinstance(unit, RANGED):
            result.append(unit)
            continue
        text = doc.read_text(unit) or ""
        start, end = range_of(unit) or (0, len(text))
        # JSON numbers and booleans are indivisible; only strings accept ranges.
        if isinstance(unit, JsonLocator) and doc.locator_problem(JsonLocator(unit.position_path, (start, end))) is not None:
            result.append(unit)
            continue
        cuts = {start, end}
        for c in relevant:
            if isinstance(c, RANGED) and (bounds := range_of(c)) is not None:
                cuts.update(n for n in bounds if start < n < end)
        if len(cuts) == 2:
            # A range over a whole value is that value; take the claim's form so containment sees it covers it.
            whole = None if range_of(unit) is not None else next(
                (c for c in relevant if isinstance(c, (JsonLocator, TableLocator)) and c.span == (start, end)), None)
            result.append(whole or unit)
            continue
        ordered = sorted(cuts)
        for a, b in pairwise(ordered):
            while a < b and text[a - start].isspace():
                a += 1
            while b > a and text[b - start - 1].isspace():
                b -= 1
            if a == b:
                continue
            result.extend(doc.coverage_units(narrowed(unit, a, b)))  # discard punctuation-only pieces and trim gaps
    return result


def aggregate(statuses: list[SourceChainStatus]) -> SourceChainStatus:
    values = set(statuses) - {S.NOT_APPLICABLE}
    if S.UNRESOLVED in values:
        return S.UNRESOLVED
    if not values:
        return S.NOT_APPLICABLE
    if values == {S.COMPLETE}:
        return S.COMPLETE
    if values == {S.INCOMPLETE}:
        return S.INCOMPLETE
    return S.PARTIAL


@dataclass
class _Node:
    parts: list[tuple[Locator, list[StoredCitation]]] = field(default_factory=list)
    dependencies: list[ContentRef] = field(default_factory=list)
    fixed: SourceChainStatus | None = None
    cycle: bool = False


@dataclass(frozen=True)
class Walk:
    """One walk of a reference's provenance: the trace it followed and the support it found.

    max_depth bounds the hops of citations followed, for the trace and its support alike: a node max_depth hops
    from the root is reached but not stepped into, so if citations cover it, its support is unknown (depth_limit).
    nodes are the references reached, nearest first, each once at its shortest distance (those past limit left
    out); edges, a citation from each stepped node whose claim covers part of it; complete, whether neither
    budget cut the walk short.
    """

    nodes: list[ContentRef]
    edges: list[ProvenanceTraceEdge]
    traversal_complete: bool
    report: SourceChainReport


async def check_source_chains(graph: Graph, root: ContentRef, max_depth: int | None, limit: int) -> SourceChainReport:
    """The support report of one walk from root (see walk)."""
    return (await walk(graph, root, max_depth, limit)).report


async def walk(graph: Graph, root: ContentRef, max_depth: int | None, limit: int) -> Walk:
    """Read each distinct reference at most once, breadth first, recording the trace it follows; then evaluate the
    graph without recursion.

    Paths retain one route to each issue, avoiding exponential expansion of shared ancestry.
    The limit counts references, including the root, rather than versions or citation edges.
    """
    if limit < 1:
        raise ValueError("limit must be at least 1")
    if max_depth is not None and max_depth < 0:
        raise ValueError("max_depth must be non-negative or None")
    nodes = {root: _Node()}
    paths: dict[ContentRef, tuple[ContentRef, ...]] = {root: (root,)}
    pending = deque([(root, 0)])
    admitted = 1
    issues: list[SourceChainIssue] = []
    owned: dict[VersionId, list[StoredCitation]] = {}
    reached: list[ContentRef] = [root]  # the trace's nodes, nearest first
    edges: list[ProvenanceTraceEdge] = []
    complete = True

    def issue(ref: ContentRef, reason: SourceChainReason, via: ContentRef) -> None:
        path = paths[via]
        if path[-1] != ref:
            path += (ref,)
        item = SourceChainIssue(ref, reason, path)
        if item not in issues:
            issues.append(item)

    fetched: set[VersionId] = set()
    while pending:
        if pending[0][0].version_id not in fetched:  # a new level: read every version waiting, in one batch
            level = [r.version_id for r, _ in pending if r.version_id not in fetched]
            await graph.prefetch(level)
            fetched.update(level)
        ref, depth = pending.popleft()
        node = nodes[ref]
        doc = await graph.parsed(ref.version_id)
        if doc is None:
            node.fixed = S.UNRESOLVED
            issue(ref, R.UNREACHABLE, ref)
            continue
        if doc.locator_problem(ref.locator) is not None:
            node.fixed = S.INCOMPLETE
            issue(ref, R.INVALID_REFERENCE, ref)
            continue
        if ref.version_id not in owned:
            owned[ref.version_id] = await graph.list_citations(ref.version_id)
        citations = [c for c in owned[ref.version_id] if overlaps(c.subject, ref.locator)]
        if citations and max_depth is not None and depth >= max_depth:  # reached, but not stepped into
            node.fixed = S.UNRESOLVED
            issue(ref, R.DEPTH_LIMIT, ref)
            complete = False
            continue
        relevant: dict[str, StoredCitation] = {}
        for part in partition(doc, ref.locator, [c.subject for c in citations]):
            covering = [c for c in citations if contains(c.subject, part)]
            node.parts.append((part, covering))
            if not covering:
                issue(ContentRef(ref.version_id, part), R.UNDECLARED, ref)
            relevant.update((c.id, c) for c in covering)
        edges.extend(ProvenanceTraceEdge(ref, c) for c in relevant.values())
        for c in relevant.values():
            if c.kind is CitationKind.SOURCE:
                continue
            if c.kind is CitationKind.UNSOURCED:
                issue(ContentRef(ref.version_id, c.subject), R.UNSOURCED, ref)
                continue
            if not c.evidence_refs:
                issue(ContentRef(ref.version_id, c.subject), R.UNDECLARED, ref)
            for support in c.evidence_refs:
                if support not in node.dependencies:
                    node.dependencies.append(support)
                if support in nodes:
                    continue
                paths[support] = paths[ref] + (support,)
                nodes[support] = _Node()
                if admitted >= limit:
                    nodes[support].fixed = S.UNRESOLVED
                    issue(support, R.LIMIT, support)
                    complete = False
                else:
                    admitted += 1
                    reached.append(support)
                    pending.append((support, depth + 1))

    # Iterative DFS finds cycles and produces dependency-before-parent evaluation order.
    order: list[ContentRef] = []
    finished: set[ContentRef] = set()
    active: list[ContentRef] = []  # the path being explored, root first
    stack = [(root, False)]
    while stack:
        ref, leaving = stack.pop()
        if leaving:
            active.pop()
            finished.add(ref)
            order.append(ref)
            continue
        if ref in finished:
            continue
        if ref in active:
            for member in active[active.index(ref):]:
                nodes[member].cycle = True
            issue(ref, R.CYCLE, ref)
            continue
        active.append(ref)
        stack.append((ref, True))
        stack.extend((d, False) for d in reversed(nodes[ref].dependencies))

    # Unknown propagates through cycles too; DFS order alone cannot propagate a back-edge's unknown.
    parents: dict[ContentRef, list[ContentRef]] = {}
    for ref, node in nodes.items():
        for dep in node.dependencies:
            parents.setdefault(dep, []).append(ref)
    unresolved = {ref for ref, node in nodes.items() if node.fixed is S.UNRESOLVED}
    queue = deque(unresolved)
    while queue:
        for parent in parents.get(queue.popleft(), []):
            if parent not in unresolved:
                unresolved.add(parent)
                queue.append(parent)

    results: dict[ContentRef, SourceChainStatus] = {}
    regions: dict[ContentRef, tuple[SourceChainRegion, ...]] = {}
    for ref in order:
        node = nodes[ref]
        if node.fixed is not None:
            results[ref] = node.fixed
            regions[ref] = (SourceChainRegion(ref, node.fixed),)
            continue
        parts = []
        for loc, citations in node.parts:
            states = []
            if not citations or node.cycle:
                states.append(S.INCOMPLETE)
            for c in citations:
                if c.kind is CitationKind.SOURCE:
                    states.append(S.COMPLETE)
                elif c.kind is CitationKind.UNSOURCED or not c.evidence_refs:
                    states.append(S.INCOMPLETE)
                else:
                    for dep in c.evidence_refs:
                        status = S.UNRESOLVED if dep in unresolved else results.get(dep, S.INCOMPLETE)
                        # An unresolved back edge without missing data is a detected cycle.
                        if status is S.NOT_APPLICABLE:
                            issue(dep, R.NO_REQUIRED_CONTENT, ref)
                        # A whole cited support must pass; its partial result cannot be mapped onto claim words.
                        states.append(S.COMPLETE if status is S.COMPLETE else
                                      S.UNRESOLVED if status is S.UNRESOLVED else S.INCOMPLETE)
            status = (S.UNRESOLVED if S.UNRESOLVED in states else
                      S.INCOMPLETE if S.INCOMPLETE in states else S.COMPLETE)
            parts.append(SourceChainRegion(ContentRef(ref.version_id, loc), status))
        regions[ref] = tuple(parts)
        results[ref] = aggregate([p.status for p in parts])
    return Walk(reached, edges, complete, SourceChainReport(root, results[root], regions[root], tuple(issues)))
