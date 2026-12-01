# Python API

A `Bond` is one workspace. See [Concepts](concepts.md) for what versions, citations and locators are.

Bond is async: it reads its host by awaiting it ([hosts.md](hosts.md)), so every method that reads or writes is a
coroutine. A script runs its `main` with `asyncio.run` once; a notebook awaits Bond at the top level.

```python
import asyncio

from bond import Citation, CitationKind, Ref, TextLocator, VersionLocator
from bond.folder import Folder
from bond.sources import add


async def main() -> None:
    bond = Folder("./cases/case-001").bond()  # a folder of files, as a workspace; any other host:
                                              # bond.Bond(corpus, workspace), see hosts.md

    await add(bond, "policy.md", "policy.md")  # a source: a file the folder keeps (a host adds sources its own way)
    [hit] = await bond.search("at least 6 weeks of written notice")    # discovery and citing in one

    content = "Policy requires at least 6 weeks of written notice."
    cite = [Citation(CitationKind.PARAPHRASE, claim=TextLocator(0, len(content)), supports=[hit.ref])]
    plan = await bond.plan_write("note", content, cite)    # checked now, nothing stored; WriteError with every issue
    result = await bond.commit(plan)                       # the write itself (write_document does both)

    await bond.citations(result.version)                                    # one hop
    await bond.trace(Ref(result.version, TextLocator(0, len(content))))     # all the way down
    (await bond.check_support(Ref(result.version, VersionLocator()))).status  # all resting on declared sources?

    # A change is a new version. Where it goes is the host's: the folder writes the file named "note", and refuses
    # if that file holds anything but the version the writer says it replaces.
    edited = "Policy requires six weeks of written notice."
    await bond.write_document("note", edited, [Citation(CitationKind.PARAPHRASE, TextLocator(0, len(edited)), [hit.ref])],
                              replaces=result.version)


asyncio.run(main())
```

## Evidence

| Function | Does |
|---|---|
| `write_document(document, content, citations, *, format=None, replaces=None, policy=STRICT)` | Check a cited version (bytes, or text stored as UTF-8) and hand it to the host's `put`, which returns its ref (`WriteResult.version`); or raise `WriteError` with every issue at once. The format is sniffed if not given (Markdown or JSON; name CSV and TSV). `document` (may be `None`) and `replaces` are the writer's word on where it goes, passed to the host as given ([hosts.md](hosts.md#no-filing)). |
| `search(phrase, *, documents=None, within=None, limit=50)` | Find a phrase in the versions this workspace's host lists, or inside one reference (not both, and the reference may be in a linked workspace), and pin each match to an exact locator. Matching is case-insensitive and forgives whitespace, quote characters, ligatures and hyphenated line breaks. Each hit carries its direct `declarations` and overlapping `kinds`. |
| `declarations(ref)` | Direct declarations, one hop: `ref`, overlapping `citations` with their original subject spans and supports, and exact `undeclared` gaps (the uncovered words of a version written under `ALLOW_GAPS`, for one). No ancestry judgment. |
| `check_support(ref, *, max_depth=None, limit=1000)` | Assess all selected declarations' ancestry to declared sources. Returns a `SupportReport`: enum `status`, selected `regions` with individual outcomes, `issues` with reasons and explanatory paths. Computed on demand, never stored. See [Support](concepts.md#support). |
| `citations(version)` | The citations a version was written with. |
| `trace(ref, max_depth=None, limit=1000)` | Follow provenance from a reference down to its sources, as a DAG: each distinct reference is one node, and each edge is a citation. `limit` keeps the nearest nodes, and `complete` says whether limits omitted any traversal. Nodes may be in linked workspaces; unreachable versions are reported separately, as `unreachable`. One walk: `Trace.support` is the `check_support` report of the same walk, so a caller that wants both (like the agent's `trace` tool) walks once. |
| `cited_by(ref)` | The reverse of one hop: citations, from any version in this workspace, with a support overlapping a reference (which may be in a linked workspace). |
| `verify(version, policy=STRICT)` | Check a version and every version beneath it: recompute their content hashes, citation ids and pins, and run the write checks again on each as it was written. Returns the issues found, each naming its version (none if intact). |
| `blob(version)`, `text(ref)` | A version's raw bytes; the text a reference addresses (`Ref(v, VersionLocator())` for all of it). A version whose stored bytes are missing or malformed raises `CorruptVersion`; `verify` reports it instead. |

Lower-level reads for tools built on Bond (version records, the names a version is listed under, where a span is and the text around it, claim units, JSON Pointers) are coroutine functions in `bond.details`.

### Async

There is one API, and it is async: `await bond.search(...)`, `await tools.write(...)`, `await details.version(...)`. Code with an event loop (an agent's tools, a web server, an MCP server) awaits it directly. A script or command line enters a loop once, at its entry point (`asyncio.run(main())`, as `bond`'s own commands and the examples do); a notebook already runs one, and awaits Bond at the top level. Bond keeps nothing tied to one event loop, so a host that does (a connection pool, say) is opened inside the loop that uses it.

Within one call, Bond reads each thing it needs from its host once, in batches, however many lookups the call makes; concurrent calls (`asyncio.gather`) each read in their own view.

## What the host lists

| Function | Does |
|---|---|
| `document(name)`, `find(name)`, `documents()` | A `Document` (`name`, `ref`, `format`, `title`) the host lists, or all of them. `document` raises `UnknownDocument` for a name the host doesn't list; `find` returns `None` instead. |

Bond keeps no filing ([hosts.md](hosts.md#no-filing)): a write is a new version, and the host decides what its catalog lists under which name. A name, if a writer gives one, must not be blank (`invalid_name`). A host that files by name may refuse a write (`stale_base`, `document_exists`), raised from `commit` as a `WriteError`.

To add a source to a host that takes them through Bond (`bond.host.AddsSources`, as a folder does), `bond.sources.add(bond, name, bytes_or_path, format=None, replace=False)` checks Bond can read it and returns its ref.

## Workspaces and links

Everything above happens inside one workspace: a write stores and files in it, and search finds its documents. A workspace can also link to others, as its deployment decides: its citations can then rest on their versions where they are, with nothing copied. A case links to a shared policy library and quotes it:

```python
policies = Bond(Folder("./policies").bond())               # shared: the office's intake policies
case = Bond(Folder("./cases/case-001").bond())             # one case; its name is its folder's
case.set_links([policies])

[hit] = policies.search("at least 6 weeks", documents=["policy/IP-112"])
case.write_document("note", "at least 6 weeks", [Citation(CitationKind.QUOTE, TextLocator(0, 16), [hit.ref])])
case.trace(Ref(case.document("note").ref, VersionLocator()))   # from the case into policies, down to its source
```

| Function | Does |
|---|---|
| `Bond(..., links=...)`, `Folder(...).bond(links)`, `set_links(links)` | The workspaces this one links to: a list of opened workspaces, or a function giving them, asked on every read, for a deployment whose links change while it runs. |
| `links()` | The workspaces this one links to directly, as its deployment says now. |
| `reachable()` | Every workspace this one can read: those it links to, those they link to, and so on, each once. A link that loops back is followed no further. |
| `workspace` | This workspace's `id` and `name`. |

A link gives read access only. Reading a version (`text`, `blob`, `citations`), checking a write's supports, `declarations`, `check_support`, `trace` and `verify` all look in the workspace first, then in what it can reach; `search` and `documents` stay in this workspace (search a linked workspace on its own `Bond`, or with the agent tools, which search both), and `cited_by` answers what in this workspace cites a span, so a library never learns which cases cite it. `bond.details.owner(bond, version)` says which workspace a version is read from.

A version no reachable workspace can read (its link was removed, or its host no longer has it) is unreachable: a valid state, never a broken one, since what cites it still pins it. `trace` stops there and lists it in `Trace.unreachable`; a support check reports it as `unreachable`, so the result is `UNKNOWN`; `verify` reports it once as `unreachable` and checks everything else, skipping only what needs its text (a quote's match). Linking again makes it reachable, and nothing else changes. A write refuses a support no reachable workspace holds.

A version's ref is the same wherever it is read from, so a host that can open many cases can ask each one `cited_by` the same span of a policy, which is how to find every determination resting on a paragraph that changed. Bond doesn't run that query across workspaces itself; the host does, over the workspaces it may open.

Bond keeps no record of links: they are the deployment's decision (`bond.local` keeps them in its home, refuses a link that would loop, and reads them at each call). Keep links pointing one way, from cases to shared workspaces, so nothing outside a case rests on it and a case can be deleted alone.

[examples/workspaces.py](../examples/workspaces.py) builds a policies workspace and a workspace per case that links to it.

## Plans: deciding a write apart from doing it

```python
plan = await bond.plan_write("note", content, cite)   # checked now; stores nothing; WriteError as a write would raise
result = await bond.commit(plan)                       # hands plan.output to the host's put; its ref comes back
```

| Method | What it does |
|---|---|
| `plan_write(...)` | Takes what `write_document` takes, and returns a `WritePlan` (`bond.plans`) holding the `Output` to hand the host: its bytes, format, citations, manifest, and the writer's `name` and `replaces`. Checked against the workspace and its links as they are, or `WriteError` with every issue; nothing is stored. |
| `commit(plan)` | Hand the plan's output to the host's `put`, which keeps it and returns its ref. A host that files by name may refuse (`WriteError`), having kept nothing. Committing again is harmless. |

To check a write without doing it, plan it and don't commit: that is how the agent tools' `dry_run` works. Only the host's put can say whether it will put the version where it was asked.

A plan lives in memory, in the process that made it. `commit` doesn't check it again, so it commits only plans `plan_write` made, and refuses one built any other way. A plan stays good: refs never change what they name, so what it checked stays true. A host that keeps writes as steps of its own, to commit later or in another process, keeps what it would write (name, content, citations) and plans again when it commits: the output comes out the same, and whatever changed meanwhile (a removed link, say) is checked again.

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

Some formats hold no text of their own: a PDF is a picture of pages (`has_text` is false in its format's entry), and adding one extracts none. Its text is a **transcription**: a document holding a producer's output for the source, stored byte-for-byte in the producer's output format, whose citations say what each part of the output is. Text read from a region of a page is a `transcription` of that region, a label given to a region a `classification`, what a region shows in words (a figure's summary) a `description`, a judgment of text that was read an `assessment`, and the rest (job metadata, layout, page numbers) `unsourced`. Search finds the text, an agent cites it, and a trace follows it down to the region it was read from.

A transcription is written like any other document: with `write_document`, under a policy that allows the kinds it uses, and kept by the host's `put` like an agent's write. There is no separate API, and Bond records no producer: who wrote a version is the host's to record. What Bond has is, for each producer whose output it knows, a function from that output to its citations, in `bond.importers`:

| Producer | Function | Runs in Bond | Cites |
|---|---|---|---|
| `pypdf` | `text_layer.transcribe(pdf, version) -> (output, citations)`; `text_layer.citations(output, version)` | yes: it needs only the PDF | the text a PDF made from a document carries, in Bond's own JSON. Each page's text is a transcription of the whole page: pypdf gives no box per line, so the region is the page, which certainly holds it. A scan or fax has no text layer and is refused (`OutputError`), with nothing written. |
| `reducto` | `reducto.citations(parse, version)` | no: write the parse Reducto returned | Reducto's JSON parse: each block's `content` is a transcription of the block's box, `type` a classification of it, and `confidence` an assessment resting on the content |

```python
from bond.importers import reducto, text_layer

pdf = bond.document("fax.pdf").ref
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
| `reducto.import_reducto(bond, pdf, parse, name)` | Write the Reducto parse of the PDF at ref `pdf` (a source the host has) as `name`; importing again replaces what is listed under `name`, if the host files by name. |

A function raises `OutputError` for output it can't read as its producer's, before anything is written; the write checks that every region cited exists in the source. A new producer is a new function, in the host or here: nothing needs registering. The citations name the version the producer read, so a transcription that finishes just as its source changes is evidence of the version it read, and says so.

What a transcription transcribes is read from its citations, never from its name: `bond.transcriptions_of(version)` lists the versions with `transcription` citations into it, each with the names its host lists it under.

The kinds that rest on a region are declared, and Bond can't check them against the page: an agent writing "page 3 says X" as a transcription would report itself supported down to the source. So give them only to writers that read pages, such as an OCR pipeline. `AGENT_POLICY` allows none of them, and on the command line `bond transcribe` is a person's command (see [Running Bond locally](local.md#only-people-add-sources)).
