# Bond manifest reader

Read [v4 manifests](../../spec/manifest.md) in TypeScript. This package is private to the repository during development. Run `npm ci && npm test` here with Node 22 to build it and run the shared examples. The digest helpers use Web Crypto.

```ts
import { manifestHash, readManifest, resolveCitations } from "@bond/manifest";

const manifest = readManifest(bytes);
const digest = await manifestHash(bytes);
const citations = resolveCitations(manifest, versionId);
```

Supply the original uncompressed bytes and the immutable ID of the version they describe. The result retains manifest order. Each support has a concrete version ID, a locator, and the expected pin (null for a self-reference). The reader does no I/O. The caller chooses which versions can be read.

- Use `matchesDependency(pin, kind, bytes)` with the target's actual kind and its content bytes for a source or exact manifest bytes for a derived target. A missing target remains unresolved. Never substitute the latest version.
- Use `utf16Range(text, span)` to convert a code-point span for JavaScript string slicing. For a table cell, pass its decoded text.
- For JSON, create `const resolve = jsonResolver(originalJsonText)` once per document. Call `resolve(locator)` to get an RFC 6901 pointer and, when present, UTF-16 offsets within the decoded string value. Object positions follow encoded order, including numeric-looking keys.
- PDF boxes are normalized to the page with the origin at top left. CSV rows and columns and PDF pages are zero-based. A version locator selects the whole target.

`ManifestError.code` distinguishes `malformed`, `unsupported_version`, `unsupported_feature` and `invalid_target`. Positions must be safe JavaScript integers. Unknown metadata is ignored when decoding. Store the original bytes for identity.

This reader decodes structure and can check individual pins. Use Python's `verify_provenance` for content validation, citation IDs, policy and transitive checks.
