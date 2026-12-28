import type { ReadResult, TaskPage } from "../../data";

export type PageRead = Pick<ReadResult<TaskPage>, "data" | "status" | "error" | "refresh" | "updatedAt">;
/** A page read with its answer number and the tasks its newest answer lost against the one before. */
export type Reported = PageRead & { seq: number; lost: readonly string[]; gen: number };

export const createPageReports = () => ({
  live: new Map<string, Reported>(),
  prefix: new Map<string, Reported>(),
  previousIds: new Map<string, string[]>(),
});
