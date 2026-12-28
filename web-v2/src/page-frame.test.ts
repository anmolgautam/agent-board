// The shared page frame: one fixed left edge for every route on desktop, phone and tablet untouched.
import { readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { DESKTOP_MIN, DESKTOP_QUERY, PHONE_QUERY } from "./app/use-narrow";

const read = (path: string): string => readFileSync(join("src", path), "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
const styles = read("styles.css");

/** The bodies of every block whose prelude matches, with nested blocks kept. */
function blocks(css: string, prelude: RegExp): string[] {
  const found: string[] = [];
  for (const match of css.matchAll(/([^{}]+)\{/g)) {
    if (!prelude.test(match[1].trim())) continue;
    let depth = 1;
    let at = match.index + match[0].length;
    const start = at;
    while (depth > 0 && at < css.length) {
      if (css[at] === "{") depth++;
      else if (css[at] === "}") depth--;
      at++;
    }
    found.push(css.slice(start, at - 1));
  }
  return found;
}

/** The declarations of `selector` inside the given CSS (top level of that text only). */
function rule(css: string, selector: string): string {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return new RegExp(`(?:^|[}\\s])${escaped}\\s*\\{([^{}]*)\\}`).exec(css)?.[1] ?? "";
}

/** The CSS with every min-width media block removed: what phone and tablet can see. */
function withoutDesktop(css: string): string {
  let out = css;
  for (;;) {
    const match = /@media \(min-width: \d+px\)\s*\{/.exec(out);
    if (!match) return out;
    let depth = 1;
    let at = match.index + match[0].length;
    while (depth > 0 && at < out.length) {
      if (out[at] === "{") depth++;
      else if (out[at] === "}") depth--;
      at++;
    }
    out = out.slice(0, match.index) + out.slice(at);
  }
}

const laptop = blocks(styles, /^@media \(min-width: 1024px\)$/).join("\n");
const wide = blocks(styles, /^@media \(min-width: 1600px\)$/).join("\n");

describe("page frame tokens", () => {
  it("sets the laptop frame: 1200 px pages, 1600 px data pages, a 256 px side panel", () => {
    const shell = rule(laptop, ".ab-shell");
    expect(shell).toMatch(/--page-gutter:\s*48px/);
    expect(shell).toMatch(/--page-max:\s*1200px/);
    expect(shell).toMatch(/--page-max-data:\s*1600px/);
    expect(shell).toMatch(/--side-w:\s*256px/);
    expect(shell).toMatch(/--feed-list-width:\s*880px/);
  });

  it("widens the frame and the side panel from 1600 px", () => {
    const shell = rule(wide, ".ab-shell");
    expect(shell).toMatch(/--page-gutter:\s*64px/);
    expect(shell).toMatch(/--page-max:\s*1360px/);
    expect(shell).toMatch(/--side-w:\s*320px/);
    expect(shell).toMatch(/--feed-list-width:\s*960px/);
  });

  it("keeps prose at one measure on every width", () => {
    expect(rule(styles, ":root")).toMatch(/--measure:\s*64ch/);
    expect(rule(read("features/task/task.css"), ".task-view .markdown")).toMatch(/max-width:\s*var\(--measure\)/);
    expect(rule(read("features/activity/activity.css"), ".a-snip")).toMatch(/max-width:\s*var\(--measure\)/);
  });
});

describe("one left edge for every route", () => {
  it("sets the edge once, from the widest page, whatever page is open", () => {
    expect(rule(laptop, ".ab-main")).toMatch(
      /--page-edge:\s*max\(var\(--page-gutter\),\s*calc\(\(100% - var\(--page-max-data\)\) \/ 2 \+ var\(--page-gutter\)\)\)/,
    );
    expect(laptop.match(/--page-edge:/g)).toHaveLength(1);
  });

  it("keeps the edge still when one page scrolls and the next does not", () => {
    expect(rule(laptop, ".ab-main")).toMatch(/scrollbar-gutter:\s*stable/);
  });

  it("starts the header and the notices at the edge, and ends the header at the same distance", () => {
    const bars = /\.ab-main > :is\(\.ab-ctx, \.ab-stale, \.ab-note, \.ab-note\[data-compact\]\)\s*\{([^{}]*)\}/.exec(laptop);
    expect(bars?.[1]).toMatch(/padding-inline:\s*var\(--page-edge\)/);
  });

  it("starts every route root at the edge; only the width of the content differs", () => {
    const frame = /\.ab-main > :is\(([^)]*)\),\s*\.ab-main > \.task-view > \.task-page\s*\{([^{}]*)\}/.exec(laptop);
    expect(frame).not.toBeNull();
    const roots = frame?.[1].split(",").map((part) => part.trim()) ?? [];
    expect(roots).toEqual(expect.arrayContaining([".ab-page", ".ab-skeleton", ".act", ".at-page", ".agents-tab", ".dashboard-tab"]));
    expect(frame?.[2]).toMatch(/max-width:\s*calc\(var\(--page-edge\) \+ var\(--frame\) - var\(--page-gutter\)\)/);
    expect(frame?.[2]).toMatch(/margin-inline:\s*0/);
    expect(frame?.[2]).toMatch(/padding-inline:\s*var\(--page-edge\) var\(--page-gutter\)/);
  });

  it("centres no page, neither here nor in a page's own styles", () => {
    expect(laptop).not.toMatch(/margin-inline:\s*auto/);
    expect(rule(read("features/activity/activity.css"), ".act")).not.toMatch(/margin-inline:\s*auto/);
  });

  it("picks the data width for All tasks, Agents and Dashboard and the reading width for Activity", () => {
    expect(rule(laptop, ".ab-main")).toMatch(/--frame:\s*var\(--page-max\)/);
    expect(laptop).toMatch(/\.ab-main:has\(> :is\(\.at-page, \.agents-tab, \.dashboard-tab\)\)\s*\{[^}]*--frame:\s*var\(--page-max-data\)/);
    expect(laptop).toMatch(/\.ab-main:has\(> \.act\)\s*\{[^}]*--frame:\s*var\(--feed-list-width\)/);
  });

  it("starts the Docs list at the edge and leaves its columns the rest of the pane", () => {
    expect(rule(laptop, ".ab-main > [data-stub]")).toMatch(/margin-inline:\s*var\(--page-edge\)/);
    const docs = rule(laptop, ".ab-main > .docs-view");
    expect(docs).toMatch(/padding-inline-start:\s*var\(--page-edge\)/);
    expect(rule(laptop, ".ab-main > .docs-view > .docs-list")).toMatch(/padding-inline-start:\s*0/);
  });

  it("gives the task side panel the --side-w token", () => {
    const task = read("features/task/task.css");
    const gated = blocks(task, /^@container \(min-width: 960px\)$/).join("\n");
    expect(rule(gated, ".task-page")).toMatch(/grid-template-columns:\s*minmax\(0, 1fr\) var\(--side-w\)/);
  });
});

describe("phone and tablet", () => {
  it("see no frame rule", () => {
    for (const file of ["styles.css", "features/task/task.css", "features/lane/lane.css"]) {
      const narrow = withoutDesktop(read(file));
      expect(narrow).not.toMatch(/var\(--(frame|page-max|page-max-data|page-gutter|page-edge|side-w)\)/);
    }
  });
});

describe("one shell switch", () => {
  it("exports the 1023/1024 px switch once", () => {
    expect(PHONE_QUERY).toBe("(max-width: 1023px)");
    expect(DESKTOP_QUERY).toBe("(min-width: 1024px)");
  });

  it("derives both queries from one breakpoint number", () => {
    expect(DESKTOP_MIN).toBe(1024);
    const source = readFileSync(join("src", "app/use-narrow.ts"), "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
    expect(source.match(/\b\d{3,4}\b/g)).toEqual(["1024"]);
  });

  it("has no other copy of the switch in script", () => {
    const sources: string[] = [];
    const walk = (dir: string): void => {
      for (const entry of readdirSync(join("src", dir), { withFileTypes: true })) {
        const path = dir ? `${dir}/${entry.name}` : entry.name;
        if (entry.isDirectory()) walk(path);
        else if (/\.tsx?$/.test(entry.name) && !/\.test\.tsx?$/.test(entry.name) && path !== "app/use-narrow.ts") sources.push(path);
      }
    };
    walk("");
    const copies = sources.filter((path) => /\((?:max|min)-width:\s*102[34]px\)/.test(readFileSync(join("src", path), "utf8")));
    expect(copies).toEqual([]);
  });
});
