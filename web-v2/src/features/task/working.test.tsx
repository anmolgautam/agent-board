// @vitest-environment happy-dom
import { cleanup, render } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { WorkingNow } from "./working";

afterEach(cleanup);

describe("working now", () => {
  it("never claims that nobody is working when there is no signal data", () => {
    const view = render(<WorkingNow taskId="T71" working={[]} />);
    expect(view.container.textContent ?? "").not.toMatch(/nobody is working/i);
    expect(view.queryByRole("status")).toBeNull();
  });

  it("still names an agent with a fresh signal", () => {
    const view = render(<WorkingNow taskId="T71" working={[{ agent: "codex-a", ageSeconds: 12, kind: "run_heartbeat" }]} />);
    expect(view.getByRole("status").textContent).toContain("codex-a");
    expect(view.getByRole("status").textContent).toContain("is working on T71");
  });
});
