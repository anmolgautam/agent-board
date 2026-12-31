import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const css = ["task.css", "story-glyph.css", "review-trail.css"].map((name) => readFileSync(new URL(name, import.meta.url), "utf8")).join("\n");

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

/** Every font size in the source that is not on the shared type scale, as "selector: value". */
function offScale(text: string): string[] {
  const scale = /^(var\(--fs-(12|13|15|18|28)\)|inherit)$/;
  const found: string[] = [];
  for (const [selector, body] of rules(text)) {
    for (const [, value] of body.matchAll(/(?:^|;)\s*font-size\s*:\s*([^;]+)/g)) {
      if (!scale.test(value.trim())) found.push(`${selector}: ${value.trim()}`);
    }
    for (const [, value] of body.matchAll(/(?:^|;)\s*font\s*:\s*([^;]+)/g)) {
      const shorthand = value.trim();
      if (shorthand === "inherit") continue;
      // The size is the part before the slash, or else the part before the family.
      const size = /(\S+)\s*\//.exec(shorthand)?.[1] ?? shorthand.split(/\s+(?![^(]*\))/).at(-2) ?? "";
      if (!scale.test(size)) found.push(`${selector}: ${shorthand}`);
    }
  }
  return found;
}

it("sets every font size on the shared type scale", () => {
  expect(offScale(css)).toEqual([]);
});

it("reads the size, not the line height, in a font shorthand", () => {
  expect(offScale(".a { font: 400 var(--fs-12)/20px var(--font-mono); }")).toEqual([]);
  expect(offScale(".a { font: 400 11px/var(--fs-18) var(--font-mono); }")).toHaveLength(1);
  expect(offScale(".a { font: 600 11px var(--font-mono); }")).toHaveLength(1);
  expect(offScale(".a { font: 11px/20px var(--font-mono); }")).toHaveLength(1);
});

it("clips a collapsed brief and the decision question by whole lines", () => {
  expect(css).toMatch(/\.task-fold\[data-open="false"\]\s*\{[^}]*-webkit-line-clamp:\s*8/);
  expect(css).toMatch(/\.task-dec-q\s*\{[^}]*-webkit-line-clamp:\s*3/);
});

it("keeps message bodies indented under the author on phones, as the mock does", () => {
  const bodies = rules(css).filter(([selector]) => selector.includes(".task-body"));
  expect(bodies.length).toBeGreaterThan(0);
  for (const [selector, body] of bodies) expect(/(?:^|;)\s*padding-left\s*:\s*0(?:px)?\s*(?:;|$)/.test(body), selector).toBe(false);
});

it("on phones the brief's Show full brief control sits under the author, as in the mock, while its text stays indented", () => {
  const body = rules(css).find(([selector]) => selector === ".task-body")?.[1] ?? "";
  const toggle = rules(css).find(([selector]) => selector === ".task-brief > .task-unfold")?.[1] ?? "";
  expect(body).toMatch(/padding-left:\s*var\(--mark-indent\)/);
  expect(toggle).toMatch(/margin-left:\s*calc\(-1 \* var\(--mark-indent\)\)/);
});

it("lifts the decision card, the page's one card, with the shared card shadow", () => {
  expect(rules(css).find(([selector]) => selector === ".task-decision")?.[1]).toMatch(/box-shadow:\s*var\(--card-shadow\)/);
});

it("ends a merged story line on a large filled node with a full-contrast Merge label", () => {
  const node = rules(css).find(([selector]) => selector === '.task-line[data-tone="complete"] .task-beat[data-pos="4"] .task-beat-node::before')?.[1] ?? "";
  expect(node).toMatch(/width:\s*14px/);
  expect(node).toMatch(/height:\s*14px/);
  expect(node).toMatch(/background:\s*var\(--t1\)/);
  const label = rules(css).find(([selector]) => selector === '.task-line[data-tone="complete"] .task-beat[data-pos="4"] .task-beat-label')?.[1] ?? "";
  expect(label).toMatch(/color:\s*var\(--t1\)/);
});

it("sets rail people names at regular weight", () => {
  expect(rules(css).find(([selector]) => selector === ".task-prop .agent-name")?.[1]).toMatch(/font-weight:\s*400/);
});

it("defines the mock's card shadow token for both themes", () => {
  const tokens = readFileSync(new URL("../../styles.css", import.meta.url), "utf8");
  const shadows = [...tokens.matchAll(/--card-shadow:\s*([^;]+);/g)].map((match) => match[1].trim());
  expect(shadows).toEqual([
    "0 1px 0 rgb(40 36 28 / .04), 0 12px 32px -16px rgb(40 36 28 / .22)",
    "inset 0 1px 0 rgb(255 255 255 / .05), 0 16px 40px -20px rgb(0 0 0 / .7)",
  ]);
});

it("fills the room under the top bar and any notice, no more, so that a short task never scrolls", () => {
  const view = /\n\.task-view \{([^}]*)\}/.exec(css)?.[1] ?? "";
  expect(view).toMatch(/min-height:\s*calc\(100% - var\(--head-h, 0px\) - var\(--notice-h, 0px\)\)/);
});

describe("the column beside the thread", () => {
  const rule = (selector: string) => new RegExp(`\\n${selector.replace(/[.>]/g, "\\$&")} \\{([^}]*)\\}`).exec(css)?.[1] ?? "";
  const column = rule(".task-rail, .task-rail-stack");

  it("stops where it rests: under the top bar, any notice, and the page's own space", () => {
    expect(rule(".task-page")).toMatch(/padding:\s*var\(--task-top\) 48px var\(--task-end\)/);
    expect(column).toMatch(/top:\s*calc\(var\(--head-h, 0px\) \+ var\(--notice-h, 0px\) \+ var\(--task-top\)\)/);
    expect(css.match(/position:\s*sticky/g)).toHaveLength(1);
  });

  it("scrolls by itself when it is taller than the window, down to its last entry", () => {
    expect(column).toMatch(/max-height:\s*calc\(100dvh - var\(--head-h, 0px\) - var\(--notice-h, 0px\) - var\(--task-top\) - var\(--task-rail-gap\)\)/);
    expect(column).toMatch(/overflow:\s*hidden auto/);
    // The page's empty foot would push a tall column up at the very end.
    expect(column).toMatch(/margin-block-end:\s*calc\(var\(--task-rail-gap\) - var\(--task-end\) - 1px\)/);
    expect(rule(".task-rail-stack > .task-rail")).toMatch(/position:\s*static[^}]*max-height:\s*none[^}]*overflow:\s*visible/);
  });
});

describe("a commit that is not on GitHub", () => {
  const plain = css.replace(/\/\*[\s\S]*?\*\//g, "");

  it("opens its hint upwards in the side panel, which cuts off what hangs below its last row", () => {
    expect(rules(css).find(([selector]) => selector === ".task-prop .commit-copy > .name-tip")?.[1]).toMatch(/top:\s*auto;\s*bottom:\s*calc\(100% \+ 8px\)/);
  });

  it("says it in words in the side panel, and in the page itself only where no side panel shows", () => {
    const panel = /@media \(min-width: 1280px\) \{\s*@container \(min-width: 960px\) \{\s*([^{}]+)\{\s*display:\s*none;\s*\}/.exec(plain.slice(plain.indexOf(".commit-where") - 200));
    expect(panel?.[1].trim()).toBe(":is(.task-head, .task-chapters) .commit-where");
  });
});
