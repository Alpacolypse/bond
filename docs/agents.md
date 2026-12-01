# Agents

`bond.authoring.AuthoringTools` binds a Bond workspace and a citation policy. Its tools read and write drafts with inline citation markup, so callers do not need to manage character offsets. The MCP server serves the same operations.

```python
from bond.authoring import AuthoringTools, Edit

case.set_readable_workspaces([policies])  # the deployment chooses what the case can read
tools = AuthoringTools(case)
```

```python
matches = await tools.search_text("No significant damage to other rooms.", document_name="fax_case_001.reducto")
match = matches[0]
written = await tools.write_document(
    "notes.md",
    f'<bond:cite kind="quote" from="{match.citation_handle}">{match.text}</bond:cite>',
)
reading = await tools.read_document("notes.md", include_citation_markup=True)
await tools.edit_document("notes.md", [Edit(old="…", new="…")], reading.version_handle)
await tools.trace_provenance(match.citation_handle)
```

## Tools

Every tool is async. The Python `AuthoringTools` object is already bound to a working workspace. Over MCP, every tool takes that working `workspace` as its first argument. The server remembers no current workspace.

| Python and MCP tool | Purpose |
|---|---|
| `list_documents(source_workspace=None)` | List `DocumentSummary(document_name, format)` entries in the working workspace, or one readable linked workspace. |
| `read_document(document_name, source_workspace=None, include_citation_markup=False)` | Read the full document and return its `version_handle`. With citation markup, return the tagged text that edits apply to, plus its evidence. PDFs identify available transcription documents instead of returning text. |
| `search_text(phrases, document_name=None, within_handle=None, max_results_per_phrase_per_workspace=20, source_workspace=None)` | Find literal text in the working workspace and readable linked workspaces. Each `SearchMatch` has `citation_handle`, exact `text`, `source_chain_status`, citation `kinds`, `workspace`, `document_names`, `location_label`, display `context`, and optional `passage_handle`. The cap applies separately to each phrase/workspace pair. |
| `trace_provenance(citation_handle, max_display_spans=30)` | Return a `ProvenanceTrace`: source-chain `status`, issues, provenance spans, whether display/traversal was truncated, and unavailable versions. The underlying source-chain computation has a separate 1,000-reference budget. |
| `write_document(document_name, draft, base_version_handle=None, dry_run=False, format=None)` | Write a whole draft. A new document uses the explicit format, its suffix, or Markdown. A change retains its base's format. The backend determines which document names the new version is listed under. |
| `edit_document(document_name, edits, base_version_handle, dry_run=False)` | Apply ordered find-and-replace edits to the base version's text with citation markup, then validate and write the entire result. |

MCP `phrases` is a list; Python also accepts one string. MCP `write_document` takes `draft` before optional `document_name`, and `edit_document` takes `edits` and `base_version_handle` before optional `document_name`, so host-assigned document names can be omitted. Python takes `document_name` first and accepts `None`.

The optional `source_workspace` consistently means a readable workspace to select within the working workspace's access boundary. It never grants access. `within_handle` is already inside one version and cannot be combined with document/workspace selectors.

A write returns `WriteSuccess(status="written", version_handle=..., source_chain_status=..., document_names=[...])`, `WriteRejected(status="refused", issues=[...])`, or `WriteValidationSuccess(status="checked")` for a successful dry run. A refusal saves nothing. A call that cannot run at all raises a `ToolError` with a repairable explanation. Backend state can change between validation and save.

`AGENT_POLICY` requires every required word to have a citation entry and allows only `quote`, `paraphrase`, and explicit `unsourced` entries. An agent cannot declare its own text a source or act as a page transcriber. This is structural validation, not a judgment that a paraphrase is correct or a source authoritative. See [source-chain status meanings](python-api.md#coverage-source-chains-and-verification).

## Citation markup

Supports are citation handles from search results or a read with citation markup, or `#id` naming another citation tag or anchor within the same draft:

```
<bond:cite kind="quote" from="d246983a71c5/result/chunks/1/blocks/4/content@12-63"><bond:anchor id="drip">Active drip</bond:anchor> from the bathroom ceiling light fixture</bond:cite>.

<bond:cite kind="paraphrase" from="#drip">The leak is still active.</bond:cite>
```

`quote` must match its evidence under Bond's normalization. `paraphrase` declares a relationship without semantic evaluation and may cite several handles separated by spaces. `unsourced` declares no evidence, such as a heading or the writer's own assertion. Every required word needs coverage, including headings and labels; punctuation and syntax do not.

An anchor names content without citing it. Tags can nest but cannot partly overlap. In-document evidence cannot form cycles. Compilation removes the markup before saving; rendering it for editing restores equivalent content and citations. `<bond:` and `$bond` are reserved.

For JSON, wrap a whole value as `{"$bond": {"cite": {"kind": "quote", "from": "HANDLE"}}, "value": ...}`. The `$bond` object can hold `cite` entries and an `anchor`. Parts of strings use tags with single-quoted attributes. Written JSON uses two-space indentation, unescaped non-ASCII, and a trailing newline. Numbers keep their written form.

CSV/TSV drafts contain tags inside decoded cells. A wrapping tag cites part of a cell; a self-closing tag cites the cell, or a row/column selected with `on='row'` or `on='column'`:

```
"<bond:cite kind='unsourced' on='row'/>code",description
"<bond:cite kind='quote' from='2c1394cc:r4:c5'/>R300","<bond:cite kind='quote' from='2c1394cc:r4:c6@0-7'>Ceiling</bond:cite> repair"
```

Symbolic reasoning policy (`.srg`) drafts use the same tags around each complete declaration and comments between declarations. Bond uses symbolic-reasoning's parser. SRG's own `citation` blocks and `cite:` properties are ordinary content to Bond, not provenance declarations.

## Edits and citation handles

Read with `include_citation_markup=True` before editing. `Edit.old` must occur exactly once unless `replace_all=True`. Edits apply in order; the entire batch must apply and validate before anything is saved. Untouched tags carry citations forward. A write/edit takes `base_version_handle` from the read or prior write's `version_handle`. The folder backend refuses a stale base or an attempt to overwrite a named document without one; other backends can publish each version independently.

A citation handle starts with 12 hex characters derived from the version ID and contains its locator. It is self-contained; resolving uses no stored handle table. Ambiguous prefixes are refused. Existing handles and their encoding are unchanged by the naming refactor.

| Selection | Example |
|---|---|
| Whole version | `88dd9008a1f3` |
| Text range | `88dd9008a1f3@305-393` |
| JSON value or string range | `c3a863cb52e0/result/chunks/1/blocks/4/content@6-33` |
| PDF region | `9f1e2a7c04bd:p2:0.114,0.294,0.601,0.352` |
| Table cell, row, or column | `4b7e0d21c96a:r3:c2`, `4b7e0d21c96a:r3`, `4b7e0d21c96a:c2` |

Handle pages, rows, and columns are one-based, while Python locators are zero-based. Text offsets are Unicode code points. JSON pointers are percent-encoded. An unavailable version is reported by its full ID until a readable workspace can resolve its handle again.

<a id="over-mcp"></a>
<a id="building-a-server-in-python"></a>
<a id="the-app-view"></a>

## Serving tools and the app view

```bash
bond mcp --workspace case-001 --workspace case-002
bond mcp --workspace case-001 --read-from policies
bond mcp --configuration desktop
```

The first two select existing workspaces in the Bond home. Grant mode serves workspaces granted to the named server configuration. Its `list_workspaces()` tool lists current grants and shows the person a picker. Grants belong to the configuration across restarts and chats, not to a conversation. Only people can grant access, create workspaces, change links, add sources, or import transcriptions.

A deployment can serve its own backends:

```python
from bond.mcp.server import AuthoringService, create_server
from bond.mcp.view import packaged_view
from bond.workspaces import FixedWorkspaces

case.set_readable_workspaces([policies])
workspaces = FixedWorkspaces({"case-001": case})
server = create_server(AuthoringService(workspaces), view=packaged_view())
```

`create_server` accepts a `WorkspaceProvider` or an `AuthoringService` binding a custom policy. Providers are consulted on every call. `authoring_tools(service)` returns tool definitions for another server integration. `bond.local.grants.create_server(GrantedWorkspaces(home, configuration_name), view=...)` adds grant mode. Additional tools, instructions, and app-only extensions can be supplied through `tools`, `more`, and `extend`.

With a built view, `show_document(workspace, document_name)` presents a document in the chat. Successful writes and edits also render it. The view can follow citations through text, JSON, tables, and PDF regions. `read_document` reads content for the agent; `show_document` presents it to the person.

The view continues to use the existing app-only transport tools: `view_api`, `view_version`, `view_blob`, `upload_part`, `add_sources`, and the grant picker's `view_workspaces`, `grant_workspace`, and `new_workspace`. Their existing payloads and the [viewer HTTP API](../ui/API.md) remain compatible in this PR. Hosts keep these tools from the model; Bond also refuses them for clients without app support. Mutations require a secret present only in the rendered view. Renamed model tools retain these access boundaries.
