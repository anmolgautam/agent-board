import { useCallback, useEffect, useMemo, type ComponentType, type ReactElement, type ReactNode } from "react";
import { LaneShell } from "../components/app-shell";
import { CommandMenu, type CommandItem } from "../components/command-menu";
import { ThemeToggle } from "../components/theme-toggle";
import { AgentsTab } from "../features/agents";
import { DashboardTab } from "../features/dashboard";
import { AllClear, type Merge } from "../features/lane/all-clear";
import { ContextHeader } from "../features/lane/context-header";
import { Lane, LaneGroups, type GlyphSlot } from "../features/lane/lane";
import { filterFrom, laneSections, type LaneGroup } from "../features/lane/model";
import { TabBar } from "../features/lane/tab-bar";
import { BoardSwitcher } from "../features/nav/board-switcher";
import { useRowKeys } from "../features/nav/use-row-keys";
import { TaskView } from "../features/task";
import { navigate, routeUrl, useRoute, viewRouteOf, type Route } from "./router";
import { ContentSkeleton, EmptyBoard, ErrorPage, StaleNotice, TaskPane } from "./states";
import { ActivityStub, AllTasksStub, DocsStub } from "./stubs/stubs";
import { TaskData } from "./task-source";
import { useNarrow } from "./use-narrow";
import { useNow } from "./use-now";
import { useShell, type ShellRead } from "./use-shell";
import type { ViewRoute } from "./view-route";
import { workspaceHome } from "./workspace-home";

/**
 * What the shell mounts in the content slot. Defaults are the real screens; Docs, Activity and All tasks are
 * marked stubs until their views land. Every view gets `route` (see `./view-route`): the only way a view reads or
 * changes the URL. A view typed without `route` (`ActivityView({ board })`) still fits its slot and ignores it.
 */
type Mounted = { route: ViewRoute };
type TabProps = { board?: string; taskHref?: (taskId: string) => string };
export type Views = {
  TaskView: ComponentType<{ taskId: string } & Mounted>;
  DashboardTab: ComponentType<TabProps & Mounted>;
  AgentsTab: ComponentType<TabProps & { selectedAgent?: string | null } & Mounted>;
  DocsTab: ComponentType<Mounted>;
  /** Owner page v2: the board timeline at `/activity` and the task list at `/all`. */
  ActivityView: ComponentType<{ board: string } & Mounted>;
  AllTasksView: ComponentType<{ board: string } & Mounted>;
  /** The five-dot story glyph for lane rows; `done` asks for the complete line of a merged task. */
  glyph?: GlyphSlot;
};

const DEFAULTS: Views = { TaskView, DashboardTab, AgentsTab, DocsTab: DocsStub, ActivityView: ActivityStub, AllTasksView: AllTasksStub };

const TITLES = { activity: "Activity", all: "All tasks", agents: "Agents", dashboard: "Dashboard", docs: "Docs" } as const;

/** Task ids in lane order, once each: what the header's previous and next arrows walk. */
function laneOrder(groups: readonly LaneGroup[] | null): string[] {
  const ids = (groups === null ? [] : laneSections(groups)).flatMap((section) => section.rows.map((task) => task.id));
  return [...new Set(ids)];
}

/** Today's merges for the all-clear line, from the Merged today preview; `total` is the exact count. */
function mergesOf(groups: readonly LaneGroup[] | null): { merges: Merge[]; total: number } {
  const merged = groups?.find((group) => group.key === "merged_today");
  const merges = (merged?.preview ?? []).map((task) => ({ id: task.id, title: task.title, sha: task.merged_commit ?? null, at: task.latest_event_at ?? "" }));
  return { merges, total: merged?.count ?? 0 };
}

/** The board-level failure: what happened and what to do. */
function BoardError({ shell }: { shell: ShellRead }): ReactElement {
  const text = shell.lane.offline || shell.offline
    ? { title: "Board unreachable", detail: "The board did not answer. Check that it is running, then retry." }
    : { title: "Could not load the board", detail: "The board answered with an error. Retry; if it keeps failing, check the board's log." };
  return <ErrorPage {...text} onRetry={shell.retry} retrying={shell.retrying} />;
}

type HomeProps = { shell: ShellRead; route: Route; narrow: boolean; now: Date; glyph?: GlyphSlot };

/** The Workspace with no task open: skeleton, all clear, an empty board, an error, or (phone) the lane as the page. */
function WorkspaceHome({ shell, route, narrow, now, glyph }: HomeProps): ReactElement {
  const groups = shell.lane.groups;
  const needs = groups === null ? null : groups.find((group) => group.key === "needs_you");
  const home = workspaceHome({ taskId: route.taskId, needs: groups === null ? null : (needs?.count ?? 0), firstNeeds: needs?.preview[0]?.id ?? null, narrow });
  const open = home.show === "open" ? home.taskId : null;
  useEffect(() => {
    // A desktop opens the first task that needs the owner beside the lane: a replace, so Back skips the bare `/`.
    if (open !== null) navigate({ view: "workspace", taskId: open }, { replace: true });
  }, [open]);
  if (shell.status === "error") return <BoardError shell={shell} />;
  if (home.show === "loading" || home.show === "open") return <ContentSkeleton />;
  if (shell.allCount === 0) return <EmptyBoard board={shell.board?.label ?? ""} />;
  if (home.show === "all_clear") return <AllClear {...mergesOf(groups)} now={now} />;
  return (
    <div className="ab-phone-lane">
      <LaneGroups groups={groups ?? []} selectedTaskId={null} lead={shell.board?.lead ?? ""} now={now} glyph={glyph} />
    </div>
  );
}

function header(route: Route, shell: ShellRead, now: Date, actions: ReactNode): ReactElement {
  const taskId = route.view === "workspace" ? route.taskId : null;
  if (taskId !== null) {
    const order = laneOrder(shell.lane.groups);
    const at = order.indexOf(taskId);
    const step = (id: string | undefined) => (id === undefined ? null : () => navigate({ view: "workspace", taskId: id }, { replace: true }));
    // A task outside the lane previews has no place in lane order: no arrows.
    const arrows = at === -1 ? {} : { onPrev: step(order[at - 1]), onNext: step(order[at + 1]) };
    return <ContextHeader title={taskId} mono back {...arrows} actions={actions} />;
  }
  if (route.view === "workspace") {
    return <ContextHeader title="Workspace" detail={now.toLocaleDateString("en-GB", { weekday: "long", day: "numeric", month: "long" })} actions={actions} />;
  }
  const count = route.view === "all" && shell.allCount !== null ? <span className="ln-mono">{shell.allCount}</span> : undefined;
  return <ContextHeader title={TITLES[route.view]} detail={count} actions={actions} />;
}

export function App({ views }: { views?: Partial<Views> }): ReactElement {
  const mounted = { ...DEFAULTS, ...views };
  const route = useRoute();
  const viewRoute = useMemo(() => viewRouteOf(route), [route]);
  const shell = useShell(route.board);
  const narrow = useNarrow();
  const now = useNow();
  const board = shell.board;
  const groups = shell.lane.groups;

  const openSearch = useCallback(() => document.querySelector<HTMLButtonElement>(".ab-shell button[aria-haspopup='dialog']")?.click(), []);
  useRowKeys({ onSearch: openSearch });

  const items: CommandItem[] = [
    ...shell.tasks.map((task) => ({ id: task.id, title: task.title, kind: "task" as const })),
    ...shell.agents.map((name) => ({ id: name, title: name, kind: "agent" as const })),
  ];
  const choose = (item: CommandItem) => {
    if (item.kind === "task") navigate({ view: "workspace", taskId: item.id });
    else navigate({ view: "agents", agent: item.id });
  };
  // One search menu: in the lane on a desktop, in the header on a phone (the lane is hidden there).
  const search = <CommandMenu items={items} onChoose={choose} label="Search tasks and agents" triggerText="Search" />;
  const onBoard = (id: string) => {
    if (id !== board?.id) navigate({ view: route.view, board: id });
  };
  const taskHref = (taskId: string) => routeUrl({ view: "workspace", taskId, space: route.space, board: route.board });
  const theme = <ThemeToggle />;
  const taskId = route.view === "workspace" ? route.taskId : null;

  const { DashboardTab: Dashboard, AgentsTab: Agents, DocsTab: Docs, TaskView: Task, ActivityView: Activity, AllTasksView: AllTasks } = mounted;
  let content: ReactNode;
  if (route.view === "docs") content = <Docs route={viewRoute} />;
  else if (taskId !== null) {
    content = (
      <TaskData key={taskId} taskId={taskId}>
        {(state) => <TaskPane state={state} taskId={taskId}><Task taskId={taskId} route={viewRoute} /></TaskPane>}
      </TaskData>
    );
  } else if (route.view === "workspace") content = <WorkspaceHome shell={shell} route={route} narrow={narrow} now={now} glyph={mounted.glyph} />;
  // The other views read their own data: they wait only for the board to be known.
  else if (board === null) content = shell.status === "error" ? <BoardError shell={shell} /> : <ContentSkeleton />;
  else if (route.view === "activity") content = <Activity board={board.id} route={viewRoute} />;
  else if (route.view === "all") content = <AllTasks board={board.id} route={viewRoute} />;
  else if (route.view === "dashboard") content = <Dashboard board={board.id} taskHref={taskHref} route={viewRoute} />;
  else content = <Agents board={board.id} taskHref={taskHref} selectedAgent={route.agent} route={viewRoute} />;

  // A failed refresh keeps what is shown and says when it was last good; a first failure names itself in the lane.
  const { lane } = shell;
  const notice = lane.failed ? <StaleNotice offline={lane.offline} updatedAt={lane.updatedAt} onRetry={lane.retry} retrying={lane.retrying} /> : null;
  const needsCount = groups === null ? null : (groups.find((group) => group.key === "needs_you")?.count ?? 0);
  return (
    <LaneShell
      lane={
        <Lane
          groups={groups}
          view={route.view}
          folded={route.view === "activity" || route.view === "all"}
          selectedTaskId={taskId}
          activeFilter={route.view === "all" ? filterFrom(route.viewQuery) : null}
          lead={board?.lead ?? ""}
          now={now}
          allCount={shell.allCount}
          switcher={board === null ? null : <BoardSwitcher boards={shell.boards} current={board} onBoard={onBoard} />}
          search={narrow ? null : search}
          working={shell.working}
          theme={theme}
          notice={groups === null ? notice : null}
          glyph={mounted.glyph}
        />
      }
      header={header(route, shell, now, narrow ? search : null)}
      content={
        <>
          {groups !== null ? notice : null}
          {content}
        </>
      }
      tabBar={<TabBar route={route} needsCount={needsCount} theme={theme} />}
    />
  );
}
