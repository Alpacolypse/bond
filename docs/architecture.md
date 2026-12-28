# Architecture

Bond has a provenance core, portable agent tools, transport adapters, hosts that keep documents, and deployments that decide which workspaces exist and who reaches them.

- The **core** (`bond`) keeps provenance. It is also the API for software: a program opens workspaces and calls `Bond` directly, as importers do. It stores nothing and keeps no filing: `Bond` reads a host's workspace backend and hands each version it accepts to the backend's `save_version` (`bond.backend`, [hosts.md](hosts.md)). `bond.folder` is the host Bond ships.
- **`bond.tools`** defines the agent tools, their schemas, instructions, behavioral hints, JSON validation, and workspace/policy binding. It has no server dependency. **`bond.mcp`** registers this catalog over MCP and adds the document in the chat (the app view, `show_document`, adding sources). **`bond.http`** is the read-only JSON API the viewer uses.
- A **deployment** decides which workspaces an API offers and which each links to (whose versions its citations may rest on). It hands the first over as a `bond.workspaces.WorkspaceProvider`: `list_workspace_names()` and `open_workspace(name)`, read on every call; each `Bond` it opens carries its links (`Bond.set_readable_workspaces`, a list or a function read on every call). `FixedWorkspaces` holds workspaces a program opened itself. **`bond.local`** is one deployment: one person's computer, where workspaces live in a home and the person decides who reaches them (see [Running Bond locally](local.md)).

## Layering rules

The core imports neither transport API nor `bond.local`, `bond.http` imports neither `bond.mcp` nor `bond.local`, and `bond.mcp` never imports `bond.local`. Only `bond.cli` ties them together.

Domain models, shared search-result data, and backend contracts do not import parser implementations, the engine, or persistence machinery. Parser contracts are independent of format implementations. Authoring data models are independent of tool execution. `tests/test_layers.py` checks these boundaries.

So a deployment with its own system of record and access control implements a host (a `WorkspaceBackend`) and `WorkspaceProvider`, takes the APIs it wants, and leaves `bond.folder` and `bond.local` out.

Changes must also keep the [invariants](concepts.md#invariants).

## Source layout

```
src/bond/
  engine.py       the Bond class: the public core facade and operation orchestration
  snapshot.py     Read-only workspace over a fixed catalog of immutable blob references
  backend.py      WorkspaceBackend, VersionWriter, WriteValidator and SourceWriter contracts; VersionContent
  workspace_reader.py   batched backend reads and memoization within one engine operation
  workspace_queries.py  citation graph and listing queries over workspace records
  manifest.py     canonical manifest serialization and source-record construction
  timestamps.py   monotonic timestamps for host metadata, independent of provenance serialization
  folder.py       the host Bond ships: a folder of files, with Bond's manifests beside them in .bond
  models.py       core domain data, including PreparedVersion and VersionRecord
  search_types.py shared search matches and location context, independent of parser implementations
  inspection.py   advanced content reads, locations, excerpts, and JSON Pointer conversion
  formats.py      the format registry: each format's media type, suffixes, sniffing, parser and whether it has text
  locations.py    display coordinates and batched text offset conversion
  locators.py     locator types (and what each addresses), validation, containment and overlap
  citation_validation.py  validators for each citation kind
  policies.py     policies: what a version must meet beyond integrity (REQUIRE_CITATION_COVERAGE, ALLOW_UNCOVERED_CONTENT, ...)
  parsers/        shared contracts and format implementations
    base.py       ParsedDoc, malformed-content results, shared coverage and search helpers
    text.py       character-addressed text behavior shared by Markdown and SRG
    markdown.py   Markdown block parsing
    json.py       strict JSON decoding, positional values, search and coverage
    table.py      CSV/TSV cells, rows, columns, search and coverage
    pdf.py        PDF page geometry and region validation
    srg.py        symbolic reasoning policy declarations
  source_chains.py the recursive source-chain walk and structural assessment
  parse_cache.py  process-wide cache of parsed content and manifest records, bounded by source-byte size
  normalize.py    quote normalization with raw-offset mapping
  ids.py          the hashes that name bytes, citations and versions
  jsonvalue.py    JSON as a type
  workspaces.py   the WorkspaceProvider protocol: what a deployment offers an API, and FixedWorkspaces
  sources.py      adding files to a workspace as sources (bond add-sources, the app view)
  importers/      producers' outputs, cited: a function per producer from its output to citations of the source it
                  read (a PDF's text layer, run by Bond with pypdf; Reducto's parse)
  authoring/      read and write as text with inline citations
    models.py     inputs and results, independent of operation execution
    operations.py host draft preparation and the operations behind the agent tools
    tools.py      AuthoringTools binds the six agent tools to one workspace and policy
    codecs.py, drafts.py, markup.py, jsonmarkup.py, tablemarkup.py, handles.py
                  citation-markup compilation/rendering and handle syntax
  tools/          the public agent-tool integration API, independent of any transport
    catalog.py    the six model-facing functions and their shared registration metadata
    workspace.py  per-request invocation, extensible write arguments and host-managed publication
    definitions.py schemas, validation, result serialization, and host binding
    context.py    internal workspace/policy dependencies and per-call workspace access
    instructions.py agent workflow and current workspace discovery
  mcp/            the API for agents: the authoring tools over MCP (server), and the document in the chat
                  (view: the app view, show_document, adding sources), over any WorkspaceProvider
  http/           the read-only JSON API for the viewer (server, ui/API.md), from whole-workspace reads (viewer)
  local/          one person's machine: the local registry (workspace_registry.py; home.db: links, grants), grant mode
                  (grants.py, GrantedWorkspaces) and its picker, the Claude Desktop extension (desktop.py)
  cli.py          the bond command: view, mcp, and the person's commands (create-workspace, add-sources, transcribe, link-workspace, unlink-workspace, grant, revoke)
ui/               the viewer and app view (React, Vite); built into src/bond/static/, not committed
packaging/mcpb/   the Claude Desktop extension: manifest, entry point, build script
fixtures/         synthetic faxes to a legal aid office, their OCR output, an expense log and intake policies (all invented)
examples/         case_001.py: the end-to-end example; workspaces.py: a policies workspace and a workspace per case;
                  seed.py: the viewer's demo Bond home
tests/
```

Import implementation types and helpers from the modules that define them. `bond` exposes the engine. `bond.authoring` exposes `prepare_document` and `prepare_edit` for hosts and `AuthoringTools` for typed agent calls. `bond.tools` exposes the agent-tool catalog for framework integrations. Bond is in early development and does not retain compatibility aliases or forwarding modules across API changes.
