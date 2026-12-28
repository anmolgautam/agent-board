// The task feature's theme guard, for this folder: tokens only, and no HTML injection.
import { readdirSync, readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const dir = new URL("./", import.meta.url);
const files: Record<string, string> = Object.fromEntries(
  readdirSync(dir)
    .filter((name) => /\.(css|tsx?)$/.test(name) && !/\.test\./.test(name))
    .map((name) => [`./${name}`, readFileSync(new URL(name, dir), "utf8")]),
);

/** Custom-property definitions are where a token may hold a value; everything else must use `var()`. */
function usage(text: string): string[] {
  return text.split("\n").filter((line) => !/^\s*--[\w-]+\s*:/.test(line));
}

function offenders(pattern: RegExp, only?: RegExp): string[] {
  const out: string[] = [];
  for (const [name, text] of Object.entries(files)) {
    if (only !== undefined && !only.test(name)) continue;
    usage(text).forEach((line, index) => {
      if (pattern.test(line)) out.push(`${name}:${index + 1} ${line.trim().slice(0, 90)}`);
    });
  }
  return out;
}

it("scans the view's css and tsx", () => {
  expect(Object.keys(files)).toContain("./all-tasks.css");
  expect(Object.keys(files)).toContain("./all-tasks.tsx");
});

it("has no raw radius: every radius is a token", () => {
  expect(offenders(/border-radius\s*:\s*(?=\S)(?!var\()[^;]*\d/)).toEqual([]);
  expect(offenders(/\brounded(-\w+)?(-\[[^\]]*\])?(?=[\s"'`])/, /\.tsx$/)).toEqual([]);
});

it("has no raw box-shadow: every shadow is a token", () => {
  expect(offenders(/box-shadow\s*:\s*(?=\S)(?!var\([^)]*\)\s*[;}])(?!none\s*[;}])/)).toEqual([]);
  expect(offenders(/\bshadow(-[\w[\]]+)?(?=[\s"'`])/, /\.tsx$/)).toEqual([]);
});

it("has no colour literal", () => {
  expect(offenders(/#[0-9a-fA-F]{3,8}\b|\b(rgb|rgba|hsl|hsla|hwb|lab|lch|oklab|oklch)\(/, /\.(css|tsx)$/)).toEqual([]);
  expect(offenders(/\b(bg|text|border|ring|fill|stroke)-\[?#|style=/, /\.tsx$/)).toEqual([]);
});

it("never injects HTML", () => {
  expect(offenders(/innerHTML|dangerouslySetInnerHTML|outerHTML|insertAdjacentHTML/)).toEqual([]);
});

it("never uses the legacy --accent tokens, which are outside the frozen names", () => {
  expect(offenders(/var\(--accent/, /\.(css|tsx)$/).filter((line) => !line.startsWith("./preview"))).toEqual([]);
});

it("uses --ring only as an outline, as the global focus style does", () => {
  expect(offenders(/box-shadow\s*:[^;]*var\(--ring\)/)).toEqual([]);
  expect(files["./all-tasks.css"]).toMatch(/\.at-search:focus-within\s*\{[^}]*outline:\s*var\(--ring\)/);
});

it("relies on the frozen tokens without fallbacks now that they ship", () => {
  expect(offenders(/var\(--(stuck|fs-1[23]),/, /\.css$/)).toEqual([]);
});

it("keeps a row title on one line with an ellipsis on phones too, as the mock does", () => {
  const css = files["./all-tasks.css"].replace(/\/\*[\s\S]*?\*\//g, "");
  const titles = [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)].filter((match) => match[1].trim() === ".at-title").map((match) => match[2]);
  expect(titles.length).toBeGreaterThan(0);
  for (const body of titles) {
    expect(body).not.toMatch(/white-space:\s*normal/);
    expect(body).not.toMatch(/line-clamp/);
  }
});

it("keeps Activity on the feed measure and puts All tasks in the shared data frame", () => {
  const styles = readFileSync(new URL("../../styles.css", dir), "utf8");
  const activity = readFileSync(new URL("../activity/activity.css", dir), "utf8");
  expect(styles).toMatch(/--feed-list-width:\s*776px/);
  expect(styles).toMatch(/\.ab-main:has\(> \.act\)\s*\{[^}]*--frame:\s*var\(--feed-list-width\)/);
  expect(activity).toMatch(/\.act\s*\{[^}]*max-width:\s*var\(--feed-list-width\)/);
  expect(activity).not.toMatch(/margin-inline:\s*auto/);
  expect(styles).toMatch(/\.ab-main:has\(> :is\([^)]*\.at-page[^)]*\)\)\s*\{[^}]*--frame:\s*var\(--page-max-data\)/);
  expect(files["./all-tasks.css"]).not.toMatch(/max-width:\s*var\(--feed-list-width\)/);
});

it("keeps every state on one text line, with or without an icon", () => {
  const css = files["./all-tasks.css"].replace(/\/\*[\s\S]*?\*\//g, "");
  // A flex cell places the word itself. In a text line, a word that starts with an icon sits on the icon's bottom edge.
  expect(/(?:^|\})\s*\.at-state\s*\{([^}]*)\}/.exec(css)?.[1]).toMatch(/display:\s*flex/);
});

describe("the filters under the tabs", () => {
  const css = files["./all-tasks.css"] ?? "";
  const phone = css.slice(css.indexOf("@media (max-width: 1023px)"));
  const rule = (text: string, selector: string) => new RegExp(`\\n\\s*\\${selector} \\{([^}]*)\\}`).exec(text)?.[1] ?? "";
  const px = (body: string, name: string) => Number(new RegExp(`(?:^|[;\\s])${name}:\\s*(?:0 )?(\\d+)px`).exec(body)?.[1]);

  it("start where the tabs' own marks and words start: border plus padding, then the same room inside", () => {
    expect(px(rule(css, ".at-chips"), "padding-inline")).toBe(1 + px(rule(css, ".at-scopes"), "padding"));
    expect(px(rule(css, ".at-chip"), "padding")).toBe(px(rule(css, ".at-scope-label"), "padding-inline"));
  });

  it("stand in clean columns on a phone, with 44 px to touch", () => {
    expect(rule(phone, ".at-chips")).toMatch(/display:\s*grid/);
    expect(rule(phone, ".at-chips")).toMatch(/grid-template-columns:\s*repeat\(3, auto\)/);
    const height = px(rule(phone, ".at-chip"), "min-height");
    expect(height + px(rule(phone, ".at-chips"), "row-gap")).toBeGreaterThanOrEqual(44);
    expect(phone).toMatch(/\.at-chip::after \{[^}]*inset:/);
  });
});
