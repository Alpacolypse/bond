# Bond

**Every claim an agent writes, traceable to the exact span it came from.**

[![An agent reviews a case through Bond: it searches instead of reading, cites exact spans of a PDF, a CSV, JSON and Markdown, is refused an uncited sentence, edits in place, and every sentence traces to its source.](https://raw.githubusercontent.com/Alpacolypse/bond/main/docs/bond-story.gif)](https://github.com/Alpacolypse/bond/blob/main/docs/local.md#the-viewer)

Bond gives AI agents doing knowledge work token-efficient, provenance-preserving operations over your system of record. Agents search, read and write through Bond's tools, and cite with a single mechanism that works at any precision on every document type: a phrase in a note, a cell in a spreadsheet, a region of a scanned PDF page.

Bond checks every write (each word covered by a citation, each quote matching its source) and records it in a provenance graph, so a human reviewer can trace any claim back to its source.

> **Early release (0.x).** The Python API can change between minor versions, so pin one (`bond-provenance==0.1.*`). [Manifest v4](https://github.com/Alpacolypse/bond/blob/main/spec/manifest.md) is stable: later releases keep reading it. Bond has had no independent security review; before using it with sensitive data, read [where document content ends up](https://github.com/Alpacolypse/bond/blob/main/docs/hosts.md#where-document-content-ends-up).

## What it looks like

For example, an agent writes Markdown with inline citations. The handles come from Bond's `search_text`:

```
<bond:cite kind="quote" from="d246983a71c5/result/chunks/1/blocks/4/content@12-63"><bond:anchor id="drip">Active drip</bond:anchor> from the bathroom ceiling light fixture</bond:cite>.

<bond:cite kind="paraphrase" from="#drip">The leak is still active.</bond:cite>
```

Bond turns the tags into citations, checks that every word is covered and every quote matches its source, and stores the version. Tracing "still active" then walks back to the source:

```
"still active"                            notes, line 3
  └─ paraphrase → "Active drip"            notes, line 1
       └─ quote → "Active drip from the bathroom ceiling light fixture"   fax_case_001.reducto
            └─ transcription (reducto) → page 2, region 0.11,0.29 – 0.60,0.35   fax_case_001.pdf
                 └─ source
```

## Quick start

Bond needs Python 3.12+. The package is `bond-provenance`; you import it as `bond`, and it installs the `bond` command:

```bash
uv add bond-provenance                                     # or: pip install bond-provenance
```

Extras add the MCP server (`bond-provenance[mcp]`) and the local viewer (`bond-provenance[view]`). The examples below use the sample files in this repository, so run them from a checkout, with [uv](https://docs.astral.sh/uv/):

```bash
git clone https://github.com/Alpacolypse/bond.git && cd bond
uv sync --extra mcp
```

### Give an agent a case

```bash
uv run bond create-workspace case-001 --folder ~/Cases/case-001         # a folder of files, as a workspace
cp fixtures/policy_ip112.md fixtures/expenses_case_001.csv ~/Cases/case-001/     # its files are its documents
claude mcp add bond -- uv run --directory "$PWD" --extra mcp bond mcp --workspace case-001
```

The agent gets the authoring tools (`list_documents`, `read_document`, `search_text`, `trace_provenance`, `write_document` and `edit_document`) and instructions on how to cite. It can reach only the workspaces its server was given, and its tools can't add sources: only people do, by putting files in the folder (or with `bond add-sources`). What it writes lands in the folder as plain files, and Bond keeps their citations beside them in `.bond/`. `bond mcp` speaks MCP over stdio, so any MCP client works the same way. Before you give an agent a shell, read [Running Bond locally](https://github.com/Alpacolypse/bond/blob/main/docs/local.md#only-people-add-sources).

### Use it from Python

```python
import asyncio

from bond import Citation, CitationKind, ContentRef, TextLocator, WholeVersionLocator
from bond.folder import FolderBackend
from bond.sources import add_source


async def main() -> None:                                    # Bond is async: a script enters a loop once
    bond = FolderBackend("./cases/case-001").open_workspace()                 # a folder of files, as a workspace
    await add_source(bond, "policy.md", "fixtures/policy_ip112.md")  # a source, put in the folder as "policy.md"
    [hit] = await bond.search_text("at least 6 weeks of written notice")

    note = "Policy requires at least 6 weeks of written notice."
    cited = [Citation(CitationKind.PARAPHRASE, TextLocator(0, len(note)), [hit.content_ref])]
    version = await bond.write_version(note, cited, document_name="note.md")    # the ref the folder keeps it under

    (await bond.check_source_chains(ContentRef(version, WholeVersionLocator()))).status  # SourceChainStatus.COMPLETE
    await bond.write_version("An uncited claim.", [], document_name="other.md")  # WriteError: no citation covers 'An uncited claim.'


asyncio.run(main())
```

### Use with agents

Import `TOOLS` and `INSTRUCTIONS` from `bond.tools` to register Bond's document tools with any agent framework. Each definition includes input/output JSON schemas, behavioral hints, validated workspace binding, and JSON result serialization. The base package supports this integration without MCP or web server dependencies. See [the agent guide](https://github.com/Alpacolypse/bond/blob/main/docs/agents.md#use-with-any-agent-framework) and the runnable [agent tools example](https://github.com/Alpacolypse/bond/blob/main/examples/agent_tools.py).

### See it

```bash
(cd ui && npm install && npm run build)                    # build the viewer UI once (Node 22)
uv run python examples/seed.py --home .bond-demo           # two synthetic cases and a policies workspace
uv run bond view --home .bond-demo
```

## What Bond guarantees, and what it doesn't

Bond checks structure, not meaning. It validates that every reference points at real content, that every required word has a citation, that quotes match their sources, and that stored bytes still match their ids. It does **not** judge whether a paraphrase follows from what it cites or whether a source is authoritative. A successful write is not a factual endorsement; deciding which sources and reviews are enough is the application's job.

| Term | Contract |
|---|---|
| `source` | A declared origin of evidence. Authority is not evaluated. |
| `unsourced` | No supporting evidence is declared. This can describe a heading or an unsupported assertion; it says nothing about whether the text is true. |
| `quote` | The text matches its support under Bond's normalization. The support may itself be unsourced. |
| `paraphrase` | The writer declares that the cited material supports the claim. Semantic support is not evaluated. |
| `REQUIRE_CITATION_COVERAGE` (default policy) | Every required word has a declaration, including explicit `unsourced` ones. |
| `verify_provenance(version)` | Recomputes hashes and pins and re-runs the write checks down the chain, and reports missing dependencies explicitly. |

[tests/test_provenance.py](https://github.com/Alpacolypse/bond/blob/main/tests/test_provenance.py) exercises these boundaries, including structurally valid contradictory paraphrases and entirely unsourced drafts.

## Concepts

- **Version**: one exact file plus its citations, immutable, named by the ref its host keeps it under. The only thing a citation can point at.
- **Document**: a name the host lists a version under, like a file path. What a name holds is the host's: Bond keeps no filing.
- **Citation**: this span of a version rests on these spans of other versions, in this way (`quote`, `paraphrase`, `transcription`, …); or it declares a `source`; or it declares itself `unsourced`.
- **Locator**: the address of a span in its version's format: a character range, a JSON value, a table cell, or a region of a PDF page.
- **Workspace**: a world of documents, such as one case. Writes cite what is in it, or in the workspaces it links to (a shared policy library, say), where they are.

[docs/concepts.md](https://github.com/Alpacolypse/bond/blob/main/docs/concepts.md) defines each precisely, with citation kinds, locators, policies, identity, trace and support.

## How it fits together

Bond is a **core**, two **APIs** over it, and **deployments** that decide where workspaces live and who can reach them.

- **`bond`**, the core, keeps provenance. Programs call `Bond` directly.
- **`bond.mcp`** is the API for agents: authoring tools over MCP, plus an in-chat view of the document. **`bond.http`** is the read-only JSON API behind the viewer.
- **`bond.local`** is one deployment: one person's computer, with workspaces in a Bond home and the person granting access. Another deployment implements the `WorkspaceProvider` protocol over its own stores and access control and leaves `bond.local` out.

Bond isn't the system of record. A **host application** keeps the versions and decides who may read them, and gives Bond a **workspace backend**: its named document entries, bytes and manifests by version ID, and `save_version` (keep a checked version, return its ref). Refs are the host's own, and must never change what they name; sources need nothing from Bond. For what Bond writes, the host keeps the bytes and a small [manifest](https://github.com/Alpacolypse/bond/blob/main/docs/hosts.md#the-manifest) beside them, which pins everything it cites. Bond keeps no filing: a write is a new version, and what the host lists under which name is the host's. `bond.folder` is the host Bond ships: a plain folder of files, with Bond's manifests beside them in `.bond/`.

## Documentation

| Doc | Covers |
|---|---|
| [Concepts](https://github.com/Alpacolypse/bond/blob/main/docs/concepts.md) | Versions, citations, kinds, locators, policies, identity, trace, support, invariants |
| [Python API](https://github.com/Alpacolypse/bond/blob/main/docs/python-api.md) | `Bond`'s methods, workspaces and links, formats, transcriptions of PDFs |
| [Agents](https://github.com/Alpacolypse/bond/blob/main/docs/agents.md) | The authoring tools, inline citation markup, handles, the MCP server and its app view |
| [Running Bond locally](https://github.com/Alpacolypse/bond/blob/main/docs/local.md) | The Bond home, the `bond` CLI, grants, the viewer, the Claude Desktop extension |
| [Hosts](https://github.com/Alpacolypse/bond/blob/main/docs/hosts.md) | Running Bond on a system of record it doesn't own: the corpus, refs, no filing, the manifest and pins, the folder host, and where document content can end up |
| [Architecture](https://github.com/Alpacolypse/bond/blob/main/docs/architecture.md) | Layering rules and the source layout, for contributors |
| [Viewer API](https://github.com/Alpacolypse/bond/blob/main/ui/API.md), [UI development](https://github.com/Alpacolypse/bond/blob/main/ui/README.md) | The viewer's JSON API and its React front end |

## Development

```bash
uv sync                                                    # all dev dependencies
uv run pytest                                              # the suite
uv run ruff check && uv run ty check                       # lint and types
uv run python examples/case_001.py                         # ingest a fax, write a cited summary, trace it to the page
(cd ui && npm ci && npm test && npm run build)             # the viewer UI
```

[CI](https://github.com/Alpacolypse/bond/blob/main/.github/workflows/ci.yml) runs all of the above on every push and pull request, on Linux and Windows, and also builds the wheel and serves a workspace from it.

To release, set the new version everywhere with one command, and merge that:

```bash
uvx bump-my-version@1.8.8 bump patch                       # or minor, for a breaking change while Bond is 0.x
```

Then push the tag `v<version>`. [The release workflow](https://github.com/Alpacolypse/bond/blob/main/.github/workflows/release.yml) builds and tests that commit and waits for approval, then publishes it to PyPI and makes a GitHub release. The manifest format has its own number, which changes only with the format.

All fixture data in [fixtures/](https://github.com/Alpacolypse/bond/blob/main/fixtures/) is synthetic; `fixtures/generate.py` regenerates it.

## License

Bond is licensed under the [Apache License 2.0](https://github.com/Alpacolypse/bond/blob/main/LICENSE). The built viewer bundles third-party JavaScript, whose licenses ship beside it in the package. To report a vulnerability, see [SECURITY.md](https://github.com/Alpacolypse/bond/blob/main/SECURITY.md). Bond isn't accepting code contributions yet.
