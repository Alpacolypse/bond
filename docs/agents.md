# Agents

`bond.authoring` is how an LLM agent (or anything that would rather not handle offsets) uses Bond: it reads and writes text with inline citation tags, never offsets or version ids. `Tools` binds a workspace and a policy, for a host to hand to an agent, which reads, searches and cites the workspace and the workspaces it links to; `bond mcp` serves the same tools over MCP.

## The authoring tools

```python
from bond import SupportStatus
from bond.authoring import Edit, Tools

case.set_links([policies])                            # the host's decision: case may cite policies
tools = Tools(case)                                   # policy: AGENT_POLICY by default; every tool is a coroutine
await tools.read("fax_case_001.reducto")                    # the whole document as it is, to read before citing

hits = await tools.search("No significant damage to other rooms.", document="fax_case_001.reducto")
hit = next(h for h in hits if h.support is SupportStatus.SUPPORTED)
# hit.handle "d246983a71c5/result/chunks/1/blocks/4/content@131-168" (the exact span), hit.kinds ["transcription"],
# hit.where "page 2 · /result/chunks/1/blocks/4/content", the text around it, and the handle of its passage.
# The same words also appear, unsourced, in Reducto's chunk-level text: those hits come back "unsupported".

out = await tools.write("notes", f'<bond:cite kind="quote" from="{hit.handle}">No significant damage to other rooms.</bond:cite>')
# Written(base="…", support=SupportStatus.SUPPORTED, documents=["notes"]): the base for the next change, whether it all
# rests on sources, and where the host lists it; or Refused(issues=[…]), every issue in the agent's terms, nothing written

await tools.trace(hit.handle)      # support status and reasons, then what it rests on, hop by hop: the OCR's text, a region of page 2
tagged = await tools.read("notes", citations=True)   # the text with its citations as tags, the evidence, and its base
await tools.edit("notes", [Edit(old="…", new="…")], tagged.base)    # find-and-replace on tagged.text
```

| Tool | Does |
|---|---|
| `documents(workspace=None)` | The documents in this workspace, or in one it links to (directly or not). |
| `read(document, workspace=None, citations=False)` | A document and its `base`; with `workspace`, one of a workspace it links to. By default exactly as it is, to read in full before citing. With `citations`, its citations written in as tags and the `evidence` they point at: the text `edit` changes and `write` takes back. |
| `search(phrases, document=None, within=None, limit=20, workspace=None)` | Matches with exact handles, in this workspace and every workspace it links to (or only `workspace`), each with the `workspace` it is in, its `support` status, the `kinds` of citation over it, where it is, the text around it, and its passage's handle. Every match is returned; the agent prefers supported ones. A linked workspace's handles are cited as they are. |
| `trace(handle, limit=30)` | The span's support `status` and `issues`, then what it rests on, nearest first, down to a page region, a declared source or unsourced text: each span with its handle, its citations and its `undeclared` parts. |
| `write(document, draft, base=None, dry_run=False, format=None)`, `edit(document, edits, base, dry_run=False)` | Write a whole draft, or find-and-replace on the text `read(…, citations=True)` returned. The outcome's `status` says what happened: `written`, with the next `base`, the `support` status of what was written and the `documents` the host lists it as; `refused`, with `issues` in the agent's terms and nothing written; or, with `dry_run`, `checked` if nothing would stop the write, the host's checks included. A new document is in `format`, else the one its name's suffix names (`notes.json`, `intake.srg`), else Markdown. Each write is a new version; its name and base are passed to the host, which decides where it goes (a folder writes that file, and refuses one that changed since the base). `document` may be `None`: a change then goes under the name its base is listed as, and a host that names writes itself (an event log of artifacts) needs none. |

## Citation markup

Citations are inline tags around the text they cite. Supports are handles from a search or a read with citations, or `#id`: the text of another tag, or of a `<bond:anchor id="…">`, in the same draft. An anchor names part of a sentence without citing it, so a conclusion can rest on just that part:

```
<bond:cite kind="quote" from="d246983a71c5/result/chunks/1/blocks/4/content@12-63"><bond:anchor id="drip">Active drip</bond:anchor> from the bathroom ceiling light fixture</bond:cite>.

<bond:cite kind="paraphrase" from="#drip">The leak is still active.</bond:cite>
```

A quote's text must match its support, so the full stop sits outside the tag: punctuation needs no citation.

**JSON** is written the same way: a value cited whole is wrapped as `{"$bond": {"cite": {"kind": "quote", "from": "…"}}, "value": …}`. Everything Bond adds is inside `$bond`, mirroring the tags: `cite` (one citation or a list) and `anchor` (an id that names the value for `#id`). Part of a string is tagged as above, in single quotes. JSON is stored in one layout (two-space indent, non-ASCII as is, trailing newline), whatever the draft's.

**CSV and TSV** are written as the table itself, with tags inside its cells: a wrapping tag cites part of a cell, and a self-closing tag cites its cell, or with `on='row'` or `on='column'` its row or column. Citations live in cells, so they move with them when rows and columns are moved, inserted or deleted.

```
"<bond:cite kind='unsourced' on='row'/>code",description
"<bond:cite kind='quote' from='2c1394cc:r4:c5'/>R300","<bond:cite kind='quote' from='2c1394cc:r4:c6@0-7'>Ceiling</bond:cite> repair"
```

**SRG** policies ([symbolic-reasoning](https://github.com/anteriorai/symbolic-reasoning)'s `.srg`) are written as the policy text, tagged as Markdown is. A declaration (`predicate`, `outcome`, `define`, `path`, `citation`, `policy_context`) is cited whole: one tag around it, properties and all, citing the passage the rule encodes. Comments between declarations are tagged too. Where each declaration starts and ends is what symbolic-reasoning's parser says, so Bond keeps no SRG grammar of its own. Bond's tags are the provenance: SRG's own `citation` blocks and `cite:` properties mean nothing to Bond and are ordinary policy text, so a policy needn't have them. A draft symbolic-reasoning's parser rejects is refused with its error.

```
<bond:cite kind="paraphrase" from="9f2c41aa0d7e@412-498">predicate unrepaired: "Is a needed repair still not made after at least 6 weeks of written notice?"
  label: "Notice ignored"</bond:cite>
<bond:cite kind="paraphrase" from="9f2c41aa0d7e@120-187">path accept: any(emergency, unrepaired) => accepted</bond:cite>
```

## Rules the layer keeps

- **The core still enforces everything.** The tools compile tags into citations and write through `Bond.check` and `Bond.put`; tags are never stored. `AGENT_POLICY` requires every word covered and allows only `quote`, `paraphrase` and `unsourced`, so an agent can't mark its own text `source`, nor declare a linked workspace's text one.
- **Edits carry citations forward.** An agent edits the text a read with citations gave it, so untouched sentences keep their tags. Editing plain text instead fails to match (the tags are missing) and is refused, saying to read with citations. An edit's `old` must occur exactly once (or set `replace_all`); a batch of edits is written all or nothing.
- **The layer stores nothing and decides nothing.** It is a translator built only on the core, so every write must meet the core's structural checks and selected policy. This does not guarantee correct evidence selection or semantic support. Nothing in it is specific to agents beyond the default policy: a human editor can use the same form.
- **Rendering and compiling are inverses.** Compiling what a read with citations rendered gives back the same bytes and citations, so the same version id. Tag ids (`#c1`, `#c2`) are names within one draft and never stored; the rendering places anchors (`a1`, `a2`, …) wherever a stored citation rests on a span no citation claims.
- **A citation never silently moves.** Nothing re-points a citation at newer evidence.
- **Changes start from an explicit base.** `read` returns the base (the version read, as a handle), and each successful write returns the next one. The tools pass it on to the host as the version the write replaces; a host that files by name (a folder) refuses a write to an existing document without one, or from one it has moved past.
- **`<bond:` and `$bond` are reserved.** Other HTML in Markdown is ordinary content. Tags and anchors nest but can't partly overlap, so a version whose citations' claims partly overlap (nothing writes one today) can be viewed, searched and cited, but not read for editing.

## Handles

Handles are readable and self-contained: 12 hex characters naming a version (the start of the sha256 of its host's ref, `bond.ids.ref_digest`, whatever the host's refs look like) and the locator written out. The prefix is always 12 characters, so a handle given out once never changes as more versions arrive. Nothing is stored to resolve one, and a prefix that names no version, or more than one, is refused. Handles resolve in the workspace and in the workspaces it links to. An unreachable version (one no linked workspace can read now) is named by its whole ref, which can't be resolved until the link is made again.

| Addresses | Handle |
|---|---|
| A whole version | `88dd9008a1f3` |
| A range of text | `88dd9008a1f3@305-393` |
| A range in a JSON value (pointer percent-encoded, so a handle never holds a space or a quote) | `c3a863cb52e0/result/chunks/1/blocks/4/content@6-33` |
| A PDF region | `9f1e2a7c04bd:p2:0.114,0.294,0.601,0.352` |
| A table's cell, part of a cell, row or column | `4b7e0d21c96a:r3:c2`, `4b7e0d21c96a:r3:c2@0-5`, `4b7e0d21c96a:r3`, `4b7e0d21c96a:c2` |

Pages, rows and columns in handles count from 1.

## Over MCP

```bash
bond mcp --workspace smith --workspace jones                       # workspaces in the Bond home, with their links
bond mcp --workspace case-001 --link policies                      # and a workspace it may cite too
bond mcp --grants desktop                                          # the workspaces a person granted (grant mode)
```

`bond mcp` (with the `mcp` extra) serves the tools over stdio, with its workspaces and `AGENT_POLICY`; the agent can't reach any other workspace, except to read and cite the ones they link to.

- `--workspace` repeats. A name opens a workspace in the Bond home, which must exist, linked to the workspaces it links to there, as they are at each call (see [Running Bond locally](local.md)).
- `--link` links every workspace served to another as well.
- The command serves the home's workspaces. A deployment on its own system of record builds the server in Python: see [Building a server in Python](#building-a-server-in-python).
- `--grants NAME` serves the workspaces a person granted that configuration; see [Grants](local.md#grants).

The server keeps no current workspace, since it may restart or serve several chats, so every tool takes the workspace as its first argument:

| Tool over MCP | Does |
|---|---|
| `documents(workspace, from_workspace=None)` | The documents in `workspace`, or in `from_workspace`, a workspace it links to; refused, naming the links, when it isn't one. |
| `read(workspace, document, from_workspace=None, citations=False)`, `search(workspace, phrases, …, from_workspace=None)` | As above, with `from_workspace` for `Tools`' `workspace`. |
| `trace`, `write`, `edit` | As above, with `workspace` first: `trace(workspace, handle)` and so on. |
| `show(workspace, document)` | Present a document in the app view; offered only to clients that render apps. |
| `workspaces()` | In grant mode: list the granted workspaces and show the person a picker to grant another. |

A workspace cites itself and the workspaces it links to: a handle found in one names nothing in a workspace that doesn't link to it, and writes go only to the workspace named. The server's instructions tell the agent how to cite, to name the workspace on every call, that a PDF's text is cited through a transcription, and which workspaces it can work in, with their links, when the server was created. A write's issues come back as its result, for the agent to fix and write again; a call that can't be carried out (a workspace it can't work in, a document that doesn't exist, a handle that names nothing) is a tool error with the reason, naming the workspaces or links it could have used.

### Building a server in Python

```python
from bond.mcp.server import Served, authoring_tools, create_server
from bond.mcp.view import packaged_view
from bond.workspaces import Fixed

case.set_links([policies])                     # what case may cite besides itself
workspaces = Fixed({"case-001": case})         # what the agent works in
server = create_server(workspaces, view=packaged_view())
```

`create_server` takes any `bond.workspaces.Workspaces`. The workspaces are looked up on every call and never copied, so ones offered as access is granted are served from then on. `Served(workspaces, policy=...)` binds a policy other than `AGENT_POLICY`. `authoring_tools(Served(workspaces))` lists the tools, so a host can serve them its own way; `create_server` without a view serves just them.

For grant mode, `bond.local.grants.create_server(GrantedWorkspaces(home, name), view=...)` builds the server `bond mcp --grants` runs (`GrantedWorkspaces` is the home's `Workspaces`: what was granted to `name`, each linked as the home says at each call). A deployment adds model tools, instructions and app-only tools the same way grant mode does (`tools`, `more`, `extend`).

### The app view

Given the built view (the one packaged in `bond/static/app`), the server is also an MCP App: `write` and `edit` render `ui://bond/workspace` in hosts that support apps (Claude Desktop and claude.ai, ChatGPT, Cursor, Goose; VS Code experimentally). It shows the document with its citations, and a click on a claim follows its trace to the span, cell or page region it rests on. `show` returns only the document's name and support status for the view to render; elsewhere `read` is the whole document already. This works over any workspaces, Postgres included.

The view fetches what it shows through app-only tools, so tool results stay small:

- `view_api(workspace, url)` answers any GET of the [viewer's API](../ui/API.md) with the same handlers as `bond view`.
- `view_version(workspace, document)` names the version a document lists.
- `view_blob(workspace, version, offset)` returns a version's bytes in chunks.

A person's acts are app-only too: `add_sources`, naming files first sent in parts with `upload_part`, and in grant mode `view_workspaces`, `grant_workspace(name, granted)` and `new_workspace`.

A host that renders apps keeps app-only tools from its model; for a client that doesn't, Bond neither lists them nor answers a call to one. The acts that change anything (adding sources, granting, revoking, creating) also need a secret the server writes into the view's HTML at each start, which hosts render but don't give their models. So a host that leaked app-only tools to its model still wouldn't let it act as the person.
