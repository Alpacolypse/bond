# Python API

A `Bond` is the engine for one workspace. It reads a `WorkspaceBackend` and can save directly if that backend also implements `VersionWriter`. The backend manages document names; Bond manages citations and their validation. For hosts with an existing catalog, [`Bond.from_snapshot(workspace_id=..., documents=..., versions=..., read_blob=...)`](hosts.md#open-a-snapshot) builds a read-only backend from `Source` and `DerivedVersion` descriptors. See [Concepts](concepts.md) and [Backend integration](hosts.md).

Every operation that reads or writes is async. A script enters an event loop once with `asyncio.run`; a notebook or server awaits operations directly.

```python
import asyncio

from bond import Citation, CitationKind, ContentRef, TextLocator, WholeVersionLocator
from bond.folder import FolderBackend
from bond.sources import add_source


async def main() -> None:
    bond = FolderBackend("./cases/case-001").open_workspace()
    await add_source(bond, "policy.md", "fixtures/policy_ip112.md")
    [match] = await bond.search_text("at least 6 weeks of written notice")

    content = "Policy requires at least 6 weeks of written notice."
    citations = [Citation(
        CitationKind.PARAPHRASE,
        subject=TextLocator(0, len(content)),
        evidence_refs=[match.content_ref],
    )]
    prepared = await bond.prepare_version(content, citations, document_name="notes.md")
    version_id = await bond.save_version(prepared)
    selection = ContentRef(version_id, WholeVersionLocator())

    await bond.get_citation_coverage(selection)  # direct citations and uncovered content
    await bond.check_source_chains(selection)   # recursive paths to declared sources
    await bond.verify_provenance(version_id)    # stored hashes and validation rules


asyncio.run(main())
```

The folder must exist. The common one-step operation is `await bond.write_version(content, citations, document_name="notes.md")`. It prepares and saves together. Preparation alone saves nothing and is useful for a dry run. A backend can still refuse a save if its state changed since preparation.

## Core operations

| Operation | Result and scope |
|---|---|
| `list_documents()` | `list[DocumentEntry]`: `name`, `version_id`, `format`, and optional `title`, in backend order. Names are catalog entries, not provenance identities or a promise of version history. |
| `find_document(document_name)` | A `DocumentEntry` or `None`. |
| `resolve_version_id(document_name)` | A `VersionId`; raises `UnknownDocumentName` when the name is absent. |
| `read_bytes(version_id)` | Raw bytes in any format. |
| `read_text(content_ref)` | The selected text, or `None` when the selection has no textual representation, such as a PDF region. |
| [`resolve_locations(refs, *, offset_unit="codepoint")`](#display-coordinates) | A mapping from each distinct `ContentRef` to its coordinates, or `None` for an unreachable version. |
| `search_text(phrase, *, document_names=None, within=None, max_results=50)` | `list[SearchMatch]`, each with `content_ref`, `workspace`, `document_names`, `format`, `snippet`, display `context`, `citation_coverage`, and overlapping `kinds`. Searches the local catalog, optionally restricted to document names, or one `ContentRef` supplied as `within`. Those scopes cannot be combined. |
| `get_citation_coverage(content_ref)` | `CitationCoverage`: the selected `content_ref`, overlapping `citations`, and exact `uncovered` references. Retains each citation's full subject span. No recursive judgment. |
| `check_source_chains(content_ref, *, max_depth=None, max_references=1000)` | `SourceChainReport`: `status`, per-region outcomes, and issues with reasons and explanatory paths. Recomputed against currently available evidence. |
| `prepare_version(content, citations, *, format=None, policy=REQUIRE_CITATION_COVERAGE, document_name=None, base_version_id=None)` | `PreparedVersion`: bytes, format, manifest, and placement hints. Raises `WriteError` with `.issues` and `.codes`; saves nothing. Includes optional backend write validation. |
| `save_version(prepared_version)` | The `VersionId` assigned by the backend. Accepts an already prepared version; does not repeat all preparation checks. Retrying an identical save is harmless. |
| `write_version(content, citations, **options)` | Prepares and saves with the same options as `prepare_version`. Returns a `VersionId`. |
| `list_citations(version_id)` | Stored citations in subject reading order, ties by citation ID. Each has `version_id`, `kind`, `subject`, and `evidence_refs`. |
| `trace_provenance(content_ref, max_depth=None, max_references=1000)` | A `ProvenanceTrace` graph: `root`, distinct reference `nodes`, citation `edges`, `traversal_complete`, `unreachable` version IDs, and a `source_chains` report computed in the same walk. |
| `find_citations_to(content_ref)` | One reverse hop: citations in this workspace whose evidence overlaps the selection. Does not search other workspaces for their dependents. |
| `list_transcription_versions(version_id)` | Version IDs with transcription citations into the source, looked up in the workspace holding it. |
| `verify_provenance(version_id, policy=REQUIRE_CITATION_COVERAGE)` | Issues across the available dependency graph: hashes, citation identities, dependency pins, locators, citation rules, and the supplied current policy. Unavailable dependencies are reported explicitly. |

A missing ID raises `UnknownVersionId`. Unreadable or missing stored bytes can raise `UnreadableVersion`; verification reports issues instead. Invalid locators raise `ValueError`.

## Coverage, source chains, and verification

`CitationPolicy(allow_uncovered_content=False, allowed_citation_kinds=frozenset(CitationKind))` controls declaration coverage and which kinds a writer can use. Integrity checks cannot be waived.

- `REQUIRE_CITATION_COVERAGE` requires every required word or value to have a citation entry, including explicit `source` and `unsourced` declarations.
- `ALLOW_UNCOVERED_CONTENT` permits uncovered regions. They remain uncovered; Bond never silently declares them unsourced.
- `AGENT_POLICY` additionally restricts writers to quotes, paraphrases, and explicit unsourced declarations.

A successful write or provenance verification does not establish that evidence is authoritative or that a paraphrase follows from it. An entirely unsourced draft can meet the coverage policy. `check_source_chains` asks a different structural question: whether all relevant declarations and dependencies reach declared sources.

| `SourceChainStatus` member | Meaning | Serialized value |
|---|---|---|
| `COMPLETE` | All selected required content passes the recursive source-chain rules | `supported` |
| `PARTIAL` | Some selected regions pass and some fail, with none unresolved | `partially_supported` |
| `INCOMPLETE` | All selected required regions fail | `unsupported` |
| `UNRESOLVED` | Missing evidence or a traversal budget leaves a region unresolved | `unknown` |
| `NOT_APPLICABLE` | Only content exempt from coverage rules is selected | `not_applicable` |

The serialized values remain stable for existing viewer clients. The UI describes these as “Reaches declared sources,” “Partly reaches declared sources,” and so on. A completed traversal can still find incomplete source chains. Neither result is a factual endorsement or a fresh integrity verification.

`max_references` counts distinct references including the root. `max_depth` bounds citation hops. Shared ancestry is inspected once per query. All evidence references of a relevant citation must pass. For the detailed boundary rules, see [Source chains](concepts.md#source-chains).

## Workspaces and links

```python
policies = FolderBackend("./policies").open_workspace()
case = FolderBackend("./cases/case-001").open_workspace()
case.set_readable_workspaces([policies])

[match] = await policies.search_text("at least 6 weeks", document_names=["policy/IP-112"])
version_id = await case.write_version(
    "at least 6 weeks",
    [Citation(CitationKind.QUOTE, TextLocator(0, 16), [match.content_ref])],
    document_name="notes.md",
)
await case.trace_provenance(ContentRef(version_id, WholeVersionLocator()))
```

`Bond(backend, workspace_info, readable_workspaces=...)`, `FolderBackend(...).open_workspace(readable_workspaces=...)`, and `set_readable_workspaces(...)` accept opened engines or a callable that returns them. A deployment chooses these dependencies; a link gives read/citation access, never write access.

`list_linked_workspaces()` lists direct dependencies. `list_readable_workspaces()` lists transitive dependencies nearest first, each once, excluding this workspace. Cycles are not followed again. The local registry refuses cycles when configuring links.

Reads, citation validation, coverage, source-chain checks, tracing, and verification can follow linked evidence. Core text search normally searches only the local catalog; the authoring tools search linked workspaces too. Reverse citation lookup stays local so a shared library does not reveal which private cases cite it.

An unavailable dependency yields unresolved source chains and an explicit `unreachable` verification issue. A new write cannot cite a version no readable workspace holds. Restoring a link or missing content can resolve an existing chain without changing its version ID.

## Formats and locators

Supported formats are Markdown, JSON, CSV, TSV, symbolic reasoning policy (`.srg`), and PDF. Text queries use normalized literal phrase matching: case, whitespace, quote characters, ligatures, and line-break hyphens are folded while locators retain their exact positions in the original bytes.

Use `TextLocator` for code-point ranges; `JsonLocator(position_path, span=None)` for JSON values by member position; `TableLocator(row=None, column=None, span=None)` for CSV/TSV cells, rows, and columns; `PdfLocator(page, bbox)` for normalized page regions; and `WholeVersionLocator()` for a whole version. Page, row, and column indexes are zero-based. JSON `position_path` contains positions, not keys; JSON locators serialize these positions under `path`.

`details.locate_pointer(bond, version_id, pointer)` converts a JSON Pointer to a `ContentRef`; `details.pointer(bond, content_ref)` converts back using the version's content. JSON keys never enter canonical manifest locators.

Format inference recognizes PDF, JSON objects/arrays, and Markdown. Explicitly select CSV, TSV, or SRG when writing through the core. The authoring tools also use a document name's suffix. Duplicate JSON keys, nonfinite numbers, and nesting beyond 200 levels are refused. JSON numbers retain their written representation. Table values are decoded cells; the first row is not implicitly a header.

## Display coordinates

Use `resolve_locations` to highlight exact references from search results, citations or provenance traces. It accepts any iterable of `ContentRef` objects. It also works on an unpublished preview.

```python
from bond.locations import TextLocation

matches = await bond.search_text("written notice")
locations = await bond.resolve_locations(
    (match.content_ref for match in matches), offset_unit="utf16"
)
for ref, location in locations.items():
    if isinstance(location, TextLocation):
        print(ref.version_id, location.span.start, location.span.end, location.span.unit)
```

Ranges are half-open. The default unit is `"codepoint"`, as in Python strings and Bond locators. Use `"utf16"` for JavaScript string indices. In `"😀x"`, the range of `x` is [1, 2) in code points or [2, 3) in UTF-16. The unit applies only to the returned ranges. Keep the original references for citations and edits.

| Result in `bond.locations` | Coordinates |
|---|---|
| `TextLocation` | A `span` in the decoded document text. |
| `JsonLocation` | A tuple `path` of string keys and integer array indices. The empty tuple addresses the root. An optional `span` addresses part of the decoded string value. |
| `TableLocation` | Zero-based `row` or `column`, or both for a cell. An optional `span` is relative to the decoded cell. |
| `PdfLocation` | Zero-based `page_index` and normalized `bbox` measured from the top left. |
| `WholeVersionLocation` | The version's `format` and, for Markdown and SRG, the full text `span`. |

Resolution uses the exact readable version, including retained history. Each missing or inaccessible version maps to `None` without falling back to a newer version. Invalid locators or units raise `ValueError`. Malformed or missing bytes for a known version raise `UnreadableVersion`. JSON paths can contain document keys. Treat these results as display data with the same access restrictions as the document. Manifests keep their original positional locators.

## Transcriptions

Bond reads PDFs through separately cited transcriptions. Adding a PDF extracts no text. A PDF with an embedded text layer can be extracted locally; a scan needs OCR performed outside Bond.

```python
from bond import Format
from bond.importers import reducto, text_layer

pdf_id = await bond.resolve_version_id("fax.pdf")
output, citations = text_layer.extract_text_with_citations(await bond.read_bytes(pdf_id), pdf_id)
await bond.write_version(output, citations, format=Format.JSON, document_name="fax.pypdf.json")

# parse_bytes is output already obtained from Reducto; Bond makes no vendor request.
await reducto.import_parse(bond, pdf_id, parse_bytes, "fax.reducto.json")
```

`text_layer.build_citations(output, pdf_id)` and `reducto.build_citations(output, pdf_id)` build citations without saving. Text is a page-region `transcription`, block type a `classification`, confidence an `assessment` of the transcribed text, and remaining metadata `unsourced`. The original producer output is stored without translating its values onto a Bond scale.

For another JSON producer, `build_json_citations(output, [JsonValueCitation(kind, pointer, evidence_refs), ...])` builds the specified citations and marks remaining nonempty values unsourced. An evidence reference can be a `ContentRef` or a JSON Pointer into the same output. Import helpers raise `InvalidImportOutput` when the input is invalid.

Only trusted writers should have policies allowing page-region transcription, classification, or description: Bond cannot check these declarations against the page's meaning. Agents receive none of these kinds by default.

Advanced inspection functions remain in `bond.inspection`: `get_version`, `versions`, `list_document_names`, `describe_location`, `excerpt`, `claim_units`, and pointer conversion.


## Resolving direct evidence

`await bond.inspection.dependencies(workspace, version_id)` gives a copy of the direct external pins. It also works when the targets are offline. Repeating this lookup with a visited set walks version dependencies. For the support chain behind a specific passage, use `workspace.trace_provenance`.

```python
from bond.inspection import Resolution, resolve_citations

for item in await resolve_citations(workspace, version_id):
    for support in item.supports:
        if support.status == Resolution.RESOLVED:
            print(item.citation.id, support.ref, support.version)
        else:
            print(item.citation.id, support.ref, support.status)
```

The result follows claim reading order and preserves each citation's support order. A self-reference points to the owning version with no external pin. External evidence resolves against the nearest reachable record. An absent target returns `UNREACHABLE`. A changed kind or digest returns `PIN_MISMATCH`. Neither supplies a replacement version. Missing required manifests and decoding errors propagate to the caller.

Resolution compares direct pins. It reads source bytes and derived manifests in batches. Use `verify_provenance` to check the content of derived versions, citation IDs, locators and the rest of the chain.

## Trace every citation in a version

```python
for row in await bond.trace_version(version_id):
    print(row.citation.id, row.trace.traversal_complete)
    for direct, sources in row.origins.items():
        print(direct, sources)
```

Rows follow citation reading order. Each row carries the same trace as `trace_provenance` on the claim's span. A trace includes other citations overlapping that span. The origins map starts from just this citation's direct targets and follows each to the precise references where the walk reached a source declaration. Several targets can lead to the same source.

An empty tuple means no source was reached for that target. A declaration with no direct targets has an empty map. Inspect `trace.source_chains`, `trace.unreachable` and `trace.traversal_complete` separately. A complete traversal can find gaps or missing evidence. Structural support does not establish whether a statement is true.

The `max_depth` and `max_references` bounds apply to each subject independently. Reads, integrity checks and locator indexes are shared within the operation. Call this on a [preview](hosts.md#inspect-a-draft-before-saving) to inspect a prepared version before publishing it.
