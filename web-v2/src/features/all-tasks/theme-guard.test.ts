// The task feature's theme guard, for this folder: tokens only, and no HTML injection.
import { readdirSync, readFileSync } from "node:fs";
import { expect, it } from "vitest";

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
