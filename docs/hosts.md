# Hosts: running Bond on a system of record it doesn't own

Bond is an engine. It checks writes, searches, traces and verifies. It doesn't need to be where documents live. A **host** holds the documents and decides who may read them: a document platform, a case system, an object store, a folder, or Bond's own storage. The host gives Bond two things:

| The host gives | What it is | Required |
|---|---|---|
| a `Resolver` | one workspace's versions and documents, as the caller may read them | yes |
| `keep` | how the host keeps a write Bond accepted: its bytes and its [manifest](#the-manifest) | to write |

```python
from bond import Bond

bond = Bond(resolver, workspace, keep=keep)                       # the engine on a host's workspace
bond = Bond.open(store, blobs, "case-001")                        # the same engine on Bond's own storage
```

`Bond.open` and `Bond.local` are this engine on `bond.storage.own.OwnStorage`, which is a host like any other ([storage.md](storage.md)). Everything else, from `search` and `trace` to the agent tools and the viewer, works the same on every host. The protocols are in `bond.host`.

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

A host may offer two more things, and Bond uses them when it does:

- **`History`** (`history`, `holding`): the versions each document held before its head. Without it, a document holds only its head. The one thing lost is the warning that cited evidence was superseded, once no head holds it.
- **`Index`** (`supported_by`, `outside`, `counts`, `edges`, `view`): reverse lookups the host keeps up to date. Without one, Bond scans every record, once per query. That's fine for one case's documents. Bond's own storage keeps an index.

A version the resolver gives must stay readable by its id: citations point at versions, so a cited version that disappears breaks the chain that rests on it. That makes **version pins** the one hard requirement on a platform: S3 object versions, a document store's revisions, git objects, an EHR's document versions. A platform with no pins keeps a copy of each version when it is first cited, as the [folder host](#the-folder-host) does.

## keep

`keep(plan)` stores `plan.new`, if there is one (its `data`, and `manifest(plan.new, created_at)`), files `plan.filing` (its `version` becomes the document's head, from `base`) and returns whether the document advanced. Filing is a compare-and-set on the document's head: if the head isn't `base` any more, `keep` raises `WriteError` with `stale_base` (`bond.storage.filing_problem` says exactly when). That is the only coordination Bond asks of a host. Keeping a plan twice is harmless, and once `keep` returns, the resolver must hold what was kept.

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

A manifest holds no content: hashes, enums, positional locators and producer ids ([storage.md](storage.md#what-bond-stores)). A host can keep it beside the output, as object metadata, a sidecar file or a database row, or embed it in an export envelope.

## The folder host

`bond.folder.Folder` is a reference host on the plainest system of record there is: a folder of files, which people read and edit with their own tools (an editor, a synced drive, git). It shows the whole contract in a few hundred lines.

```python
from bond.folder import Folder

case = Folder.open("./case-001")            # the folder's files are its documents; writes land there as files
```

```
case-001/policies/ip112.md                  a source a person put there: Bond stores nothing for it until it is cited
case-001/notes/summary.md                   an output an agent wrote: a plain file, for people
case-001/.bond/documents/<h>.json           one per document Bond wrote: its name, id, head and title
case-001/.bond/manifests/<version>.json     one per version Bond wrote or cited
case-001/.bond/pins/<sha256>                the bytes of every version Bond wrote or cited
```

- **Documents** are the files with a known suffix outside dot-directories, named by their path. A file Bond didn't write is a source.
- **Pins.** A folder keeps no old versions, so keeping a write pins what it cites: its bytes and manifest go into `.bond`. A source edited or deleted after it was cited still verifies.
- **Outputs never pass for sources.** Bond-written documents are filed in `.bond/documents`. If someone edits or deletes an output's file, `drift()` names it, and Bond keeps reading the version it wrote until the next write puts the file back.
- **Names stay inside the folder.** A name with `..`, a leading `/`, a dot-directory or no known suffix is refused with `invalid_name`.
- **Writers coordinate** through a lock file in `.bond`, which makes `keep`'s compare-and-set safe across processes on one machine.
- Everything Bond knows is in the folder. A fresh `Folder.open` on it verifies and traces every output, as `tests/test_folder.py` checks.

`tests/test_folder.py` runs the same agent scenario on Bond's own storage and on a folder, a host with the five required methods alone, and checks they answer the same.
