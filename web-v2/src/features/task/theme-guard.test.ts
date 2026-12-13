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

const globalCss = readFileSync(new URL("../../styles.css", dir), "utf8");
const light = globalCss.match(/:root\s*\{([^}]*)\}/)?.[1] ?? "";
const dark = globalCss.match(/\.dark\s*\{([^}]*)\}/)?.[1] ?? "";

function token(theme: string, name: string): string | undefined {
  return theme.match(new RegExp(`--${name}:\\s*([^;]+);`))?.[1].trim();
}

function luminance(color: string): number {
  const components = color.slice(1).match(/../g)!.map((value) => {
    const channel = Number.parseInt(value, 16) / 255;
    return channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * components[0] + 0.7152 * components[1] + 0.0722 * components[2];
}

it.each([
  ["paper", light, ["#f7f6f2", "#efede7", "#ffffff", "#e7e4dc", "#e2dfd6", "#1a1c20", "#4c5159", "#5b6068", "#2f4fc4", "#1d7048", "#7f5a12"]],
  ["ink", dark, ["#101318", "#0c0f13", "#161a20", "#171c22", "#1c222a", "#e8ecf0", "#a7b0ba", "#808a96", "#8fa7ff", "#6cc49a", "#d9b36c"]],
] as const)("uses the approved %s palette with 4.5:1 text contrast", (_name, theme, values) => {
  const surfaces = ["canvas", "s1", "s2", "s3", "s4"];
  const text = ["t1", "t2", "t3", "owner", "pass", "stuck"];
  expect([...surfaces, ...text].map((name) => token(theme, name))).toEqual(values);
  for (const background of surfaces) {
    for (const foreground of [...text, "risk"]) {
      const backgroundLuminance = luminance(token(theme, background)!);
      const foregroundLuminance = luminance(token(theme, foreground)!);
      const [low, high] = [backgroundLuminance, foregroundLuminance].sort((a, b) => a - b);
      expect((high + 0.05) / (low + 0.05), `--${foreground} over --${background}`).toBeGreaterThanOrEqual(4.5);
    }
  }
});

it("exposes the shared type and radius tokens and uses system fonts", () => {
  expect([12, 13, 15, 18, 28].map((size) => token(light, `fs-${size}`))).toEqual(["12px", "13px", "15px", "18px", "28px"]);
  expect(["ctl", "row", "card", "panel"].map((name) => token(light, `radius-${name}`))).toEqual(["6px", "6px", "10px", "14px"]);
  expect(token(light, "font-sans")).toMatch(/system-ui, sans-serif$/);
  expect(token(light, "font-mono")).toMatch(/^ui-monospace,.*monospace$/);
  expect(globalCss).toMatch(/\.agent-name\s*\{[^}]*color:\s*var\(--t2\)/);
});
