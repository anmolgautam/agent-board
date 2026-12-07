import type { Pane } from "../components/app-shell";
import type { Route } from "./router";

/**
 * The column a phone shows, from the URL alone: an explicit `?panel=` wins, then a task or any
 * other view shows the right-hand column, and the bare workspace shows the task list.
 */
export function phonePane(route: Route): Pane {
  if (route.panel === "board") return "board";
  if (route.panel === "tasks") return "tasks";
  return route.view !== "workspace" || route.taskId ? "workspace" : "tasks";
}
