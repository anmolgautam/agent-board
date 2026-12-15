// @vitest-environment happy-dom
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import fixture from "./fixture/t71.json";
import { TaskSourceProvider, TaskView } from "./index";
import { createFixtureSource } from "./source";
import type { TaskSnapshot } from "./types";

const snapshot = fixture as TaskSnapshot;

beforeEach(() => {
  window.matchMedia = () => ({ matches: false, media: "", addEventListener: () => undefined, removeEventListener: () => undefined, dispatchEvent: () => false, onchange: null, addListener: () => undefined, removeListener: () => undefined });
  Element.prototype.scrollIntoView = vi.fn();
  window.history.replaceState(null, "", "/");
});
afterEach(cleanup);

it("mounts by task id alone and reads through the provided source", async () => {
  const other = { ...snapshot, task: { ...snapshot.task, id: "T72", title: "Second task" }, detail: { ...snapshot.detail, id: "T72", title: "Second task" } };
  const source = createFixtureSource(snapshot, other);
  const { rerender } = render(
    <TaskSourceProvider source={source}>
      <TaskView taskId="T71" />
    </TaskSourceProvider>,
  );
  expect(await screen.findByRole("heading", { level: 2, name: /Bind the window/ })).toBeTruthy();
  rerender(
    <TaskSourceProvider source={source}>
      <TaskView taskId="T72" />
    </TaskSourceProvider>,
  );
  expect(await screen.findByRole("heading", { level: 2, name: "Second task" })).toBeTruthy();
});

const withSource = (taskId: string) => (
  <TaskSourceProvider source={createFixtureSource(snapshot)}>
    <TaskView taskId={taskId} />
  </TaskSourceProvider>
);

it("shows no sample data when no data source is provided", async () => {
  render(<TaskView taskId="T71" />);
  expect((await screen.findByRole("alert")).textContent).toMatch(/T71 was not found/);
  expect(screen.queryByText(/Bind the window/)).toBeNull();
});

it("keeps the milestone hash for the selected task", async () => {
  window.history.replaceState(null, "", "/tasks/T71#m-fix");
  render(withSource("T71"));
  await screen.findByRole("heading", { level: 2, name: /Bind the window/ });
  expect(document.activeElement?.id).toBe("m-fix");
});

it("does not apply a milestone hash from a different task path", async () => {
  window.history.replaceState(null, "", "/tasks/T99#m-fix");
  render(withSource("T71"));
  await screen.findByRole("heading", { level: 2, name: /Bind the window/ });
  expect(document.activeElement?.id).not.toBe("m-fix");
});
