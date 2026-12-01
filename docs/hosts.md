# Hosts: running Bond on a system of record it doesn't own

Bond is an engine. It checks writes, searches, traces and verifies. It doesn't need to be where documents live. A **host** holds the documents and decides who may read them: a document platform, a case system, an object store, a folder. The host gives Bond two things:

| The host gives | What it is | Required |
|---|---|---|
| a `Resolver` | one workspace's documents, as the caller may read them: batched point lookups | yes |
| `keep` | how the host keeps a write Bond accepted: its bytes and its [manifest](#the-manifest); a coroutine | to write |

```python
from bond import Bond

bond = Bond(resolver, workspace, keep=keep)                       # the engine on a host's workspace
```

Everything else, from `search` and `trace` to the agent tools and the viewer, works the same on every host. The protocols are in `bond.host`, and the [folder host](#the-folder-host) is the one Bond ships.

A host never computes a Bond id. Content people put in the system of record (a **source**) is known by the sha256 of its bytes, which a host already has or computes on upload. Content Bond wrote (agents' outputs, transcriptions) has a Bond id, which `keep` hands the host along with the bytes and a manifest to store. That manifest is the one piece of data no system of record had before, and it lives in the host's store, beside the output.

## A host over native artifacts

`bond.artifacts.ArtifactHost` implements the resolver and write bookkeeping for an immutable artifact store.
The application selects sources, supplies native reads and writes, validates its output schemas, and publishes
Bond's records. Bond reconstructs heads, history, manifests and native-reference/hash mappings from those records.
The existing `Resolver` and `keep` remain available for hosts with their own indexed implementations.

```python
from bond import Format
from bond.artifacts import ArtifactHost, ArtifactRecord, Source
from bond.authoring import Tools

host = ArtifactHost(
    workspace,
    artifacts,  # async read(refs) -> {ref: bytes}; async put(data, format) -> native ref
    sources=[Source("record", "native-id@revision-7", Format.JSON)],
    records=records,  # ArtifactRecords in authoritative journal order
    validate_output=validate_output,  # optional async callback taking a checked WritePlan
)
tools = Tools(host.bond())
outcome = await tools.write("summary.json", draft)
for change in host.changes:
    await store_record(change.record.encode())
```

Native references must identify immutable bytes, including a revision for a mutable document system. `read` is
batched, omits unavailable references, enforces the caller's access and propagates service failures. `put` is
idempotent for the same bytes and format; it stores a blob without publishing a document head. A source may
provide `sha256` to avoid reading it just to discover its identity. Source names are read-only to this host.

`ArtifactRecord` contains a document name, base, native content reference, `Content`, manifest, optional title,
and `source_hashes`: native references and hashes of directly cited sources. `encode`/`decode` provide a
versioned envelope. An application can wrap the public fields in its own record instead;
`ArtifactRecord.from_manifest(document, content_ref, manifest, base=..., title=..., source_hashes=...)` reads
the Bond-specific fields of an existing manifest. A record is durable data, never a serialized checked plan.
Names and native references may be sensitive: store the envelope inside the application's data boundary.
The manifest's content-free contract remains unchanged.

The records make cold reads of cited evidence possible without hashing every other source. They grant no
access: a source binding is usable only if its native reference is also in the caller's selected sources.
Recorded outputs are removed from source candidates, including outputs whose filing lost a conflict, so a
derived artifact never silently becomes a source. Sharing an output with another context must also share its
record; the application chooses which of its dependencies that context may access.

### Deferred publication and immediate commits

Without `publish`, this is a **deferred session**: content bytes are stored, the local overlay sees each accepted
filing, and `host.changes` contains the records the application must publish. `WriteResult.pending` and the
authoring outcome's `pending` are true. An event-backed harness packages these changes into native events and
lets its orchestrator publish them. A later session reconstructs state from the published journal. Replay
uses the same base rule as `keep`: the first record from a head wins; `host.lost` counts rejected filings.
Both concurrent sessions may therefore return pending acceptance; only replay determines which becomes head.

For an immediate commit, pass `publish=publish`, an async callback taking an `ArtifactChange`. It must compare
the record's base against the authoritative head and durably publish it atomically, or raise `WriteError` on
a conflict. It must be idempotent. Only after it succeeds does the host update its overlay, and the result
has `pending=False`. A callback failure may leave an unreferenced immutable blob, but no local filing or change.
An in-process base check alone is insufficient to coordinate separate writers.

`change.record` describes the filing, `change.advanced` says whether the head moved, and `change.new_content`
says whether its native reference was already represented in this session. The application translates these
into its own events. An unchanged version retried in the same session produces no duplicate change. Retitling
produces a record without adding a history entry. Identical bytes with different citations share native content
while retaining distinct provenance versions. `host.artifact(version)` returns an authorized native reference
and its bytes for application renderers. `host.hold(data, ref)` registers an artifact a producer already stored
before asking Bond to file it.

For warm calls, a deployment may pass the same `ArtifactIdentities` instance as `identities=` to successive
sessions over one native store namespace. This is a bounded, thread-safe memo of native reference/hash pairs
(200,000 entries by default), with no content bytes. Native references must be globally unique within that
memo's namespace. It is consulted only for selected sources, so it grants no access; `clear()` drops its entries.
Separate stores with overlapping native references use separate memos. Published source bindings also work
without a process memo, including after a restart.

This implementation replays a bounded journal into memory. It is a convenience host for cases and sessions;
listing, prefix resolution and broad phrase search still enumerate the workspace. An indexed large-corpus
host can continue to implement `Resolver` directly.

## The Resolver

`bond.host.Resolver` is five lookups, each a coroutine. Every one but `names` takes a batch and answers for what the host has, leaving the rest out, so a host answers each with one query (one `SELECT … WHERE id IN`, one `BatchGetItem`, one gather of object reads):

| Method | Gives |
|---|---|
| `names()` | every document's name |
| `documents(names)` | the named documents there are, each a `Document` (below) |
| `contents(ids)` | what each id names (a source's sha256, or a version id `keep` was handed), for ids a document holds or held: its `Content` |
| `read(sha256s)` | bytes by their sha256, for those the host still has |
| `manifests(versions)` | the manifest `keep` stored for each version Bond wrote (a source has none) |

That is all Bond requires to read. What the host leaves out can't be found or cited, so it is the host's access control. Bond works out everything else: each version's id and record, histories, which citations rest on a version, the viewer's graph. Bond checks every byte it reads against its sha256, so a host that returns the wrong bytes is caught, never trusted.

**Bond reads what an operation needs, in batches.** Within one operation (a write, a search, a trace), each thing is asked of the host once. A write reads the versions it cites together: their manifests (or, for sources, their contents), then their bytes. A support walk or trace reads one batch per level of the chain. Bond lists the workspace (`names`, then `documents` of all of them) only to list or search it, and to find which documents hold a version (where a search hit is filed, whether a cited version was superseded): that asks for documents, never for their bytes. Reading or editing one document asks for it by name.

**Everything is async.** `keep` is a coroutine too (`async def keep(plan) -> bool`), and Bond's own methods are awaited (`await bond.search(...)`). A host whose store is local (a folder, an in-memory map) just writes its lookups as `async def`. Scripts enter an event loop once, at their entry point ([python-api.md](python-api.md#async)).

A `Document` is the host's name for its content:

| Field | Holds |
|---|---|
| `name` | how agents and code address it, unique in the workspace (`"policies/ip112.md"`) |
| `head` | its content now, as `Content(sha256, format, version=None)` |
| `title` | optional, for people to read it by |
| `earlier` | the content it held before, oldest first; `None` if the host keeps no such record |

`Content` is what the host already knows: the sha256 of the bytes, their format (`markdown`, `json`, `csv`, `tsv`, `srg`, `pdf`), and for content Bond wrote, the version id `keep` handed it (`plan.filing.content` is exactly this, ready to file). A source's id is its sha256; content Bond wrote is known by its version id. Without `earlier`, a document holds only its head, and the one thing lost is the warning that cited evidence was superseded once no document holds it.

**Durability is the host's.** Cited content should stay readable: citations point at versions, so content that disappears leaves what rests on it unverifiable. Bond never keeps a copy to prevent that; it reports it (`verify` says `blob_missing`, a support check says `unknown`). Bond is never a second copy of the system of record. In practice:

- **A host that keeps versions** (S3 versioning, git, a document store's revisions) stays verifiable: every version anything cites can be read.
- **A plain folder** ([the folder host](#the-folder-host)) keeps current documents verifiable; what cites an edited or deleted one becomes unverifiable.
- **A workspace others link to** (shared policies, say) must keep every version anything in those workspaces cites, or editing a policy leaves every workspace that cited it unverifiable.

**What Bond keeps in memory.** A version's parse, and the normalized text search derives from it, depend on its bytes alone, so Bond keeps them for every engine in the process, by the bytes' sha256 (`bond.derived`). A host that opens an engine per request starts warm: on the first search the process pays for each document once, and every later engine reuses it. Only what is derived is kept. Bond still asks the host for a version's bytes each time an engine first needs them, so content the host no longer has is missing, whatever was derived from it: once a host deletes content, Bond no longer serves it. What was derived from it stays in the process's memory until the cache evicts it; `bond.derived.clear()` drops everything at once. Bytes that don't hash to their sha256 are reported malformed, and nothing derived from them is kept. The cache is bounded by the size of the content it came from, 64 MiB by default; `bond.derived.set_budget(n)` changes it, and `0` keeps nothing.

## keep

Existing hosts may return a boolean. A host accepting a filing locally before publication returns
`KeepResult(advanced, pending=True)` instead; Bond carries `pending` through `WriteResult` and agent outcomes.

`keep(plan)` stores `plan.new`, if there is one: its `data` (by `plan.new.content_hash`) and its `manifest` (by `plan.new.id`; `None` for a source, which needs none). It files `plan.filing`: `plan.filing.content` becomes the document's head, from `plan.filing.base`, with `plan.filing.title` if given. It returns whether the document advanced. It is the one seam between Bond and a host's storage, and its rule is short:

- **Compare-and-set on the head, as the host knows it.** `keep` files the content only if the id of the document's head (`head.version`, or for a source its sha256) is `plan.filing.base`; otherwise it raises `WriteError` with `stale_base` (`bond.host.filing_problem` says exactly when). "As the host knows it" includes writes the host has accepted but not yet applied.
- **Read your writes.** Once `keep` returns, the same caller's resolver shows what was kept.
- Keeping a plan twice is harmless.

A host that writes straight to its store (a folder, a database, an object store with conditional writes) meets this directly. A host that writes events for an orchestrator to apply later meets it with an overlay: `keep` appends the event and records it for the rest of the turn, and the resolver reads the log plus that overlay. Two writes in one turn are then ordered: the second sees the first as the head, and is refused if it started from an older one. Two turns writing one document at once are the log's to settle: it applies an event only if its base is still the head, and the turn that lost finds the head isn't its version when it next reads.

Without `keep`, Bond checks and plans writes, and `commit` refuses: for a host that only wants plans (a batch pipeline, say). The agent tools need `keep`.

## Writers

Everything a host writes through Bond takes the same path: an agent's draft through the agent tools, and a pipeline's output (an OCR parse, a transcription) through `bond.write_document` with the citations its code computes. Each is checked the same way, and `keep` stores each the same way. Two things are the host's:

- **What each writer may claim:** the policy it writes under. The kinds that rest on a region of a page (`transcription`, `classification`, `description`) are declared and can't be checked against the page, so give them to the writers you trust to read pages, such as your OCR pipeline, not to your agents.
- **Who wrote each version.** Bond records no author: a citation is its kind, claim and supports. If you need it, record the writer (the agent, the task, the person) beside the manifest, as you would when it was kept.

Running a producer (Reducto, an OCR service) is the host's too: credentials, network and cost are its decisions. `bond.importers` has functions that cite the outputs Bond knows ([python-api.md](python-api.md#transcriptions)), and a host writes its own for its own formats. For a JSON output, that is a list of what each value rests on, by JSON Pointer: `cite_json(output, [JsonCitation(kind, pointer, supports), ...])` cites those and everything else `unsourced`.

## The manifest

A manifest is a version's record without its content: canonical JSON (sorted keys, no spaces, UTF-8), as `bond.manifest` writes and reads it (`NewVersion.manifest` is the bytes to store).

```json
{"bond_manifest":2,"citations":[{"claim":{"end":49,"start":0,"type":"text"},"id":"5c0f…","kind":"quote",
  "supports":[["9b41…",{"end":465,"start":412,"type":"text"}]]}],
 "content_hash":"e3b0…","format":"markdown","id":"7d2a…"}
```

| Field | Holds |
|---|---|
| `bond_manifest` | the manifest's format: 2 |
| `id` | the version's id (below) |
| `content_hash` | sha256 of the version's bytes, hex |
| `format` | `markdown`, `json`, `csv`, `tsv`, `srg` or `pdf` |
| `citations` | each citation once, in id order: its `id`, `kind`, `claim` (a [locator](concepts.md#locators) in this version) and `supports`, as `[version, locator]` pairs |

A support inside the version itself names the version's own id; a support in a source names its sha256. A manifest depends on its version alone: keeping one version twice gives the same bytes, so a step re-run by a host gives the same content-addressed reference. When a version was kept, and anything else a host wants to record beside it, is the host's.

**Recomputing ids.** Anyone can recompute every id from the manifests and the bytes, with no Bond state:

- A source's id is the sha256 of its bytes.
- A citation's id is the sha256 of `"bond.citation.v3\n"` followed by the canonical JSON of `{"claim", "kind", "supports"}`. In `supports`, the version's own id is replaced by `"self"`, and the pairs are sorted by their canonical JSON.
- A version Bond wrote has the id sha256 of `"bond.version.v2\n"` followed by the canonical JSON of `{"citations": sorted citation ids, "content": content_hash, "format": format}`. (A version whose only citation declares it a source throughout is a source: its id is its sha256.)

Supports name other versions by id, so ids form a Merkle DAG: an output's id commits to everything beneath it. `verify` recomputes all of it from what the resolver returns and runs the write checks again. A manifest copied, edited or moved to the wrong key is caught, not trusted.

A manifest holds no content: hashes, enums and positional locators, never text from a document (`tests/test_private_data_stays_out_of_records.py` checks this against adversarial documents). A host keeps it beside the output as a sidecar file, an object or a database row, or embeds it in an export envelope. Object metadata is usually too small: S3 caps user metadata near 2 KB, and a summary with dozens of citations has a manifest of tens of KB.

## Ids

A host never has to use Bond's ids as its own keys, or compute one.

- **Sources are their sha256.** Most platforms compute a checksum on upload (S3's SHA-256 checksum, Drive's `sha256Checksum`); otherwise the host hashes the bytes once, when they arrive. It is plain sha256 of the raw bytes, nothing Bond-specific. git's own object ids are SHA-1 over a header and the content, so a git-backed host computes a sha256 too.
- **Bond ids are values the host stores, not keys it must adopt.** Where a store assigns its own ids (SharePoint and Drive items, auto-increment rows, UUIDs), the host keeps the Bond id as an attribute (a column, a custom property, a sidecar's name) and looks manifests up by it. Every store can do that with an indexed field or a small side table.
- **Ids are deterministic.** Writing the same version again gives the same id, so `keep` treats "already there" as success, not a duplicate-key error. The same version filed under two names is one id: the host stores its manifest once, or twice identically.
- **Ids carry no time or order.** A host that wants time-sortable keys (ULIDs, timestamps) adds its own; Bond's ids are for identity only.
- **The id is known only once Bond has planned the write.** A host whose workflow allocates its own id first attaches the Bond id when `keep` runs.
- **The hashing is versioned.** Bond ids are tagged (`bond.version.v2`); a new scheme would be a new tag, read beside the old, so no stored id ever changes meaning.
- **A hash of a tiny private document can be guessed.** If a source is a lone name or date, someone with its hash could find it by hashing candidates. That holds for any content hash; whole documents are rarely that short.

**Changing the manifest.** Hosts keep manifests for as long as they keep documents, so the format changes only in these ways:

- **A new optional field:** the same format number. Readers ignore fields they don't know.
- **A new value of a known field** (a citation kind, a locator type, a format): the same format number. A Bond that doesn't know the value refuses to read that manifest and says so, so a reader learns it before a writer relies on it.
- **A changed meaning or shape:** a new format number. Readers keep reading every older number, and refuse a newer one by name.
- **Ids never change meaning.** A new way of hashing would be a new tag (`bond.version.v3`), and both would be read; no stored id is ever reinterpreted.

`verify` checks every version against today's rules and the policy its caller passes. Policy is chosen at write time by whoever writes (the agent tools use theirs), and isn't recorded.

## The folder host

`bond.folder.Folder` is the host Bond ships, on the plainest system of record there is: a folder of files, which people read and edit with their own tools (an editor, a synced drive, git). `bond.local` makes each workspace one. Its lock is a file, so it orders writers on one machine only: two machines writing one synced folder at once can still race.

```python
from bond.folder import Folder

case = Folder("./case-001").bond()          # the folder's files are its documents; writes land there as files
```

```
case-001/policies/ip112.md                  a source a person put there: Bond stores nothing for it until it is cited
case-001/notes/summary.md                   an output an agent wrote: a plain file, for people
case-001/.bond/workspace.json               the workspace's id
case-001/.bond/documents/<sha256>.json      per document Bond filed or saw cited: its name, title and versions
case-001/.bond/manifests/<version>.json     per version Bond filed or saw cited
```

- **The files are the documents**, named by their paths. A file people put there is a source if Bond reads its suffix (`.md`, `.json`, `.csv`, `.tsv`, `.srg`, `.pdf`). Removing a file takes it out of what agents can read.
- **No copies.** The folder's files are the only bytes there are. A folder keeps no old versions, so once a cited source is edited or deleted, what cites it is reported unverifiable, never quietly trusted.
- **History.** A source a person edits gets a new version, and `.bond/documents` remembers the versions it held, so a trace of what cites the old one says a newer one exists.
- **Outputs never pass for sources.** If a person edits an output's file, the version Bond wrote can't be read any more, and Bond never takes the edit for a source: `drift()` names the document, search skips it, and an agent reading it is told it was changed outside Bond, until the next write to it.
- **Names stay inside the folder.** A name with `..`, a leading `/`, a dot-directory, or a path through a file is refused with `invalid_name`.
- **Writers coordinate** through a lock file in `.bond`, which makes `keep`'s compare-and-set safe across processes on one machine.
- **Everything Bond knows is in the folder.** A fresh engine on it verifies and traces every output, as `tests/test_folder.py` checks.

### Where document content ends up

For whoever runs Bond on documents that matter:

- **Manifests** hold no content (above), and every file Bond names in `.bond` is named by a hash, never by a document's name.
- **`.bond/documents`** holds documents' names and titles, which may be anything a person or agent typed.
- **Nothing else.** Bond keeps no copy of any document's bytes, so deleting a file from the folder removes its content entirely; what cited it can then no longer be checked against it.
- **Anything that can write the folder can add a source.** A file in the folder is a source, so an agent whose own tools can write there could declare its own text a source. Keep workspace folders outside what agents can write ([Running Bond locally](local.md#only-people-add-sources)).
