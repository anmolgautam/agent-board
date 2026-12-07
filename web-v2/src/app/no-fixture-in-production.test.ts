import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { expect, it } from "vitest";

const SRC = join(__dirname, "..");
const FIXTURE_FILES = /(fixture-workspace|workspace)\.(test\.)?(tsx?|json)$/;

function walk(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name);
    return entry.isDirectory() ? walk(path) : [path];
  });
}

it("no production file imports the fixture workspace hook or workspace.json", () => {
  const offenders = walk(SRC)
    .filter((file) => /\.(ts|tsx)$/.test(file) && !/\.test\.(ts|tsx)$/.test(file) && !FIXTURE_FILES.test(file))
    .filter((file) => /fixture-workspace|workspace\.json/.test(readFileSync(file, "utf8")));
  expect(offenders).toEqual([]);
});
