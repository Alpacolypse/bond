# Architecture

Bond is a core, two APIs over it, hosts that keep the documents, and deployments that decide which workspaces there are and who reaches them.

- The **core** (`bond`) keeps provenance. It is also the API for software: a program opens workspaces and calls `Bond` directly, as importers do. It stores nothing and keeps no filing: `Bond` reads a host's workspace backend and hands each version it accepts to the backend's `save_version` (`bond.host`, [hosts.md](hosts.md)). `bond.folder` is the host Bond ships.
- **`bond.mcp`** is the API for agents: the authoring tools over MCP, and the document in the chat (the app view, `show_document`, adding sources). **`bond.http`** is the read-only JSON API the viewer uses.
- A **deployment** decides which workspaces an API offers and which each links to (whose versions its citations may rest on). It hands the first over as a `bond.workspaces.WorkspaceProvider`: `list_workspace_names()` and `open_workspace(name)`, read on every call; each `Bond` it opens carries its links (`Bond.set_readable_workspaces`, a list or a function read on every call). `FixedWorkspaces` holds workspaces a program opened itself. **`bond.local`** is one deployment: one person's computer, where workspaces live in a home and the person decides who reaches them (see [Running Bond locally](local.md)).

## Layering rules

The core imports neither API nor `bond.local`, `bond.http` imports neither `bond.mcp` nor `bond.local`, and `bond.mcp` never imports `bond.local`. `tests/test_layers.py` checks this. Only `bond.cli` ties them together.

So a deployment with its own system of record and access control implements a host (a `WorkspaceBackend`) and `WorkspaceProvider`, takes the APIs it wants, and leaves `bond.folder` and `bond.local` out.

Changes must also keep the [invariants](concepts.md#invariants).

## Source layout

```
src/bond/
  api.py          the Bond class: the core API
  host.py         what a host gives Bond: the WorkspaceBackend (list_documents, read_contents, read_manifests, save_version), and SourceWriter
  manifest.py     the manifest a host keeps beside each version Bond wrote, and a source's record from its bytes
  folder.py       the host Bond ships: a folder of files, with Bond's manifests beside them in .bond
  models.py       plain data types passed in and out of the core API
  details.py      lower-level reads for tools built on the core: version records, places, JSON Pointers, reverse lookups
  formats.py      the format registry: each format's media type, suffixes, sniffing, parser and whether it has text
  locators.py     locator types (and what each addresses), validation, containment and overlap
  kinds.py        citation kinds and their validators
  policies.py     policies: what a version must meet beyond integrity (REQUIRE_CITATION_COVERAGE, ALLOW_UNCOVERED_CONTENT, ...)
  parsers.py      Markdown, JSON, CSV/TSV, SRG and PDF parsed documents
  support.py      the recursive support check
  normalize.py    quote normalization with raw-offset mapping
  ids.py          the hashes that name bytes, citations and versions
  jsonvalue.py    JSON as a type
  workspaces.py   the WorkspaceProvider protocol: what a deployment offers an API, and FixedWorkspaces
  sources.py      adding files to a workspace as sources (bond add-sources, the app view)
  importers/      producers' outputs, cited: a function per producer from its output to citations of the source it
                  read (a PDF's text layer, run by Bond with pypdf; Reducto's parse)
  authoring/      read and write as text with inline citations: codecs, markup, handles and the tools
  mcp/            the API for agents: the authoring tools over MCP (server), and the document in the chat
                  (view: the app view, show_document, adding sources), over any WorkspaceProvider
  http/           the read-only JSON API for the viewer (server, ui/API.md), from whole-workspace reads (viewer)
  local/          one person's machine: the Bond home (home.py; home.db: links, grants), grant mode
                  (grants.py, GrantedWorkspaces) and its picker, the Claude Desktop extension (desktop.py)
  cli.py          the bond command: view, mcp, and the person's commands (create-workspace, add-sources, transcribe, link-workspace, unlink-workspace, grant, revoke)
ui/               the viewer and app view (React, Vite); built into src/bond/static/, not committed
packaging/mcpb/   the Claude Desktop extension: manifest, entry point, build script
fixtures/         synthetic faxes to a legal aid office, their OCR output, an expense log and intake policies (all invented)
examples/         case_001.py: the end-to-end example; workspaces.py: a policies workspace and a workspace per case;
                  seed.py: the viewer's demo Bond home
tests/
```
