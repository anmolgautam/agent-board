import { readdirSync, readFileSync } from "node:fs";
import { expect, it } from "vitest";

it("shell and nav files keep the shared focus ring: no outline reset, and --ring never drawn as a box-shadow", () => {
  const dirs = ["src/features/lane", "src/features/nav", "src/app"];
  const files = [
    "src/components/app-shell.tsx",
    ...dirs.flatMap((dir) => readdirSync(dir).filter((name) => /\.(css|tsx?)$/.test(name) && !/\.test\./.test(name)).map((name) => `${dir}/${name}`)),
  ];
  for (const file of files) {
    const text = readFileSync(file, "utf8");
    expect(text, file).not.toMatch(/shadow[^;\n]*--ring/);
    expect(text, file).not.toMatch(/outline(-style)?\s*:\s*(none|0)\b|outline-none/);
  }
});
