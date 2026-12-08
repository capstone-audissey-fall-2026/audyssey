import assert from "node:assert/strict";
import test from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { ssr } from "./helpers.mjs";

const props = {
  videoSrc: "/api/jobs/j/files/input.mp4",
  duration: 7.1,
  time: 1.2,
  isPlaying: false,
  onTogglePlay() {},
  onSeek() {},
  videoRef: { current: null },
};

test("Stage shows the time readout and a seconds slider", async (context) => {
  const { default: Stage } = await (await ssr(context)).ssrLoadModule("/src/components/Stage.tsx");
  const html = renderToStaticMarkup(createElement(Stage, props));
  assert.match(html, /1\.20 s \/ 7\.10 s/);
  assert.match(html, /<input[^>]*aria-label="Position"[^>]*max="7.1"|<input[^>]*max="7.1"[^>]*aria-label="Position"/);
  assert.match(html, /step="0.01"/);
  assert.match(html, /aria-label="Play video"/);
  assert.match(renderToStaticMarkup(createElement(Stage, { ...props, isPlaying: true })), /aria-label="Pause video"/);
});
