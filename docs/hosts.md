# Hosts: running Bond on a system of record it doesn't own

Bond is an engine. It checks writes, searches, traces and verifies. It doesn't need to be where documents live. A **host** holds the versions and decides who may read them: a document platform, an agent platform's event log, a case system, an object store, a folder. The host gives Bond one thing, a **workspace backend** over one workspace:

| Method | Gives |
|---|---|
| `list_documents()` | what the caller may list and search: each a `DocumentEntry` (a name, the version ID of the version it names, its format, and a title if the host has one) |
| `read_contents(version_ids)` | the bytes each version ID names, and their format (a `VersionContent`), for the version IDs the caller may read |
| `read_manifests(version_ids)` | the [manifest](#the-manifest) kept beside each version Bond wrote (a source has none) |
| `save_version(output)` | keep a version Bond checked (its bytes and manifest), and return its version ID |

```python
from bond import Bond

bond = Bond(backend, workspace)          # the engine on a host's workspace
```

Everything else, from `search_text` and `trace_provenance` to the agent tools and the viewer, works the same on every host. The protocol is `bond.backend.WorkspaceBackend`, and the [folder host](#the-folder-host) is the one Bond ships.

## Version IDs

A **version ID** is the host's own name for a version: an artifact version ID, an object key with a version id, a content hash, a row id. Bond asks one thing of it: **a version ID never changes what it names.** Citations rest on version IDs, so a host that rewrites what a version ID names breaks what cites it; Bond catches that (a [pin](#pins) no longer matches), never trusts it.

A host never computes anything for Bond. Content people put in the system of record (a **source**) is whatever the host has, under whatever version ID it has. Content Bond wrote (an agent's output, a transcription) is a `PreparedVersion`, which `save_version` keeps and names. A host whose version IDs are content addresses can use `output.manifest_hash`, the sha256 of the manifest, which commits to the bytes and everything beneath them; a host that mints its own ids (an artifact store, a database) uses those.

## No filing

Bond keeps **no filing**: it never says what a name holds now or held before, and a write moves no name. What a host lists under which name is the host's alone.

- **A write is a new version.** `save_version` gets the output and returns a version ID. Nothing in Bond replaces, advances or supersedes anything.
- **The writer's words are passed on.** `output.document_name` is what the writer called it and `output.base_version_id` the version it started from, if it changed one. A host that lists versions under writers' names (a folder: the file of that name) uses them, and may refuse a write that would replace something other than what the writer started from (`WriteError` with `stale_base` or `name_taken`). A host that keeps every version as its own (an event log of artifacts) ignores them: each write is listed under a name the host gives it.
- **Concurrent writers can't race in Bond.** There is nothing shared to race on. Two agents writing from one base get two versions; which one counts is the host's question, or a person's.
- **Retries are safe.** The same write gives the same output (bytes and manifest), so a host that re-runs a step can keep it once.

## What Bond reads, and when

Every lookup but `list_documents` takes a batch and answers for what the host has, leaving the rest out, so a host answers each with one query (one `SELECT … WHERE id IN`, one `BatchGetItem`, one gather of object reads). What the host leaves out can't be found or cited: that is its access control.

- **Within one operation, each thing is asked of the host once.** An operation is one `Bond` method or one agent tool call (`bond.tools`, `bond.authoring`), however many lookups it makes. A write reads the versions it cites together: their manifests, then their bytes. A support walk or trace reads one batch per level of the chain. A tool call that writes reads again after the host keeps the version, since what the host has may have changed with it.
- **A write never reads the catalog.** Bond reads it only to list or search the workspace, to find a document by name, to say which names a version is listed under, and, in an agent tool call, to resolve the handles it was given.
- **A source's record follows from its bytes**, so Bond reads a source's bytes to know its content hash, and only of the sources an operation needs. Resolving a handle or finding what transcribes a PDF reads listings and manifests, and search reads no bytes of a version whose listed format has no text to search. Bond checks every written version's bytes against the content hash its manifest records, so a host that returns the wrong bytes is caught.
- **Everything is async.** Every method is a coroutine; a host whose store is local (a folder, an in-memory map) just writes them as `async def`.

**Durability is the host's.** Citations point at version IDs, so content that disappears leaves what rests on it unverifiable. Bond never keeps a copy to prevent that; it reports it (`verify_provenance` says `unreachable` or `blob_missing`, a support check says `unknown`). A host that keeps every version (an event log, S3 versioning, git) stays verifiable; a plain folder keeps current files verifiable, and what cites an edited or deleted one becomes unverifiable.

**What Bond keeps in memory.** A version's parse, and the normalized text search derives from it, depend on its bytes alone, so Bond keeps them for every engine in the process, by the bytes' sha256 (`bond.parse_cache`). The record read from a manifest is kept the same way, by the manifest's sha256 and its version ID; a manifest holds no document text. Bond still asks the host for a version's bytes and manifest each time an operation first needs them, so content the host no longer has is missing, whatever was derived from it. `bond.parse_cache.clear()` drops everything at once; `bond.parse_cache.set_budget(n)` bounds parses by `n` bytes of content and records by `n` bytes of manifests (64 MiB each by default).

## Writers

Everything a host writes through Bond takes the same path: an agent's draft through the agent tools, and a pipeline's output (an OCR parse, a transcription) through `bond.write` with the citations its code computes. Each is checked the same way, and `save_version` keeps each the same way. Two things are the host's:

- **What each writer may claim:** the policy it writes under. The kinds that rest on a region of a page (`transcription`, `classification`, `description`) are declared and can't be checked against the page, so give them to the writers you trust to read pages, such as your OCR pipeline, not to your agents.
- **Who wrote each version.** Bond records no author: a citation is its kind, claim and supports. If you need it, record the writer (the agent, the task, the person) beside the manifest when `save_version` keeps it.

Running a producer (Reducto, an OCR service) is the host's too. `bond.importers` has functions that cite the outputs Bond knows ([python-api.md](python-api.md#transcriptions)), and a host writes its own for its own formats. For a JSON output, that is a list of what each value rests on, by JSON Pointer: `cite_json(output, [JsonCitation(kind, pointer, supports), ...])` cites those and everything else `unsourced`.

A host that checks what it keeps (an artifact schema, a name it can list a write under) implements `bond.backend.WriteValidator`: `validate_write(prepared_version) -> Sequence[Issue]`. `Bond.prepare_version` asks it, and returns its issues with Bond's own, so a dry run sees everything `save_version` would refuse for; `save_version` still refuses whatever changed in between. The folder checks names there (`invalid_name`, `name_taken`, `stale_base`).

A host that adds sources through Bond's own tools (`bond add-sources`, the app view) implements `bond.backend.SourceWriter` (`add_source(name, data, format, replace=False)`); the folder does. Most hosts get sources their own way, and an agent never adds one.

## The manifest

A manifest is a version's record without its content: canonical JSON (sorted keys, no spaces, UTF-8), as `bond.manifest` writes and reads it (`PreparedVersion.manifest` is the bytes to keep).

```json
{"bond_manifest":3,"citations":[{"claim":{"end":49,"start":0,"type":"text"},"id":"5c0f…","kind":"quote",
  "supports":[["ant://ws/9b41…",{"end":465,"start":412,"type":"text"}]]}],
 "content_hash":"e3b0…","format":"markdown","pins":{"ant://ws/9b41…":"a77c…"}}
```

| Field | Holds |
|---|---|
| `bond_manifest` | the manifest's format: 3 |
| `content_hash` | sha256 of the version's bytes, hex |
| `format` | `markdown`, `json`, `csv`, `tsv`, `srg` or `pdf` |
| `citations` | each citation once, in id order: its `id`, `kind`, `claim` (a [locator](concepts.md#locators) in this version) and `supports`, as `[version_id, locator]` pairs; a support inside the version itself names `"self"` |
| `pins` | for each version ID it cites, what that version ID named when it was cited |

A manifest names no id of its own: the version is named by the version ID its host keeps it under. It depends on its version alone, so the same write gives the same bytes. When it was kept, and anything else a host wants to record beside it, is the host's.

A manifest holds no content: hashes, enums, positional locators and the host's version IDs, never text from a document (`tests/test_private_data_stays_out_of_records.py` checks this against adversarial documents). A host's version IDs are the host's to choose; ones that embed names a person typed would carry them into manifests.

### Pins

A **pin** is what a version ID named when a version cited it: a source's content hash, or for a version Bond wrote, the sha256 of its manifest, which pins in turn everything that version cites. So a manifest commits to the whole chain beneath it, whatever the host's version IDs are, and `verify_provenance` recomputes each pin and reports `pin_mismatch` where a version ID names something else now.

**Recomputing hashes.** Anyone can recompute every hash from the manifests and the bytes, with no Bond state:

- A citation's id is the sha256 of `"bond.citation.v4\n"` followed by the canonical JSON of `{"claim", "kind", "supports"}`, with supports as stored (`"self"` for the version itself), sorted by their canonical JSON.
- A source's pin is the sha256 of its bytes; a written version's pin is the sha256 of its manifest's bytes.

**Changing the manifest.** Hosts keep manifests for as long as they keep documents, so the format changes only in these ways: a new optional field keeps the format number (readers ignore fields they don't know); a new value of a known field (a kind, a locator type, a format) keeps it too, and a Bond that doesn't know the value refuses that manifest by name; a changed meaning or shape is a new format number.

`verify_provenance` checks every version against today's rules and the policy its caller passes. CitationPolicy is chosen at write time by whoever writes (the agent tools use theirs), and isn't recorded.

## The folder host

`bond.folder.FolderBackend` is the host Bond ships, on the plainest system of record there is: a folder of files, which people read and edit with their own tools (an editor, a synced drive, git). `bond.local` makes each workspace one.

```python
from bond.folder import FolderBackend

case = FolderBackend("./case-001").open_workspace()          # the folder's files are its documents; writes land there as files
```

```
case-001/policies/ip112.md                  a source a person put there: Bond stores nothing for it
case-001/notes/summary.md                   an output an agent wrote: a plain file, for people
case-001/.bond/workspace.json               the workspace's id
case-001/.bond/manifests/<version-id>.json         per version Bond wrote: its manifest
case-001/.bond/names.json                   by path: the version ID of the version Bond wrote there, a title for people
                                            (retitle), the format of a source added without a suffix
```

- **Refs are content addresses.** A source's version ID is the sha256 of its bytes; a version Bond wrote is the sha256 of its manifest (`PreparedVersion.manifest_hash`). So the same bytes are one source wherever they are, read in the format they were first listed in.
- **The folder files by path.** A write goes in the file it names, and the folder refuses one that would replace a file other than the version the writer started from (`stale_base`), or replace one without saying so (`name_taken`). Its lock is a file, so it orders writers on one machine only.
- **No copies.** The folder's files are the only bytes there are. A folder keeps no old versions, so once a cited source is edited or deleted, what cites it is reported unverifiable, never quietly trusted.
- **Outputs never pass for sources.** If a person edits an output's file, the version Bond wrote can't be read any more, and Bond never takes the edit for a source: `drift()` names the document, search skips it, and an agent reading it is told it was changed outside Bond, until the next write to it.
- **Names stay inside the folder.** A name with `..`, a leading `/`, a dot-directory, or a path through a file is refused with `invalid_name`.

### Where document content ends up

- **Manifests** hold no content, and every file Bond names in `.bond` is named by a hash, never by a document's name.
- **`.bond/names.json`** holds documents' names and titles, which may be anything a person or agent typed.
- **Nothing else.** Bond keeps no copy of any document's bytes, so deleting a file from the folder removes its content entirely.
- **Anything that can write the folder can add a source.** Keep workspace folders outside what agents can write ([Running Bond locally](local.md#only-people-add-sources)).
