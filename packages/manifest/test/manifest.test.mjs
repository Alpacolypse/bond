import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import {
  jsonResolver, manifestHash, matchesDependency, ManifestError,
  readManifest, resolveCitations, utf16Range,
} from "../dist/index.js";

const fixture = name => JSON.parse(readFileSync(new URL(`../../../tests/fixtures/${name}.json`, import.meta.url)));
const example = fixture("manifest_v4");
const raw = Buffer.from(example.manifest_bytes);
const bytes = obj => Buffer.from(JSON.stringify(obj));
const error = code => e => e instanceof ManifestError && e.code === code;

test("the Python writer's exact bytes, digest, IDs, self and external references", async () => {
  const manifest = readManifest(raw);
  assert.deepEqual(manifest, example.manifest);
  assert.equal(await manifestHash(raw), example.manifest_hash);
  const [external, internal] = resolveCitations(manifest, "written-456");
  assert.deepEqual([external.id, internal.id], example.citation_ids);
  assert.deepEqual(internal.supports[0], { version: "written-456", pin: null, locator: external.claim });
  const { version, pin } = external.supports[0];
  assert.equal(version, "source-123");
  assert.deepEqual(pin, example.manifest.dependencies[version]);
  assert.equal(await matchesDependency(pin, "source", Buffer.from("alpha")), true);
  assert.equal(await matchesDependency(pin, "source", Buffer.from("beta")), false);
  assert.equal(await matchesDependency(pin, "derived", Buffer.from("alpha")), false);
  assert.equal(await matchesDependency({ kind: "derived", hash: example.manifest_hash }, "derived", raw), true);
  assert.throws(() => resolveCitations(manifest, version), error("malformed"));
});

test("identity includes ignored metadata and byte spelling", async () => {
  for (const input of [Buffer.concat([raw, Buffer.from("\n")]), bytes({ ...example.manifest, extension: 1 })]) {
    assert.deepEqual(readManifest(input), example.manifest);
    assert.notEqual(await manifestHash(input), example.manifest_hash);
  }
});

test("reject invalid encoding, duplicate keys, mistyped fields and inconsistent pins", () => {
  const mutate = (a, b) => Buffer.from(example.manifest_bytes.replace(a, b));
  for (const input of [
    Buffer.from([255]), Buffer.concat([Buffer.from([239,187,191]), raw]),
    mutate("{", '{"bond_manifest":4,'), mutate("{", '{"extension":{"a":0,"a":1},'),
    mutate("{", "{/*comment*/"), mutate(":4,", ":4.0,"), mutate(":0,", ":0.5,"),
    mutate(":0,", ":9007199254740993,"), mutate('"quote"', "false"),
    mutate('"source-123"', '"other"'), mutate('"source-123"', '"self"'),
    mutate(example.citation_ids[0], "bad"), bytes({ ...example.manifest, dependencies: {} }),
  ]) assert.throws(() => readManifest(input), error("malformed"));
  for (const version of [3, 5]) {
    assert.throws(() => readManifest(bytes({ bond_manifest: version })), error("unsupported_version"));
  }
  for (const name of ["quote", "source", "markdown"]) {
    assert.throws(() => readManifest(mutate(`"${name}"`, '"unknown"')), error("unsupported_feature"));
  }
});

test("opaque reference keys use own properties only", () => {
  const changed = Buffer.from(example.manifest_bytes.replaceAll("source-123", "__proto__"));
  const manifest = readManifest(changed);
  assert.equal(resolveCitations(manifest, "note")[0].supports[0].pin.kind, "source");
  assert.throws(() => readManifest(Buffer.from(example.manifest_bytes.replace("source-123", "constructor"))),
    error("malformed"));
});

for (const [status, locators] of Object.entries(fixture("manifest_v4_locators"))) {
  test(`shared v4 locator vectors (${status})`, () => {
    for (const locator of locators) {
      const data = structuredClone(example.manifest);
      data.citations[0].claim = locator;
      const read = () => readManifest(bytes(data)).citations[0].claim;
      if (status === "valid") assert.deepEqual(read(), locator);
      else assert.throws(read, error(status));
    }
  });
}

test("preserve encoded JSON order, escaped keys, and Unicode code-point bounds", () => {
  const resolve = jsonResolver('{"20":{"~/":["🍎🍐!"]},"1":false}');
  assert.deepEqual(resolve({ type: "json", path: [0, 0, 0], start: 1, end: 2 }),
    { pointer: "/20/~0~1/0", range: { start: 2, end: 4 } });
  assert.deepEqual(resolve({ type: "json", path: [1] }), { pointer: "/1" });
  assert.deepEqual(resolve({ type: "json", path: [] }), { pointer: "" });
  assert.deepEqual(utf16Range("x🍐!", { start: 1, end: 2 }), { start: 1, end: 3 });
  assert.throws(() => resolve({ type: "json", path: [2] }), error("invalid_target"));
  assert.throws(() => resolve({ type: "json", path: [1], start: 0, end: 1 }), error("invalid_target"));
  assert.throws(() => utf16Range("🍐", { start: 0, end: 2 }), error("invalid_target"));
  assert.throws(() => jsonResolver('{"a":1,"a":2}'), error("malformed"));
});
