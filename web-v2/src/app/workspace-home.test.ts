import { expect, it } from "vitest";
import { workspaceHome } from "./workspace-home";

it("an open task always shows the task", () => {
  expect(workspaceHome({ taskId: "T1", needs: null, firstNeeds: null, narrow: false })).toEqual({ show: "task" });
  expect(workspaceHome({ taskId: "T1", needs: 0, firstNeeds: null, narrow: true })).toEqual({ show: "task" });
});

it("waits for the lane read before claiming anything", () => {
  expect(workspaceHome({ taskId: null, needs: null, firstNeeds: null, narrow: false })).toEqual({ show: "loading" });
});

it("nothing waiting: all clear, on desktop and phone", () => {
  expect(workspaceHome({ taskId: null, needs: 0, firstNeeds: null, narrow: false })).toEqual({ show: "all_clear" });
  expect(workspaceHome({ taskId: null, needs: 0, firstNeeds: null, narrow: true })).toEqual({ show: "all_clear" });
});

it("a zero that is a lower bound is no all-clear", () => {
  expect(workspaceHome({ taskId: null, needs: 0, unsure: true, firstNeeds: null, narrow: false })).toEqual({ show: "unsure" });
  expect(workspaceHome({ taskId: null, needs: 0, unsure: true, firstNeeds: null, narrow: true })).toEqual({ show: "lane" });
});

it("something waiting: a desktop opens the first, a phone lists the lane", () => {
  expect(workspaceHome({ taskId: null, needs: 2, firstNeeds: "T254", narrow: false })).toEqual({ show: "open", taskId: "T254" });
  expect(workspaceHome({ taskId: null, needs: 2, firstNeeds: "T254", narrow: true })).toEqual({ show: "lane" });
  // Only wake requests wait: a desktop has no task to open, and the lane is no page there.
  expect(workspaceHome({ taskId: null, needs: 2, firstNeeds: null, narrow: false })).toEqual({ show: "requests" });
  expect(workspaceHome({ taskId: null, needs: 2, firstNeeds: null, narrow: true })).toEqual({ show: "lane" });
});
