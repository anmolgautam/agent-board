/// <reference types="node" />
import { existsSync, readFileSync, readdirSync } from "node:fs";
import { resolve } from "node:path";
import { expect, it } from "vitest";

const root = resolve(__dirname, "../..");
const web = resolve(root, "web-v2");
const notices = readFileSync(resolve(root, "THIRD_PARTY_NOTICES.md"), "utf8");
const pkg = JSON.parse(readFileSync(resolve(web, "package.json"), "utf8")) as { dependencies: Record<string, string> };
/** Installed by a runtime dependency and bundled with it (react-dom needs scheduler). */
const bundledExtras = ["scheduler"];
const required = [...Object.keys(pkg.dependencies), ...bundledExtras];

function section(name: string): string | undefined {
  const match = new RegExp(`^### ${name.replace("/", "\\/")} (\\S+) \\((.+)\\)\\n\\n\`\`\`text\\n([\\s\\S]*?)\\n\`\`\`$`, "m").exec(notices);
  return match?.[0];
}

it("has a notice section for every runtime dependency", () => {
  const missing = required.filter((name) => section(name) === undefined);
  expect(missing).toEqual([]);
});

it("names the installed version and copies the licence text unchanged", () => {
  for (const name of required) {
    const dir = resolve(web, "node_modules", name);
    if (!existsSync(dir)) continue;
    const version = (JSON.parse(readFileSync(resolve(dir, "package.json"), "utf8")) as { version: string }).version;
    const file = readdirSync(dir).find((entry) => /^LICENSE/i.test(entry));
    expect(file, `${name} licence file`).toBeDefined();
    const text = readFileSync(resolve(dir, file as string), "utf8").replace(/\n+$/, "");
    const body = section(name) ?? "";
    expect(body, name).toContain(`### ${name} ${version} (`);
    expect(body, name).toContain(text);
  }
});

it("keeps the Lucide and Feather notices", () => {
  expect(notices).toContain("ISC License");
  expect(notices).toContain("Copyright (c) 2013-present Cole Bemis");
});
