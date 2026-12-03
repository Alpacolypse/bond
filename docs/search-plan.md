# Plan: host-configurable, citable search

## Goal

A host supplies a simple search API. An agent searches, reads useful passages, and copies their citation handles into its writing. The same Bond authoring tools work across hosts, with no separate retrieval or grounding call required from the agent.

This is a proposed implementation plan; it changes no runtime behavior. Build on the existing [backend](hosts.md) and [authoring tools](agents.md).

## Interface and responsibilities

Add one configurable agent-facing `search(query)` operation. The integration shape is approximately:

```python
async def host_search(query: str, *, limit: int) -> Sequence[ContentRef]:
    ...

tools = AuthoringTools(bond, search=host_search)
```

The callback is optional, bound to the caller's authorized scope, and returns ordered passage references. Each `ContentRef` identifies an exact host version and selection. The host owns query interpretation, ranking, filters, and its index. `WorkspaceBackend` gains no required methods.

Bond supplies agent-friendly results: exact selected text, a citation handle, and optional source/location labels. If the host already returns a `ContentRef`, Bond does not search for that passage again. It reads selected content as needed and formats the result. Citation validation, quote checks, coverage, and provenance pins continue to apply when writing; search relevance and semantic correctness are not new Bond guarantees. Recursive source-chain inspection is optional rather than mandatory for every match.

Keep core `search_text` as a normalized literal-matching utility and the starting implementation for small workspaces, with its literal semantics documented. Hosts can replace the agent search implementation with their existing search. Both paths return the same citable result shape.

For an index that returns an exact excerpt and version ID, provide a small adapter using within-version phrase matching to obtain references. Multiple matches require narrowing or returning the alternatives; never silently select the first. Summaries without a mapping to source passages are not precise evidence.

## Implementation steps

1. **Share result formatting.** Extract the existing authoring evidence conversion into a batched internal helper. Search returns exact text and handles, with one total result/context budget. Display labels must not force a workspace scan. If a selection is shortened, its locator must still identify exactly the citable text shown.
2. **Add the optional search callback.** Wire it through the authoring facade and its tool adapters. Preserve host ordering and avoid duplicate passages. Search results never grant access beyond the existing backend/workspace boundary. No additional provider framework, generic filter language, or indexing service is required.
3. **Make handles resolve directly across calls.** The current digest-prefix lookup enumerates workspace references. Replace that dependency for search results with directly resolvable identity or an explicit host alias lookup. Persisted citations retain full version IDs and locators; correctness must not depend on an implicit process-local table.
4. **Exercise two hosts.** Keep the built-in folder path and add an Antelope-style fake indexed host using native version IDs. The latter must work with versions readable by ID even when not listed in the catalog.

## Acceptance checks

- Search, then cite a result in a separate tool call using a fresh engine; the written output verifies.
- Indexed search and subsequent citation read only selected versions and necessary provenance dependencies, without listing the corpus or fetching unrelated documents.
- Inaccessible versions, invalid locators, and ambiguous excerpt matches are handled explicitly.
- Returned text agrees with its selection; duplicate hits and long passages respect the total response budget.
- A minimal host integrates without implementing filing, session journals, or additional storage contracts.
