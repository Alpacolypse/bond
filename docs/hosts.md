# Hosts: running Bond on a system of record it doesn't own

Bond is an engine. It checks writes, searches, traces and verifies. It doesn't need to be where documents live. A **host** holds the documents and decides who may read them: a document platform, a case system, an object store, a folder. The host gives Bond two things:

| The host gives | What it is | Required |
|---|---|---|
| a `Resolver` | one workspace's versions and documents, as the caller may read them | yes |
| `keep` | how the host keeps a write Bond accepted: its bytes and its [manifest](#the-manifest) | to write |

```python
from bond import Bond

bond = Bond(resolver, workspace, keep=keep)                       # the engine on a host's workspace
```

Everything else, from `search` and `trace` to the agent tools and the viewer, works the same on every host. The protocols are in `bond.host`, and the [folder host](#the-folder-host) is the one Bond ships.

What Bond writes for a host is small. Sources need nothing from Bond: a version whose only citation declares it a source is named by its bytes and format alone, so a host keeps just the bytes. Bond creates data only for documents it produced (agents' outputs and transcriptions): each one's bytes and its manifest. That manifest is the one piece of data no system of record had before, and it lives in the host's store, beside the output.

## The Resolver

`bond.host.Resolver` is five methods:

| Method | Gives |
|---|---|
| `record(version)` | a version and its citations: from its manifest or, for a source, `source_record(bytes, format, created_at)` |
| `blob(content_hash)` | a version's bytes, by sha256 |
| `versions()` | every version in the workspace |
| `documents()`, `document(name)` | the workspace's documents, each with its head (its current version) |

That is all Bond requires to read. What `versions` and `documents` leave out can't be found or cited, so they are the host's access control. Bond works out everything else from them, such as which citations rest on a version and the viewer's graph.

A host that keeps the versions each document held may also offer **`History`** (`history`, `holding`), and Bond uses it. Without it, a document holds only its head, and the one thing lost is the warning that cited evidence was superseded once no head holds it. Reverse lookups (what cites a version, the viewer's graph) Bond works out itself, by reading every record once per query: fine for one case's documents.

A version the resolver gives should stay readable by its id: citations point at versions, so a cited version that disappears leaves what rests on it unverifiable. Bond never keeps a copy to prevent that; it reports it (`verify` says `blob_missing`, a support check says `unknown`). So a host whose platform keeps versions of its own (S3 object versions, git, a document store's revisions, an EHR's document versions) keeps everything verifiable, and one that doesn't ([a plain folder](#the-folder-host)) keeps current documents verifiable, and what cites an edited or deleted one becomes unverifiable. Bond is never a second copy of the system of record.

## keep

`keep(plan)` stores `plan.new`, if there is one (its `data`, and `manifest(plan.new, created_at)`), files `plan.filing` (its `version` becomes the document's head, from `base`) and returns whether the document advanced. Filing is a compare-and-set on the document's head: if the head isn't `base` any more, `keep` raises `WriteError` with `stale_base` (`bond.host.filing_problem` says exactly when). That is the only coordination Bond asks of a host. Keeping a plan twice is harmless, and once `keep` returns, the resolver must hold what was kept.

Without `keep`, Bond checks and plans writes, and `commit` refuses: the host commits each plan its own way, for example as a step in its own event log.

## Transcribers

Transcribers are the host's: a deployment runs a producer (Reducto, OCR) and records its output with `bond.transcription.record` ([python-api.md](python-api.md#transcriptions)).

## The manifest

A manifest is a version's record without its content: canonical JSON (sorted keys, no spaces, UTF-8), as `bond.host.manifest` writes it and `bond.host.from_manifest` reads it.

```json
{"citations":[{"claim":{"end":49,"start":0,"type":"text"},"id":"5c0f…","kind":"quote","producer":null,
  "supports":[["9b41…",{"end":465,"start":412,"type":"text"}]]}],
 "content_hash":"e3b0…","created_at":"2026-11-29T10:00:00.000000+00:00","format":"markdown","id":"7d2a…"}
```

| Field | Holds |
|---|---|
| `id` | the version's id (below) |
| `content_hash` | sha256 of the version's bytes, hex |
| `format` | `markdown`, `json`, `csv`, `tsv` or `pdf` |
| `created_at` | when it was written (ISO 8601, UTC). A label, not provenance: not hashed |
| `citations` | each citation once, in id order: its `id`, `kind`, `claim` (a [locator](concepts.md#locators) in this version), `producer` (a registered producer's id, or null) and `supports`, as `[version, locator]` pairs |

A support inside the version itself names the version's own id.

**Ids.** Anyone can recompute both kinds of id from a manifest and the bytes, with no Bond state:

- A citation's id is the sha256 of `"bond.citation.v2\n"` followed by the canonical JSON of `{"claim", "kind", "producer", "supports"}`. In `supports`, the version's own id is replaced by `"self"`, and the pairs are sorted by their canonical JSON.
- A version's id is the sha256 of `"bond.version.v2\n"` followed by the canonical JSON of `{"citations": sorted citation ids, "content": content_hash, "format": format}`.

Supports name other versions by id, so ids form a Merkle DAG: an output's id commits to everything beneath it. `verify` recomputes all of it from what the resolver returns and runs the write checks again. A manifest copied, edited or moved to the wrong key is caught, not trusted.

A manifest holds no content: hashes, enums, positional locators and producer ids, never text from a document (`tests/test_private_data_stays_out_of_records.py` checks this against adversarial documents). A host can keep it beside the output, as object metadata, a sidecar file or a database row, or embed it in an export envelope.

## The folder host

`bond.folder.Folder` is the host Bond ships, on the plainest system of record there is: a folder of files, which people read and edit with their own tools (an editor, a synced drive, git). `bond.local` makes each workspace one.

```python
from bond.folder import Folder

case = Folder("./case-001").bond()          # the folder's files are its documents; writes land there as files
```

```
case-001/policies/ip112.md                  a source a person put there: Bond stores nothing for it until it is cited
case-001/notes/summary.md                   an output an agent wrote: a plain file, for people
case-001/.bond/workspace.json               the workspace's id
case-001/.bond/documents/<sha256>.json      per document Bond filed or saw cited: its name, title and history
case-001/.bond/manifests/<version>.json     per version Bond filed or saw cited
```

- **The files are the documents**, named by their paths. A file people put there is a source if Bond reads its suffix (`.md`, `.json`, `.csv`, `.tsv`, `.pdf`). Removing a file takes it out of what agents can read.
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
