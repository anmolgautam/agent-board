import { describe, expect, it } from "vitest";
import { parseTaskLocation, taskHref } from "./route";

describe("task deep links", () => {
  it("reads the task id from /tasks/:id", () => {
    expect(parseTaskLocation("/tasks/T71", "")).toEqual({ taskId: "T71", anchor: null });
    expect(parseTaskLocation("/tasks/T71/", "")).toEqual({ taskId: "T71", anchor: null });
  });

  it("reads a milestone anchor from the hash", () => {
    expect(parseTaskLocation("/tasks/T71", "#m-fix-2")).toEqual({ taskId: "T71", anchor: "m-fix-2" });
  });

  it("drops an anchor that is not a milestone id", () => {
    expect(parseTaskLocation("/tasks/T71", "#<img src=x>")).toEqual({ taskId: "T71", anchor: null });
    expect(parseTaskLocation("/tasks/T71", "#top")).toEqual({ taskId: "T71", anchor: null });
  });

  it("rejects other paths and malformed ids", () => {
    expect(parseTaskLocation("/", "")).toBeNull();
    expect(parseTaskLocation("/gallery", "")).toBeNull();
    expect(parseTaskLocation("/tasks/", "")).toBeNull();
    expect(parseTaskLocation("/tasks/T71/events", "")).toBeNull();
    expect(parseTaskLocation("/tasks/../x", "")).toBeNull();
    expect(parseTaskLocation("/tasks/t71", "")).toBeNull();
  });

  it("builds links that parse back", () => {
    expect(taskHref("T71")).toBe("/tasks/T71");
    expect(taskHref("T71", "m-pass")).toBe("/tasks/T71#m-pass");
    expect(parseTaskLocation("/tasks/T71", "#m-pass")?.anchor).toBe("m-pass");
  });
});
