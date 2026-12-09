"""A read-only JSON API over the workspaces a deployment offers, for the viewer in ui/. The contract is ui/API.md.

`bond view` (bond.cli) serves it on localhost, with the built UI that ships in the package; bond.mcp's view answers
it in process. Needs the `view` extra (fastapi, uvicorn).
"""

from __future__ import annotations

import os
from importlib import resources
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response

from .. import inspection
from ..engine import Bond
from ..formats import spec
from ..locators import LocatorError, WholeVersionLocator
from ..models import ContentRef, UnknownDocumentName, UnknownVersionId, VersionId
from ..parsers.base import Malformed
from ..parsers.json import load_json
from ..workspaces import WorkspaceProvider
from . import viewer
from .viewer import GRAPH_LIMIT

# The built UI, packaged with bond: ui/'s `npm run build` writes it here.
STATIC = Path(str(resources.files("bond") / "static" / "viewer"))


def _workspace(request: Request, workspace: str | None = None) -> Bond:
    """The workspace a request names, by the name it is offered under; without one, the first offered."""
    offered: WorkspaceProvider = request.app.state.workspaces
    if workspace is None:
        names = offered.list_workspace_names()
        if not names:
            raise HTTPException(404, "no workspaces are offered")
        workspace = names[0]
    try:
        return offered.open_workspace(workspace)
    except KeyError:
        raise HTTPException(404, f"unknown workspace {workspace!r}") from None


SelectedBond = Annotated[Bond, Depends(_workspace)]


def create_app(
    workspaces: WorkspaceProvider, static_dir: str | os.PathLike[str] | None = STATIC, graph_limit: int = GRAPH_LIMIT,
    replay: str | os.PathLike[str] | None = None,
) -> FastAPI:
    """The API over the workspaces a deployment offers, plus the built UI from static_dir.

    workspaces is read on every request, so what it offers may change while the app runs. Every data request selects a workspace by the name
    it is offered under (?workspace=), defaulting to the first offered. Versions in the workspaces a workspace
    links to are read through it, so the viewer can follow a citation into a policy library. /api/graph refuses
    a store of more than graph_limit versions; the UI browses such a store with /api/documents and
    /api/neighborhood instead. replay is a recorded agent session (examples/agent_session.py) for the UI to replay
    over its workspace, served as it is from /api/replay, read on each request.
    """
    app = FastAPI(title="Bond viewer API")
    app.state.workspaces = workspaces

    @app.get("/api/workspaces")
    def list_workspaces() -> list[viewer.WorkspaceView]:
        listed: list[viewer.WorkspaceView] = []
        for name in workspaces.list_workspace_names():
            try:
                w = workspaces.open_workspace(name).workspace
            except KeyError:  # no longer offered since names() was read
                continue
            listed.append({"id": w.id, "name": name})
        return listed

    app.add_middleware(
        CORSMiddleware, allow_origin_regex=r"https?://(localhost|127\.0\.0\.1)(:\d+)?", allow_methods=["GET"],
    )

    @app.exception_handler(UnknownVersionId)
    @app.exception_handler(UnknownDocumentName)
    async def unknown(_: Request, e: UnknownVersionId | UnknownDocumentName) -> JSONResponse:
        return JSONResponse({"detail": str(e)}, status_code=404)

    @app.exception_handler(ValueError)  # a malformed parameter, or a locator that is invalid: includes LocatorError
    async def bad_request(_: Request, e: ValueError) -> JSONResponse:
        return JSONResponse({"detail": str(e)}, status_code=400)

    @app.exception_handler(RequestValidationError)
    async def bad_params(_: Request, e: RequestValidationError) -> JSONResponse:
        problems = "; ".join(f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in e.errors())
        return JSONResponse({"detail": problems}, status_code=400)

    # Handlers are coroutines: Bond reads its host by awaiting it, so a slow read doesn't hold up the others.

    @app.get("/api/overview")
    async def overview(bond: SelectedBond) -> viewer.Overview:
        return await viewer.overview(bond, graph_limit)

    @app.get("/api/graph")
    async def graph(bond: SelectedBond) -> viewer.Graph:
        count = len(await inspection.versions(bond))
        if count > graph_limit:
            raise HTTPException(400, f"the store has {count} versions, more than the {graph_limit} drawn whole; "
                                     "browse it with /api/documents and /api/neighborhood")
        return await viewer.graph(bond)

    @app.get("/api/neighborhood")
    async def neighborhood(bond: SelectedBond, version: str, depth: int = 2, limit: int = 200) -> viewer.Neighborhood:
        if not 0 <= depth <= 5:
            raise HTTPException(400, "depth must be between 0 and 5")
        if not 1 <= limit <= 1000:
            raise HTTPException(400, "limit must be between 1 and 1000")
        return await viewer.neighborhood(bond, VersionId(version), depth, limit)

    @app.get("/api/documents")
    async def list_documents(bond: SelectedBond, q: str = "", offset: int = 0, limit: int = 50) -> viewer.DocumentsPage:
        if offset < 0:
            raise HTTPException(400, "offset must be non-negative")
        if not 1 <= limit <= 500:
            raise HTTPException(400, "limit must be between 1 and 500")
        return await viewer.list_documents(bond, q, offset, limit)

    @app.get("/api/versions")
    async def versions(bond: SelectedBond) -> list[viewer.VersionSummary]:
        summaries = viewer.Summaries(bond)
        return [await summaries.summary(v) for v in await inspection.versions(bond)]

    @app.get("/api/versions/{version}")
    async def version(bond: SelectedBond, version: str) -> viewer.VersionDetail:
        return await viewer.Summaries(bond).detail(await inspection.get_version(bond, VersionId(version)))

    @app.get("/api/versions/{version}/blob")
    async def read_bytes(bond: SelectedBond, version: str) -> Response:
        v = VersionId(version)
        return Response(await bond.read_bytes(v), media_type=spec((await inspection.get_version(bond, v)).format).media_type)

    @app.get("/api/versions/{version}/citations")
    async def list_citations(bond: SelectedBond, version: str) -> list[viewer.CitationView]:
        return await viewer.serialize_citations(bond, await bond.list_citations(VersionId(version)))

    @app.get("/api/versions/{version}/annotations")
    async def annotations(bond: SelectedBond, version: str) -> viewer.Annotations:
        return await viewer.claim_annotations(bond, VersionId(version))

    @app.get("/api/cited-by")
    async def find_citations_to(bond: SelectedBond, version: str, locator: str | None = None) -> list[viewer.CitationView]:
        return await viewer.serialize_citations(bond, await bond.find_citations_to(await _ref(bond, version, locator)))

    @app.get("/api/trace")
    async def trace_provenance(bond: SelectedBond, version: str, locator: str | None = None, max_depth: int | None = None) -> viewer.TraceView:
        if max_depth is not None and max_depth < 0:
            raise HTTPException(400, "max_depth must be non-negative")
        return await viewer.trace_provenance(bond, await _ref(bond, version, locator), max_depth)

    @app.get("/api/search")
    async def search_text(bond: SelectedBond, q: str, limit: int = 50, documents: str | None = None) -> list[viewer.SearchHitView]:
        if not q:
            raise HTTPException(400, "q must not be empty")
        if limit < 1:
            raise HTTPException(400, "limit must be at least 1")
        names = None if documents is None else _split(documents)
        return await viewer.search_hits(bond, await bond.search_text(q, document_names=names, max_results=limit))

    @app.get("/api/declarations")
    async def get_citation_coverage(bond: SelectedBond, version: str, locator: str | None = None) -> viewer.DeclarationsView:
        return await viewer.get_citation_coverage(bond, await _ref(bond, version, locator))

    @app.get("/api/check-support")
    async def check_source_chains(bond: SelectedBond, version: str, locator: str | None = None, max_depth: int | None = None,
                      limit: int = 1000) -> viewer.SupportReportView:
        return await viewer.check_source_chains(bond, await _ref(bond, version, locator), max_depth=max_depth, limit=limit)

    @app.get("/api/text")
    async def read_text(bond: SelectedBond, version: str, locator: str | None = None) -> viewer.TextView:
        return {"text": await bond.read_text(await _ref(bond, version, locator))}

    @app.get("/api/replay", include_in_schema=False)
    def read_replay() -> Response:
        if replay is None:
            raise HTTPException(404, "no replay is served; pass bond view --replay FILE")
        return FileResponse(replay, media_type="application/json")

    @app.get("/api/{path:path}", include_in_schema=False)
    def no_route(path: str) -> None:
        raise HTTPException(404, f"no route /api/{path}")

    if static_dir is not None:
        dist = Path(static_dir)

        @app.get("/{path:path}", include_in_schema=False)
        def ui(path: str) -> Response:
            if not (dist / "index.html").is_file():
                return HTMLResponse(_UNBUILT, status_code=503)
            file = (dist / path).resolve()
            if path and file.is_file() and file.is_relative_to(dist.resolve()):
                return FileResponse(file)
            return FileResponse(dist / "index.html")  # client-side routes

    return app


_UNBUILT = """<!doctype html><meta charset="utf-8"><title>Bond</title>
<body style="font-family: system-ui; padding: 48px; max-width: 640px">
<h2>The viewer's UI isn't built</h2>
<p>This copy of Bond comes from a source checkout, which doesn't include the built UI. Build it with
<code>npm install</code> and <code>npm run build</code> in <code>ui/</code>, or run <code>npm run dev</code>
there to serve the UI on :5173 against this API.</p>
<p>The API is up: <a href="/api/overview">/api/overview</a>.</p>"""


async def _ref(bond: Bond, version: str, raw: str | None) -> ContentRef:
    """A ref from a version id and a locator in its URL-encoded JSON form, as the viewer shows locators (a JSON
    value by its pointer); the whole version if the locator is absent."""
    v = VersionId(version)
    if raw is None:
        return ContentRef(v, WholeVersionLocator())
    parsed = load_json(raw)
    if isinstance(parsed, Malformed):
        raise LocatorError(f"locator is not valid JSON: {parsed.reason}")
    if not isinstance(parsed, dict):
        raise LocatorError(f"locator must be a JSON object, got {raw!r}")
    await inspection.get_version(bond, v)  # an unknown version is a 404, before its locator is read
    return ContentRef(v, await viewer.located(bond, v, parsed))


def _split(raw: str) -> list[str]:
    """The non-empty items of a comma-separated query parameter."""
    return [s for s in raw.split(",") if s]
