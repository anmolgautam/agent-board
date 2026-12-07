import { useEffect, useState } from "react";
import type { TaskDetail } from "./api-types";
import type { TaskSource } from "./source";
import type { ActivitySignal, BoardEvent, TaskSummary } from "./types";

export type TaskState =
  | { status: "loading"; task: null; detail: null; events: BoardEvent[]; signals: ActivitySignal[]; liveIds: ReadonlySet<string> }
  | { status: "missing"; task: null; detail: null; events: BoardEvent[]; signals: ActivitySignal[]; liveIds: ReadonlySet<string> }
  | { status: "ready"; task: TaskSummary; detail: TaskDetail; events: BoardEvent[]; signals: ActivitySignal[]; liveIds: ReadonlySet<string> };

const EMPTY: ReadonlySet<string> = new Set();

function idle(status: "loading" | "missing"): TaskState {
  return { status, task: null, detail: null, events: [], signals: [], liveIds: EMPTY };
}

/**
 * History is quiet. Only events that arrive through `subscribe` after the first
 * load are live, so only they get the word-by-word reveal.
 */
export function useTask(source: TaskSource, taskId: string): TaskState {
  const [state, setState] = useState<{ id: string; value: TaskState }>({ id: taskId, value: idle("loading") });

  useEffect(() => {
    let active = true;
    let unsubscribe: (() => void) | undefined;
    setState({ id: taskId, value: idle("loading") });
    void source.load(taskId).then((snapshot) => {
      if (!active) return;
      if (snapshot === null) {
        setState({ id: taskId, value: idle("missing") });
        return;
      }
      setState({
        id: taskId,
        value: { status: "ready", task: snapshot.task, detail: snapshot.detail, events: snapshot.events, signals: snapshot.signals, liveIds: EMPTY },
      });
      unsubscribe = source.subscribe(taskId, (update) => {
        setState((previous) => {
          if (previous.value.status !== "ready") return previous;
          const known = new Set(previous.value.events.map((event) => event.id));
          const fresh = (update.events ?? []).filter((event) => !known.has(event.id));
          const liveIds = new Set(previous.value.liveIds);
          for (const event of fresh) liveIds.add(event.id);
          return {
            id: previous.id,
            value: {
              ...previous.value,
              detail: update.detail ?? previous.value.detail,
              events: [...previous.value.events, ...fresh],
              signals: update.signals ?? previous.value.signals,
              liveIds,
            },
          };
        });
      });
    });
    return () => {
      active = false;
      unsubscribe?.();
    };
  }, [source, taskId]);

  return state.id === taskId ? state.value : idle("loading");
}
