"""Agent workflow instructions, with optional workspace discovery supplied by the host."""

from ..workspaces import WorkspaceProvider

INSTRUCTIONS = """\
You are working in Bond workspaces: sets of documents with traceable citations. Every required word you write \
must have a citation entry: quoted or paraphrased from evidence, or explicitly unsourced. A refused write \
returns every issue at once; fix the issues and retry. dry_run=true validates without saving.

Bond checks references, citation structure, normalized quote matching, and coverage. It does not judge source \
authority, paraphrase correctness, or factual truth. A successful write is not a factual endorsement.

Every tool takes the workspace to work in as its first argument: pass it on every call.

How to work:
1. list_documents(workspace) lists document_name, format, title and is_source (evidence, or a document written through Bond). read_document(workspace, document_name) reads \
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

_LINK_INSTRUCTIONS = """
A workspace may link to others (a shared policy library, say): you can read, search and cite their documents from \
the workspace, but you write only in the workspace itself. search_text(workspace, phrases) covers the workspace and \
every workspace it links to, and each hit names the workspace it is in; list_documents(workspace, \
source_workspace=...) lists a linked workspace's documents, read_document(workspace, document_name, source_workspace=...) reads \
one, and search_text(workspace, phrases, source_workspace=...) searches only it. Cite a linked document's handles as \
they are.
"""

INSTRUCTIONS += _LINK_INSTRUCTIONS


def instructions(workspaces: WorkspaceProvider) -> str:
    """The tool workflow and the workspaces currently offered, including their readable links."""
    names = workspaces.list_workspace_names()
    if not names:
        return INSTRUCTIONS + "\nNo workspaces are available to you yet. A call naming one you can't work in lists those you can.\n"
    lines = []
    for name in names:
        linked = [b.workspace.name for b in workspaces.open_workspace(name).list_linked_workspaces()]
        lines.append(f"- {name!r}" + (f", links to: {', '.join(map(repr, linked))}" if linked else ""))
    return INSTRUCTIONS + "\nWorkspaces you can work in:\n" + "\n".join(lines) + "\n"
