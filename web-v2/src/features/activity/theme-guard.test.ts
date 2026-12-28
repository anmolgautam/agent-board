import { readdirSync, readFileSync } from "node:fs";
import { expect, it } from "vitest";

const dir = new URL("./", import.meta.url);
const files: Record<string, string> = Object.fromEntries(
  readdirSync(dir)
    .filter((name) => /\.(css|tsx?)$/.test(name) && !/\.test\./.test(name) && name !== "fixtures.ts" && name !== "preview.tsx")
    .map((name) => [`./${name}`, readFileSync(new URL(name, dir), "utf8")]),
);

/** Custom-property definitions are where a token may hold a value; everything else uses `var()`. */
function offenders(pattern: RegExp, only?: RegExp): string[] {
  const out: string[] = [];
  for (const [name, text] of Object.entries(files)) {
    if (only !== undefined && !only.test(name)) continue;
    text.split("\n").forEach((line, index) => {
      if (!/^\s*--[\w-]+\s*:/.test(line) && pattern.test(line)) out.push(`${name}:${index + 1} ${line.trim().slice(0, 90)}`);
    });
  }
  return out;
}

it("scans the view's css and tsx", () => {
  expect(Object.keys(files)).toEqual(expect.arrayContaining(["./activity.css", "./activity-view.tsx"]));
});

it("has no colour literal and no inline style", () => {
  expect(offenders(/#[0-9a-fA-F]{3,8}\b|\b(rgb|rgba|hsl|hsla|hwb|lab|lch|oklab|oklch)\(/)).toEqual([]);
  expect(offenders(/\b(bg|text|border|ring|fill|stroke)-\[?#|style=/, /\.tsx$/)).toEqual([]);
});

it("takes every radius and shadow from a token", () => {
  expect(offenders(/border-radius\s*:\s*(?=\S)(?!var\()[^;]*\d/)).toEqual([]);
  expect(offenders(/box-shadow\s*:\s*(?=\S)(?!var\([^)]*\)\s*[;}])(?!none\s*[;}])/)).toEqual([]);
  expect(offenders(/\b(rounded|shadow)(-[\w[\]]+)?(?=[\s"'`])/, /\.tsx$/)).toEqual([]);
});

it("never writes raw HTML", () => {
  expect(offenders(/dangerouslySetInnerHTML|innerHTML/)).toEqual([]);
});

it("leaves focus to the shared --ring outline: no focus rule or outline of its own", () => {
  expect(offenders(/outline\s*:|:focus|--ring/, /\.css$/)).toEqual([]);
  expect(offenders(/\b(outline|ring)(-[\w[\]]+)?(?=[\s"'`])|focus:/, /\.tsx$/)).toEqual([]);
});

it("ends the updates button's arrow where the times below it end, with its click area unchanged", () => {
  const css = files["./activity.css"].replace(/\/\*[\s\S]*?\*\//g, "");
  const button = /(?:^|\})\s*\.a-more\s*\{([^}]*)\}/.exec(css)?.[1] ?? "";
  // 8 px of padding and the 4 px of air inside the 14 px arrow.
  expect(button).toMatch(/margin-inline-end:\s*-12px/);
  expect(button).toMatch(/height:\s*24px/);
  expect(button).toMatch(/padding:\s*0 8px/);
});

it("never cuts off what happened on a phone: the line takes a second row", () => {
  const phone = /@media \(max-width: 1023px\) \{([\s\S]*?)\n\}/.exec(files["./activity.css"])?.[1] ?? "";
  expect(phone).toMatch(/\.a-line \{[^}]*white-space:\s*normal/);
});

it("sets the task number and the times on the line of the text beside them", () => {
  const css = files["./activity.css"] ?? "";
  const rule = (selector: string) => new RegExp(`(?:^|\\n)${selector.replace(/[.,]/g, "\\$&")} \\{([^}]*)\\}`).exec(css)?.[1] ?? "";
  expect(rule(".a-title, .a-id")).toMatch(/align-self:\s*baseline/);
  expect(rule(".a-line, .a-age")).toMatch(/align-self:\s*baseline/);
  expect(rule(".a-ev")).toMatch(/align-items:\s*start/);
});
