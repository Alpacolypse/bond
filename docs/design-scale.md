# Design: Bond at the scale of a document platform

Status: draft, for review before any of it is built.

## Summary

Bond's checks are local: a write needs the versions it cites, a trace needs the chain beneath one span, a verify needs the same. What isn't local is how Bond reaches them today. The `Resolver` hands Bond every document of a workspace (`documents()`), Bond scans every version to search, to resolve a handle's prefix and to answer "what cites this", and it reads bytes one at a time, synchronously. That's right for a case or a folder, and wrong for a policy library of a hundred thousand documents, or for a host whose every read is a network call.

This design keeps everything Bond decides (ids, manifests, kinds, policies, the checks) and changes only how Bond reaches documents:

1. **An async, batched resolver of point lookups.** Bond asks for exactly the versions it needs, by id, in batches, and never for all of them.
2. **Corpus queries become capabilities.** Listing, retrieval, reverse lookups and history are protocols a host implements over indexes it already runs. Bond falls back to scanning when a host doesn't offer one, so small hosts change nothing.
3. **Bond defines what gets indexed.** `units` splits content into stable passages, each with its exact locator. Hosts index units, so whatever their retrieval returns is already a span Bond can name and cite. Checking it stays where it is today: in the write that cites it.
4. **Handles resolve without enumeration.**
5. **Derived data is cached by content.** Parsed documents, normalized text and units depend only on a version's bytes, so any process (or a shared store) keeps them forever.

## What scales and what doesn't

| Operation | Needs | Today | After |
|---|---|---|---|
| Check a write | the versions it cites | point reads, one at a time | one batch |
| Support, trace, verify | the manifests along one chain | point reads, plus a scan of every record per query for reverse lookups | one batch per level of the chain |
| Read, edit | one document | `documents()` for every document | `document(name)` |
| Search | the whole scope | parse and scan every head | the host's `Retriever`, returning units |
| List documents | the whole scope | `documents()` | `Listing`, paged and filtered |
| Resolve a handle | ids by prefix | scan every id | `resolve_prefix`, or scan |
| What cites a version, transcriptions of a PDF | a reverse index | scan every record | `CitedBy`, or scan |

## Design

### 1. The resolver: point lookups, async and batched

```python
class Resolver(Protocol):
    async def contents(self, ids: Sequence[str]) -> Mapping[str, Content]:
        """What the host knows of each id (a Bond version id, or a source's sha256): sha256, format, version.
        Ids it doesn't hold are left out."""

    async def read(self, sha256s: Sequence[str]) -> Mapping[str, bytes]:
        """Bytes by their sha256; those the host no longer has are left out."""

    async def manifests(self, versions: Sequence[VersionId]) -> Mapping[VersionId, bytes]:
        """The manifests keep stored, for versions Bond wrote."""

    async def document(self, name: str) -> Document | None:
        """One document by name, with its head."""
```

- **Every method takes a batch.** A host answers with one query, one `BatchGetItem` or one gather of object reads, not one round trip per version.
- **The engine plans its reads.** A write check compiles the draft, collects the ids its citations name, fetches their contents, manifests and bytes in one batch, then checks. A support walk fetches one level of the chain at a time. A trace does the same, bounded by its limit.
- **The engine stays pure.** Parsing, locators, kinds, coverage and ids don't change. Only the code that gathers their inputs moves.
- **Async at the top.** `Bond`'s methods become coroutines, because every host worth scaling reads over a network. `bond.sync.Bond` wraps the same engine for scripts, the CLI and the folder host, which answers from memory or disk.
- **`documents()` leaves the required contract.** Hosts that want Bond to list documents offer `Listing` (below).

`keep` keeps its rule (compare-and-set on the head as the host knows it, and read your writes) and becomes async too.

### 2. Capabilities: what a host may index, and what Bond does without them

Each is a protocol, detected on the resolver. Without one, Bond falls back as the last column says.

| Capability | Methods | Without it |
|---|---|---|
| `Listing` | `async documents(prefix=None, after=None, limit=…) -> Page[Document]` | Bond can't list or search the workspace as a whole: tools that need it say so. Small hosts implement it as their whole list. |
| `Retriever` | `async retrieve(query, scope, limit) -> list[Retrieved]` | Bond scans the units of every document `Listing` gives (today's search). |
| `CitedBy` | `async cited_by(ids) -> Mapping[str, list[VersionId]]`: the versions whose manifests cite each id | Bond scans the manifests of every document `Listing` gives. |
| `History` | `async history(name) -> list[Content]` | A document's earlier versions are the `earlier` its `Document` gives, or none. |
| `PrefixLookup` | `async resolve_prefix(prefix) -> list[str]` | Bond scans the ids `Listing` gives. |

- **A capability is an index the host already runs**: a search engine, a table of edges, a document store's revisions. Bond never runs one of its own on a host's behalf.
- **Fallbacks keep small hosts unchanged.** The folder host implements `Listing` (its files) and nothing else, and behaves exactly as today.
- **Scope is the host's.** `retrieve` takes the scope the caller may read (the workspace and the ones it links to). What the host leaves out can't be found or cited, as with `documents()` today.

### 3. Units and retrieval

Search is where a host's own index meets Bond's handles. One function gives both sides the same passages, so what the host's index returns is already a span Bond can name.

**`bond.units(content: bytes, format: Format) -> list[Unit]`**

```python
@dataclass(frozen=True)
class Unit:
    locator: Locator      # exactly where it is in the version
    text: str             # its text, exactly as the version holds it at locator
    where: str            # a heading path, a JSON path, a page: for people and agents
```

- A unit is a passage worth retrieving: a Markdown paragraph, list item or table cell; a JSON string leaf (with its scalars beside it); a CSV row; an SRG declaration; a transcription's block. They build on the claim units each format's parser already defines, so a unit is also something a citation can cover whole.
- **Stable by contract.** The same bytes in the same format always give the same units, under a versioned algorithm (`units.v1`). A host indexes each sha256 once, ever: a policy shared by a thousand cases is indexed once.
- **The key holds no content.** A host indexes `(sha256, locator)` with the unit's text and whatever else its retriever needs (embeddings, normalized or tokenized forms, scope). The locator is positional, so the key carries no document text.

**What a retriever returns**

```python
@dataclass(frozen=True)
class Retrieved:
    id: str               # the version's id: a source's sha256, or the version id keep was handed
    locator: Locator      # the unit's locator, as units gave it
    text: str             # the unit's text, as units gave it
    where: str            # as units gave it
    score: float | None = None
```

**How search uses it**

1. Bond's search tool calls `retrieve(query, scope, limit)`. The host searches its index however it likes (lexical, semantic or hybrid) and filters by scope, so search stays the host's access control.
2. Each unit becomes a hit by formatting alone: its handle is the id's prefix and the locator, as today. No fetch is needed.
3. **For an exact phrase, `bond.locate(retrieved, phrase) -> Locator | None` narrows the hit** to the phrase inside the unit, with the same matching today's search uses (forgiving case, whitespace and quote characters). It works on the unit's text and locator alone, so it reads nothing: the phrase's place in the text gives its place in the version. This is today's `search(within=…)`, and it gives lexical queries the same quote-sized handles as today.
4. **A unit that doesn't hold the phrase stays a whole-unit hit**, marked as not narrowed. That is what semantic and hybrid retrieval usually return: a passage that answers the question in other words. It is citable as a passage (a paraphrase of it), or the agent searches within it for words to quote.
5. **Support status is added for the top hits**, from the manifests of the versions they're in (one batch), so the agent can prefer evidence that rests on sources. A source's support is itself, so hits in sources need nothing fetched.

**Why search doesn't verify what it returns.** Bond's guarantee is enforced when a document is written: the write check fetches every cited version by id and confirms each span exists and each quote matches it exactly. Content is addressed by its sha256, so a unit's text can't change under its key. What an index can get wrong is only content the host has since deleted, or a unit it indexed badly, and a citation of either is refused with a message saying so. Checking at search time would fetch what the write fetches anyway, for every hit, including the ones no one cites.

**Without a retriever**, Bond's search computes the units of every document `Listing` gives (cached by sha256) and matches them in memory. That is today's search, rebuilt on units, and the folder host keeps it.

The agent tool `search` doesn't change shape: its hits have the same handles, passages and `where` as today.

### 4. Handles without enumeration

A handle names a version by a 12-hex prefix of its id. Today Bond resolves it by scanning every id it can see.

- A host with `PrefixLookup` answers from an index on ids (a range query on a sorted key, an S3 prefix listing, a table index).
- Without it, Bond scans the ids `Listing` gives, as today.
- A prefix that matches more than one id is refused, as today, and the agent is told to use more of the id. At 48 bits, a library of a million versions has about one chance in 560 of any two sharing a prefix.

### 5. Caching derived data

Everything Bond derives from bytes depends on the bytes alone: the parsed document, its normalized text (what search and quote checks compare against), its units. Bond keys them by sha256 and format, and they never go stale.

```python
class DerivedCache(Protocol):
    def get(self, key: str) -> bytes | None: ...
    def put(self, key: str, value: bytes) -> None: ...
```

- By default, an in-process cache shared by every engine in the process, bounded by size. Today's cache is per `Bond` instance, so a host that opens an engine per request starts cold every time.
- A host may back it with Redis, a disk or its object store, so units and normalized text are computed once across its fleet.
- Normalization is cached here, which removes the cost that dominates today's search.

### 6. Smaller changes that make hosts simpler

Each came up integrating Antelope, and each removes code every platform host would otherwise write:

- **Host data on plans.** `Tools.write(…, host_data=…)` carries values (an artifact type, a tenant) through the plan to `keep`, instead of through state the host sets aside before calling Bond.
- **A default producer.** `Tools(…, producer="antelope")` names the producer of the agent's assessments, so drafts don't repeat it.
- **Constant values.** `Policy(constant=["/artifact_type"])`: values the host's schema dictates count as accounted for, without an unsourced wrapper.
- **Drafts as JSON objects.** JSON drafts may be passed as parsed objects, as tool calls deliver them.
- **Citations as pointers.** `details.citations_as_pointers(version)` gives each citation's claim and supports as JSON Pointers with spans, in code points or UTF-16 code units. Hosts that show citations in their own UI stop converting positional paths themselves.
- **Tool specs not tied to MCP.** `bond.authoring.specs(tools)` gives each tool's name, description, JSON schema and function. MCP serves them as today, and a host with its own agent loop registers them instead of rewriting them.
- **One error for agents.** Everything an agent can act on (an unknown document or version, content the host no longer has) is raised as `ToolError`, so a host catches one type.
- **`Workspace.created_at` optional.** It's a label.

## What doesn't change

- Ids, manifests and their format, citation kinds, locators, policies and every check.
- What a host stores: bytes, and a manifest for each version Bond wrote.
- The agent tools' names and outcomes.
- The folder host's behaviour, through the fallbacks.

## How a platform host uses it

Antelope on its document platform, as an example:

- `contents` and `read` answer from an artifact table that records each artifact's sha256 at upload, and from the artifact store. `manifests` answers from Bond's records, indexed by version id.
- `Retriever` is the platform's search index (lexical and semantic) over units, filled when a document is parsed and transcribed, keyed by `(sha256, locator)` and filtered by scope. It returns each unit's text and `where` with it, as `units` gave them.
- `CitedBy` and `History` come from a projection the platform keeps of Bond's records.
- `Listing` is paged over the stem's artifacts and the libraries it links to.

A write then costs a batch of point reads for the versions it cites, and a search one index query (plus a batch of manifests for the support of its top hits), however large the library.

## Rollout

Each step leaves `main` working.

1. **Derived cache and normalization caching**, shared across engines. No interface change.
2. **Units and `locate`**, with today's search rebuilt on them as the fallback retriever. No interface change.
3. **The capability protocols**, detected on today's resolver, with the fallbacks above.
4. **The async, batched resolver**, with `bond.sync` for the folder host, the CLI and the MCP server. This is the breaking change: hosts move to the new methods, and `documents()` becomes `Listing`.
5. **The smaller changes** in section 6, each on its own.

Steps 1 and 2 help every host straight away; 3 and 4 are what a large host needs.

## Open questions

- **Units for long passages.** A paragraph can run to pages in some records. Should units have a maximum size, split at sentence boundaries, with the split part of `units.v1`?
- **Semantic hits and citation.** A semantic hit is a whole unit. Is citing a whole unit as a paraphrase enough, or should search also suggest the sentence in it that best matches the query?
- **Sync or async first.** Making the engine async touches every caller. Is a sync engine with batched reads, run in a worker thread by async hosts, enough for a first version?
- **Where units live.** Should Bond offer a reference `Retriever` over a SQL full-text index (SQLite FTS, Postgres `tsvector`), for hosts with a database and no search engine?
- **Scope in retrieval.** Is "the workspace and the ones it links to" enough, or do hosts need finer scope (a document type, a date range) passed through Bond's search tool?
