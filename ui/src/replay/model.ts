// A recorded agent session (examples/agent_session.py, served by `bond view --replay`), and the pure questions the
// replay asks of it: which versions exist after a step, the graph as it stood then, and the tokens spent so far.

import type { Backend } from "../api/client";
import type { Graph, Ref } from "../api/types";

export const REPLAY_FORMAT = "bond.replay/1";

/** One tool call: what the agent sent, what Bond returned, and what it cost next to an agent without Bond. */
export type ReplayStep = {
  tool: string;
  /** What the agent is doing, in a line. */
  say: string;
  arguments: Record<string, unknown>;
  result: unknown;
  /** Estimated tokens of the arguments sent and the result received. */
  tokens: { sent: number; received: number };
  /** The same step for an agent that reads and writes whole files and cites nothing. */
  naive: { tokens: number; what: string };
  /** The versions this call wrote, by full id. */
  created: string[];
  /** Every handle the result gives, as the ref it names. */
  refs: Record<string, Ref>;
  /** The handle the drawer opens at this step, if any. */
  focus: string | null;
  /** After a write, the graph as it stood: by the end the host may no longer hold what this step wrote. */
  graph: Graph | null;
};

export type Replay = {
  format: typeof REPLAY_FORMAT;
  workspace: string;
  title: string;
  /** How a token was estimated, e.g. "4 characters". */
  tokens_per: string;
  steps: ReplayStep[];
  /** What the viewer read of each version the session wrote, by API route, as it was when written. */
  snapshots: Record<string, unknown>;
};

/** The replay in `value`, or null if it isn't one this viewer reads. */
export function asReplay(value: unknown): Replay | null {
  if (typeof value !== "object" || value === null) return null;
  const r = value as Partial<Replay>;
  return r.format === REPLAY_FORMAT && typeof r.workspace === "string" && Array.isArray(r.steps) ? (r as Replay) : null;
}

/**
 * The graph as it stood after the first `done` steps: as recorded after the last write among them, or before any, the
 * graph now without what the session wrote (the sources, and whatever the session didn't write, were there from the
 * start).
 */
export function graphAt(graph: Graph, replay: Replay, done: number): Graph {
  const recorded = replay.steps.slice(0, done).findLast((s) => s.graph !== null)?.graph;
  if (recorded) return recorded;
  const written = new Set(replay.steps.flatMap((s) => s.created));
  if (written.size === 0) return graph;
  return {
    nodes: graph.nodes.filter((n) => !written.has(n.version)),
    edges: graph.edges.filter((e) => !written.has(e.from) && !written.has(e.to)),
  };
}

/**
 * `backend`, answering from the replay's snapshots for the versions the session wrote: a host that keeps no old
 * versions (a folder) no longer holds the ones an edit replaced.
 */
export function replayBackend(backend: Backend, replay: Replay): Backend {
  const snapshots = replay.snapshots ?? {};
  return {
    ...backend,
    getJson: async (url) => {
      const route = url.split("?")[0] ?? url;
      return Object.hasOwn(snapshots, route) ? snapshots[route] : backend.getJson(url);
    },
  };
}

export type Totals = { bond: number; naive: number };

/** Tokens spent in the first `done` steps: through Bond (sent and received), and by the agent without it. */
export function totalsAt(replay: Replay, done: number): Totals {
  let bond = 0;
  let naive = 0;
  for (const s of replay.steps.slice(0, done)) {
    bond += s.tokens.sent + s.tokens.received;
    naive += s.naive.tokens;
  }
  return { bond, naive };
}

export type Outcome = { label: string; tone: "ok" | "refused" | "neutral" };

/** A step's result in a few words. */
export function outcome(step: ReplayStep): Outcome {
  const r = step.result as Record<string, unknown> | unknown[] | null;
  if (Array.isArray(r)) {
    const noun = step.tool === "list_documents" ? "document" : "match";
    return { label: `${r.length} ${noun}${r.length === 1 ? "" : noun === "match" ? "es" : "s"}`, tone: "neutral" };
  }
  if (r && typeof r === "object") {
    if (r.status === "refused") {
      const n = Array.isArray(r.issues) ? r.issues.length : 0;
      return { label: `refused: ${n} issue${n === 1 ? "" : "s"}`, tone: "refused" };
    }
    if (r.status === "written") return { label: "written", tone: "ok" };
    if (step.tool === "trace_provenance") {
      const spans = Array.isArray(r.spans) ? r.spans.length : 0;
      return { label: `${String(r.status)} · ${spans} spans`, tone: r.status === "supported" ? "ok" : "refused" };
    }
  }
  return { label: "done", tone: "neutral" };
}

/** A token count as people read it: 940, 1.2k, 12k. */
export function formatTokens(n: number): string {
  if (n < 1000) return String(n);
  return n < 10_000 ? `${(n / 1000).toFixed(1)}k` : `${Math.round(n / 1000)}k`;
}
