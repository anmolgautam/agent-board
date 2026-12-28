// @vitest-environment happy-dom
import { readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";
import { cleanup, render } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { Avatar, initials } from "./avatar";

afterEach(cleanup);

describe("the mark in an agent's circle", () => {
  it.each([
    ["claude-builder-30", "C30"], ["claude-builder-31", "C31"], ["codex-builder-30", "X30"], ["cursor-builder-2", "U2"],
    ["grok-4", "G4"], ["opencode-builder-7", "O7"], ["codex-builder-helper-1", "X1"], ["cursor-c3", "U3"],
  ])("shows the tool's letter and the number of %s", (name, mark) => expect(initials(name)).toBe(mark));

  it.each([
    ["claude-lead", "CL"], ["codex-coordinator", "XC"], ["claude-coordinator", "CC"], ["codex-builder", "XB"],
    ["claude-builder", "CB"], ["claude-reviewer-of-release-notes", "CR"], ["opencode-research", "OR"], ["Codex-A", "XA"],
  ])("shows the tool's letter and the role of %s, which has no number", (name, mark) => expect(initials(name)).toBe(mark));

  it.each([
    ["observer", "OB"], ["studio-lead", "SL"], ["claude", "CL"], ["reviewer-2", "R2"], ["reviewer-claude-2", "R2"],
  ])("leaves %s, which does not start with a tool and a part after it, as it was", (name, mark) => expect(initials(name)).toBe(mark));

  it.each([
    ["claude-builder-123", "C123"], ["claude-builder-456", "C456"], ["claude-builder-1234567", "C567"], ["reviewer-12345", "R345"],
  ])("never drops the number of %s; a longer one keeps its last three digits", (name, mark) => expect(initials(name)).toBe(mark));

  it("keeps the full name on the mark, unless the list around it shows the name itself", () => {
    const { container } = render(<><Avatar name="claude-builder-30" /><Avatar name="claude-lead" named /></>);
    const [plain, named] = [...container.querySelectorAll(".av")];
    expect(plain?.getAttribute("title")).toBe("claude-builder-30");
    expect(named?.hasAttribute("title")).toBe(false);
  });
});

describe("the size of a mark", () => {
  const sources = readdirSync("src", { recursive: true, encoding: "utf8" })
    .filter((path) => /\.(css|tsx)$/.test(path) && !/test|gallery|preview/.test(path))
    .map((path) => [path, readFileSync(join("src", path), "utf8")] as const);
  const styles = sources.find(([path]) => path === "styles.css")?.[1] ?? "";
  const list = sources.find(([path]) => path.endsWith("all-tasks.css"))?.[1] ?? "";

  it("is one size for every mark, 11 px or more, whatever its length", () => {
    expect(Number(/--feed-avatar-font-size:\s*([\d.]+)px/.exec(styles)?.[1])).toBeGreaterThanOrEqual(11);
    expect(/\n\.av \{([^}]*)\}/.exec(styles)?.[1]).toMatch(/font:\s*600 var\(--feed-avatar-font-size\)/);
    for (const [path, text] of sources) {
      expect(text, path).not.toMatch(/data-long|av-mark/);
      for (const tag of text.match(/<Avatar[^>]*>/g) ?? []) expect(tag, path).not.toMatch(/text-\[|h-\[|w-\[/);
    }
  });

  it("lets a mark grow with its text", () => {
    for (const rule of [/\n\.av \{([^}]*)\}/.exec(styles)?.[1], /\.at-stack \.at-av \{([^}]*)\}/.exec(list)?.[1]]) {
      expect(rule).toMatch(/min-width:/);
      expect(rule).toMatch(/(?<!-)width:\s*auto/);
    }
  });
});

it("closes a dismissed name tip with a rule stronger than the ones that open it", () => {
  const css = (path: string) => readFileSync(join("src", path), "utf8");
  const weight = (selector: string) => (selector.match(/\.[\w-]+|\[[^\]]+\]|:(?:hover|focus-visible)/g) ?? []).length;
  const opens = [css("features/all-tasks/all-tasks.css"), css("features/lane/lane.css")]
    .flatMap((text) => [...text.matchAll(/([^{}]*\.name-tip)\s*\{\s*display: block/g)].flatMap((match) => match[1]!.split(",")));
  const closes = /([^{}\n]*\.name-tip)\s*\{\s*display: none; \}/.exec(css("styles.css"))?.[1] ?? "";
  expect(opens).toHaveLength(4);
  for (const rule of opens) expect(weight(closes), rule).toBeGreaterThan(weight(rule));
});
