import { describe, expect, it } from "vitest";
import { nextIndex } from "./next-index";

describe("keyboard index", () => {
  it("moves with arrows and jumps with home and end", () => {
    expect(nextIndex(0, 3, "ArrowRight")).toBe(1);
    expect(nextIndex(0, 3, "ArrowLeft")).toBe(2);
    expect(nextIndex(1, 3, "Home")).toBe(0);
    expect(nextIndex(1, 3, "End")).toBe(2);
    expect(nextIndex(1, 3, "a")).toBeNull();
  });
});
