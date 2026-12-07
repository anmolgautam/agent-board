import { describe, expect, it } from "vitest";
import { filterTasks } from "./filter-tasks";
import { nextIndex } from "./next-index";

const tasks = [
  { id: "T71", title: "Bind the window after an ordinary join" },
  { id: "T78", title: "Web v2 gallery" },
];

describe("command list", () => {
  it("filters tasks by id or title", () => {
    expect(filterTasks(tasks, "gallery").map((task) => task.id)).toEqual(["T78"]);
    expect(filterTasks(tasks, "  ")).toHaveLength(2);
  });
});

describe("keyboard index", () => {
  it("moves with arrows and jumps with home and end", () => {
    expect(nextIndex(0, 3, "ArrowRight")).toBe(1);
    expect(nextIndex(0, 3, "ArrowLeft")).toBe(2);
    expect(nextIndex(1, 3, "Home")).toBe(0);
    expect(nextIndex(1, 3, "End")).toBe(2);
    expect(nextIndex(1, 3, "a")).toBeNull();
  });
});
