import type { Job } from "../types";

export interface StatusLine {
  tone: "idle" | "run" | "done" | "fail";
  text: string;
  progress: number | null; // 0..1, or null for an indeterminate bar
}

const BUSY_TEXT: Record<string, string> = { continue: "Starting…", export: "Exporting…", start: "Starting…", upload: "Uploading…" };

const STEP_TEXT: Record<string, string> = {
  preprocess: "Preparing the video",
  plan: "Planning sounds",
  validate_plan: "Checking the plan",
  ground: "Locating sound sources",
  separate: "Separating",
  generate: "Generating",
  judge: "Checking quality",
  score: "Scoring",
  residual: "Computing the rest of the audio",
  render: "Rendering",
};

// These steps run once per source, so the bar can fill as sources finish.
const PER_SOURCE = new Set(["separate", "generate", "judge", "score"]);

const stepKey = (key: string) => key.split(":")[0];

export function statusLine(job: Job | null, busy: string | null): StatusLine {
  if (busy && BUSY_TEXT[busy]) return { tone: "run", text: BUSY_TEXT[busy], progress: null };
  if (!job) return busy ? { tone: "run", text: "Working…", progress: null } : { tone: "idle", text: "Open a video to start.", progress: null };
  // A change in progress reports the step that runs, whatever the job state says.
  if (!busy) {
    if (job.state === "new") return { tone: "idle", text: "Choose Separate or Generate to start.", progress: null };
    if (job.state === "review") return { tone: "idle", text: "Review the plan, then continue.", progress: null };
    if (job.state === "failed") return { tone: "fail", text: job.error || "Something went wrong. Try again.", progress: null };
  }
  const tracks = job.sources.filter((s) => s.status !== "skipped").length;
  if (job.state === "ready" && !busy) {
    if (tracks === 0) return { tone: "done", text: "Done. No sound sources found.", progress: null };
    return { tone: "done", text: `Done. ${tracks} ${tracks === 1 ? "track" : "tracks"} ready to play.`, progress: null };
  }
  const running = job.steps.find((s) => s.status === "running");
  if (!running) return { tone: "run", text: "Working…", progress: null };
  const key = stepKey(running.key);
  const verb = STEP_TEXT[key] ?? "Working";
  if (PER_SOURCE.has(key)) {
    const group = job.steps.filter((s) => stepKey(s.key) === key);
    const done = group.filter((s) => s.status !== "running" && s.status !== "pending").length;
    const total = Math.max(tracks, group.length);
    // No "2 of 7": a change redoes only some sources, so an index or fraction would mislead.
    return { tone: "run", text: verb, progress: busy ? null : done / total };
  }
  return { tone: "run", text: running.round > 1 ? `${verb} (round ${running.round})` : verb, progress: null };
}
