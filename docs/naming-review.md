# Bond naming review

> Historical proposal. The public API, authoring, CLI, and UI wording implementation is described in [the naming migration](naming-migration.md); serialized viewer contracts and private helper cleanup remain follow-ups.

Reviewed December 1, 2026, against `main` at `3ea5976f98544571479461f4016f5fa23f77755a` (`refactor!: Bond keeps no filing; hosts give it a Corpus (#27)`). The checkout was fast-forwarded from `788cd78` before this review. These are proposals; no application interfaces or stored data have been changed.

The review covers the core Python API, public models and protocols, authoring and MCP tools, source import helpers, CLI, viewer HTTP API and TypeScript models, visible labels, and contributor-facing helpers. Recommendations are based on implementation, documentation, examples, and the existing contract tests. This is a naming and interface review, not a runtime correctness audit.

## Recommendation

Bond's vocabulary requires too much translation between layers. The largest problems are ambiguous guarantees, multiple names for the same thing, and names that hide an operation's output or scope. Short names are sometimes appropriate: `Citation`, `Version`, `Workspace`, `Locator`, `parse`, and `render` already communicate useful concepts. They do not all need replacing.

Make these changes first:

1. Distinguish **citation coverage**, **source-chain checks**, and **provenance verification**. `STRICT`, `supported`, and `verify` currently invite stronger interpretations than their actual contracts.
2. Distinguish a **version ID**, a **content reference**, and a **citation handle**. All three are currently called a “ref” in places; a whole-version handle also becomes a “base.”
3. Name operations for what they do: `prepare_version`, `save_version`, `write_version`, `read_document`, `search_text`, and `trace_provenance`.
4. Replace incidental metaphors and generic nouns: `Corpus`, `Output`, `Grounds`, `Chain`, `Fixed`, and `Served` should describe their responsibilities or contents.

This can preserve the architecture. A document name remains a host-managed catalog entry; a write produces an immutable version, and the storage provider decides whether to publish it under a name. Renaming must not introduce document history, replacement guarantees, or ownership that Bond does not have.

## A vocabulary users can learn once

| Concept | Recommended name | Meaning and boundary |
|---|---|---|
| A case or other access boundary | **Workspace** | The documents available to work on and the other workspaces available for reading and citation. Keep this name. |
| Something found by a human-readable name | **Document**; `DocumentEntry` for its catalog row | A name associated with a version by the storage provider. It does not promise a history or a unique owning document for a version. |
| Immutable evidence | **Version** | Exact content, format, and citations under an immutable provider-assigned ID. It need not have a hash as its ID. |
| The ID of that evidence | **Version ID**; `VersionId` | An opaque identifier. Use `version_id` when it appears in another object or parameter. An entity's own `id` can remain `id`. |
| Content inside a version | **Content reference**; `ContentRef` | A version ID plus a locator, including a whole-version locator. |
| The location inside content | **Locator** | Keep the developer term. Show “text range,” “JSON value,” “table cell,” or “page region” to people. |
| An agent's compact way to cite content | **Citation handle** | The existing encoded string. Keep the encoding; qualify the name in documentation and parameters. |
| A record relating content to evidence | **Citation** | A subject locator, kind, and evidence references; source and unsourced entries are declarations within this same model. |
| A directly declared origin | **Declared source** | An origin declaration, not an authority rating, review approval, or proof of truth. It can cover a region, not just a whole file. |
| Uncovered content | **Uncovered** | No citation entry covers content that requires coverage. Different from explicitly `unsourced`. |
| Explicit absence of evidence | **Unsourced** | A citation entry declares no supporting evidence. Keep this term. |
| Paths through citations to declared origins | **Source chains** | The recursive structural result. It makes no judgment about entailment or source quality. |
| Integration with the document system | **Workspace backend** | Implements storage access and persistence for one workspace. “Host application” can then refer unambiguously to the application running the MCP view. |

Do not ask everyday users to learn `Corpus`, manifests, pins, locators, or backend protocols before they can read a document and follow a citation. Introduce those in the relevant developer documentation.

## Guarantees need separate names

These distinctions are implemented today, rather than hypothetical concerns. An entirely unsourced draft can pass a write and `verify`; a contradictory paraphrase can pass structural checks. See [the public guarantee tests](../tests/test_provenance.py), [policy enforcement](../src/bond/policies.py), and [verification](../src/bond/api.py).

| Question | Current surface | Proposed surface | What success means |
|---|---|---|---|
| Is all required content accounted for? | `STRICT`, `declarations()` | `REQUIRE_CITATION_COVERAGE`, `get_citation_coverage()` | Every required region has a citation entry, including explicit source or unsourced declarations. |
| Do the selected declarations recursively reach declared sources? | `check_support()`, `SupportStatus` | `check_source_chains()`, `SourceChainStatus` | All relevant declarations and dependencies pass the existing structural rules. |
| Are stored content and provenance consistent, and do they pass validation now? | `verify()` | `verify_provenance()` | Hashes, citation IDs, dependency hashes, locators, citation rules, and the caller's current policy pass throughout the available dependency graph. |

Do not call the last operation `verify_integrity`: it also reapplies policy. Do not call any of these `verify_facts`, `validate_evidence`, or an approval check. A successful source-chain check is also not a fresh provenance-integrity verification.

Proposed status names preserve the existing outcomes and precedence rules:

| Current `SupportStatus` | Proposed `SourceChainStatus` | Visible label |
|---|---|---|
| `SUPPORTED` | `COMPLETE` | Reaches declared sources |
| `PARTIALLY_SUPPORTED` | `PARTIAL` | Partly reaches declared sources |
| `UNSUPPORTED` | `INCOMPLETE` | Does not reach declared sources |
| `UNKNOWN` | `UNRESOLVED` | Source chain unresolved |
| `NOT_APPLICABLE` | `NOT_APPLICABLE` | No content requiring evidence |

“Complete” is scoped to source chains: it includes the current rules for overlapping declarations and every dependency. It does not mean a trace merely finished walking. Rename `Trace.complete` to `traversal_complete` to preserve that distinction. Missing evidence or an exhausted traversal budget remains unresolved, not incomplete. Punctuation-only or null content remains not applicable.

Use the new human labels first; change serialized status strings only with a coordinated contract migration.

## Core Python API: every public operation

The following maps all 19 public operations on `Bond`, excluding its constructor and attributes. See [the implementation](../src/bond/api.py). This is the proposed end state, not a request to support both vocabularies indefinitely.

| Current | Proposed | Reason or retained boundary |
|---|---|---|
| `listing()` | `list_documents()` | Returns named catalog entries; singular “listing” hides the collection. |
| `find(name)` | `find_document(document_name)` | Returns a `DocumentEntry` or `None`; names the entity being found. |
| `ref(name)` | `resolve_version_id(document_name)` | Returns a `VersionId`, not a `Ref`; raises when the name cannot be resolved. |
| `blob(version)` | `read_bytes(version_id)` | States the returned representation and the read operation. |
| `text(ref)` | `read_text(content_ref)` | Reads selected content; may return `None` for a page region. |
| `search(phrase, names=…, within=…, limit=…)` | `search_text(phrase, document_names=…, within=…, max_results=…)` | This is normalized literal phrase matching, not semantic search. Keep `within` for a `ContentRef`; the method's scope is the local catalog unless `within` selects linked content. |
| `declarations(ref)` | `get_citation_coverage(content_ref)` | Returns overlapping citations and exact uncovered regions, rather than an unspecified set of declarations. |
| `check_support(ref, max_depth=…, limit=…)` | `check_source_chains(content_ref, max_depth=…, max_references=…)` | Names the structural question and what the budget counts. |
| `check(content, citations, …)` | `prepare_version(content, citations, …)` | Validates and builds content plus a manifest; it returns a persistable object, not a Boolean or just a report. |
| `put(output)` | `save_version(prepared_version)` | Persists a prepared version and returns its ID. Does not redo all preparation checks. |
| `write(content, citations, …)` | `write_version(content, citations, …)` | Prepares and saves a new immutable version; publication under a name remains backend-specific. |
| `citations(version)` | `list_citations(version_id)` | Explicit collection read, with the existing subject-reading order. |
| `trace(ref, max_depth=…, limit=…)` | `trace_provenance(content_ref, max_depth=…, max_references=…)` | Names what is traced and the budget's unit. Returns a graph, not necessarily a linear chain. |
| `cited_by(ref)` | `find_citations_to(content_ref)` | Returns citation records whose evidence overlaps the reference, not a list of citing documents or all transitive dependents. Still searches this workspace only. |
| `transcriptions_of(version)` | `list_transcription_versions(version_id)` | Returns version IDs, not transcription text; retains the existing lookup in the workspace holding the source. |
| `set_links(links)` | `set_readable_workspaces(workspaces)` | Configures directional read/citation dependencies, including the existing callable-provider form. This is configuration supplied by the deployment, not a new authorization operation. |
| `links()` | `list_linked_workspaces()` | Direct dependencies only. |
| `reachable()` | `list_readable_workspaces()` | Transitive dependencies, excluding the current workspace. Document that exclusion. |
| `verify(version, policy=…)` | `verify_provenance(version_id, policy=…)` | Rechecks stored provenance and policy across dependencies; returns issues, including unavailable dependencies. |

Keep `Bond` as the branded entry class. Describe it as “the Bond engine for one workspace.” Its `workspace` metadata can become `workspace_info` if the corresponding model is renamed, and `corpus` should become `backend`. Avoid a name such as `WorkspaceSession`, which would imply a lifecycle or transaction the engine does not have.

For `prepare_version` and `write_version`, use `document_name` instead of `name`, and `base_version_id` instead of `replaces`. The latter is the version the writer started from. The folder backend uses it for concurrency checking; other backends can ignore placement hints. The name must not imply Bond itself replaces a catalog entry.

For example, the proposed Python API would make the preparation/persistence boundary visible:

```python
# Proposed interface; these names are not implemented yet.
prepared = await bond.prepare_version(content, citations, document_name="notes.md")
version_id = await bond.save_version(prepared)

selection = ContentRef(version_id, WholeVersionLocator())
coverage = await bond.get_citation_coverage(selection)
source_chains = await bond.check_source_chains(selection)
verification_issues = await bond.verify_provenance(version_id)
```

The common one-step write remains `await bond.write_version(content, citations, document_name="notes.md")`. Callers should not have to learn preparation and persistence separately until they need a dry run or a backend integration.

## Models and fields

See [core models](../src/bond/models.py), [manifests](../src/bond/manifest.py), and [locators](../src/bond/locators.py).

| Current | Proposed | Why |
|---|---|---|
| `Ref`, `SelfRef`, `Support` | `ContentRef`, `DraftRef`, `EvidenceRef` | Distinguish a stored content address, a locator in the version being authored, and their union in citation evidence. |
| Embedded `Ref.version`; string-valued `Listing.ref` | `version_id` in both | One field name for an ID. Keep `content_ref` for the compound object. |
| Core `Listing` | `DocumentEntry` | A row in the host's document catalog. Authoring's different `Listing` becomes `DocumentSummary`. |
| `Workspace` metadata | `WorkspaceInfo` | Distinguishes descriptive metadata from the `Bond` engine operating on it. |
| `Citation.claim` | `Citation.subject` | It identifies the cited region, including headings, labels, or metadata; no factual-claim detection occurs. |
| `Citation.supports` | `Citation.evidence_refs` | Explicitly a list of declared references; avoids mixing them up with a support status or assessment. Apply to `StoredCitation` and `JsonCitation` too. |
| `owner_version` | `version_id` | The version that contains the citation; avoid implying ownership by a document or workspace. |
| `Declarations`; `.undeclared` | `CitationCoverage`; `.uncovered` | Uses coverage terms consistently. Source/unsourced declarations remain citation entries and therefore count as covered. |
| `SupportReport`, `SupportRegion`, `SupportIssue`, `SupportReason` | `SourceChainReport`, `SourceChainRegion`, `SourceChainIssue`, `SourceChainReason` | Separates recursive outcomes from direct evidence references. |
| `Hit` | `SearchMatch` | A result type should identify the operation it belongs to. |
| `Trace` | `ProvenanceTrace` | Names the graph's purpose; `TraceEdge` becomes `ProvenanceTraceEdge`. |
| `Trace.complete`, `.support`, `.unreachable` | `.traversal_complete`, `.source_chains`, `.unavailable_version_ids` | Separate walking completeness, source-chain outcomes, and currently unavailable versions. “Unavailable” does not claim deletion or corruption. |
| `Output` | `PreparedVersion` | The validated bytes and manifest ready to hand to a backend. Preparation can become stale before persistence. It is not an unforgeable validation token. |
| `Output.digest` | `PreparedVersion.manifest_hash` | It hashes the manifest, not just the content, and need not be the backend's version ID. |
| `Record`, `.pins`, `.pin` | `VersionRecord`, `.dependency_hashes`, `.integrity_hash` | Says what is recorded and hashed. A dependency's integrity hash is its content hash for a source, or its manifest hash for a written version. Keep that rule explicit. |
| `Policy`, `.gaps`, `.kinds` | `CitationPolicy`, `.allow_uncovered_content`, `.allowed_citation_kinds` | Describes the configurable rules and avoids confusion with business policies in `.srg` documents. |
| `STRICT`, `ALLOW_GAPS` | `REQUIRE_CITATION_COVERAGE`, `ALLOW_UNCOVERED_CONTENT` | Names the actual coverage requirement. Integrity checks remain unconditional under both. |
| `CsvLocator` | `TableLocator` | The same type locates CSV and TSV cells, rows, and columns. |
| `VersionLocator` | `WholeVersionLocator` | It selects a whole version; it does not locate a version in storage. |
| `JsonLocator.path` | `position_path` | It is a sequence of member positions, not JSONPath or a sequence of JSON keys. |
| `Addresses` | `LocatorTarget` | `TEXT`, `REGION`, and `WHOLE` categorize the content a locator selects. |
| `CitationCounts.citations`, `.self_supported`, `.whole_source` | `.citation_count`, `.internal_citation_count`, `.declares_whole_version_source` | Counts should read as counts; self-reference is not a support judgment. |

Keep `Version`, `Citation`, `StoredCitation`, `CitationKind`, `TextLocator`, `JsonLocator`, `PdfLocator`, and `Locator`. Their existing names are useful in context. `StoredCitation.as_written()` and `Trace.edges_at()` are clear within their types. A separate `DocumentVersion` type name adds little value inside this library.

Keep the eight citation-kind meanings. `quote`, `paraphrase`, `transcription`, and `unsourced` are understandable. Show `source` as **Declared source**, `classification` as **Page-region classification**, `description` as **Page-region description**, and `assessment` as **Evidence assessment**. These labels clarify the evidence relationship without creating eight new stored tokens. Explain that quote matching uses normalization. Do not present classification, transcription, or assessment as judgments Bond made.

Error types mostly need consistency, not new concepts: retain `BondError`, `WriteError`, and `IssueCode`; prefer `UnknownDocumentName` for `UnknownName`, `UnknownVersionId` for `UnknownVersion`, and `UnreadableVersion` for `CorruptVersion`, which also includes missing bytes. Use `WriteError.issues` instead of `.errors` to match the `Issue` objects and other interfaces. `IssueCode.ID_MISMATCH` should be `CITATION_ID_MISMATCH`; `UNCOVERED_CLAIM` should be `UNCOVERED_CONTENT`. Rename pin-related codes only alongside the serialized-contract migration. Existing `UNREACHABLE` and any future `UNAVAILABLE` code must retain the distinction between inaccessible dependencies and malformed content.

## Backend integration, local storage, and import helpers

These affect developers more than everyday users. See [backend protocols](../src/bond/host.py), [workspace providers](../src/bond/workspaces.py), [folder backend](../src/bond/folder.py), [source helpers](../src/bond/sources.py), and [local workspace management](../src/bond/local/home.py).

| Current | Proposed | Reason |
|---|---|---|
| `Corpus` | `WorkspaceBackend` | It reads content, lists named entries, and saves writes. “Corpus” sounds like a passive collection. |
| `catalog()`, `read(refs)`, `records(refs)`, `put(output)` | `list_documents()`, `read_contents(version_ids)`, `read_manifests(version_ids)`, `save_version(prepared_version)` | Names the payloads and uses the same save vocabulary as the core. Reads remain batched and partial mappings; a missing manifest can mean a source, not a missing version. |
| `Blob` | `VersionContent` | Carries bytes **and format**; core `read_bytes` still returns bytes only. |
| `Checks.check(output)` | `WriteValidator.validate_write(prepared_version)` | An optional backend validation capability returning issues. Distinct from preparation and persistence. |
| `AddsSources.add(…)` | `SourceWriter.add_source(…)` | Names the optional capability and operation. |
| `Workspaces.names()/open(name)` | `WorkspaceProvider.list_workspace_names()/open_workspace(name)` | Distinguishes a dynamic provider from a collection or the workspace metadata type. |
| `Fixed` | `FixedWorkspaces` | Names what is fixed: the provided workspace mapping. |
| `Folder`, `.bond()`, `.retitle()`, `.drift()` | `FolderBackend`, `.open_workspace()`, `.set_document_title()`, `.list_modified_outputs()` | Describes the adapter and the affected entities. Drift currently identifies changed outputs, not every form of deletion or missing data. |
| `Home` | `LocalWorkspaceRegistry` | It records workspace-folder mappings, links, and grants; it does not contain every workspace's content. Keep “Bond home” for the application-data directory. |
| `Home.names/exists/folder/require/create/open` | `list_workspace_names/workspace_exists/find_workspace_folder/require_workspace_folder/create_workspace/open_workspace` | Return shapes and optional-versus-required lookup become visible. |
| `Home.links/reaches/link/unlink` | `list_linked_workspace_names/is_workspace_linked/link_workspace/unlink_workspace` | States the direction and keeps links distinct from agent grants; the predicate includes transitive links and excludes the workspace itself. |
| `Home.granted/grantees/grant/revoke` | `list_granted_workspace_names/list_granted_configuration_names/grant_workspace_access/revoke_workspace_access` | Names what is returned and whose access changes. Use explicit `configuration_name` and `workspace_name` parameters. |
| `GrantedWorkspaces` | Keep | Already describes the dynamic provider. Its methods follow `WorkspaceProvider`. |
| `sources.add`, `add_sources` | `add_source`, `add_sources` | Make the single-source helper parallel with the batch helper; retain the existing byte/path versus file-list contracts. |
| `NewSource`, `Added`, `AddResult` | `SourceFile`, `SourceAddOutcome`, `AddSourcesResult` | Identify inputs and results. Prefer `results` over `AddResult.added`, which contains skipped entries too. |
| `update` versus `replace` for adding sources | `replace_existing` | The same explicit opt-in should have one name in Python, MCP, and the CLI. It is not a conditional edit based on a version ID. |
| `sources.readable(name)` | `format_from_filename(name)` | Returns a format or raises; it is not a Boolean readability predicate. |

For import helpers, distinguish **building citations**, **extracting text**, and **saving an imported result**:

- `reducto.citations` and `text_layer.citations` → `build_citations`; these construct records and save nothing.
- `reducto.parse_citations` → `_build_citations_from_document`; it consumes an already parsed document rather than parsing citation syntax.
- `reducto.import_reducto` → `import_parse`; the module supplies the vendor name, and this function saves an existing vendor result for an already available PDF. It neither calls Reducto nor adds that PDF.
- `text_layer.transcribe` → `extract_text_with_citations`; it reads an embedded PDF text layer and returns output plus citations, without OCR or persistence.
- `cite_json` → `build_json_citations`, with an explicit keyword such as `mark_remaining_unsourced=True` for its current behavior. Adding the keyword is an interface clarification: the helper currently adds unsourced declarations for uncovered nonempty values, which its name does not reveal.
- `JsonCitation` → `JsonValueCitation`; `OutputError` → `InvalidImportOutput` to distinguish producer-output problems from a prepared version or a failed write.

Keep the `importers` package name. Update its docstrings: several still say `import_reducto` adds a PDF and its parse together, while the current implementation takes an existing PDF version ID.

## Authoring and MCP

See [authoring tools and result models](../src/bond/authoring/tools.py), [MCP registration](../src/bond/mcp/server.py), [view-only tools](../src/bond/mcp/view.py), and [grant-mode tools](../src/bond/local/grants.py).

Use the same operation names for the bound Python tools and MCP tools:

| Current tool | Proposed tool | Important parameters |
|---|---|---|
| `documents` | `list_documents` | `workspace` selects the working/access workspace; `source_workspace` optionally selects a readable linked workspace. |
| `read` | `read_document` | `document_name`, `source_workspace`, `include_citation_markup=False`. The last parameter says tags are inserted into the returned text. |
| `search` | `search_text` | `phrases`, `document_name`, `within_handle`, `max_results_per_phrase_per_workspace`, `source_workspace`. The long limit name is justified by the actual multiplication across phrases and workspaces; do not silently turn it into a global cap. |
| `trace` | `trace_provenance` | `citation_handle`, `max_display_spans`. The tool currently computes support with a separate 1,000-reference budget and only limits displayed spans with this argument. |
| `write` | `write_document` | `document_name`, `draft`, `base_version_handle`, `dry_run`, `format`. Writes still produce a version; a backend decides its catalog name. |
| `edit` | `edit_document` | `document_name`, `edits`, `base_version_handle`, `dry_run`. |
| `show` | `show_document` | Makes the presentation action distinct from reading. |
| `workspaces` | `list_workspaces` | Grant-mode tool also opens the existing picker; document this visible effect. |

Keep `dry_run`, `draft`, `Edit.old`, `Edit.new`, and `replace_all`: they are familiar and describe the operations. The model-facing tool vocabulary should remain small; do not expose backend preparation, persistence, or human-only source actions as additional agent tools.

Unify the linked-workspace parameter. It is currently `workspace` on `Tools` but `from_workspace` in MCP, where `workspace` already means the working workspace. Use `source_workspace` in both. This selection must not widen access.

Result-type mapping:

| Current | Proposed |
|---|---|
| `Tools` | `AuthoringTools` |
| `Evidence` | `EvidenceSpan` |
| `SearchHit` | `SearchMatch` within `bond.authoring` |
| `Reading` | `DocumentReadResult` |
| `Grounds` | `ProvenanceSpan` |
| `Link` | `CitationLink` |
| `Chain` | `ProvenanceTrace` within `bond.authoring`; the result represents a graph's spans, not one linear chain |
| `Shortfall` | `SourceChainIssue` |
| `Written`, `Refused`, `Checked`, `Outcome` | `WriteSuccess`, `WriteRejected`, `WriteValidationSuccess`, `WriteResult` |
| `Served`, `ServedTool` | `AuthoringService`, `ToolDefinition` |
| `Shown`, `Listed` | `DocumentShown`, `DocumentVersionResult` |
| Grant-mode `Granted`, `Library`, `Opened` | `GrantedWorkspaceList`, `WorkspaceAccessList`, `WorkspaceAccessResult` |

Repeated result concepts should have repeated field names: `document_names` for lists of names; `source_chain_status` for a scalar recursive outcome; `version_handle` for the version read or written; `base_version_handle` only for an input an edit starts from; `location_label` instead of `where`; `passage_handle` instead of `passage`; and `citations` instead of `rests_on`. Use `citation_handle` for an individual evidence span's handle. Internally keep imports qualified when core and authoring result types share a concept but have different representations.

For app-only tools, prefer `get_view_data`, `resolve_document_version`, `read_content_chunk`, `upload_file_chunk`, `list_workspace_access`, `set_workspace_access`, and `create_workspace` over `view_api`, `view_version`, `view_blob`, `upload_part`, `view_workspaces`, `grant_workspace(granted=…)`, and `new_workspace`. A setter name is clearer for an operation that can both grant and revoke. `add_sources` is already clear. Rename the `person` secret parameter to `interaction_token`; it is a credential, not a person object or identity. Keep these tools app-only.

In chunk models use `upload_id`, `data_base64`, `offset_bytes`, `next_offset_bytes`, and either `received_bytes` or `total_bytes` as appropriate. Existing `size` means received bytes in upload progress and total bytes in a download chunk; name those quantities separately.

## Viewer API and UI

The HTTP API already has useful resource names: `/workspaces`, `/documents`, `/versions`, and `/versions/{id}/citations`. Keep them. HTTP resource nouns need not mechanically imitate Python method verbs. See [routes](../src/bond/http/server.py), [response construction](../src/bond/http/viewer.py), [TypeScript models](../ui/src/api/types.ts), and [the contract](../ui/API.md).

| Current | Proposed |
|---|---|
| `/api/check-support` | `/api/source-chains` |
| `/api/declarations` | `/api/citation-coverage` |
| `/api/trace` | `/api/provenance-trace` |
| `/api/neighborhood` | `/api/version-neighborhood`; qualify the graph's unit, but retain the familiar graph term |
| `/api/versions/{id}/blob` | `/api/versions/{id}/content` for raw bytes |
| `/api/versions/{id}/annotations` | `/api/versions/{id}/coverage-units`; preserve that it is a viewer summary of units and kinds, not the selection-level exact coverage report |
| Search parameter `q` | Keep; `q` is a conventional HTTP query name. Use `document_names` consistently for its optional name filter. |
| String `ref` in document rows; embedded `version` in references | `version_id` |
| `documents: string[]` | `document_names: string[]` |
| First catalog name exposed as a version's `name` | `display_name`; it is a selected label and can fall back to an ID, not a canonical home or owner |
| String `workspace` in results | `workspace_name`; distinguish it from nested workspace metadata |
| UI type `Support` for expanded evidence, and another UI `Support` for statuses | `EvidenceDetail` and `SourceChainStatus` |
| `Kind`, `Format`, `Graph`, `Neighborhood` | `CitationKind`, `DocumentFormat`, `VersionGraph`, `VersionNeighborhood` in the viewer's exported types |
| `is_source` | `declares_whole_version_source`; a written version can also have this declaration |

The stored and displayed JSON locators deserve separate type names: `JsonLocator` or `JsonPositionLocator` for stored positional paths, and `JsonPointerLocator` for the viewer's pointer representation. The API contract currently says locators are exactly `to_dict()` while also specifying the pointer conversion. Name this conversion explicitly; never replace positional locators in manifests with document keys as a naming cleanup.

Visible wording can improve immediately:

| Current wording | Proposed wording | Evidence |
|---|---|---|
| “source” checkbox for raw Markdown | **Show Markdown** | Avoids a second meaning of “source” in the citation legend. [Drawer](../ui/src/drawer/Drawer.tsx) |
| `supported` badge | **Reaches declared sources** | Describes the structural result without implying evidence quality. [App labels](../ui/src/app/mode.ts) |
| `uncited` internally, “undeclared” visibly | **Uncovered** consistently | Does not conflate an unsourced citation with missing coverage. [Theme and legend](../ui/src/theme.ts) |
| “ingested source” ring | **Whole-version source declaration** | The graph checks a declaration, not ingestion history. [Graph legend](../ui/src/graph/Legend.tsx) |
| “unreachable” | **Evidence unavailable here** | Covers absent content and access/link changes without claiming deletion. |
| “free” graph layout | **Automatic**; tooltip “Arranges documents automatically” | “Free” does not describe the arrangement. “Rings” and “Columns” are already understandable. [Layout control](../ui/src/graph/LayoutSwitch.tsx) |
| `srg` format label | **Symbolic reasoning policy (.srg)** | Expand the unfamiliar acronym at presentation boundaries; retain the real file extension. |

Keep “Add sources,” “Documents,” “Workspace,” and “Declared source.” For PDF messaging say **“Bond reads this PDF through a transcription”** or **“No transcription is available yet”**. “A PDF has no text of its own” is a Bond processing choice, not a general property of PDFs; the text-layer importer explicitly handles PDFs that contain text.

## CLI and product description

The CLI should expose the entity after the action without forcing a large command hierarchy. See [argument definitions](../src/bond/cli.py).

| Current | Proposed |
|---|---|
| `bond new NAME` | `bond create-workspace NAME` |
| `bond add WORKSPACE FILE…` | `bond add-sources WORKSPACE FILE…` |
| `--update` | `--replace-existing` |
| `bond transcribe … --with … --output … --of …` | `bond transcribe … --producer … --producer-output-file … --source-version-id …` |
| `bond link WORKSPACE --to OTHER [--remove]` | `bond link-workspace WORKSPACE --read-from OTHER`; inverse `bond unlink-workspace WORKSPACE --read-from OTHER` |
| `bond grant WORKSPACE --to CONFIG --remove` | `bond revoke WORKSPACE --configuration CONFIG`; retain `grant` for granting, with the same explicit option |
| `bond mcp --grants NAME` | `bond mcp --configuration NAME` for grant mode; explain that grants belong to this configuration across chats and restarts |
| `bond view`, `bond mcp`, `bond workspaces`, `--home`, `--folder`, `--as` | Keep; these are clear in the CLI's context. |

`--producer-output-file` identifies a result to consume; `--parse-file` is a shorter alternative if the command restricts this path to parse outputs. The present `--output` looks like a destination even though Bond reads that file. Do not imply `--producer reducto` calls the service: the current command imports a result the person already obtained. A later split into `extract-pdf-text` and `import-transcription` would clarify that workflow further, but is a command-design change beyond renaming.

Replace the README's “virtual file system” and the CLI's “the filesystem that remembers why” with a concrete description: **“Bond helps agents write documents with traceable citations.”** The current core is an engine over a host's documents and keeps no filesystem or filing of its own. The folder backend is one deployment choice.

## Contributor conventions and lower-level functions

Apply these conventions across Python and exported TypeScript APIs:

- `list_…` returns a collection; `find_…` may return no match; `resolve_…` resolves an identity and raises when it cannot; `read_…` retrieves content; `prepare_…` builds a validated persistable value; `save_…` persists it.
- Use `is_…`, `has_…`, or `can_…` for predicates. Use `validate_…` for validation with a documented return/raise contract; do not make callers infer it from “check.”
- Qualify IDs, names, handles, hashes, and limits at API boundaries. Use `max_results`, `max_references`, and `max_display_spans` according to what actually gets counted. Retain conventional pagination `offset` and `limit` on list endpoints.
- Use verbs for functions and nouns for data. Keep standard operations such as `parse`, `render`, `compile`, `normalize`, `contains`, `overlaps`, `to_dict`, `from_bytes`, `parse_pointer`, `format_pointer`, `hash_bytes`, and `citation_id` when module/type context supplies the object.
- Keep positional offsets as Unicode code points and core page/table indexes zero-based. Preserve the existing one-based presentation in handles; document the conversion once. Renaming should not silently change units or coordinates.
- Prefer one canonical spelling in Python, JSON fields, agent instructions, examples, and UI types. Different representations may need different types; they should not need unrelated metaphors.

Specific lower-level cleanup, after the public changes:

| Current area | Proposed names or decision |
|---|---|
| `bond.details` | Prefer `bond.inspection` for developer-facing advanced reads. Map `version/versions/refs` to `get_version/list_versions/list_known_version_ids`; `owner/held_by` to `find_version_workspace/require_version_workspace`. “Owner” is a lookup preference, not unique ownership. |
| Other inspection helpers | `names` → `list_document_names`; `where` → `describe_location`; `claim_units` → `list_citation_units`; `locate_pointer/pointer` → `resolve_json_pointer/to_json_pointer`; `citing` → `find_citations_to_version`; `covering_kinds` → `overlapping_citation_kinds`. Keep `excerpt` and `locator_problem` in context. |
| `details.cited_elsewhere` / `Reads.outside` | `list_unlisted_cited_version_ids`. The implementation tests catalog membership, not whether the backend stores a version; “elsewhere” is not established by this query. |
| `Reads`, `.view()`, `_Memo` | `_WorkspaceReader`, `.read_scope()`, `_ReadMemo`. This memoizes reads within an operation; do not call it a transaction or atomic snapshot. |
| Parser protocol | `ParsedDoc` → `ParsedDocument`; `claims` → `citation_units`; `check(locator)` → `locator_problem`; `where` → `describe_location`; `position` → `reading_order_key`; `search(pattern)` uses `phrase`, because matching is literal. Keep `coverage_units` distinct from block-sized citation units: PDFs have geometric coverage but no text claim blocks. |
| Format registry | `spec` → `get_format_spec`; `from_suffix` → `format_from_suffix`; `sniff` → `detect_format`; `has_text` → `supports_text_queries`. The capability describes Bond's handling of PDF content rather than claiming the file has no text layer. |
| Manifest helpers | `manifest/from_manifest` → `serialize_manifest/parse_manifest`; `FORMAT` → `MANIFEST_SCHEMA_VERSION`; `now` → `monotonic_timestamp` and move it out of manifest serialization when convenient. |
| Identity helpers | `ref_digest` → `hash_version_id`; `canonical` → `canonical_citations`; `supports` → `canonical_evidence_refs`; `dumps` → `canonical_json`. Do not alter hashing bytes or domain tags during renaming. |
| Derived data | `derived` → `parse_cache`; `parsed` → `get_or_parse`; `set_budget` → `set_source_byte_budget`; `_Kept` → `_ParseCache`. The budget measures source bytes represented, not exact Python heap use. |
| Draft implementation types | `Compiled/Entry` → `CompiledDraft/CitationEntry`; `names` → `anchors`; `sources` → `evidence_handles`; keep codec `compile/render`, `parse_handle/format_handle`, and markup terminology. |
| UI transport | `Backend` → `ViewerTransport`, `Api` → `ViewerApi`, app `Host` → `McpHostConnection`; distinguish viewer transport, document storage backend, and MCP host. |
| Server factories | Keep module-qualified `create_server` and `create_app`; clarify parameters `view` → `view_html`, `more` → `additional_instructions`, `extend` → `register_view_tools`. |
| Rendering, layout, and private helpers | Keep conventional geometric and React names (`Point`, `useAsync`, `useNav`, `drawNode`, `edgePath`, `overlaps`). Qualify internal helpers when extracting them for public use; no blanket expansion of every short local name. |

## Documentation inconsistencies to fix with the rename

Several current examples teach interfaces the latest code no longer has. These should be corrected before using the documentation to judge onboarding:

- [Python API](python-api.md): core search is documented with `documents=`, but the implementation takes `names=`. The linked-workspace example wraps `Folder(...).bond()` in another `Bond(...)`, and several async examples omit `await`.
- [Concepts](concepts.md): the support example calls async `check_support` without `await`.
- [Viewer contract](../ui/API.md): version IDs are still described as content-and-citation hashes, versions as “oldest first,” and search as running over document “heads.” Current IDs are host-assigned, listing order is host-defined, and Bond stores no document history. The kind list omits `description`; the support-reason list says `missing_version` while the enum uses `unreachable`.
- The [core](../src/bond/api.py), [inspection](../src/bond/details.py), and [policy](../src/bond/policies.py) docstrings contain references to plans, version creation time, supersession warnings, or what is “stored elsewhere” that need reconciliation with the new model. Not all are renaming problems, but they make the terminology harder to trust.
- The README, CLI help, authoring instructions, app labels, and import-helper docstrings need the same vocabulary and the same descriptions of what Bond checks.

## Rollout and priorities

**First: wording and high-value public interfaces.** Fix visible source/Markdown ambiguity, guarantee labels, stale examples, version-ID terminology, and `check`/`put`/`Output`. Publish this small glossary before doing a broad mechanical rename.

**Second: one coordinated public API change.** Apply the core, authoring, backend-protocol, model, CLI, and viewer mappings together, including examples and tests. Bond is a research preview with no release; prefer a deliberate breaking refactor over a permanently doubled public vocabulary. Add temporary aliases only for known consumers that need a transition, with one documented removal point. Structural protocols need wrappers/adapters if old third-party implementations must continue working; method aliases on Bond alone do not migrate them.

**Third: serialized contracts, separately.** Python names and visible labels can change while existing manifest keys, enum values, hash domain tags, and citation handles remain stable. Renaming `claim`, `supports`, `pins`, locator discriminators such as `csv`, or serialized status/reason values is not a harmless symbol rename. For persisted manifests, follow the format-version rules in [the host contract](hosts.md), retain a reader for existing data if required, and expect changed canonical bytes to change hashes. Never rewrite old evidence in place. HTTP and MCP payload changes require synchronized clients and tool schemas, even when they do not affect manifests.

**Last: contributor-only cleanup.** Rename private helpers and modules when touching their area. These have much lower onboarding value than fixing the public contracts.

For implementation validation, reuse and update the existing coverage, support, provenance, check/save, backend, authoring, MCP, CLI, and viewer contract tests. Add focused assertions for any compatibility adapter or serialized-shape transition; do not add tests that merely repeat the new spellings. Confirm that citations still resolve to the same content, source-chain outcomes retain their meanings, dry runs save nothing, and catalog/access scopes have not changed.

The proposed vocabulary is successful if a new caller can explain the path without translating metaphors: **read a document, search its text, cite a content reference, write a version, and trace its citations to declared sources.**
