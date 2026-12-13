import { TaskLink } from "../../components/ui/task-link";
import { useEffect, useMemo, useState, type ReactElement } from "react";
import "./task.css";
import type { TaskDetail } from "./api-types";
import { pageBeats } from "./beats";
import { useBody } from "./body";
import { buildChapters } from "./chapters";
import { DecisionCard } from "./decision-card";
import { TaskHeader } from "./header";
import { deriveNext, historyFacts, type Next } from "./next";
import { filesOf, Properties } from "./properties";
import type { TaskSource } from "./source";
import { buildStory, workingNow, type Story } from "./story-model";
import { StoryLine } from "./story-line";
import { Thread } from "./thread";
import type { BoardEvent } from "./types";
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

/** The open owner decision's card, with who asked and the current verdict from what is loaded. */
function Decision({ detail, events, timeZone }: { detail: TaskDetail; events: readonly BoardEvent[]; timeZone?: string }): ReactElement | null {
  const render = useBody();
  const [decision, ...rest] = detail.open_decisions;
  if (decision === undefined || detail.state === "done" || detail.state === "cancelled") return null;
  const ask = events.find((event) => event.id === decision.event_id);
  const verdict = detail.current_verdict;
  return (
    <DecisionCard
      decision={decision}
      more={rest.length}
      lead={detail.coordinator}
      asked={ask === undefined ? undefined : { author: ask.author, at: ask.at }}
      verdict={verdict === null ? undefined : { author: verdict.author ?? "board", result: verdict.payload.result, commit: verdict.payload.commit, at: verdict.created_at }}
      timeZone={timeZone}
      body={render(decision.question, { clamp: 3 })}
    />
  );
}

function holds(story: Story, type: BoardEvent["type"]): boolean {
  return story.groups.some((group) => group.entries.some((entry) => entry.type === "message" && entry.event.type === type));
}

/**
 * The byline's next step. None while the decision card is up: the card says it. A cancellation
 * reason the thread cannot show (its row is not loaded in a milestone) is said here, once.
 */
function nextLine(detail: TaskDetail, next: Next, story: Story, ownerNext: boolean): string | null {
  if (ownerNext) return null;
  if (detail.state === "cancelled" && next.detail !== "" && !holds(story, "cancel")) return `Cancelled: ${next.detail}`;
  return next.lead;
}

function Loading({ taskId }: { taskId: string }): ReactElement {
  return (
    <div className="task-view" aria-busy="true">
      <div className="task-page">
        <div className="task-thread task-skeleton" aria-hidden="true">
          <span />
          <span />
          <span />
          <span />
        </div>
      </div>
      <p className="sr-only" role="status">
        Loading <TaskLink id={taskId} />…
      </p>
    </div>
  );
}

export function TaskStoryView({ source, taskId, anchor, nowMs, timeZone }: TaskStoryViewProps): ReactElement {
  const state = useTask(source, taskId);
  const now = useNow(nowMs);
  const story = useMemo(() => buildStory(state.events), [state.events]);
  const chapters = useMemo(() => buildChapters(story.groups), [story]);
  const files = useMemo(() => filesOf(story), [story]);
  useDeepLink(anchor, state.status === "ready");

  if (state.status === "loading") return <Loading taskId={taskId} />;
  if (state.status === "missing") {
    return (
      <p className="task-view task-note" role="alert">
        Task <TaskLink id={taskId} /> was not found, or you cannot see it.
      </p>
    );
  }
  const { detail, events } = state;
  const facts = historyFacts(detail, events);
  const next = deriveNext(detail, facts);
  const finished = detail.state === "done" || detail.state === "cancelled";
  const ownerNext = !finished && detail.open_decisions.length > 0;
  const beats = pageBeats({ detail, story, events, timeZone });
  const pr = [...events].reverse().find((event) => event.type === "pr");
  const ctx = { taskId, liveIds: state.liveIds, timeZone, target: anchor };
  return (
    <main className="task-view" aria-labelledby="task-title-heading">
      <div className="task-page">
        <article className="task-thread">
          <TaskHeader detail={detail} next={nextLine(detail, next, story, ownerNext)} />
          <StoryLine beats={beats} taskId={taskId} />
          <Decision detail={detail} events={events} timeZone={timeZone} />
          <Thread chapters={chapters} ctx={ctx} ownerNext={ownerNext} />
          <WorkingNow taskId={taskId} working={workingNow(state.signals, taskId, now)} />
        </article>
        <Properties taskId={taskId} detail={detail} requestedCommit={facts.commit} pr={pr} files={files} />
      </div>
    </main>
  );
}
