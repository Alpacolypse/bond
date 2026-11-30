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
| `record(version)` | a version and its citations, and when the host kept it: `from_manifest(manifest, created_at)` or, for a source, `source_record(bytes, format, created_at)` |
| `blob(content_hash)` | a version's bytes, by sha256 |
| `versions()` | every version in the workspace |
| `documents()`, `document(name)` | the workspace's documents, as `DocumentRef`s |

That is all Bond requires to read. What `versions` and `documents` leave out can't be found or cited, so they are the host's access control. Bond works out everything else from them, such as which citations rest on a version and the viewer's graph, by reading every record once per query: fine for one case's documents.

A `DocumentRef` is the host's name for a version:

| Field | Holds |
|---|---|
| `name` | how agents and code address it, unique in the workspace (`"policies/ip112.md"`) |
| `head` | the Bond version id of its current content: the version `keep` filed, or for a source, `source_record(...).version.id` |
| `title` | optional, for people to read it by |
| `versions` | the versions it held before its head, oldest first; `None` if the host keeps no such record |

Without `versions`, a document holds only its head, and the one thing lost is the warning that cited evidence was superseded once no head holds it.

**Durability is the host's.** A version the resolver gives should stay readable by its id: citations point at versions, so a cited version that disappears leaves what rests on it unverifiable. Bond never keeps a copy to prevent that; it reports it (`verify` says `blob_missing`, a support check says `unknown`). Bond is never a second copy of the system of record. In practice:

- **A host that keeps versions** (S3 versioning, git, a document store's revisions) stays verifiable: every version anything cites can be read.
- **A plain folder** ([the folder host](#the-folder-host)) keeps current documents verifiable; what cites an edited or deleted one becomes unverifiable.
- **A workspace others link to** (shared policies, say) must keep every version anything in those workspaces cites, or editing a policy leaves every workspace that cited it unverifiable.

## keep

`keep(plan)` stores `plan.new`, if there is one (its `data`, and `manifest(plan.new)`), files `plan.filing` (its `version` becomes the document's head, from `base`) and returns whether the document advanced. It is the one seam between Bond and a host's storage, and its rule is short:

- **Compare-and-set on the head, as the host knows it.** `keep` files the version only if the document's head is `plan.filing.base`; otherwise it raises `WriteError` with `stale_base` (`bond.host.filing_problem` says exactly when). "As the host knows it" includes writes the host has accepted but not yet applied.
- **Read your writes.** Once `keep` returns, the same caller's resolver shows what was kept.
- Keeping a plan twice is harmless.

A host that writes straight to its store (a folder, a database, an object store with conditional writes) meets this directly. A host that writes events for an orchestrator to apply later meets it with an overlay: `keep` appends the event and records it for the rest of the turn, and the resolver reads the log plus that overlay. Two writes in one turn are then ordered: the second sees the first as the head, and is refused if it started from an older one. Two turns writing one document at once are the log's to settle: it applies an event only if its base is still the head, and the turn that lost finds the head isn't its version when it next reads.

Without `keep`, Bond checks and plans writes, and `commit` refuses: for a host that only wants plans (a batch pipeline, say). The agent tools need `keep`.

## Transcribers

Transcribers are the host's: a deployment runs a producer (Reducto, OCR) and records its output with `bond.transcription.record` ([python-api.md](python-api.md#transcriptions)).

## The manifest

A manifest is a version's record without its content: canonical JSON (sorted keys, no spaces, UTF-8), as `bond.host.manifest` writes it and `bond.host.from_manifest` reads it.

```json
{"bond_manifest":1,"citations":[{"claim":{"end":49,"start":0,"type":"text"},"id":"5c0f…","kind":"quote",
  "producer":null,"supports":[["9b41…",{"end":465,"start":412,"type":"text"}]]}],
 "content_hash":"e3b0…","format":"markdown","id":"7d2a…"}
```

| Field | Holds |
|---|---|
| `bond_manifest` | the manifest's format: 1. A manifest without it is format 1 |
| `id` | the version's id (below) |
| `content_hash` | sha256 of the version's bytes, hex |
| `format` | `markdown`, `json`, `csv`, `tsv` or `pdf` |
| `citations` | each citation once, in id order: its `id`, `kind`, `claim` (a [locator](concepts.md#locators) in this version), `producer` (a registered producer's id, or null) and `supports`, as `[version, locator]` pairs |

A support inside the version itself names the version's own id. A manifest depends on its version alone: keeping one version twice gives the same bytes, so a step re-run by a host gives the same content-addressed reference. When a version was kept is the host's to say (`from_manifest(data, created_at)`), and so is anything else a host wants to record beside it.

**Ids.** Anyone can recompute both kinds of id from a manifest and the bytes, with no Bond state:

- A citation's id is the sha256 of `"bond.citation.v2\n"` followed by the canonical JSON of `{"claim", "kind", "producer", "supports"}`. In `supports`, the version's own id is replaced by `"self"`, and the pairs are sorted by their canonical JSON.
- A version's id is the sha256 of `"bond.version.v2\n"` followed by the canonical JSON of `{"citations": sorted citation ids, "content": content_hash, "format": format}`.

Supports name other versions by id, so ids form a Merkle DAG: an output's id commits to everything beneath it. `verify` recomputes all of it from what the resolver returns and runs the write checks again. A manifest copied, edited or moved to the wrong key is caught, not trusted.

A manifest holds no content: hashes, enums, positional locators and producer ids, never text from a document (`tests/test_private_data_stays_out_of_records.py` checks this against adversarial documents). A host can keep it beside the output, as object metadata, a sidecar file or a database row, or embed it in an export envelope.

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
