import { CommitBoard } from "../../components/ui/commit-id";
import { TaskLink } from "../../components/ui/task-link";
import { useCallback, useEffect, useMemo, useState, type ReactElement } from "react";
import "./task.css";
import { AttachmentPreviews } from "./attachments";
import type { TaskDetail } from "./api-types";
import { pageBeats } from "./beats";
import { useBody } from "./body";
import { buildChapters } from "./chapters";
import { DecisionCard } from "./decision-card";
import { isDiscussion, TaskHeader } from "./header";
import { deriveNext, historyFacts, ownerNext as isOwnerNext, type Next } from "./next";
import { reviewTrailFromApi } from "./from-api";
import { filesOf, Properties, type FileRef } from "./properties";
import { ReviewTrailBlock } from "./review-trail";
import type { TaskSource } from "./source";
import { buildStory, workingNow, type Story } from "./story-model";
import type { ActivitySignal } from "./types";
import { detailAsOf, prAsOf } from "./replay/as-of";
import { buildReplay } from "./replay/model";
import { ReplayBar } from "./replay/replay-bar";
import { ReplayRail } from "./replay/replay-rail";
import { useReplay } from "./replay/use-replay";
import { useReplayFocus } from "./replay/use-replay-focus";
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

/** Who is working now. It owns the clock, so a tick re-renders this line and nothing else. */
function WorkingLive({ taskId, signals, nowMs }: { taskId: string; signals: ActivitySignal[]; nowMs?: number }): ReactElement | null {
  const now = useNow(nowMs);
  return <WorkingNow taskId={taskId} working={workingNow(signals, taskId, now)} />;
}

interface Reveal {
  taskId: string;
  id: string;
  file: string;
  /** The deep link when the file was picked. A new deep link supersedes the file request. */
  anchor: string | null;
}

/** Brings a file picked in the rail into view: its fold is open by now; focus its first control. */
function useReveal(reveal: Reveal | null): void {
  useEffect(() => {
    if (reveal === null) return;
    const row = [...document.querySelectorAll<HTMLElement>(".task-thread [data-file]")].find((item) => item.dataset.file === reveal.file);
    if (row === undefined) return;
    row.scrollIntoView?.({ block: "center" });
    (row.querySelector<HTMLElement>("button, a[href]") ?? row).focus({ preventScroll: true });
  }, [reveal]);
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
  if (decision === undefined || !isOwnerNext(detail)) return null;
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
      body={render(decision.question)}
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
  return next.lead === "" ? null : next.lead;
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
  // A finished task's story line is a scrubber. It opens on the last step, where nothing is cut.
  const replay = useMemo(
    () => (state.status === "ready" && state.detail.state === "done" && !isDiscussion(state.detail) ? buildReplay(state.events, reviewTrailFromApi(state.detail.review_trail)) : null),
    [state],
  );
  const replaySteps = replay !== null && replay.steps.length > 0 ? replay : null;
  const control = useReplay(replaySteps?.steps.length ?? 0, taskId);
  const step = replaySteps?.steps[control.index];
  const replaying = replaySteps !== null && control.index < replaySteps.steps.length - 1;
  const shown = useMemo(() => (replaying && step !== undefined ? state.events.slice(0, step.eventIndex + 1) : state.events), [state.events, replaying, step]);
  useReplayFocus(step?.eventId ?? null, replaying, control.index);
  const story = useMemo(() => buildStory(shown), [shown]);
  const chapters = useMemo(() => buildChapters(story.groups), [story]);
  const files = useMemo(() => filesOf(story), [story]);
  const [reveal, setReveal] = useState<Reveal | null>(null);
  const openFile = useCallback((ref: FileRef) => setReveal({ id: ref.eventId, file: ref.file.id, anchor, taskId }), [anchor, taskId]);
  // The latest navigation wins: a deep link that arrives after a file request replaces it at once.
  if (reveal && (reveal.anchor !== anchor || reveal.taskId !== taskId)) setReveal(null);
  const liveIds = state.liveIds;
  const ctx = useMemo(() => ({ taskId, liveIds, timeZone, target: anchor, reveal }), [taskId, liveIds, timeZone, anchor, reveal]);
  useDeepLink(anchor, state.status === "ready");
  useReveal(reveal);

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
  const ownerNext = isOwnerNext(detail);
  const beats = pageBeats({ detail, story, events, timeZone });
  const pr = replaying ? prAsOf(shown) : [...events].reverse().find((event) => event.type === "pr");
  const trail = reviewTrailFromApi(detail.review_trail);
  const railDetail = replaying ? detailAsOf(detail, shown, trail) : detail;
  const railFacts = replaying ? historyFacts(railDetail, shown) : facts;
  const said = nextLine(detail, next, story, ownerNext);
  const named = [facts.commit, detail.current_verdict?.payload.commit].find((commit) => commit !== undefined && said?.includes(commit.slice(0, 7)));
  return (
    <CommitBoard value={detail.board}>
    <main className="task-view" aria-labelledby="task-title-heading">
      <div className="task-page">
        <article className="task-thread">
          <TaskHeader detail={detail} next={said} commit={named} />
          {replaySteps !== null ? (
            <ReplayBar replay={replaySteps} control={control} nowMs={nowMs} timeZone={timeZone} />
          ) : (
            !isDiscussion(detail) && <StoryLine beats={beats} taskId={taskId} />
          )}
          <Decision detail={detail} events={events} timeZone={timeZone} />
          {!replaying && <ReviewTrailBlock taskId={taskId} trail={trail} story={story} />}
          <AttachmentPreviews key={taskId}>
            <Thread chapters={chapters} ctx={ctx} ownerNext={ownerNext} replaying={replaySteps === null ? undefined : replaying} />
          </AttachmentPreviews>
          <WorkingLive taskId={taskId} signals={state.signals} nowMs={nowMs} />
        </article>
        {replaySteps !== null && step !== undefined ? (
          <div className="task-rail-stack">
            <ReplayRail step={step} totalRounds={replaySteps.bands.length} />
            <Properties taskId={taskId} detail={railDetail} requestedCommit={railFacts.commit} pr={pr} files={files} onOpenFile={openFile} />
          </div>
        ) : (
          <Properties taskId={taskId} detail={detail} requestedCommit={facts.commit} pr={pr} files={files} onOpenFile={openFile} />
        )}
      </div>
    </main>
    </CommitBoard>
  );
}
