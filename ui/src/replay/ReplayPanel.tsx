// The replay of a recorded agent session, beside the graph: its tool calls as steps to walk through, the tokens
// each one spent next to an agent without Bond, and what each one sent and got back. Each step opens what it found or
// wrote in the drawer, and the graph shows only the versions written so far.

import { useEffect, useRef, useState, type ReactNode } from "react";
import type { Ref } from "../api/types";
import { clip } from "../nav/chips";
import { useNav } from "../nav/NavContext";
import { formatTokens, outcome, totalsAt, type Replay, type ReplayStep } from "./model";

const PLAY_MS = 2600;

/** `done` steps have run; the last of them is the one shown. */
export function ReplayPanel({
  replay,
  done,
  onDone,
  onClose,
}: {
  replay: Replay;
  done: number;
  onDone(done: number): void;
  onClose(): void;
}) {
  const nav = useNav();
  const steps = replay.steps;
  const [playing, setPlaying] = useState(false);
  const go = (n: number) => onDone(Math.max(0, Math.min(steps.length, n)));

  // Each step opens its focus in the drawer; back at the start, the drawer closes.
  const navigate = useRef(nav.navigate);
  navigate.current = nav.navigate;
  const close = useRef(nav.close);
  close.current = nav.close;
  useEffect(() => {
    const step = steps[done - 1];
    if (!step) return close.current();
    const ref = step.focus ? step.refs[step.focus] : undefined;
    if (ref) navigate.current(ref.version, ref.locator);
  }, [done, steps]);

  useEffect(() => {
    if (!playing) return;
    if (done >= steps.length) return setPlaying(false);
    const timer = setTimeout(() => onDone(done + 1), done === 0 ? 300 : PLAY_MS);
    return () => clearTimeout(timer);
  }, [playing, done, steps.length, onDone]);

  // Arrow keys step, space plays, Home starts over: for a talk, from a clicker.
  const keys = useRef((_: KeyboardEvent) => {});
  keys.current = (e) => {
    if (e.target instanceof HTMLElement && e.target.closest("input, textarea, select, [contenteditable]")) return;
    if (e.key === "ArrowRight" || e.key === "PageDown") go(done + 1);
    else if (e.key === "ArrowLeft" || e.key === "PageUp") go(done - 1);
    else if (e.key === " ") setPlaying((p) => !p);
    else if (e.key === "Home") go(0);
    else return;
    e.preventDefault();
  };
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => keys.current(e);
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const list = useRef<HTMLOListElement>(null);
  useEffect(() => {
    list.current?.querySelector(".replay-step.current")?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }, [done]);

  return (
    <aside className="replay" aria-label="Agent replay">
      <header className="replay-head">
        <div className="replay-title">
          <span>{replay.title}</span>
          <button type="button" className="link" onClick={onClose} title="Close the replay and show everything">
            ✕
          </button>
        </div>
        <Meter replay={replay} done={done} />
        <div className="replay-controls">
          <button type="button" onClick={() => go(0)} disabled={done === 0} title="Start over (Home)">
            ⏮
          </button>
          <button type="button" onClick={() => go(done - 1)} disabled={done === 0} title="Back a step (←)">
            ◀
          </button>
          <button type="button" className="play" onClick={() => setPlaying((p) => !p)}
            disabled={done >= steps.length && !playing} title="Play or pause (space)">
            {playing ? "❚❚ Pause" : "▶ Play"}
          </button>
          <button type="button" onClick={() => go(done + 1)} disabled={done >= steps.length} title="Next step (→)">
            ▶
          </button>
          <span className="muted">
            {done} / {steps.length}
          </span>
        </div>
      </header>
      <ol className="replay-steps" ref={list}>
        {steps.map((step, i) => (
          <Step key={i} n={i + 1} step={step} state={i + 1 < done ? "done" : i + 1 === done ? "current" : "todo"}
            onSelect={() => go(i + 1)} />
        ))}
      </ol>
    </aside>
  );
}

/** Tokens so far: through Bond, and by an agent that reads and rewrites whole files, on one scale. */
function Meter({ replay, done }: { replay: Replay; done: number }) {
  const now = totalsAt(replay, done);
  const end = totalsAt(replay, replay.steps.length);
  const scale = Math.max(end.bond, end.naive, 1);
  return (
    <div className="replay-meter" title={`Estimated at one token per ${replay.tokens_per} of JSON`}>
      <MeterRow label="Through Bond" value={now.bond} scale={scale} className="bond" />
      <MeterRow label="Read & rewrite" value={now.naive} scale={scale} className="naive" />
      <div className="replay-meter-note muted">
        tokens across the tool boundary, ≈ 1 per {replay.tokens_per}
      </div>
    </div>
  );
}

function MeterRow({ label, value, scale, className }: { label: string; value: number; scale: number; className: string }) {
  return (
    <div className={`replay-meter-row ${className}`}>
      <span className="replay-meter-label">{label}</span>
      <span className="replay-meter-track">
        <span className="replay-meter-bar" style={{ width: `${(100 * value) / scale}%` }} />
      </span>
      <span className="replay-meter-value">{formatTokens(value)}</span>
    </div>
  );
}

function Step({
  n,
  step,
  state,
  onSelect,
}: {
  n: number;
  step: ReplayStep;
  state: "done" | "current" | "todo";
  onSelect(): void;
}) {
  const o = outcome(step);
  return (
    <li className={`replay-step ${state}`}>
      <button type="button" className="replay-step-head" onClick={onSelect}>
        <span className="replay-step-n">{n}</span>
        <span className="replay-step-text">
          <code className="replay-tool">{step.tool}</code>
          <span className="replay-say">{step.say}</span>
        </span>
        {state !== "todo" && <span className={`replay-outcome ${o.tone}`}>{o.label}</span>}
      </button>
      {state === "current" && (
        <div className="replay-detail">
          <Cost step={step} />
          <Detail step={step} />
        </div>
      )}
    </li>
  );
}

function Cost({ step }: { step: ReplayStep }) {
  const bond = step.tokens.sent + step.tokens.received;
  return (
    <div className="replay-cost">
      <div>
        <b className="bond">{formatTokens(bond)}</b> through Bond: {formatTokens(step.tokens.sent)} sent,{" "}
        {formatTokens(step.tokens.received)} back
      </div>
      <div>
        <b className="naive">{formatTokens(step.naive.tokens)}</b> without Bond: {step.naive.what}
      </div>
    </div>
  );
}

type Args = { phrases?: string[]; draft?: unknown; edits?: { old: string; new: string }[]; citation_handle?: string };
type Match = { citation_handle: string; text: string; document_names: string[]; source_chain_status: string };
type Span = { citation_handle: string; text: string | null; document_names: string[]; location_label: string };
type Written = { status: string; issues?: string[]; version_handle?: string };

/** What the step sent and got back, in the shape each tool has. */
function Detail({ step }: { step: ReplayStep }) {
  const args = step.arguments as Args;
  switch (step.tool) {
    case "search_text": {
      const matches = step.result as Match[];
      return (
        <>
          <Label>Phrases sent</Label>
          <ul className="replay-phrases">
            {(args.phrases ?? []).map((p) => (
              <li key={p}>“{clip(p, 90)}”</li>
            ))}
          </ul>
          <Label>Handles back</Label>
          <Refs step={step} items={matches.map((m) => ({
            handle: m.citation_handle,
            title: m.document_names[0] ?? "",
            text: m.text,
            note: m.source_chain_status,
          }))} />
        </>
      );
    }
    case "write_document":
    case "edit_document": {
      const r = step.result as Written;
      return (
        <>
          {step.tool === "edit_document" ? (
            <>
              <Label>Edit sent (the rest of the document, and its citations, stay as they are)</Label>
              {(args.edits ?? []).map((e, i) => (
                <div className="replay-edit" key={i}>
                  <Markup className="del" text={e.old} />
                  <Markup className="ins" text={e.new} />
                </div>
              ))}
            </>
          ) : (
            <>
              <Label>Draft sent, with its citations written in</Label>
              <Markup className="replay-draft"
                text={typeof args.draft === "string" ? args.draft : JSON.stringify(args.draft, null, 2)} />
            </>
          )}
          {r.status === "refused" ? (
            <>
              <Label>Refused: nothing was saved</Label>
              <ul className="replay-issues">
                {(r.issues ?? []).map((issue) => (
                  <li key={issue}>{issue}</li>
                ))}
              </ul>
            </>
          ) : (
            <Label>
              Written as <code>{r.version_handle}</code>
            </Label>
          )}
        </>
      );
    }
    case "trace_provenance": {
      const r = step.result as { status: string; spans: Span[] };
      return (
        <>
          <Label>
            Traced <code>{args.citation_handle}</code>: {r.status}
          </Label>
          <Refs step={step} items={r.spans.map((s) => ({
            handle: s.citation_handle,
            title: s.document_names[0] ?? "",
            text: s.text ?? s.location_label,
            note: null,
          }))} />
        </>
      );
    }
    default:
      return <pre className="replay-draft">{clip(JSON.stringify(step.result), 600)}</pre>;
  }
}

type RefItem = { handle: string; title: string; text: string; note: string | null };

/** Handles a step gave back, each opening the span it names. */
function Refs({ step, items }: { step: ReplayStep; items: RefItem[] }) {
  const nav = useNav();
  const open = (ref: Ref | undefined) => ref && nav.navigate(ref.version, ref.locator);
  return (
    <ul className="replay-refs">
      {items.map((item, i) => (
        <li key={`${item.handle}-${i}`}>
          <button type="button" onClick={() => open(step.refs[item.handle])}
            className={item.handle === step.focus ? "on" : undefined} title={item.handle}>
            <span className="replay-ref-doc">{item.title}</span>
            <span className="replay-ref-text">{clip(item.text, 110)}</span>
            {item.note && <span className={`replay-ref-note ${item.note}`}>{item.note}</span>}
          </button>
        </li>
      ))}
    </ul>
  );
}

/** Text with Bond's citation markup set apart, so the tags read as structure around the words. */
function Markup({ text, className }: { text: string; className: string }) {
  const parts = text.split(/(<\/?bond:[^>]*>|"\$bond":\s*\{[^}]*\{[^}]*\}\s*\})/g);
  return (
    <pre className={className}>
      {parts.map((p, i) => (i % 2 === 1 ? <span key={i} className="replay-tag">{p}</span> : p))}
    </pre>
  );
}

function Label({ children }: { children: ReactNode }) {
  return <div className="replay-label">{children}</div>;
}
