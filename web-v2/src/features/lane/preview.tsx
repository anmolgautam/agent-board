// PREVIEW ONLY (Phase A): the shell and lane with fixtures, for screenshots next to the mock. Not production.
// States by hash: #busy #clear #activity #tasks #loading #stale #empty #error. Add #light or #dark to force a theme.
import { StrictMode, useEffect, useState, type ReactElement } from "react";
import { createRoot } from "react-dom/client";
import { parseRoute } from "../../app/router";
import { ContentSkeleton, EmptyBoard, ErrorPage, StaleNotice } from "../../app/states";
import { LaneShell } from "../../components/app-shell";
import { CommandMenu } from "../../components/command-menu";
import { ThemeToggle } from "../../components/theme-toggle";
import type { TaskSummary } from "../../data";
import { BoardSwitcher } from "../nav/board-switcher";
import { useRowKeys } from "../nav/use-row-keys";
import "../../styles.css";
import { AllClear } from "./all-clear";
import { ContextHeader } from "./context-header";
import { BUSY, CLEAR, LANE, NOW } from "./fixtures";
import { Lane, LaneGroups } from "./lane";
import type { LaneGroup } from "./model";
import "./preview-tokens.css";
import { TabBar } from "./tab-bar";

const flags = new Set(window.location.hash.slice(1).split(/[,&]/));
if (flags.has("dark") || flags.has("light")) document.documentElement.classList.toggle("dark", flags.has("dark"));
const state = ["busy", "clear", "activity", "tasks", "loading", "stale", "empty", "error", "phonelane"].find((name) => flags.has(name)) ?? "task";

const BEAT = { ready: 0, building: 2, fixing: 2, in_review: 3, passed_review: 3, stale: 2, blocked_owner: 2, done: 5, cancelled: 5 } as const;

/** A stand-in for the five-dot story glyph (U4 owns the real one). */
function Mini(task: TaskSummary, done: boolean): ReactElement {
  const at = BEAT[task.state];
  return (
    <span className="pv-mini" data-done={done ? "" : undefined}>
      {[0, 1, 2, 3, 4].map((beat) => (
        <i key={beat} data-d={beat < at ? "" : undefined} data-c={beat === at ? "" : undefined} />
      ))}
    </span>
  );
}

const BOARDS = [{ id: "agent-board", label: "agent-board", lead: "claude-lead" }, { id: "web", label: "web", lead: "claude-lead" }];
const MERGES = [
  { id: "T247", title: "Owner API for attachments", sha: "066ff91", at: new Date(2026, 11, 13, 9, 47).toISOString() },
  { id: "T249", title: "Image lightbox with focus return", sha: "c47a2d1", at: new Date(2026, 11, 13, 10, 31).toISOString() },
  { id: "T248", title: "Attachments on the owner page", sha: "5d0e3b8", at: new Date(2026, 11, 13, 11, 22).toISOString() },
  { id: "T250", title: "Keyboard shortcuts in the search palette", sha: "9b31e06", at: new Date(2026, 11, 13, 12, 8).toISOString() },
  { id: "T251", title: "Fold long briefs on the task page", sha: "a1c94e7", at: new Date(2026, 11, 13, 12, 58).toISOString() },
];

/** One search menu for the page: in the lane on a desktop, in the header on a phone (the lane is hidden there). */
function useNarrow(): boolean {
  const query = "(max-width: 1023px)";
  const [narrow, setNarrow] = useState(() => matchMedia(query).matches);
  useEffect(() => {
    const media = matchMedia(query);
    const apply = () => setNarrow(media.matches);
    media.addEventListener("change", apply);
    return () => media.removeEventListener("change", apply);
  }, []);
  return narrow;
}

function Preview(): ReactElement {
  const narrow = useNarrow();
  useRowKeys({ onSearch: () => document.querySelector<HTMLButtonElement>("button[aria-haspopup='dialog']")?.click() });
  const groups: LaneGroup[] | null = state === "loading" ? null : state === "busy" ? BUSY : state === "clear" || state === "empty" ? CLEAR : LANE;
  const empty = state === "empty" ? CLEAR.map((group) => ({ ...group, count: 0, preview: [] })) : groups;
  const view = state === "activity" ? "activity" : state === "tasks" ? "all" : "workspace";
  const route = parseRoute(view === "activity" ? "/activity" : view === "all" ? "/all" : state === "task" || state === "busy" ? "/tasks/T251" : "/", "");
  const theme = <ThemeToggle />;
  const items = LANE.flatMap((group) => group.preview).map((task) => ({ id: task.id, title: task.title, kind: "task" as const }));
  const search = <CommandMenu items={items} label="Search tasks and agents" triggerText="Search" />;
  const needsCount = empty === null ? null : (empty.find((group) => group.key === "needs_you")?.count ?? 0);
  const merged = CLEAR.find((group) => group.key === "merged_today")?.count ?? 0;
  const lane = (
    <Lane
      groups={empty}
      view={view}
      folded={view !== "workspace"}
      selectedTaskId={state === "task" || state === "busy" ? "T251" : null}
      activeFilter={null}
      lead="claude-lead"
      now={NOW}
      allCount={empty === null ? null : state === "busy" ? 167 : state === "empty" ? 0 : 98}
      switcher={<BoardSwitcher boards={BOARDS} current={BOARDS[0]!} onBoard={() => undefined} />}
      search={narrow ? null : search}
      working={state === "empty" ? [] : ["claude-lead", "codex-builder", "grok-designer"]}
      theme={theme}
      glyph={Mini}
    />
  );
  const date = NOW.toLocaleDateString("en-GB", { weekday: "long", day: "numeric", month: "long" });
  const header =
    state === "activity" ? <ContextHeader title="Activity" detail="All tasks, newest first" actions={narrow ? search : null} />
    : state === "tasks" ? <ContextHeader title="All tasks" detail={<span className="ln-mono">98</span>} actions={narrow ? search : null} />
    : state === "task" || state === "busy" || state === "stale" ? <ContextHeader title="T251" mono back onPrev={() => undefined} onNext={() => undefined} actions={narrow ? search : null} />
    : <ContextHeader title="Workspace" detail={date} actions={narrow ? search : null} />;
  const content =
    state === "clear" ? <AllClear merges={MERGES} total={merged} now={NOW} />
    : state === "empty" ? <EmptyBoard board="agent-board" />
    : state === "loading" ? <ContentSkeleton />
    : state === "error" ? <ErrorPage title="Board unreachable" detail="The board did not answer. Check that it is running, then retry." onRetry={() => undefined} retrying={false} />
    : state === "phonelane" ? <div className="ab-phone-lane"><LaneGroups groups={LANE} selectedTaskId={null} lead="claude-lead" now={NOW} glyph={Mini} /></div>
    : state === "activity" ? <p className="pv-slot">ActivityView board="agent-board" (U5)</p>
    : state === "tasks" ? <p className="pv-slot">AllTasksView board="agent-board" (U6)</p>
    : (
      <>
        {state === "stale" ? <StaleNotice offline updatedAt={new Date(2026, 11, 13, 12, 31)} onRetry={() => undefined} retrying={false} /> : null}
        <p className="pv-slot">TaskView taskId="T251" (U4)</p>
      </>
    );
  return <LaneShell lane={lane} header={header} content={content} tabBar={<TabBar route={route} needsCount={needsCount} theme={theme} />} />;
}

const root = document.getElementById("root");
if (root === null) throw new Error("missing root");
createRoot(root).render(
  <StrictMode>
    <Preview />
  </StrictMode>,
);
