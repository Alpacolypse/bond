# Hosts: running Bond on a system of record it doesn't own

Bond checks writes, searches, traces and verifies. The **host** keeps each version and decides who may read it. If the host already has a catalog of names and immutable references, use a snapshot. Hosts with live queries or their own batch reads can implement a workspace backend.

## Open a snapshot

`Bond.from_snapshot` takes a catalog and an async function that reads one immutable blob by its key.

```python
from bond import Bond, DerivedVersion, Source

workspace = Bond.from_snapshot(
    workspace_id="example",
    documents={"book.md": "source", "notes.md": "v2"},
    versions={
        "source": Source(format="markdown", content_ref="book"),
        "v1": DerivedVersion(format="markdown", content_ref="text", manifest_ref="first"),
        "v2": DerivedVersion(format="markdown", content_ref="text", manifest_ref="corrected"),
    },
    read_blob=store.get,
)
```

Here the notes changed only their citations. Search sees the current notes once. A saved citation to `v1` still follows the first manifest, even though both versions use the same text.

- Put only names the caller may list and search in `documents`. Put every version they may read in `versions`, including any retained history. An optional `title` on either descriptor gives the display label.
- Keys can be any immutable, hashable references. The reader returns bytes or `None` for a missing blob. A missing manifest makes a derived version unreadable. Storage exceptions propagate to the caller.
- Opening and listing use only metadata. Reads of the same blob in a batch share one fetch. Successfully read bytes stay in memory on that snapshot, including across preparation and preview. Use a fresh snapshot per request, and always reopen when permissions or the catalog change.
- Prepare and preview drafts as usual. Publish through the host, then open the updated catalog. The snapshot has no direct save operation.

## Implement a workspace backend

| Method | Gives |
|---|---|
| `list_documents()` | what the caller may list and search: each a `DocumentEntry` (a name, the version ID of the version it names, its format, and a title if the host has one) |
| `read_contents(version_ids)` | the bytes each version ID names, and their format (a `VersionContent`), for the version IDs the caller may read |
| `read_manifests(version_ids)` | the [manifest](#the-manifest) kept beside each version Bond wrote (a source has none) |

```python
from bond import Bond

bond = Bond(backend, workspace)          # the engine on a host's workspace
```

These three methods implement `bond.backend.WorkspaceBackend`. They let Bond read evidence, prepare drafts, validate them and preview their provenance. A host that publishes drafts in its own transaction can stop here.

For direct saves, also implement `bond.backend.VersionWriter` like the [folder host](#the-folder-host). Its `save_version(output)` keeps the bytes and manifest together and returns the version ID under which both are readable. Without this method, `Bond.save_version` and direct writes raise `BondError` when they reach publication. Dry runs still work.

## Inspect a draft before saving

An agent can write or edit a document in one call. If your host needs to inspect the checked bytes and citations before saving, use the functions in `bond.authoring` inside the write handler. A tool call with `dry_run=True` returns only validation results.

Use `prepare_document` for a complete draft. It checks citation markup, applies the citation policy and runs the backend's optional validation. It returns a `PreparedVersion` with the content and complete manifest or a `WriteRejected` with the same diagnostics the agent would see.

```python
from bond import VersionId, inspection
from bond.authoring import WriteRejected, prepare_document

draft = '<bond:cite kind="unsourced">Draft</bond:cite>'
pending = await prepare_document(bond, "index.md", draft)
if isinstance(pending, WriteRejected):
    print(pending.issues)
else:
    candidate = VersionId("preview-42")  # choose a fresh ID
    view = await bond.preview(pending, candidate)
    pins = await inspection.dependencies(view, candidate)
    claims = await view.list_citations(candidate)
    saved = await bond.save_version(pending)
```

The read-only view lists just the candidate and can trace through the original workspace's readable evidence. Internal references resolve to the candidate ID. The ID must be unused across the readable workspaces. It is local to the preview and reserves nothing. Use the ID returned by the host for subsequent references. The host still checks the base at save time if it enforces edit conflicts.

For ordered replacements, pass the version handle from the original read to `prepare_edit`. It checks the complete edited draft and returns the same result types. Both functions default to `AGENT_POLICY`. If the agent uses a custom policy, pass it explicitly to both functions.

```python
from bond import ALLOW_UNCOVERED_CONTENT
from bond.authoring import AuthoringTools, Edit, prepare_edit

tools = AuthoringTools(bond, policy=ALLOW_UNCOVERED_CONTENT)
base = await tools.read_document("index.md", include_citation_markup=True)
edits = [Edit("Draft", "Final")]
pending = await prepare_edit(bond, "index.md", edits, base.version_handle, policy=tools.policy)
```

If the host already knows the exact version it is changing, it can pass `base_version_id` to either preparation function. This skips the read to obtain a handle and the search for its matching version. Edits still read the base text and citations.

```python
pending = await prepare_edit(bond, "index.md", edits, base_version_id=version_id, policy=tools.policy)
```

Use one base per change. Bond checks that the version is available to the caller. The host decides which versions may be edited and checks for conflicts when publishing. Agent tools continue to use handles.

## Version IDs

A **version ID** is the host's own name for a version: an artifact version ID, an object key with a version id, a content hash, a row id. Bond asks one thing of it: **a version ID never changes what it names.** Citations rest on version IDs, so a host that rewrites what a version ID names breaks what cites it; Bond catches that (a [pin](#pins) no longer matches), never trusts it.

A host never computes anything for Bond. Content people put in the system of record (a **source**) is whatever the host has, under whatever version ID it has. Content Bond wrote (an agent's output, a transcription) is a `PreparedVersion`, which `save_version` keeps and names. A host whose version IDs are content addresses can use `output.manifest_hash`, the sha256 of the manifest, which commits to the bytes and everything beneath them; a host that mints its own ids (an artifact store, a database) uses those.

## Retained versions

A host that keeps previous versions can implement the optional `bond.backend.VersionIndex` protocol.
Return every version ID the caller may address by handle from `async def list_version_ids(self)`, including
sources, current writes and readable history. Bond reads this index once per operation per workspace,
instead of scanning listings and manifests to discover handle candidates. Without an index, the candidates
remain listed versions and the versions they directly cite.

Only `list_documents` controls listing and search. A retained version can be traced, cited and used as an edit
base by handle even when it has no current document name. Enforce access on content and manifest reads too.

## Declaring version kinds

Hosts with a durable record of which versions they created through Bond can implement the optional `bond.backend.VersionMetadata` protocol.

```python
from collections.abc import Mapping, Sequence
from bond.models import VersionId, VersionKind

async def version_kinds(self, version_ids: Sequence[VersionId]) -> Mapping[VersionId, VersionKind]:
    return {row.id: VersionKind(row.kind) for row in await self.lookup_visible_versions(version_ids)}
```

Store the kind alongside the immutable ID. Return `SOURCE` for original content and `DERIVED` for every Bond write, including a write with no citations. Omit unavailable IDs. A listed ID must have a kind.

A host can implement either optional protocol or both. With both, return a kind for every readable ID in the [version index](#retained-versions), including older versions that no longer appear in `list_documents`. Otherwise a retained handle can be found but its evidence cannot be read.

The lookup is authoritative, so a source skips manifest reads and a derived version with no manifest raises `UnreadableVersion` when read. Document summaries need only the kinds. Without this method, Bond infers the kind from manifest presence and cannot distinguish a lost manifest from an original source.

See [resolving direct evidence](python-api.md#resolving-direct-evidence) for querying a version's pins and citations.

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
- **A source's record follows from its bytes**, so Bond reads a source's bytes to know its content hash, and only of the sources an operation needs. Resolving a handle without a version index or finding what transcribes a PDF reads listings and manifests, and search reads no bytes of a version whose listed format has no text to search. Bond checks every written version's bytes against the content hash its manifest records, so a host that returns the wrong bytes is caught.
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

[Manifest v4](../spec/manifest.md) defines the exact bytes, locator rules and compatibility contract. Keep the bytes returned by `prepare_version` unchanged. Each external dependency records its kind and the digest of the source bytes or the derived manifest. The host chooses immutable version IDs and records authorship and workflow history separately.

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
