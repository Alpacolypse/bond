# Bond manifest 4

The [standalone JSON Schema](manifest-v4.schema.json) describes the shape of a written version and works offline. The [test vector](../tests/fixtures/manifest_v4.json) fixes the exact bytes, digest, citation IDs and handle prefix for an example with external evidence and an internal reference.

## Schema layout

Edit [manifest-v4.schema.json](manifest-v4.schema.json) directly. It is the complete JSON Schema for v4. Its `$id` identifies the schema so a host can register a local copy and reference it offline; it is an address under the tag `manifest-v4`, which never moves. All references within the schema resolve to its own `$defs`. The schema file and its identifier do not participate in the manifest hash.

Each `Citation` selects a claim in the owning version and lists its evidence. Each external version used as evidence has a `DependencyPin`. The claim and each support use the same `Locator` union, but can address different formats.

For example, a Markdown claim can use a text range while its support selects a PDF region. The schema checks the shape of each locator independently. Bond checks format compatibility, range bounds and PDF box ordering against the addressed content.

## What a host keeps

Keep the original content bytes, the exact manifest bytes and a way to resolve the immutable version ID to both. A host can use the manifest digest as its version ID. Other opaque IDs work too. Reserve `self` for references within a write. IDs must be nonempty and should contain no user text. A reader needs the original IDs to resolve evidence after a transfer.

A source has no manifest. A derived version with no citations still has a manifest with an empty citation list and dependency map. Losing that record makes provenance unavailable. Keep approval, author, edit history, policy and names separately.

## Identity

All digests are lowercase hexadecimal SHA-256. Hash a source's exact bytes. For a written version, hash its exact uncompressed manifest bytes. A reader must use the bytes it received, even if it ignores an extension. Compression at rest is fine if decoding recovers those bytes exactly.

Writers produce UTF-8 JSON without a BOM, trailing newline or insignificant whitespace. Object keys sort by Unicode code point. Escape quotes, backslashes and ASCII controls as in Python's `json.dumps(ensure_ascii=False, sort_keys=True, separators=(",", ":"))`. Do not normalize Unicode. Write indices as decimal integers and PDF coordinates as finite binary64 floats using the Python JSON spelling (including `0.0` and `1.0`). A reader need not reproduce this spelling to check the manifest digest.

- `bond_manifest` is the integer 4. `format` describes the content. `content_hash` covers its original bytes.
- `citations` contains one entry per citation ID, sorted by ID. Each has a `kind`, a claim locator, and `supports`, an array of pairs of version ID and evidence locator. Sort the pairs by their canonical JSON. Use the literal `self` for the owning version.
- Compute each citation ID over the UTF-8 prefix `bond.citation.v4\n` (ending in a line feed) followed by canonical JSON of the object with just `kind`, `claim` and `supports`.
- `dependencies` has exactly one entry per distinct external support ID. Each contains a `kind` and `hash`. For `source`, pin the content. For `derived`, pin the manifest. Check both kind and digest during verification. A dependency ID grants no access by itself.

## Locators

Indices are zero-based. A range selects Unicode code points from `start` inclusive to `end` exclusive, with 0 ≤ start < end. A whole value has neither bound.

| Locator type | Target formats | Meaning |
| --- | --- | --- |
| `text` | Markdown, SRG | A range in decoded document text |
| `json` | JSON | Each index in `path` selects an array item or object member in the order encoded in the original bytes. An optional range selects part of a decoded string. |
| `csv` | CSV, TSV | A row, column or cell. Only a cell admits a range. |
| `pdf` | PDF | A page and a box [left, top, right, bottom] in [0, 1] measured from the top left, with positive width and height |
| `version` | All | The entire referenced version |

## Compatibility

V4 starts the compatibility contract. Earlier previews, including v3, are unsupported. A library release can keep writing the same format. Deploy readers before enabling a new writer. Future readers must retain decoders for published formats, dispatch separately for each dependency, and keep the original bytes for identity. No upgrade requires rewriting old manifests.

Only add ignorable metadata to open objects. Locator shapes are closed. New values of known enums require reader support. Changes to required structure, interpretation or identity rules require a new format number. Unknown versions and unknown features are distinct from malformed input. None of these implies an empty evidence list.

Reject duplicate JSON keys, invalid UTF-8 and malformed sections. Decoding checks structure. Use `verify_provenance` to check content, citation IDs, pins and rules against available evidence. A digest alone cannot establish authorship or whether an assertion is true.
