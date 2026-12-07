import { readdirSync, readFileSync } from "node:fs";
import { expect, it } from "vitest";

const dir = new URL("./", import.meta.url);
const files: Record<string, string> = Object.fromEntries(
  readdirSync(dir)
    .filter((name) => /\.(css|tsx)$/.test(name) && !/\.test\./.test(name))
    .map((name) => [`./${name}`, readFileSync(new URL(name, dir), "utf8")]),
);

/** Custom-property definitions are where a token is allowed to hold a value; everything else must use `var()`. */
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

it("scans the feature's css and tsx", () => {
  expect(Object.keys(files).some((name) => name.endsWith("task.css"))).toBe(true);
  expect(Object.keys(files).some((name) => name.endsWith("header.tsx"))).toBe(true);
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
  expect(offenders(/#[0-9a-fA-F]{3,8}\b|\b(rgb|rgba|hsl|hsla|hwb|lab|lch|oklab|oklch)\(/)).toEqual([]);
  expect(offenders(/\b(bg|text|border|ring|fill|stroke)-\[?#|style=/, /\.tsx$/)).toEqual([]);
});

it("keeps milestone links reachable without hover", () => {
  const css = files["./task.css"];
  expect(css).toMatch(/@media \(hover: none\)[^{]*\{[^}]*\.task-anchor[^}]*opacity:\s*1/);
  expect(css).toMatch(/\.task-anchor:focus-visible/);
});
