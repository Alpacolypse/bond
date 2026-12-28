# Agents

`bond.tools` exposes a catalog of agent tools for any framework. Each tool has a name, description, input/output JSON schemas, behavioral hints, and a binding to the host's workspace provider and citation policy. The MCP server consumes this catalog.

## Use with any agent framework

Install `bond`; server extras are optional. `workspaces` below is your existing `WorkspaceProvider`, such as `FixedWorkspaces({"case-001": case})`.

```python
from bond.tools import INSTRUCTIONS, TOOLS

definitions = {tool.name: tool for tool in TOOLS}
handlers = {tool.name: tool.bind(workspaces) for tool in TOOLS}

# Register with your framework using each tool's metadata:
for tool in TOOLS:
    register_tool(
        name=tool.name,
        description=tool.description,
        input_schema=tool.input_schema,
        output_schema=tool.output_schema,
        hints=tool.hints,
        handler=handlers[tool.name],
    )

async def call_tool(name, arguments):
    result = await handlers[name](**arguments)
    return definitions[name].serialize_result(result)
```

`register_tool` represents your framework's registration function. Register the bound handlers directly when the framework handles typed Python results; use `call_tool` when it needs JSON-compatible responses. Give `INSTRUCTIONS` to the agent along with the tools; `bond.tools.instructions(workspaces)` adds the currently available workspace names and their readable links.

Each bound function accepts decoded JSON arguments, including `workspace` on every call. Binding validates them and converts nested edit objects into `Edit` instances. Results retain their Python types; `serialize_result` converts dataclasses, lists, enums, and write-result variants into JSON-compatible data that can be passed to `json.dumps`.

The host chooses a custom policy with `tool.bind(workspaces, policy=my_policy)`. Providers and policies are excluded from agent schemas. Workspace access is resolved on each call, so granting, revoking, or replacing access after binding takes effect. `ToolError` identifies invalid arguments or a call the agent can correct; return its message as a tool error. Write rejections are ordinary results with issues to fix. Backend failures retain their original exceptions.

See [examples/agent_tools.py](../examples/agent_tools.py) for a complete, runnable example using the base package.

## When the host chooses the workspace

If each request already has an authorized `Bond` instance, register the same tools using `tool.workspace_input_schema`. Use `bind_workspace` inside the request handler so the workspace and policy reflect the current request.

```python
from bond.tools import TOOLS

definitions = {tool.name: tool for tool in TOOLS}
for tool in TOOLS:
    register_tool(name=tool.name, description=tool.description, input_schema=tool.workspace_input_schema)

async def call_tool(bond, name, arguments):
    tool = definitions[name]
    result = await tool.bind_workspace(bond)(**arguments)
    return tool.serialize_result(result)
```

The working `workspace` is absent from the schema and rejected if supplied. Read operations can still select a `source_workspace` among the links the host grants. Pass `policy=my_policy` to `bind_workspace` to customize citation checks. Keep these bindings within the lifetime of the authorized workspace.

Use instructions appropriate for that workspace. The default `INSTRUCTIONS` assumes the agent supplies a workspace on every call.

## When the host also publishes writes

Use `workspace_tools` if the host needs to check a draft, store other data alongside it, or include it in a larger transaction. Register the same six names once. The host supplies an authorized workspace on each call. A write or edit takes one agent call.

```python
from bond.tools import PreparedWrite, workspace_tools

tools = {t.name: t for t in workspace_tools()}
for tool in tools.values():
    register_tool(name=tool.name, description=tool.description, input_schema=tool.input_schema)

async def call_tool(bond, name, arguments):
    tool = tools[name]
    result = await tool.invoke(bond, arguments)
    if isinstance(result, PreparedWrite):
        await check_draft(result.version)
        if result.dry_run:
            return {"status": "checked"}
        return await publish(result.version)
    return tool.serialize_result(result)
```

Here `check_draft` and `publish` are host functions. The first runs without side effects. The second checks permission and the current base at commit time, stores the bytes and manifest together, and returns the host's agent-facing response. Only the host knows when a write has succeeded. `invoke` never calls `save_version`, even on a writable backend.

Pass JSON booleans for `dry_run` and `replace_all`. Strings such as `"yes"` are rejected.

Reads and `WriteRejected` results serialize normally. `PreparedWrite` is private to the host, including for dry runs. The host can [preview the version](hosts.md#inspect-a-draft-before-saving) before deciding what to return. For subsequent edits the agent can obtain the published version's handle from `read_document`.

### Adding arguments to a write or edit

If the agent needs to supply an extra field, subclass `WriteDocumentArgs` or `EditDocumentArgs` for that tool. Register the subclass's JSON schema for that tool. Pass the validated request directly to the same `invoke` method. Bond uses the policy and formats configured on the tool and skips a second round of argument validation.

```python
from pydantic import Field

from bond.tools import PreparedWrite, WriteDocumentArgs

class NamedWrite(WriteDocumentArgs):
    title: str = Field(min_length=1)

async def write_notes(bond, arguments):
    request = NamedWrite.model_validate(arguments)
    result = await tools["write_document"].invoke(bond, request)
    if not isinstance(result, PreparedWrite):
        return tools["write_document"].serialize_result(result)
    await check_draft(result.version)
    if result.dry_run:
        return {"status": "checked"}
    return await publish(result.version, title=request.title)

register_tool(
    name="write_document",
    description="Submit a draft with a title.",
    input_schema=NamedWrite.model_json_schema(),
    handler=write_notes,
)
```

For example, the agent can send `{"document_name": "notes.md", "title": "Meeting notes", "draft": "<bond:cite kind='unsourced'>Review</bond:cite>"}`. The title stays on the request. Only Bond's fields participate in preparing the content and manifest. Keep trusted values such as the acting user and permissions in the request context.

Handle Pydantic's `ValidationError` at the call to `model_validate`. When returning errors to the agent, report field locations and error types without echoing the submitted values.

`workspace_tools` defaults to `AGENT_POLICY` and all writable formats. To advertise a narrower set in a custom schema, narrow the subclass's `format` field to match the configured formats. Bond checks the resolved format even when inferred from a draft or inherited from the edit base. Existing sources in other formats remain readable.

## Calling authoring operations from Python

`bond.authoring.AuthoringTools` binds one Bond workspace and a citation policy for typed Python calls. These operations read and write drafts with inline citation markup, so callers do not need to manage character offsets.

The agent calls `write_document` or `edit_document` once per change. Hosts that need the checked draft before saving can [prepare and inspect it inside the handler](hosts.md#inspect-a-draft-before-saving).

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

Every tool is async. The Python `AuthoringTools` object is already bound to a working workspace. With `tool.bind(workspaces)` or MCP, every tool takes that working `workspace` as its first argument. There is no current workspace remembered between calls.

| Python and MCP tool | Purpose |
|---|---|
| `list_documents(source_workspace=None)` | List `DocumentSummary(document_name, format, title, is_source)` entries in the working workspace, or one readable linked workspace. `is_source` tells evidence the host keeps from versions written through Bond; listing reads manifests, never document bytes. |
| `read_document(document_name, source_workspace=None, include_citation_markup=False)` | Read the full document and return its `version_handle`. With citation markup, return the tagged text that edits apply to, plus its evidence. PDFs identify available transcription documents instead of returning text. |
| `search_text(phrases, document_name=None, within_handle=None, max_results_per_phrase_per_workspace=20, source_workspace=None)` | Find literal text in the working workspace and readable linked workspaces. Each `SearchMatch` has `citation_handle`, exact `text`, `source_chain_status`, citation `kinds`, `workspace`, `document_names`, `location_label`, display `context`, and optional `passage_handle`. The cap applies separately to each phrase/workspace pair. |
| `trace_provenance(citation_handle, max_display_spans=30)` | Return a `ProvenanceTrace`: source-chain `status`, issues, provenance spans, whether display/traversal was truncated, and unavailable versions. The underlying source-chain computation has a separate 1,000-reference budget. |
| `write_document(document_name, draft, base_version_handle=None, dry_run=False, format=None)` | Write a whole draft. A new document uses the explicit format, its suffix, or Markdown. A change retains its base's format. The backend determines which document names the new version is listed under. |
| `edit_document(document_name, edits, base_version_handle, dry_run=False)` | Apply ordered find-and-replace edits to the base version's text with citation markup, then validate and write the entire result. |

MCP `phrases` is a list; Python also accepts one string. MCP `write_document` takes `draft` before optional `document_name`, and `edit_document` takes `edits` and `base_version_handle` before optional `document_name`, so host-assigned document names can be omitted. Python takes `document_name` first and accepts `None`. Through the tool catalog and MCP, a JSON `draft` can also be the JSON object or array itself rather than its text; it is then written as JSON.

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

A citation handle starts with 12 hex characters derived from the version ID and contains its locator. It is self-contained; resolving uses no stored handle table. Ambiguous prefixes are refused.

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
from bond.mcp.server import create_server
from bond.mcp.view import packaged_view
from bond.workspaces import FixedWorkspaces

case.set_readable_workspaces([policies])
workspaces = FixedWorkspaces({"case-001": case})
server = create_server(workspaces, view=packaged_view())
```

`create_server` accepts a `WorkspaceProvider` and an optional host-selected `policy=`. Providers are consulted on every call. `bond.local.grants.create_server(GrantedWorkspaces(home, configuration_name), view=..., policy=...)` adds grant mode. Additional MCP tools (`bond.mcp.server.MCPTool`), instructions, and app-only extensions can be supplied through `tools`, `more`, and `extend`. Document display, uploads, and grants belong to their respective integrations and are excluded from the portable catalog.

With a built view, `show_document(workspace, document_name)` presents a document in the chat. Successful writes and edits also render it. The view can follow citations through text, JSON, tables, and PDF regions. `read_document` reads content for the agent; `show_document` presents it to the person.

The view uses app-only transport tools: `view_api`, `view_version`, `view_blob`, `upload_part`, `add_sources`, and the grant picker's `view_workspaces`, `grant_workspace`, and `new_workspace`. Hosts keep these tools from the model; Bond also refuses them for clients without app support. Mutations require a secret present only in the rendered view.
