import type { Node } from "jsonc-parser";
import { jsonTree, ManifestError, requireValid, type JsonLocator, type Span } from "./json.js";

export { jsonResolver, ManifestError, utf16Range, type JsonLocator, type Span } from "./json.js";

const formats = ["markdown", "json", "csv", "tsv", "srg", "pdf"] as const;
const kinds = [
  "transcription", "quote", "paraphrase", "unsourced", "source",
  "classification", "assessment", "description",
] as const;

export type Locator =
  | { type: "version" }
  | ({ type: "text" } & Span)
  | JsonLocator
  | ({ type: "csv"; row?: number; column?: number } & Partial<Span>)
  | { type: "pdf"; page: number; bbox: [number, number, number, number] };

export type Dependency = { kind: "source" | "derived"; hash: string };
export type Citation = {
  id: string;
  kind: typeof kinds[number];
  claim: Locator;
  supports: [string, Locator][];
};
export type Manifest = {
  bond_manifest: 4;
  format: typeof formats[number];
  content_hash: string;
  citations: Citation[];
  dependencies: Record<string, Dependency>;
};

type Input = Node | undefined;
function fields(node: Input): Record<string, Node> {
  requireValid(node?.type === "object", "Expected object");
  const result = Object.create(null);
  for (const property of node.children ?? []) {
    const [key, value] = property.children!;
    result[key!.value] = value;
  }
  return result;
}

function items(node: Input): Node[] {
  requireValid(node?.type === "array", "Expected array");
  return node.children ?? [];
}

function string(node: Input): string {
  requireValid(node?.type === "string", "Expected string");
  return node.value;
}

function choice<const T extends readonly string[]>(node: Input, values: T): T[number] {
  const value = string(node);
  if (!values.includes(value)) throw new ManifestError("unsupported_feature", "Unsupported enum value");
  return value as T[number];
}

function digest(node: Input): string {
  const value = string(node);
  requireValid(value.length === 64 && /^[a-f0-9]+$/.test(value), "Invalid digest");
  return value;
}

function decode(bytes: Uint8Array): string {
  try {
    return new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(bytes);
  } catch {
    throw new ManifestError("malformed", "Invalid UTF-8");
  }
}

/** Decode structure and direct pins. Keep the original bytes for identity. */
export function readManifest(bytes: Uint8Array): Manifest {
  const text = decode(bytes);
  const root = fields(jsonTree(text));
  function integer(node: Input): number {
    requireValid(node?.type === "number" && Number.isSafeInteger(node.value)
      && /^-?\d+$/.test(text.slice(node.offset, node.offset + node.length)), "Expected safe integer");
    return node.value;
  }
  if (integer(root.bond_manifest) !== 4) {
    throw new ManifestError("unsupported_version", "Expected Bond manifest v4");
  }

  function index(node: Input): number {
    const value = integer(node);
    requireValid(value >= 0, "Negative index");
    return value;
  }

  function locator(node: Input): Locator {
    const value = fields(node);
    const type = choice(value.type, ["text", "json", "csv", "pdf", "version"]);
    function keys(...allowed: string[]) {
      requireValid(Object.keys(value).every(k => k === "type" || allowed.includes(k)), "Unexpected locator field");
    }
    function span(): Span {
      const start = index(value.start), end = index(value.end);
      requireValid(end > start, "Invalid range");
      return { start, end };
    }
    const ranged = value.start !== undefined || value.end !== undefined;
    switch (type) {
      case "version":
        keys();
        return { type };
      case "text":
        keys("start", "end");
        return { type, ...span() };
      case "json":
        keys("path", "start", "end");
        return { type, path: items(value.path).map(index), ...(ranged && span()) };
      case "csv":
        keys("row", "column", "start", "end");
        requireValid(value.row || value.column, "Missing table position");
        requireValid(!ranged || (value.row && value.column), "Expected a cell");
        return {
          type,
          ...(value.row && { row: index(value.row) }),
          ...(value.column && { column: index(value.column) }),
          ...(ranged && span()),
        };
      case "pdf": {
        keys("page", "bbox");
        const box = items(value.bbox);
        requireValid(box.length === 4 && box.every(n => n.type === "number" && n.value >= 0 && n.value <= 1),
          "Invalid PDF box");
        const [x, y, right, bottom] = box.map(n => n.value);
        requireValid(x < right && y < bottom, "Empty PDF box");
        return { type, page: index(value.page), bbox: [x, y, right, bottom] };
      }
    }
  }

  const dependencies = Object.fromEntries(Object.entries(fields(root.dependencies)).map(([id, node]) => {
    requireValid(id && id !== "self", "Invalid external ID");
    const pin = fields(node);
    return [id, { kind: choice(pin.kind, ["source", "derived"]), hash: digest(pin.hash) }] as const;
  }));
  const external = new Set<string>();
  const citations = items(root.citations).map((node): Citation => {
    const c = fields(node);
    return {
      id: digest(c.id),
      kind: choice(c.kind, kinds),
      claim: locator(c.claim),
      supports: items(c.supports).map(pair => {
        const parts = items(pair);
        requireValid(parts.length === 2, "Expected support pair");
        const id = string(parts[0]);
        requireValid(id && (id === "self" || Object.hasOwn(dependencies, id)), "Missing dependency");
        if (id !== "self") external.add(id);
        return [id, locator(parts[1])];
      }),
    };
  });
  requireValid(external.size === Object.keys(dependencies).length, "Unused dependency");
  return { bond_manifest: 4, format: choice(root.format, formats),
    content_hash: digest(root.content_hash), citations, dependencies };
}

/** Preserve encoded order and bind self to the immutable owner ID supplied by the caller. */
export function resolveCitations(manifest: Manifest, owner: string) {
  requireValid(owner && owner !== "self" && !Object.hasOwn(manifest.dependencies, owner), "Invalid owner ID");
  return manifest.citations.map(({ supports, ...citation }) => ({
    ...citation,
    supports: supports.map(([id, locator]) => ({
      version: id === "self" ? owner : id,
      pin: id === "self" ? null : manifest.dependencies[id]!,
      locator,
    })),
  }));
}

/** Hash the exact uncompressed bytes, including any extensions. */
export async function manifestHash(bytes: Uint8Array): Promise<string> {
  const hash = await crypto.subtle.digest("SHA-256", new Uint8Array(bytes));
  return Array.from(new Uint8Array(hash), b => b.toString(16).padStart(2, "0")).join("");
}


/** Pass content bytes for a source or the original manifest bytes for a derived target. */
export async function matchesDependency(pin: Dependency, kind: Dependency["kind"], bytes: Uint8Array): Promise<boolean> {
  return pin.kind === kind && pin.hash === await manifestHash(bytes);
}
