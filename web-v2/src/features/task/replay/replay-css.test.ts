import { readFileSync } from "node:fs";
import { expect, it } from "vitest";

const css = readFileSync(new URL("replay.css", import.meta.url), "utf8");
const lines = css.split("\n").filter((line) => !/^\s*--[\w-]+\s*:/.test(line));
const hits = (pattern: RegExp) => lines.filter((line) => pattern.test(line));

it("uses tokens only: no colour literal, no raw radius, no raw shadow", () => {
  expect(hits(/#[0-9a-fA-F]{3,8}\b|\b(rgb|rgba|hsl|hsla|oklch)\(/)).toEqual([]);
  expect(hits(/border-radius\s*:\s*(?=\S)(?!var\()[^;]*\d/)).toEqual([]);
  expect(hits(/box-shadow\s*:\s*(?=\S)(?!var\([^)]*\)\s*[;}])(?!none\s*[;}])(?![^;]*var\()/)).toEqual([]);
});

it("sets every font size on the shared type scale", () => {
  const sizes = [...css.matchAll(/font-size\s*:\s*([^;]+);/g)].map((match) => match[1].trim());
  expect(sizes.length).toBeGreaterThan(0);
  for (const size of sizes) expect(size).toMatch(/^var\(--fs-(12|13|15|18|28)\)$/);
});

it("draws focus with the shared ring and stills its motion under reduced motion", () => {
  expect(css).toMatch(/\.task-replay-scrub:focus-visible\s*\{[^}]*outline:\s*var\(--ring\)/);
  expect(css).toMatch(/prefers-reduced-motion: reduce\)[^]*\.task-replay-fill[^]*transition:\s*none/);
});

it("colours status only: find, pass, owner and the merge", () => {
  const colours = new Set([...css.matchAll(/var\(--(find|pass|owner|risk|stuck)\)/g)].map((match) => match[1]));
  expect([...colours].sort()).toEqual(["find", "owner", "pass"]);
});

it("lets the step player scroll away when the window is low", () => {
  const low = css.slice(css.indexOf("@media (max-height: 500px)"));
  expect(low).toMatch(/\.task-replay\s*\{[^}]*position:\s*static/);
});

it("hides a beat label that has no room", () => {
  expect(css).toMatch(/\.task-replay-beats span\[data-fit="false"\]\s*\{[^}]*visibility:\s*hidden/);
});
