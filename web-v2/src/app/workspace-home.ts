/**
 * What the Workspace view (`/` and `/tasks/:id`) shows in the content area.
 *
 * - An open task always shows the task.
 * - Until the lane read answers, nothing is claimed: skeleton rows.
 * - Nothing needs the owner: the all-clear page, on desktop and phone.
 * - Something needs the owner: a desktop opens the first one beside the lane (a replace, so Back skips it);
 *   a phone, which hides the lane, lists the lane groups as the page.
 * - Only wake requests wait: a desktop has no task to open, so the page says so and leads to the Dashboard.
 */
export type Home = { show: "task" | "loading" | "all_clear" | "lane" | "requests" } | { show: "open"; taskId: string };

type Input = {
  taskId: string | null;
  /** The Needs you count from the lane read, `null` while it loads. */
  needs: number | null;
  /** The first Needs you row, when the preview has one. */
  firstNeeds: string | null;
  /** The phone layout (lane hidden). */
  narrow: boolean;
};

export function workspaceHome({ taskId, needs, firstNeeds, narrow }: Input): Home {
  if (taskId !== null) return { show: "task" };
  if (needs === null) return { show: "loading" };
  if (needs === 0) return { show: "all_clear" };
  if (narrow) return { show: "lane" };
  return firstNeeds === null ? { show: "requests" } : { show: "open", taskId: firstNeeds };
}
