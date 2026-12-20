// The shared page frame: one centred frame for every route on desktop, phone and tablet untouched.
import { readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { DESKTOP_QUERY, PHONE_QUERY } from "./app/use-narrow";

describe("one shell switch", () => {
  it("exports the 1023/1024 px switch once", () => {
    expect(PHONE_QUERY).toBe("(max-width: 1023px)");
    expect(DESKTOP_QUERY).toBe("(min-width: 1024px)");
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
