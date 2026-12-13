import { readFileSync } from "node:fs";
import { expect, it } from "vitest";

const css = ["task.css", "story-glyph.css"].map((name) => readFileSync(new URL(name, import.meta.url), "utf8")).join("\n");

/** Every rule as [selector, declarations], comments removed and at-rule wrappers flattened. */
function rules(text: string): [string, string][] {
  const plain = text.replace(/\/\*[\s\S]*?\*\//g, "");
  return [...plain.matchAll(/([^{}]+)\{([^{}]*)\}/g)].map((match) => [match[1].trim(), match[2]]);
}

it("draws every focus outline with the shared focus ring", () => {
  const outlines = rules(css).filter(([, body]) => /(^|;)\s*outline\s*:/.test(body));
  for (const [selector, body] of outlines) {
    const value = /(?:^|;)\s*outline\s*:\s*([^;]+)/.exec(body)?.[1].trim();
    if (value === "var(--ring)") continue;
    // Only programmatic focus targets (deep links) may drop the outline, their target highlight shows
    // instead; anything else may drop it only for pointer focus.
    expect(value, selector).toBe("none");
    const deepLinkTargets = /^(\.task-(chapter|sub|block):focus)(, \.task-(chapter|sub|block):focus)*$/;
    expect(deepLinkTargets.test(selector) || /:focus:not\(:focus-visible\)$/.test(selector), selector).toBe(true);
  }
});

it("keeps a visible ring on a live post focused from the keyboard", () => {
  const live = rules(css).filter(([selector]) => selector.includes(".task-live"));
  for (const [selector, body] of live) {
    if (/outline\s*:\s*none/.test(body)) expect(selector).toMatch(/:not\(:focus-visible\)/);
  }
});

it("uses the shared type and owner tokens without local stand-ins", () => {
  expect(css).not.toMatch(/var\(--fs-\d+,/);
  expect(css).not.toMatch(/--task-fs-/);
  expect(css).not.toMatch(/--task-owner-line/);
  expect(css).toMatch(/\.task-decision\s*\{[^}]*border:\s*1px solid var\(--owner-line\)/);
});

it("sets every font size on the shared type scale", () => {
  for (const [selector, body] of rules(css)) {
    for (const [, value] of body.matchAll(/(?:^|;)\s*font-size\s*:\s*([^;]+)/g)) {
      expect(value.trim(), selector).toMatch(/^(var\(--fs-(12|13|15|18|28)\)|inherit)$/);
    }
    for (const [, value] of body.matchAll(/(?:^|;)\s*font\s*:\s*([^;]+)/g)) {
      if (value.trim() === "inherit") continue;
      expect(value, selector).toMatch(/var\(--fs-(12|13|15|18|28)\)/);
    }
  }
});

it("clips a collapsed brief and the decision question by whole lines", () => {
  expect(css).toMatch(/\.task-fold\[data-open="false"\]\s*\{[^}]*-webkit-line-clamp:\s*8/);
  expect(css).toMatch(/\.task-dec-q\s*\{[^}]*-webkit-line-clamp:\s*3/);
});
