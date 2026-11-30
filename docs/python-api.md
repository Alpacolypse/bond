# Python API

A `Bond` is one workspace. See [Concepts](concepts.md) for what versions, citations and locators are.

Bond is async: it reads its host by awaiting it ([hosts.md](hosts.md)), so every method that reads or writes is a
coroutine, awaited where the caller has an event loop (an agent, a web server). Scripts, notebooks, tests and command
lines use `bond.sync`, the same API with each call run to its result; the examples here use it.

```python
from bond import Citation, CitationKind, Ref, TextLocator, VersionLocator
from bond.folder import Folder
from bond.sync import Bond

bond = Bond(Folder("./cases/case-001").bond())  # a folder of files, as a workspace; any other host:
                                                # bond.api.Bond(resolver, workspace, keep=...), see hosts.md

policy = bond.ingest("policy", "policy.md", title="Policy IP-112")   # a source throughout, filed as "policy"
[hit] = bond.search("at least 6 weeks of written notice")     # discovery and citing in one

content = "Policy requires at least 6 weeks of written notice."
cite = [Citation(CitationKind.PARAPHRASE, claim=TextLocator(0, len(content)), supports=[hit.ref])]
plan = bond.plan_write("note", content, cite)                # checked now, nothing stored; WriteError with every issue
result = bond.commit(plan)                                   # the write itself (write_document does both)

bond.citations(result.version)                                       # one hop
bond.trace(Ref(result.version, TextLocator(0, len(content))))        # all the way down
bond.check_support(Ref(result.version, VersionLocator())).status     # does it all rest on declared sources?

# The next version of a document names the head it started from, so concurrent writers can't overwrite each other.
edited = "Policy requires six weeks of written notice."
bond.write_document("note", edited, [Citation(CitationKind.PARAPHRASE, TextLocator(0, len(edited)), [hit.ref])],
                    base=result.version)
```

## Evidence

| Function | Does |
|---|---|
| `ingest(document, source, *, format=None, base=None, title=None)` | Store a file that is a source throughout, from its bytes or a path, and file it: shorthand for writing it with one whole-version `source` citation. The format comes from a path's suffix or is sniffed from the bytes if not given. The same bytes are always the same version, wherever they are filed. Where the file was on disk isn't recorded: a path can name a person. |
| `write_document(document, content, citations, *, format=None, base=None, policy=STRICT, title=None)` | Write a cited version (bytes, or text stored as UTF-8) and file it in `document`, or raise `WriteError` with every issue at once. The format is sniffed if not given (Markdown or JSON; name CSV and TSV). |
| `search(phrase, *, documents=None, within=None, limit=50)` | Find a phrase in this workspace's documents' current versions, or inside one reference (not both, and the reference may be in a linked workspace), and pin each match to an exact locator. Matching is case-insensitive and forgives whitespace, quote characters, ligatures and hyphenated line breaks. Each hit carries its direct `declarations` and overlapping `kinds`. |
| `declarations(ref)` | Direct declarations, one hop: `ref`, overlapping `citations` with their original subject spans and supports, and exact `undeclared` gaps (the uncovered words of a version written under `ALLOW_GAPS`, for one). No ancestry judgment. |
| `check_support(ref, *, max_depth=None, limit=1000)` | Assess all selected declarations' ancestry to declared sources. Returns a `SupportReport`: enum `status`, selected `regions` with individual outcomes, `issues` with reasons and explanatory paths. Computed on demand, never stored. See [Support](concepts.md#support). |
| `citations(version)` | The citations a version was written with. |
| `trace(ref, max_depth=None, limit=1000)` | Follow provenance from a reference down to its sources, as a DAG: each distinct reference is one node, and each edge is a citation. `limit` keeps the nearest nodes, and `complete` says whether limits omitted any traversal. Nodes may be in linked workspaces; unreachable versions are reported separately, as `unreachable`. One walk: `Trace.support` is the `check_support` report of the same walk, so a caller that wants both (like the agent's `trace` tool) walks once. |
| `cited_by(ref)` | The reverse of one hop: citations, from any version in this workspace, with a support overlapping a reference (which may be in a linked workspace). |
| `verify(version, policy=STRICT)` | Check a version and every version beneath it: recompute their hashes and ids, and run the write checks again on each as it was written. Returns the issues found, each naming its version (none if intact). |
| `blob(version)`, `text(ref)` | A version's raw bytes; the text a reference addresses (`Ref(v, VersionLocator())` for all of it). A version whose stored bytes are missing or malformed raises `CorruptVersion`; `verify` reports it instead. |

Lower-level reads for tools built on Bond (version records, the documents a version is filed in, where a span is and the text around it, claim units, JSON Pointers) are functions in `bond.details` (`bond.sync.details` from sync code).

### Async and sync

| Where | Use |
|---|---|
| Code with an event loop: an agent's tools, a web server, an MCP server | `bond.api.Bond` and `bond.authoring.Tools`: `await bond.search(...)`, `await tools.write(...)` |
| Scripts, notebooks, tests, command lines | `bond.sync.Bond(engine)`, `bond.sync.Tools(bond)`, `bond.sync.details`, and `bond.sync.call(fn, ...)` for any other of Bond's coroutine functions (`import_reducto`, say): each runs to its result on an event loop of its own. Not for use inside a running loop, which awaits Bond itself. |

Within one call, Bond reads each thing it needs from its host once, in batches, however many lookups the call makes; concurrent calls (`asyncio.gather`) each read in their own view.

Bond tells you when there is newer evidence, and never decides for you. A citation names an exact version, so it stays exactly as true when its document moves on, and citing an older version is often right (the text a decision was made on). So search hits and traces name what is newer (`Hit.newer` and `Trace.newer` map each document that moved past a version to its head now), and a write (or plan) that cites a version no document holds as its head any more goes through with a `cites_superseded` warning in `WriteResult.warnings` (and `WritePlan.warnings`) naming the citation and support. Whether to cite the newer version instead, or to look again at what rests on an older one, is the application's call: `cited_by` and `newer` answer "what in this case rests on a version that has since moved on".

## Filing

| Function | Does |
|---|---|
| `document(name)`, `find(name)`, `documents()` | A document (`name`, `head`, `title`, `versions`), or all of them, by name. `document` raises `UnknownDocument` for a name that isn't filed; `find` returns `None` instead, to ask whether there is one. |
| `retitle(name, title)` | Give a document a title for people to read it by. A title changes no version or provenance: the head is filed again, with the title, through the host's `keep`; the latest wins. |
| `history(name)` | The versions a document held, each once at its latest place, oldest first: its head is last. Its head alone if the host keeps no earlier versions. |

A write files its version in a document by name, which must not be blank (`invalid_name`, as for a blank title). Leave `base` out to create the document; to write its next version, pass its head as `base`.

- A write from an old head fails with `stale_base`, and nothing is stored.
- A write without a base to an existing document fails with `document_exists`, and a base for a missing document with `unknown_document`.
- Writing the version a document already points at is a no-op (`advanced` is false), so retries are safe.
- Reverting is writing the old content and citations again: they are the same version.
- `title` labels a document for people to read it by; like the name, it changes no id.

## Workspaces and links

Everything above happens inside one workspace: a write stores and files in it, and search finds its documents. A workspace can also link to others, as its deployment decides: its citations can then rest on their versions where they are, with nothing copied. A case links to a shared policy library and quotes it:

```python
policies = Bond(Folder("./policies").bond())               # shared: the office's intake policies
case = Bond(Folder("./cases/case-001").bond())             # one case; its name is its folder's
case.set_links([policies])

[hit] = policies.search("at least 6 weeks", documents=["policy/IP-112"])
case.write_document("note", "at least 6 weeks", [Citation(CitationKind.QUOTE, TextLocator(0, 16), [hit.ref])])
case.trace(Ref(case.document("note").head, VersionLocator()))   # from the case into policies, down to its source
```

| Function | Does |
|---|---|
| `Bond(..., links=...)`, `Folder(...).bond(links)`, `set_links(links)` | The workspaces this one links to: a list of opened workspaces, or a function giving them, asked on every read, for a deployment whose links change while it runs. |
| `links()` | The workspaces this one links to directly, as its deployment says now. |
| `reachable()` | Every workspace this one can read: those it links to, those they link to, and so on, each once. A link that loops back is followed no further. |
| `workspace` | This workspace's `id` and `name`. |

A link gives read access only. Reading a version (`text`, `blob`, `citations`), checking a write's supports, `declarations`, `check_support`, `trace` and `verify` all look in the workspace first, then in what it can reach; `search` and `documents` stay in this workspace (search a linked workspace on its own `Bond`, or with the agent tools, which search both), and `cited_by` answers what in this workspace cites a span, so a library never learns which cases cite it. `bond.details.owner(bond, version)` says which workspace a version is read from.

A version no reachable workspace holds (its link was removed, say) is unreachable: a valid state, never a broken one, since its id is still committed to. `trace` stops there and lists it in `Trace.unreachable`; a support check reports it as `unreachable`, so the result is `UNKNOWN`; `verify` reports it once as `unreachable` and checks everything else, skipping only what needs its text (a quote's match). Linking again makes it reachable, and nothing else changes. A write refuses a support no reachable workspace holds.

A version's id is the same wherever it is read from, so a host that can open many cases can ask each one `cited_by` the same span of a policy, which is how to find every determination resting on a paragraph that changed. Bond doesn't run that query across workspaces itself; the host does, over the workspaces it may open. A policy's newer version shows up from the case too: `newer` on a hit or a trace names the policy's head now.

Bond keeps no record of links: they are the deployment's decision (`bond.local` keeps them in its home, refuses a link that would loop, and reads them at each call). Keep links pointing one way, from cases to shared workspaces, so nothing outside a case rests on it and a case can be deleted alone.

[examples/workspaces.py](../examples/workspaces.py) builds a policies workspace and a workspace per case that links to it.

## Plans: deciding a write apart from doing it

```python
plan = bond.plan_write("note", content, cite)   # checked now; stores nothing; WriteError as a write would raise
result = bond.commit(plan)                       # stores it and files it; stale_base if the document moved since
```

| Method | What it does |
|---|---|
| `plan_write(...)`, `plan_ingest(...)` | Take what `write_document` and `ingest` take, and return a `WritePlan` (`bond.plans`): the version to store (none if it is stored already), where to file it, and any `warnings`. Checked against the workspace and its links as they are, or `WriteError` with every issue; nothing is stored. Those two methods are `commit` of these. |
| `commit(plan)` | Hand a plan to the host's `keep`, which stores its version and files it. Refused with `stale_base` if the document moved since the plan was made, having filed nothing. Committing again is harmless. A `Bond` opened without `keep` refuses: its host keeps plans its own way ([hosts.md](hosts.md#keep)). |

To check a write without doing it, plan it and don't commit: `plan_write` raises `WriteError` with every issue the write would have, filing included, and stores nothing. That is how the agent tools' `dry_run` works.

A plan lives in memory, in the process that made it. `commit` doesn't check it again, so it commits only plans `plan_write` and `plan_ingest` made, and refuses one built any other way. A plan stays good: versions are never removed, so what it checked stays true, except the document it files in, which `commit` checks again atomically. So a caller can plan in one step and commit in the next, or commit again after a crash. A host that keeps writes as steps of its own, to commit later or in another process, keeps what it would write (document, content, citations and base) and plans again when it commits: the plan, and its version's id, come out the same, and whatever changed meanwhile (a stale base, a removed link, a superseded source) is checked again.

## Formats

Everything Bond knows about a format is one entry in the format registry (`formats.py`): its media type, file suffixes, how to recognise its bytes, its parser, and whether it has text of its own to read, search and quote (a PDF doesn't). The core, the citation kinds, the server and the authoring tools ask the registry, the parsed document or what a locator addresses; none of them branches on a particular format. Adding a format is a `Format` value, a parser and a registry entry, plus an authoring codec to write it.

| Format | Claim units | Where a match is |
|---|---|---|
| Markdown | every block of text: paragraphs, list items, headings, table rows, code and HTML blocks, front matter, any other line | line number and heading path |
| JSON | non-null leaf values | its JSON path |
| CSV, TSV | non-empty cells with a word character | row and column, from 1 |
| SRG | each declaration of a [symbolic-reasoning](https://github.com/anteriorai/symbolic-reasoning) policy, whole, as its parser spans it, and each line of text between them (comments); SRG's own `citation` blocks are content, not provenance | line number and the declaration it is in |
| PDF | none: a PDF holds no text claims; its text is a document that transcribes it | its page |

Bytes are sniffed as JSON only when the top level is an object or array, so a note that is just `42` stays Markdown. Tables are never sniffed: CSV and TSV are named by suffix (`.csv`; `.tsv`, `.tab`) or by the writer, and the delimiter is fixed by the format. Nor is SRG, since plain text can parse as a policy: it is named by `.srg` or by the writer, and is well-formed when symbolic-reasoning's parser accepts it (whether every name a path uses is declared is the compiler's question, not Bond's).

Search matches literal phrases case-insensitively after folding whitespace, quote characters, ligatures and hyphenated line breaks, keeping a map back to the raw offsets, so a phrase copied from OCR text finds its source and the locator addresses the stored bytes. JSON is searched value by value, so escapes never shift locators; a number or boolean matches only whole, as the document writes it (`7.20`, `true`). Numbers keep how they were written when read and when stored, so `7.20` is quoted, searched and written back as `7.20`, never as `7.2`. Every match is returned; repeated text comes back once per occurrence.

## Transcriptions

Some formats hold no text of their own: a PDF is a picture of pages (`has_text` is false in its format's entry), and ingesting one extracts none. Its text is a **transcription**: a document holding a producer's output for the source, stored byte-for-byte in the producer's output format, whose citations say what each part of the output is. Text read from a region of a page is a `transcription` of that region, a label given to a region a `classification`, what a region shows in words (a figure's summary) a `description`, a judgment of text that was read an `assessment`, and the rest (job metadata, layout, page numbers) `unsourced`. Search finds the text, an agent cites it, and a trace follows it down to the region it was read from.

A transcription is written like any other document: with `write_document`, under a policy that allows the kinds it uses, and kept by the host's `keep` like an agent's write. There is no separate API, and Bond records no producer: who wrote a version is the host's to record. What Bond has is, for each producer whose output it knows, a function from that output to its citations, in `bond.importers`:

| Producer | Function | Runs in Bond | Cites |
|---|---|---|---|
| `pypdf` | `text_layer.transcribe(pdf, version) -> (output, citations)`; `text_layer.citations(output, version)` | yes: it needs only the PDF | the text a PDF made from a document carries, in Bond's own JSON. Each page's text is a transcription of the whole page: pypdf gives no box per line, so the region is the page, which certainly holds it. A scan or fax has no text layer and is refused (`OutputError`), with nothing written. |
| `reducto` | `reducto.citations(parse, version)` | no: write the parse Reducto returned | Reducto's JSON parse: each block's `content` is a transcription of the block's box, `type` a classification of it, and `confidence` an assessment resting on the content |

```python
from bond.importers import reducto, text_layer

pdf = bond.document("fax.pdf").head
output, cited = text_layer.transcribe(bond.blob(pdf), pdf)                          # Bond reads the text layer
bond.write_document("fax.pdf.pypdf", output, cited, format=Format.JSON)
bond.write_document("fax.pdf.reducto", parse, reducto.citations(parse, pdf), format=Format.JSON)  # Reducto's parse
```

A producer Bond doesn't know is a function its host writes. For JSON output it is a list of pointers: `cite_json(output, cited)` cites each `JsonCitation(kind, pointer, supports)` (a support is a `Ref`, or a pointer into the same output for a value resting on another, as a confidence rests on the text it judges) and every other non-empty value `unsourced`, raising `OutputError` if the output isn't JSON or a pointer names nothing.

```python
from bond.importers import JsonCitation, cite_json

page = Ref(pdf, PdfLocator(0, (0.1, 0.2, 0.9, 0.3)))
cited = cite_json(output, [
    JsonCitation(CitationKind.TRANSCRIPTION, "/blocks/0/content", [page]),
    JsonCitation(CitationKind.ASSESSMENT, "/blocks/0/confidence", ["/blocks/0/content"]),
])
bond.write_document("fax.pdf.parse", output, cited, format=Format.JSON, policy=PARSE_POLICY)
```

| Function | Does |
|---|---|
| `reducto.import_reducto(bond, pdf, parse, name)` | Ingest a PDF as `name` and write its Reducto parse as `name.reducto`, for a PDF not added yet; importing again writes the next version of either document whose content changed. |

A function raises `OutputError` for output it can't read as its producer's, before anything is written; the write checks that every region cited exists in the source. Writing a transcription's next version is like writing any document's: pass the head you read as `base`, and a write from an older one is refused (`stale_base`). A new producer is a new function, in the host or here: nothing needs registering. The citations name the version the producer read, so a transcription that finishes just as its source moves on is evidence of the older version, and says so.

What a transcription transcribes is read from its citations, never from its name: `bond.transcriptions_of(version)` lists the versions with `transcription` citations into it, each with the documents it is filed in and those it is the head of now (`current`). Reading a PDF whose current version has no transcription names those of its earlier versions, and that they may not match it.

The kinds that rest on a region are declared, and Bond can't check them against the page: an agent writing "page 3 says X" as a transcription would report itself supported down to the source. So give them only to writers that read pages, such as an OCR pipeline. `AGENT_POLICY` allows none of them, and on the command line `bond transcribe` is a person's command (see [Running Bond locally](local.md#only-people-add-sources)).
