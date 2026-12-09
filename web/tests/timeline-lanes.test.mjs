import assert from "node:assert/strict";
import test from "node:test";
import { job, plan, source, ssr } from "./helpers.mjs";
import { fakeEngine, laneOf, render, timelineProps } from "./timeline-helpers.mjs";

async function load(context) {
  const server = await ssr(context);
  return [(await server.ssrLoadModule("/src/components/Timeline.tsx")).default, (await server.ssrLoadModule("/src/lib/adapter.ts")).jobToView];
}
const twoSpans = [{ start: 0, end: 1 }, { start: 2, end: 3 }];

test("generated lanes have editable spans too, so they can be trimmed", async (context) => {
  const [Timeline, jobToView] = await load(context);
  const view = jobToView(
    job({
      sources: [
        source("s1", { plan: plan("dog", twoSpans) }),
        source("s2", { plan: plan("dog (generated)", twoSpans), origin: "generated", replaces: "s1" }),
      ],
    }),
  );
  const html = render(Timeline, timelineProps(view));
  const separated = laneOf(html, "s1");
  const generated = laneOf(html, "s2");
  assert.equal((separated.match(/ev-handle-left/g) ?? []).length, 2);
  assert.equal((generated.match(/ev-handle-left/g) ?? []).length, 2);
});

test("a silent video has no residual lane and editable spans", async (context) => {
  const [Timeline, jobToView] = await load(context);
  const view = jobToView(
    job({
      silent: true,
      residual: { path: null, keep: true, gain: 1 },
      sources: [source("s1", { origin: "generated", plan: plan("rain", twoSpans) })],
    }),
  );
  const html = render(Timeline, timelineProps(view));
  assert.doesNotMatch(html, /Rest of the original audio/);
  assert.match(html, /ev-handle/);
});

test("a failed source shows Failed, no waveform and a disabled Play", async (context) => {
  const [Timeline, jobToView] = await load(context);
  const steps = [{ key: "separate:s2", status: "failed", round: 0, max_rounds: 0, message: "tools server unreachable" }];
  const view = jobToView(
    job({
      steps,
      sources: [source("s1", { plan: plan("ok one") }), source("s2", { plan: plan("bad one"), status: "failed", track_path: null })],
    }),
  );
  const html = render(Timeline, timelineProps(view, { engine: fakeEngine }));
  const ok = laneOf(html, "s1");
  const bad = laneOf(html, "s2");
  assert.match(ok, /<polygon/);
  assert.doesNotMatch(bad, /<polygon/);
  assert.match(bad, /Failed/);
  assert.match(bad, /tools server unreachable/);
  assert.match(bad, /<button[^>]*aria-label="Play bad one"[^>]*disabled=""|<button[^>]*disabled=""[^>]*aria-label="Play bad one"/);
  assert.doesNotMatch(ok, /aria-label="Play ok one"[^>]*disabled/);
});

test("edits are disabled while a command runs, but listening is not", async (context) => {
  const [Timeline, jobToView] = await load(context);
  const view = jobToView(job({ sources: [source("s1", { plan: plan("dog", twoSpans) })] }));
  const html = render(Timeline, timelineProps(view, { disabled: "Another change is still running." }));
  const tag = (label) => html.match(new RegExp(`<[a-z]+[^>]*aria-label="${label}"[^>]*>`))?.[0] ?? "";
  assert.match(tag("dog volume"), /disabled=""/);
  assert.match(tag("Include dog in the mix"), /disabled=""/);
  assert.doesNotMatch(tag("Play dog"), /disabled/);
  assert.doesNotMatch(tag("Solo dog"), /disabled/);
  assert.doesNotMatch(html, /ev-handle/);
});

test("the playhead and ruler follow the time in seconds", async (context) => {
  const [Timeline, jobToView] = await load(context);
  const view = jobToView(job({ duration: 10, sources: [source("s1")] }));
  assert.match(render(Timeline, timelineProps(view, { time: 2.5 })), /class="playhead" style="left:25%"/);
  assert.match(render(Timeline, timelineProps(view)), /0 s/);
});

test("the all-tracks button turns everything off while anything plays, else on", async (context) => {
  const [Timeline, jobToView] = await load(context);
  const playing = jobToView(job({ sources: [source("s1"), source("s2", { keep: false })] }));
  assert.match(render(Timeline, timelineProps(playing, { onKeepAll: () => {} })), />All tracks off</);
  const silent = jobToView(job({ residual: { path: "residual.wav", keep: false, gain: 1 }, sources: [source("s1", { keep: false })] }));
  assert.match(render(Timeline, timelineProps(silent, { onKeepAll: () => {} })), />All tracks on</);
  assert.doesNotMatch(render(Timeline, timelineProps(playing)), /All tracks/);
});

test("each track name has a Remove button; the rest of the original audio does not", async (context) => {
  const [Timeline, jobToView] = await load(context);
  const view = jobToView(job({ sources: [source("s1", { plan: plan("dog", twoSpans) })] }));
  const html = render(Timeline, timelineProps(view, { onRemove() {} }));
  assert.match(laneOf(html, "s1"), /aria-label="Remove dog"/);
  assert.doesNotMatch(laneOf(html, "residual"), /lh-remove/);
  assert.doesNotMatch(render(Timeline, timelineProps(view)), /lh-remove/);
  const busy = render(Timeline, timelineProps(view, { onRemove() {}, disabled: "Wait for the change to finish." }));
  assert.match(laneOf(busy, "s1"), /<button aria-label="Remove dog" class="lh-remove" disabled=""/);
});
