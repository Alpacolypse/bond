import { describe, expect, it } from "vitest";
import { makeEdge, makeNode } from "../testing/fixtures";
import { asReplay, formatTokens, graphAt, outcome, replayBackend, totalsAt, type Replay, type ReplayStep } from "./model";

const step = (over: Partial<ReplayStep> = {}): ReplayStep => ({
  tool: "search_text",
  say: "",
  arguments: {},
  result: [],
  tokens: { sent: 10, received: 20 },
  naive: { tokens: 100, what: "reads it in full" },
  created: [],
  refs: {},
  focus: null,
  graph: null,
  ...over,
});

const replay = (steps: ReplayStep[]): Replay => ({
  format: "bond.replay/1",
  workspace: "case-002",
  title: "t",
  tokens_per: "4 characters",
  steps,
  snapshots: {},
});

describe("asReplay", () => {
  it("reads a replay and refuses anything else", () => {
    expect(asReplay(replay([]))?.workspace).toBe("case-002");
    expect(asReplay({ format: "other", workspace: "w", steps: [] })).toBeNull();
    expect(asReplay(null)).toBeNull();
    expect(asReplay("bond.replay/1")).toBeNull();
  });
});

describe("graphAt", () => {
  // A source, a review written at step 2 and edited at step 3 (the host then lists only the edit), and a decision
  // citing the edit at step 4. The graph now holds only the edit.
  const graphOf = (versions: string[], edges: [string, string][]) => ({
    nodes: versions.map((v) => makeNode(v)),
    edges: edges.map(([a, b]) => makeEdge(a, b)),
  });
  const now = graphOf(["fax", "review2", "decision"], [["review2", "fax"], ["decision", "review2"]]);
  const r = replay([
    step(),
    step({ tool: "write_document", created: ["review1"], graph: graphOf(["fax", "review1"], [["review1", "fax"]]) }),
    step(),
    step({ tool: "edit_document", created: ["review2"], graph: graphOf(["fax", "review2"], [["review2", "fax"]]) }),
    step({ tool: "write_document", created: ["decision"], graph: now }),
  ]);
  const shown = (done: number) => {
    const g = graphAt(now, r, done);
    return [g.nodes.map((n) => n.version), g.edges.map((e) => `${e.from}>${e.to}`)];
  };

  it("starts with only what the session didn't write", () => {
    expect(shown(0)).toEqual([["fax"], []]);
    expect(shown(1)).toEqual([["fax"], []]);
  });

  it("shows the graph recorded after the last write so far, with versions the host no longer holds", () => {
    expect(shown(2)).toEqual([["fax", "review1"], ["review1>fax"]]);
    expect(shown(3)).toEqual([["fax", "review1"], ["review1>fax"]]);
    expect(shown(4)).toEqual([["fax", "review2"], ["review2>fax"]]);
    expect(graphAt(now, r, 5)).toBe(now);
  });
});

describe("replayBackend", () => {
  it("answers snapshot routes from the replay and passes the rest on", async () => {
    const asked: string[] = [];
    const backend = {
      getJson: async (url: string) => {
        asked.push(url);
        return "live";
      },
      blobUrl: async (v: string) => v,
    };
    const r = { ...replay([]), snapshots: { "/api/versions/old": { version: "old" } } };
    const b = replayBackend(backend, r);
    expect(await b.getJson("/api/versions/old?workspace=case-002")).toEqual({ version: "old" });
    expect(await b.getJson("/api/versions/new")).toBe("live");
    expect(asked).toEqual(["/api/versions/new"]);
  });
});

describe("totalsAt", () => {
  it("sums both sides over the steps done", () => {
    const r = replay([step(), step({ tokens: { sent: 5, received: 5 }, naive: { tokens: 0, what: "" } })]);
    expect(totalsAt(r, 0)).toEqual({ bond: 0, naive: 0 });
    expect(totalsAt(r, 1)).toEqual({ bond: 30, naive: 100 });
    expect(totalsAt(r, 2)).toEqual({ bond: 40, naive: 100 });
  });
});

describe("outcome", () => {
  it("says what each kind of result was", () => {
    expect(outcome(step({ result: [1, 2] })).label).toBe("2 matches");
    expect(outcome(step({ result: [1] })).label).toBe("1 match");
    expect(outcome(step({ tool: "list_documents", result: [1, 2] })).label).toBe("2 documents");
    expect(outcome(step({ result: { status: "refused", issues: ["x"] } }))).toEqual({
      label: "refused: 1 issue",
      tone: "refused",
    });
    expect(outcome(step({ result: { status: "written" } })).tone).toBe("ok");
    expect(outcome(step({ tool: "trace_provenance", result: { status: "supported", spans: [1, 2, 3] } }))).toEqual({
      label: "supported · 3 spans",
      tone: "ok",
    });
  });
});

describe("formatTokens", () => {
  it("shortens thousands", () => {
    expect([formatTokens(940), formatTokens(1234), formatTokens(12_345)]).toEqual(["940", "1.2k", "12k"]);
  });
});
