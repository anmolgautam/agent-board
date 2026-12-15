import type { TaskDetail } from "./api-types";
import type { ActivitySignal, BoardEvent, TaskSnapshot } from "./types";

export interface TaskUpdate {
  /** A fresh task detail read; it replaces the one held. */
  detail?: TaskDetail;
  events?: BoardEvent[];
  signals?: ActivitySignal[];
}

/**
 * The seam between the task screen and its data. The shell supplies it over the data
 * layer's task detail and thread reads: `load` is the first complete read, `subscribe`
 * delivers newer reads. Tests and the preview use the fixture source below.
 */
export interface TaskSource {
  load(taskId: string): Promise<TaskSnapshot | null>;
  subscribe(taskId: string, onUpdate: (update: TaskUpdate) => void): () => void;
}

export interface FixtureSource extends TaskSource {
  /** Deliver an update to every open subscriber, as a stream frame would. */
  push(taskId: string, update: TaskUpdate): void;
  listenerCount(taskId: string): number;
}

export function createFixtureSource(...snapshots: TaskSnapshot[]): FixtureSource {
  const byId = new Map(snapshots.map((snapshot) => [snapshot.task.id, snapshot]));
  const listeners = new Map<string, Set<(update: TaskUpdate) => void>>();
  return {
    load: async (taskId) => {
      const found = byId.get(taskId);
      return found === undefined ? null : structuredClone(found);
    },
    subscribe(taskId, onUpdate) {
      const set = listeners.get(taskId) ?? new Set();
      set.add(onUpdate);
      listeners.set(taskId, set);
      return () => {
        set.delete(onUpdate);
      };
    },
    push(taskId, update) {
      for (const listener of [...(listeners.get(taskId) ?? [])]) listener(update);
    },
    listenerCount: (taskId) => listeners.get(taskId)?.size ?? 0,
  };
}
