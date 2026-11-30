import { useState } from "react";
import { continueJob, savePlan, type ReviewedSource } from "../api";
import { ELEVENLABS_LABEL, METHOD_LABEL, NEW_TRACK_KINDS } from "../lib/newTrack";
import type { Job, Method, SourceKind, Span } from "../types";
import Icon from "./Icon";

interface ReviewPanelProps {
  job: Job;
  busy: string | null;
  time: number; // playhead, where a new span starts
  run: <T>(label: string, fn: () => Promise<T>) => Promise<T | undefined>;
  receive: (job: Job) => void;
  onSeek: (time: number) => void;
}

const round = (t: number) => Math.round(t * 10) / 10;
const methodOf = (s: ReviewedSource): Method | "elevenlabs" =>
  s.origin === "separated" ? "separate" : s.generator === "elevenlabs" ? "elevenlabs" : "generate";

// What is wrong with the draft, or null when it can run. Mirrors the server's checks.
export function reviewProblem(draft: ReviewedSource[], duration: number): string | null {
  if (draft.length === 0) return "Keep at least one source.";
  const names = draft.map((s) => s.plan.name.trim());
  if (names.some((n) => !n)) return "Every source needs a name.";
  if (new Set(names).size !== names.length) return "Source names must be unique.";
  for (const s of draft) {
    if (!s.plan.description.trim()) return `${s.plan.name}: add a description.`;
    if (s.plan.kind === "dialogue" && s.origin === "generated") return `${s.plan.name}: speech is not generated.`;
    for (const span of s.plan.spans) {
      if (!(span.start >= 0 && span.end > span.start)) return `${s.plan.name}: each span needs start < end.`;
      if (span.end > duration + 1e-6) return `${s.plan.name}: a span runs past the end of the video.`;
    }
  }
  return null;
}

// The planner's sources, editable before separation: name, kind, method, prompt and spans.
export default function ReviewPanel({ job, busy, time, run, receive, onSeek }: ReviewPanelProps) {
  const [draft, setDraft] = useState<ReviewedSource[]>(() =>
    job.sources.map((s) => ({ id: s.id, origin: job.silent ? "generated" : s.origin, generator: s.generator ?? "internal", plan: { ...s.plan, spans: s.plan.spans.map((sp) => ({ ...sp })) } })),
  );
  const [error, setError] = useState<string | null>(null);
  const problem = reviewProblem(draft, job.duration);

  const update = (index: number, change: (s: ReviewedSource) => ReviewedSource) => setDraft((d) => d.map((s, i) => (i === index ? change(s) : s)));
  const setPlan = (index: number, plan: Partial<ReviewedSource["plan"]>) => update(index, (s) => ({ ...s, plan: { ...s.plan, ...plan } }));
  const setSpan = (index: number, at: number, span: Partial<Span>) =>
    update(index, (s) => ({ ...s, plan: { ...s.plan, spans: s.plan.spans.map((sp, j) => (j === at ? { ...sp, ...span } : sp)) } }));
  const addSpan = (index: number) => {
    const start = round(Math.min(Math.max(time, 0), Math.max(job.duration - 0.1, 0)));
    update(index, (s) => ({ ...s, plan: { ...s.plan, spans: [...s.plan.spans, { start, end: round(Math.min(start + 1, job.duration)) }] } }));
  };
  const addSource = () =>
    setDraft((d) => [
      ...d,
      { origin: job.silent ? "generated" : "separated", plan: { name: `source_${d.length + 1}`, kind: "sfx", description: "", spans: [], visual_hint: null } },
    ]);

  const submit = () => {
    setError(null);
    void run("continue", async () => {
      await savePlan(job.id, draft);
      return continueJob(job.id);
    })
      .then((next) => next && receive(next))
      .catch((e) => setError(e instanceof Error ? e.message : String(e)));
  };

  return (
    <section className="side-group" aria-label="Review plan">
      <h2>Review plan</h2>
      <div className="detail review">
        <p className="hint">Edit the sources the planner found, then continue. Prompts go to the separation or generation model as written.</p>
        {job.plan_issues.length > 0 ? (
          <ul className="plan-issues">
            {job.plan_issues.map((issue, i) => (
              <li key={i}>{issue.source_name && !issue.message.startsWith(issue.source_name) ? `${issue.source_name}: ${issue.message}` : issue.message}</li>
            ))}
          </ul>
        ) : null}
        <ul className="review-list">
          {draft.map((s, index) => (
            <li className="review-item" key={s.id ?? `new-${index}`}>
              <div className="review-row">
                <label>
                  Name
                  <input value={s.plan.name} onChange={(e) => setPlan(index, { name: e.target.value })} />
                </label>
                <label>
                  Kind
                  <select value={s.plan.kind} onChange={(e) => setPlan(index, { kind: e.target.value as SourceKind })}>
                    {NEW_TRACK_KINDS.map((k) => (
                      <option key={k} value={k}>
                        {k}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  Method
                  <select
                    value={methodOf(s)}
                    onChange={(e) =>
                      update(index, (x) => ({
                        ...x,
                        origin: e.target.value === "separate" ? "separated" : "generated",
                        generator: e.target.value === "elevenlabs" ? "elevenlabs" : "internal",
                      }))
                    }
                  >
                    <option value="separate" disabled={job.silent}>
                      {METHOD_LABEL.separate}
                    </option>
                    <option value="generate" disabled={s.plan.kind === "dialogue"}>
                      {METHOD_LABEL.generate}
                    </option>
                    <option value="elevenlabs" disabled={s.plan.kind === "dialogue"}>
                      {ELEVENLABS_LABEL}
                    </option>
                  </select>
                </label>
              </div>
              <label>
                Prompt
                <textarea rows={2} value={s.plan.description} onChange={(e) => setPlan(index, { description: e.target.value })} />
              </label>
              <div className="review-spans">
                <span>Spans (s)</span>
                {s.plan.spans.length === 0 ? <p className="hint">No spans: the whole clip is used.</p> : null}
                <ul>
                  {s.plan.spans.map((span, at) => (
                    <li key={at}>
                      <input aria-label="Start" max={job.duration} min={0} step={0.1} type="number" value={span.start} onChange={(e) => setSpan(index, at, { start: Number(e.target.value) })} />
                      <span>–</span>
                      <input aria-label="End" max={job.duration} min={0} step={0.1} type="number" value={span.end} onChange={(e) => setSpan(index, at, { end: Number(e.target.value) })} />
                      <button className="btn sm" onClick={() => onSeek(span.start)} type="button">
                        Play from
                      </button>
                      <button className="btn sm" onClick={() => update(index, (x) => ({ ...x, plan: { ...x.plan, spans: x.plan.spans.filter((_, j) => j !== at) } }))} type="button">
                        Remove
                      </button>
                    </li>
                  ))}
                </ul>
                <button className="btn sm" onClick={() => addSpan(index)} type="button">
                  Add span at playhead
                </button>
              </div>
              <button className="btn sm" onClick={() => setDraft((d) => d.filter((_, i) => i !== index))} type="button">
                Remove source
              </button>
            </li>
          ))}
        </ul>
        <button className="btn" onClick={addSource} type="button">
          Add source
        </button>
        {error ? (
          <div className="err" role="alert">
            <Icon name="x" />
            <div>{error}</div>
          </div>
        ) : null}
        {problem ? (
          <p className="reason">
            <Icon name="info" />
            {problem}
          </p>
        ) : null}
        <div className="actions">
          <button className="btn primary" disabled={problem !== null || busy !== null} onClick={submit} type="button">
            {job.method === "generate" || job.silent ? "Continue to generation" : "Continue to separation"}
          </button>
        </div>
      </div>
    </section>
  );
}
