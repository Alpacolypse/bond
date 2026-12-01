# Descriptive API names

This change implements the public API and user-facing portion of the [naming review](naming-review.md). It is a breaking Python, model-tool, and CLI change during the research preview. The semantics and access boundaries remain the same.

## Python

| Before | Now |
|---|---|
| `Ref(version, locator)`, `SelfRef(locator)` | `ContentRef(version_id, locator)`, `DraftRef(locator)` |
| `Citation(kind, claim, supports)` | `Citation(kind, subject, evidence_refs)` |
| `Listing.ref` | `DocumentEntry.version_id` |
| `Hit.ref` | `SearchMatch.content_ref` |
| `Policy(gaps=..., kinds=...)` | `CitationPolicy(allow_uncovered_content=..., allowed_citation_kinds=...)` |
| `STRICT`, `ALLOW_GAPS` | `REQUIRE_CITATION_COVERAGE`, `ALLOW_UNCOVERED_CONTENT` |
| `Corpus`, `Blob`, `Checks`, `AddsSources` | `WorkspaceBackend`, `VersionContent`, `WriteValidator`, `SourceWriter` |
| Backend `catalog/read/records/put` | `list_documents/read_contents/read_manifests/save_version` |
| Backend `check/add` | `validate_write/add_source` |
| `Folder(...).bond()` | `FolderBackend(...).open_workspace()` |
| `Workspaces`, `Fixed` | `WorkspaceProvider`, `FixedWorkspaces` |
| Provider `names/open` | `list_workspace_names/open_workspace` |
| `Home` | `LocalWorkspaceRegistry` |
| `CsvLocator`, `VersionLocator`, `JsonLocator.path` | `TableLocator`, `WholeVersionLocator`, `JsonLocator.position_path` |
| `Output`, `Output.digest` | `PreparedVersion`, `PreparedVersion.manifest_hash` |
| `Record.version/pins/pin` | `VersionRecord.version_info/dependency_hashes/integrity_hash` |
| `SupportStatus/Report/Region/Issue/Reason` | `SourceChainStatus/Report/Region/Issue/Reason` |
| `UnknownName/UnknownVersion/CorruptVersion` | `UnknownDocumentName/UnknownVersionId/UnreadableVersion` |
| `WriteError.errors` | `WriteError.issues` |

All 19 public `Bond` operations now name their purpose:

| Before | Now |
|---|---|
| `listing/find/ref` | `list_documents/find_document/resolve_version_id` |
| `blob/text/search` | `read_bytes/read_text/search_text` |
| `declarations/check_support` | `get_citation_coverage/check_source_chains` |
| `check/put/write` | `prepare_version/save_version/write_version` |
| `citations/trace/cited_by/transcriptions_of` | `list_citations/trace_provenance/find_citations_to/list_transcription_versions` |
| `set_links/links/reachable` | `set_readable_workspaces/list_linked_workspaces/list_readable_workspaces` |
| `verify` | `verify_provenance` |

Write options are `document_name` and `base_version_id`. Core search takes `document_names` and `max_results`; traversal takes `max_references`. A trace's `traversal_complete` describes the graph walk; `source_chains` contains its separate recursive outcome. Search results expose `citation_coverage`, and coverage reports expose `uncovered` content references.

Backend method renames require updating protocol implementations, not just callers. Batch reads still return partial mappings and skip unavailable IDs. Missing manifests can identify source content. Preparation still includes optional backend validation; saving can refuse a stale placement. No compatibility aliases are introduced.

## Authoring and MCP

`Tools` becomes `AuthoringTools`. Python and MCP expose `list_documents`, `read_document`, `search_text`, `trace_provenance`, `write_document`, and `edit_document`. MCP also uses `show_document` and grant-mode `list_workspaces`.

Arguments are explicit: `document_name`, `source_workspace`, `include_citation_markup`, `citation_handle`, `within_handle`, and `base_version_handle`. Search's `max_results_per_phrase_per_workspace` and trace's `max_display_spans` retain their different existing scopes.

Results use `version_handle`, `citation_handle`, `document_names`, `source_chain_status`, `location_label`, and `passage_handle`. `Reading/Grounds/Chain` become `DocumentReadResult/ProvenanceSpan/ProvenanceTrace`; write results are `WriteSuccess`, `WriteRejected`, and `WriteValidationSuccess`. See [the tool contract](agents.md).

## CLI

Use `create-workspace`, `add-sources`, `link-workspace`, and `unlink-workspace`. Granting uses `grant WORKSPACE --configuration NAME`, and revoking uses `revoke WORKSPACE --configuration NAME`. The MCP server's grant mode is `mcp --configuration NAME`; readable-workspace selection is `--read-from`.

Source replacement uses `--replace-existing`. Transcription flags are `--producer`, `--producer-output-file`, and `--source-version-id`. A producer-output file is an input file that Bond reads, not a destination. The Desktop extension generates the new command syntax.

## Evidence compatibility

Manifest schema 3 and its canonical bytes are unchanged. Stored `claim`, `supports`, `pins`, `path`, locator discriminators, and hash domain tags retain their meanings. Citation IDs, manifest hashes, content-addressed backend IDs, and citation handles remain stable. The fixed pre-refactor vector in `tests/fixtures/manifest_v3.json` checks reading and writing the old representation, including same-version evidence.

The existing viewer HTTP routes and response keys remain compatible. Its adapter explicitly translates the renamed Python fields to the established wire contract. Source-chain enum values also remain `supported`, `partially_supported`, `unsupported`, `unknown`, and `not_applicable`, while Python members are `COMPLETE`, `PARTIAL`, `INCOMPLETE`, `UNRESOLVED`, and `NOT_APPLICABLE`. UI labels explain that these describe paths to declared sources, not truth or source authority.

The app-only transport and upload/grant payloads remain compatible. Model-facing tool schemas and results are updated with their bundled viewer in this change.

## Follow-up work

The review's HTTP route/payload migration, app-only transport renames, and remaining private-module/helper cleanup are separate changes. This PR establishes the public vocabulary without changing stored evidence. A serialized-contract migration needs explicit versioning; it must never rewrite existing evidence in place.
