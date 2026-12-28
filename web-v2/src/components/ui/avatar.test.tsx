// @vitest-environment happy-dom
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

  it("never needs more than three signs", () => {
    expect(initials("claude-builder-99")).toBe("C99");
    expect(initials("claude-builder-123")).toBe("CB");
    expect(initials("claude-builder-4567")).toBe("CB");
  });

  it("sets three signs smaller, and keeps the full name on the circle", () => {
    const { container } = render(<><Avatar name="claude-builder-30" /><Avatar name="claude-lead" /></>);
    const [long, short] = [...container.querySelectorAll(".av")];
    expect(long?.hasAttribute("data-long")).toBe(true);
    expect(long?.getAttribute("title")).toBe("claude-builder-30");
    expect(short?.hasAttribute("data-long")).toBe(false);
  });
});
