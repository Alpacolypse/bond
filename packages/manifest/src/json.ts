import { parseTree, type Node, type ParseError } from "jsonc-parser";

export class ManifestError extends Error {
  constructor(
    readonly code: "malformed" | "unsupported_version" | "unsupported_feature" | "invalid_target",
    message: string,
  ) {
    super(message);
    this.name = "ManifestError";
  }
}

export function requireValid(condition: unknown, message: string): asserts condition {
  if (!condition) throw new ManifestError("malformed", message);
}

// Preserve encoded order (including integer-like keys) and reject repeated keys
// before a JS object could collapse them. Count containers as in the Python reader.
function checkTree(node: Node, depth = 0): void {
  if (node.type !== "object" && node.type !== "array") return;
  requireValid(depth < 200, "JSON nesting too deep");
  const keys = new Set<string>();
  for (const child of node.children ?? []) {
    if (child.type === "property") {
      const [key, value] = child.children!;
      requireValid(!keys.has(key!.value), "Duplicate JSON key");
      keys.add(key!.value);
      checkTree(value!, depth + 1);
    } else {
      checkTree(child, depth + 1);
    }
  }
}

export function jsonTree(text: string): Node {
  try {
    const errors: ParseError[] = [];
    const root = parseTree(text, errors, { disallowComments: true, allowTrailingComma: false });
    requireValid(root && !errors.length, "Invalid JSON");
    checkTree(root);
    return root;
  } catch (error) {
    if (error instanceof ManifestError) throw error;
    throw new ManifestError("malformed", "Invalid JSON");
  }
}

export type Span = { start: number; end: number };
export type JsonLocator = { type: "json"; path: number[] } & Partial<Span>;

function inBounds(condition: unknown): asserts condition {
  if (!condition) throw new ManifestError("invalid_target", "Locator is outside its target");
}

/** Translate Unicode code-point bounds to JS string offsets. */
export function utf16Range(text: string, { start, end }: Span): Span {
  inBounds(Number.isSafeInteger(start) && Number.isSafeInteger(end) && start >= 0 && end > start);
  let offset = 0, index = 0, left = 0;
  for (const point of text) {
    if (index === start) left = offset;
    offset += point.length;
    if (++index === end) return { start: left, end: offset };
  }
  throw new ManifestError("invalid_target", "Range exceeds text");
}

/** Parse the original JSON once. Range offsets refer to the decoded string value. */
export function jsonResolver(text: string) {
  const root = jsonTree(text);
  return ({ path, start, end }: JsonLocator) => {
    let node = root;
    let pointer = "";
    for (const index of path) {
      inBounds(Number.isSafeInteger(index) && index >= 0);
      const child: Node | undefined = node.children?.[index];
      inBounds(child);
      if (child.type === "property") {
        const key: string = child.children![0]!.value;
        pointer += "/" + key.replaceAll("~", "~0").replaceAll("/", "~1");
        node = child.children![1]!;
      } else {
        pointer += "/" + index;
        node = child;
      }
    }
    if (start === undefined && end === undefined) return { pointer };
    inBounds(node.type === "string" && start !== undefined && end !== undefined);
    return { pointer, range: utf16Range(node.value, { start, end }) };
  };
}
