"""Bond for agents: the authoring tools over MCP, over whatever workspaces a deployment offers.

Run with: bond mcp (see bond.cli). Needs the `mcp` extra. It speaks MCP over stdio, so a client (Claude Code,
Claude Desktop, an agent harness) starts it.

The server only carries calls. It serves the workspaces it is given (bond.workspaces.WorkspaceProvider), looked up on
every call, with the policy it binds them to (AGENT_POLICY: every word covered, no `source`). The agent names the
workspace on every call and the server remembers none: it may restart, or serve several chats at once, so a call
means the same whenever it is made. The agent can't change what a workspace is bound to, nor reach a workspace it
wasn't offered except to read and cite one the workspace links to. Issues from a write come
back as the tool's result, for the agent to fix and retry; a call that can't be carried out at all (a workspace or
document that doesn't exist, a handle that names nothing) is a tool error with the reason. Anything else that goes
wrong is a crash, logged here and not explained to the agent.

Given the view's HTML (bond.mcp.view), the server is also an MCP App: write and edit render the document in the
chat, and `show_document(workspace, document)` lets the agent present one. A deployment adds tools, instructions and
app-only tools of its own (bond.local.grants adds grant mode and its picker).
"""

from __future__ import annotations

import functools
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from types import FunctionType
from typing import TYPE_CHECKING, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations

from .. import authoring
from ..authoring import (
    AGENT_POLICY,
    AuthoringTools,
    DocumentReadResult,
    DocumentSummary,
    Edit,
    ProvenanceTrace,
    SearchMatch,
    WriteResult,
)
from ..authoring.operations import SUPPORT_LIMIT
from ..engine import Bond
from ..locators import WholeVersionLocator
from ..models import ContentRef, Format, SourceChainStatus
from ..policies import CitationPolicy
from ..workspaces import WorkspaceProvider

if TYPE_CHECKING:
    from .view import ViewTools

INSTRUCTIONS = """\
You are working in Bond workspaces: sets of documents with traceable citations. Every required word you write \
must have a citation entry: quoted or paraphrased from evidence, or explicitly unsourced. A refused write \
returns every issue at once; fix the issues and retry. dry_run=true validates without saving.

Bond checks references, citation structure, normalized quote matching, and coverage. It does not judge source \
authority, paraphrase correctness, or factual truth. A successful write is not a factual endorsement.

Every tool takes the workspace to work in as its first argument: pass it on every call.

How to work:
1. list_documents(workspace) lists document_name and format. read_document(workspace, document_name) reads \
the full document and returns version_handle. Read a document in full before citing it. Bond reads a PDF \
through a separate transcription; reading a PDF identifies available transcription documents to search and cite.
2. search_text(workspace, phrases=[...], document_name=...) finds normalized literal phrases. Each match \
includes citation_handle, exact text, source_chain_status, kinds, workspace, document_names, location_label, \
context, and passage_handle for the larger passage. Copy citation handles; never invent them. \
within_handle=<passage handle> searches inside that content instead of a document/workspace selector. \
max_results_per_phrase_per_workspace caps matches separately for each phrase and workspace.
3. source_chain_status is "supported" when all required content reaches declared sources, \
"partially_supported" when some regions pass and others fail, "unsupported" when none pass, "unknown" \
when evidence or a traversal budget leaves a region unresolved, or "not_applicable" for exempt content. \
Prefer evidence that reaches declared sources. trace_provenance(workspace, citation_handle) explains \
these outcomes and lists provenance spans with their own handles. max_display_spans limits displayed spans; \
source-chain checking uses a separate 1,000-reference budget. These are structural results, not truth judgments.
4. write_document(workspace, draft, document_name=NAME) writes a new draft. To change a document, \
read_document(workspace, document_name, include_citation_markup=true) first. It returns tagged text, evidence, \
and version_handle. Pass that version_handle as base_version_handle to edit_document(workspace, edits, \
base_version_handle, document_name=NAME) or write_document(workspace, draft, base_version_handle=...). \
Each successful write returns a new version_handle, source_chain_status, and document_names. Some backends \
assign document names themselves; document_name can then be omitted. If the folder changed since your base, \
read it again with citation markup and reconcile your edits.

Markdown drafts cite with inline tags around the content they cover:
  <bond:cite kind="quote" from="HANDLE">exact evidence text</bond:cite>
  <bond:cite kind="paraphrase" from="HANDLE HANDLE">your paraphrase</bond:cite>
  <bond:cite kind="unsourced">Findings</bond:cite>
Quotes match after forgiving whitespace, curly quotes, ligatures, and line-break hyphens. Paraphrases declare \
evidence relationships without semantic evaluation. Unsourced explicitly declares no evidence. Every required \
word needs coverage, headings and labels included; punctuation and Markdown syntax do not.

<bond:anchor id="x">part of a sentence</bond:anchor> names content without citing it. from="#x" cites that \
content; from="#id" can also cite another tag's id. Tags can nest but never partly overlap. Evidence inside \
a draft must not form a cycle. Cite handles from readable workspaces or local #ids only.

JSON wraps a cited value as {"$bond": {"cite": {"kind": "quote", "from": "HANDLE"}}, "value": ...}. \
The $bond object can also contain an anchor id. Parts of strings use tags with single-quoted attributes. \
Numbers and booleans are cited whole in their written form, such as 7.20 or true. CSV and TSV drafts put tags \
inside cells: wrapping tags cite part of a cell; self-closing tags cite a cell, or a row/column with on='row' \
or on='column'.

Symbolic reasoning policies (.srg) use the same tags around complete declarations (predicate, outcome, define, \
path, citation, policy_context), properties included, and around comments between declarations. SRG's own \
citation blocks and cite: properties are ordinary document content to Bond. Invalid SRG is refused with \
the parser's explanation. Bond's tags supply its provenance.
"""

LINKS = """
A workspace may link to others (a shared policy library, say): you can read, search and cite their documents from \
the workspace, but you write only in the workspace itself. search_text(workspace, phrases) covers the workspace and \
every workspace it links to, and each hit names the workspace it is in; list_documents(workspace, \
source_workspace=...) lists a linked workspace's documents, read_document(workspace, document_name, source_workspace=...) reads \
one, and search_text(workspace, phrases, source_workspace=...) searches only it. Cite a linked document's handles as \
they are.
"""

Writable = Literal["markdown", "json", "csv", "tsv", "srg"]


@dataclass(frozen=True)
class ToolDefinition:
    """One authoring tool as a server offers it: the function the SDK calls, its name and its annotations."""

    fn: Callable[..., Awaitable[Any]]
    name: str
    annotations: ToolAnnotations


@dataclass(frozen=True)
class AuthoringService:
    """The workspaces a server offers the agent, and the policy every write must meet."""

    workspaces: WorkspaceProvider
    policy: CitationPolicy = AGENT_POLICY

    def open_workspace(self, workspace: str) -> Bond:
        """The workspace the agent named, or a ToolError saying which it can work in."""
        try:
            return self.workspaces.open_workspace(workspace)
        except KeyError:
            names = ", ".join(map(repr, self.workspaces.list_workspace_names())) or "none yet"
            raise authoring.ToolError(f"{workspace!r} isn't a workspace you can work in (you can in: {names})") from None

    def tools(self, workspace: str) -> AuthoringTools:
        """The authoring tools for the workspace the agent named, bound to the policy."""
        return AuthoringTools(self.open_workspace(workspace), self.policy)


@dataclass(frozen=True)
class DocumentShown:
    """A document shown to the person: its name and whether all of it rests on declared sources."""

    document_name: str
    source_chain_status: SourceChainStatus
    status: Literal["shown"] = "shown"


VIEWED = frozenset({"write_document", "edit_document"})  # authoring tools whose result the view shows


def create_server(
    workspaces: WorkspaceProvider | AuthoringService, *, view: str | None = None, tools: Sequence[ToolDefinition] = (), more: str = "",
    extend: Callable[[ViewTools], None] | None = None,
) -> MCPServer:
    """The authoring tools over workspaces (bound to AGENT_POLICY unless given as AuthoringService), with the app view if view, its HTML, is given (bond.mcp.view.packaged_view()).

    workspaces is looked up on every call, so a workspace offered after the server started is served from then on.
    Only the instructions are fixed at creation, listing what it offered then. A deployment adds model tools (which
    render the view too), more instructions, and with extend app-only tools of its own.
    """
    served = workspaces if isinstance(workspaces, AuthoringService) else AuthoringService(workspaces)
    text = instructions(served) + more
    authoring_ = authoring_tools(served)
    if view is None:
        server = MCPServer("bond", instructions=text)
        for tool in [*authoring_, *tools]:
            server.add_tool(tool.fn, name=tool.name, annotations=tool.annotations)
        return server

    from .view import READING, attach_view

    async def show_document(workspace: str, document_name: str) -> DocumentShown:
        """Show a document to the person you're working with, in the chat, where they can follow any claim to
        what it rests on. Use it to present a document; read_document() is for reading one yourself."""
        bond = served.open_workspace(workspace)
        found = await bond.find_document(document_name)
        if found is None:
            raise authoring.ToolError(f"there's no document named {document_name!r} in {workspace!r}")
        return DocumentShown(document_name, (await bond.check_source_chains(ContentRef(found.version_id, WholeVersionLocator()), max_references=SUPPORT_LIMIT)).status)

    viewed = [t for t in authoring_ if t.name in VIEWED] + [ToolDefinition(reported(show_document), "show_document", READING), *tools]
    apps, guard = attach_view(view, viewed, served=served, extend=extend)
    server = MCPServer("bond", instructions=text, extensions=[apps])
    for tool in authoring_:
        if tool.name not in VIEWED:
            server.add_tool(tool.fn, name=tool.name, annotations=tool.annotations)
    server.middleware.append(guard)
    return server


def instructions(served: AuthoringService) -> str:
    """What the agent is told when it connects: how to cite, how links work, and the workspaces there now."""
    return INSTRUCTIONS + LINKS + _available(served)


def authoring_tools(served: AuthoringService) -> list[ToolDefinition]:
    """The authoring tools over workspaces, each taking the workspace first, with ToolErrors as MCP tool errors."""
    listed: list[ToolDefinition] = []

    def tool(annotations: ToolAnnotations) -> Callable[[FunctionType], FunctionType]:
        def register(fn: FunctionType) -> FunctionType:
            listed.append(ToolDefinition(reported(fn), fn.__name__, annotations))
            return fn
        return register

    reading = ToolAnnotations(read_only_hint=True)
    # A write appends a version; it never overwrites one, and the same write again changes nothing.
    writing = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True)

    def tools(workspace: str) -> AuthoringTools:
        return served.tools(workspace)

    # Tools are async, as Bond is: each awaits its workspace's reads on the server's event loop.

    @tool(reading)
    async def list_documents(workspace: str, source_workspace: str | None = None) -> list[DocumentSummary]:
        """Every document in `workspace`, in backend order, with its format (Bond reads PDF text
        through a separate transcription); or, with `from_workspace`, the documents of a
        workspace `workspace` links to, which you can read, search and cite from `workspace`."""
        return await tools(workspace).list_documents(source_workspace)

    @tool(reading)
    async def read_document(workspace: str, document_name: str, source_workspace: str | None = None,
                   include_citation_markup: bool = False) -> DocumentReadResult:
        """A document's current version and its base (to pass to write or edit); with `from_workspace`, a
        document of a workspace `workspace` links to.

        By default exactly as it is, to read in full before citing it: nothing in it is a handle, so to cite part
        of it, search for that text. With `citations`, its citations are written in as tags, with the evidence
        their handles point at: the text edit_document() changes, so read this way before editing. A source with no text
        of its own (a PDF) names the documents that transcribe it instead.
        """
        return await tools(workspace).read_document(document_name, source_workspace, include_citation_markup)

    @tool(reading)
    async def search_text(workspace: str, phrases: list[str], document_name: str | None = None, within_handle: str | None = None,
                     max_results_per_phrase_per_workspace: int = 20, source_workspace: str | None = None) -> list[SearchMatch]:
        """Matching text with exact handles, and whether each match's support reaches declared sources.

        Searches every document's current version in `workspace` and in every workspace it links to, or only in
        `from_workspace` (one it links to), or only `document` (in `from_workspace` if given, else in
        `workspace`), or only inside the span of a handle (`within`), e.g. to find a phrase inside a passage
        found earlier. Up to `limit` matches per phrase and workspace; each says which phrase it matched, the
        workspace it is in, where it is, the text around it (the match marked ▸like this◂), the handle of the
        passage it sits in, its support status and the kinds of citation over it.
        """
        return await tools(workspace).search_text(phrases, document_name, within_handle, max_results_per_phrase_per_workspace, source_workspace)

    @tool(reading)
    async def trace_provenance(workspace: str, citation_handle: str, max_display_spans: int = 30) -> ProvenanceTrace:
        """Whether the span a handle names rests on declared sources, and what it rests on, hop by hop.

        status is supported, partially_supported, unsupported, unknown or not_applicable, with issues saying
        where support falls short. Spans come nearest first, up to `limit`: the span itself, then each
        citation it rests on (its kind and the handles of what it rests on in turn), down to a region of a page, a declared source, or unsourced text, with the parts of each
        span no citation covers. Every span has its own handle, so evidence along the way can be cited
        directly, wherever it is. When truncated, trace a handle that was cut off; versions listed as
        unreachable are in no workspace `workspace` links to now.
        """
        return await tools(workspace).trace_provenance(citation_handle, max_display_spans)



    @tool(writing)
    async def write_document(
        workspace: str, draft: str, document_name: str | None = None, base_version_handle: str | None = None, dry_run: bool = False,
        format: Writable | None = None,
    ) -> WriteResult:
        """Write a whole draft, citations written in, in `workspace`.

        To create a document, name it with `document` (some workspaces name what you write themselves, and need
        none), in `format` (else as its name's suffix says, else markdown). To change one, pass the base from read_document()
        or from your last write; it keeps its name unless you give another. The outcome's status says what
        happened: "written", with the base for the next change, the support status of what was written, and the
        documents it is listed as; "refused", with issues saying what to fix, and nothing written; or with dry_run,
        "checked" if nothing would stop the write.
        """
        fmt = Format(format) if format is not None else None
        return await tools(workspace).write_document(document_name, draft, base_version_handle, dry_run, fmt)

    @tool(writing)
    async def edit_document(workspace: str, edits: list[Edit], base_version_handle: str, document_name: str | None = None,
                   dry_run: bool = False) -> WriteResult:
        """Find-and-replace edits on the text read_document(include_citation_markup=true) showed for `base`, applied in order, then written,
        under the name the base is listed as unless `document` gives another.

        Each edit's `old` must occur exactly once in the text (tags included), unless replace_all. Every
        edit must apply and the result must pass, or nothing is written.
        """
        return await tools(workspace).edit_document(document_name, edits, base_version_handle, dry_run)

    return listed


def _available(served: AuthoringService) -> str:
    """The workspaces there when the server is created, each with its links, so the agent starts knowing what
    to name; a call naming one it can't work in says which it can then."""
    names = served.workspaces.list_workspace_names()
    if not names:
        return ("\nNo workspaces are available to you yet. A call naming one you can't work in lists those you "
                "can.\n")
    lines = []
    for name in names:
        readable_workspaces = [b.workspace.name for b in served.workspaces.open_workspace(name).list_linked_workspaces()]
        lines.append(f"- {name!r}" + (f", links to: {', '.join(map(repr, readable_workspaces))}" if readable_workspaces else ""))
    return "\nWorkspaces you can work in:\n" + "\n".join(lines) + "\n"


def reported[**P, T](tool: Callable[P, Awaitable[T]]) -> Callable[P, Awaitable[T]]:
    """The tool, with its ToolErrors raised as MCP tool errors: the SDK shows the agent only those messages.

    A ToolError is something the agent asked for that can't be done, and its message says why. Any other
    error is the store or Bond failing, which the agent can't fix: the SDK logs it and reports a crash.
    """

    @functools.wraps(tool)
    async def reported(*args: P.args, **kwargs: P.kwargs) -> T:
        try:
            return await tool(*args, **kwargs)
        except authoring.ToolError as e:
            raise ToolError(e) from e

    return reported
