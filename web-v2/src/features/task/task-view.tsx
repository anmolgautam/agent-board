import { TaskLink } from "../../components/ui/task-link";

import { useEffect, useMemo, useState, type ReactElement } from "react";
import "./task.css";
import { NextBanner, TaskHeader } from "./header";
import type { TaskSource } from "./source";
import { currentStage, deriveNext, historyFacts } from "./next";
import { buildStory, workingNow } from "./story-model";
import { Milestone, PendingOwner } from "./story-view";
import { useTask } from "./use-task";
import { WorkingNow } from "./working";

export interface TaskStoryViewProps {
  source: TaskSource;
  taskId: string;
  /** A milestone anchor such as `m-fix`, from the deep link. */
  anchor: string | null;
  /** Fixed clock for tests and screenshots. Otherwise the view ticks every few seconds. */
  nowMs?: number;
  timeZone?: string;
}

function useNow(fixed: number | undefined): number {
  const [now, setNow] = useState(() => fixed ?? Date.now());
  useEffect(() => {
    if (fixed !== undefined) return;
    const timer = window.setInterval(() => setNow(Date.now()), 5000);
    return () => window.clearInterval(timer);
  }, [fixed]);
  return fixed ?? now;
}

function useDeepLink(anchor: string | null, ready: boolean): void {
  useEffect(() => {
    if (anchor === null || !ready) return;
    const target = document.getElementById(anchor);
    if (target === null) return;
    target.scrollIntoView?.({ block: "start" });
    target.focus({ preventScroll: true });
  }, [anchor, ready]);
}

export function TaskStoryView({ source, taskId, anchor, nowMs, timeZone }: TaskStoryViewProps): ReactElement {
  const state = useTask(source, taskId);
  const now = useNow(nowMs);
  const story = useMemo(() => buildStory(state.events), [state.events]);
  useDeepLink(anchor, state.status === "ready");

  if (state.status === "loading") return <p className="task-view task-note" role="status">Loading <TaskLink id={taskId} />…</p>;
  if (state.status === "missing") {
    return (
      <p className="task-view task-note" role="alert">
        Task <TaskLink id={taskId} /> was not found, or you cannot see it.
      </p>
    );
  }
  const ctx = { taskId, liveIds: state.liveIds, timeZone };
  const next = deriveNext(state.detail, historyFacts(state.detail, state.events));
  return (
    <main className="task-view" aria-labelledby="task-title-heading">
      <TaskHeader task={state.task} detail={state.detail} story={story} next={next} current={currentStage(state.detail)} />
      <NextBanner next={next} names={[state.detail.next_to_act, state.detail.coordinator]} />
      <div className="task-story">
        {story.groups.map((group) => (
          <Milestone key={group.anchor} group={group} ctx={ctx} target={group.anchor === anchor} />
        ))}
        {next.awaitsMerge && <PendingOwner />}
        <WorkingNow taskId={taskId} working={workingNow(state.signals, taskId, now)} />
        <p className="task-readonly">Read-only. Agents write from the CLI; the owner answers through the lead.</p>
      </div>
    </main>
  );
}
