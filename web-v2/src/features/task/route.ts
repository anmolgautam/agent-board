export interface TaskLocation {
  taskId: string;
  anchor: string | null;
}

const TASK_PATH = /^\/tasks\/(T\d+)\/?$/;
const MILESTONE = /^m-[a-z]+(?:-\d+)?$/;

/** Reads `/tasks/:id` and an optional `#m-…` milestone anchor. Anything else is not ours. */
export function parseTaskLocation(pathname: string, hash: string): TaskLocation | null {
  const match = TASK_PATH.exec(pathname);
  if (match === null) return null;
  const anchor = hash.startsWith("#") ? hash.slice(1) : hash;
  return { taskId: match[1], anchor: MILESTONE.test(anchor) ? anchor : null };
}

export function taskHref(taskId: string, anchor?: string): string {
  return anchor === undefined ? `/tasks/${taskId}` : `/tasks/${taskId}#${anchor}`;
}
