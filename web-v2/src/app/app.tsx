import { useCallback, useEffect, useMemo, useRef, useState, type ComponentType, type ReactElement, type ReactNode } from "react";
import { useTaskDetail, type TaskSummary } from "../data";
import { LaneShell } from "../components/app-shell";
import { CommandMenu, type CommandItem } from "../components/command-menu";
import { StoppedLine } from "../components/stopped";
import { Stopped } from "../components/stopped-at";
import { ThemeToggle } from "../components/theme-toggle";
import { ActivityView, type ActivityTask } from "../features/activity";
import { AgentsTab } from "../features/agents";
import { AllTasksView } from "../features/all-tasks";
import { allTasksSearch, DEFAULT_QUERY, type GroupFilter } from "../features/all-tasks/query";
import { DashboardTab } from "../features/dashboard";
import { AllClear, type Merge } from "../features/lane/all-clear";
import { ContextHeader } from "../features/lane/context-header";
import { Lane, LaneGroups, type GlyphSlot } from "../features/lane/lane";
import { countLabel, filterFrom, laneSections, type LaneGroup } from "../features/lane/model";
import { TabBar } from "../features/lane/tab-bar";
import { BoardChoices, BoardSwitcher, needsElsewhere } from "../features/nav/board-switcher";
import { isNeeds, NEEDS, NEEDS_ALL, needsLink } from "../features/needs/anchors";
import type { OtherBoard } from "../features/needs/health";
import { besidesTasks } from "../features/needs/items";
import { useRowKeys } from "../features/nav/use-row-keys";
import { StoryGlyph, TaskView } from "../features/task";
import { useHomeBoard, useLastBoard } from "./home-board";
import { Link, navigate, routeUrl, useRoute, viewRouteOf, type Route } from "./router";
import { ContentSkeleton, EmptyBoard, ErrorPage, NoBoards, Notice, RequestsPage, StaleNotice, TaskPane, UnsurePage } from "./states";
import { DocsStub } from "./stubs/stubs";
import { TaskData } from "./task-source";
import { useNarrow } from "./use-narrow";
import { useDayChange, useNow } from "./use-now";
import { boardlessShell, ShellReads, useBoardList, useShell, type BoardList, type BoardReads, type ShellRead } from "./use-shell";
import type { ViewRoute } from "./view-route";
import { workspaceHome } from "./workspace-home";

/**
 * What the shell mounts in the content slot. Defaults are the real screens; Docs is a marked stub until its
 * view lands. Every view gets `route` (see `./view-route`): the only way a view reads or
 * changes the URL. A view typed without `route` (`ActivityView({ board })`) still fits its slot and ignores it.
 */
type Mounted = { route: ViewRoute };
type TabProps = { board?: string; taskHref?: (taskId: string) => string; tasksHref?: string };
export type Views = {
  TaskView: ComponentType<{ taskId: string } & Mounted>;
  DashboardTab: ComponentType<TabProps & { title?: string; agentsHref?: string; name?: string; others?: readonly OtherBoard[] } & Mounted>;
  AgentsTab: ComponentType<TabProps & { selectedAgent?: string | null; agentHref?: (name: string) => string } & Mounted>;
  DocsTab: ComponentType<Mounted>;
  /** Owner page v2: the board timeline at `/activity` and the task list at `/all`. */
  ActivityView: ComponentType<{ board: string; glyph?: (task: ActivityTask) => ReactNode } & Mounted>;
  AllTasksView: ComponentType<{ board: string; glyph?: (task: TaskSummary) => ReactNode } & Mounted>;
  /** The five-dot story glyph for lane and All tasks rows; `done` asks for the complete line of a merged task. */
  glyph?: GlyphSlot;
};

/** U4's story glyph. Module-level, so every row gets the same function and is not drawn again. */
const storyGlyph: GlyphSlot = (task, done) => <StoryGlyph state={done ? "done" : task.state} ownerNext={task.owner_next === true} />;

const DEFAULTS: Views = { TaskView, DashboardTab, AgentsTab, DocsTab: DocsStub, ActivityView, AllTasksView, glyph: storyGlyph };

const TITLES = { activity: "Activity", all: "All tasks", agents: "Agents", dashboard: "Dashboard", docs: "Docs" } as const;
/** What Activity lists, beside its title. */
const ACTIVITY_DETAIL = "All tasks, newest first";

/** Task ids in lane order, once each: what the header's previous and next arrows walk. */
function laneOrder(groups: readonly LaneGroup[] | null): string[] {
  const ids = (groups === null ? [] : laneSections(groups)).flatMap((section) => section.rows.map((task) => task.id));
  return [...new Set(ids)];
}

/**
 * Today's merges for the all-clear line, from the Merged today preview; `total` is the exact count. The lane
 * serves no merge time (a task's latest event can be later than its merge), so the line claims none.
 */
function mergesOf(groups: readonly LaneGroup[] | null): { merges: Merge[]; total: number } {
  const merged = groups?.find((group) => group.key === "merged_today");
  // The preview is newest first; the day line reads oldest to latest.
  const merges = (merged?.preview ?? []).map((task) => ({ id: task.id, title: task.title, sha: task.merged_commit ?? null, at: null, board: task.board })).reverse();
  return { merges, total: merged?.count ?? 0 };
}

/** The board-level failure: what happened and what to do. */
function BoardError({ shell }: { shell: ShellRead }): ReactElement {
  const text = shell.lane.offline || shell.offline
    ? { title: "Board unreachable", detail: "The board does not answer. Start it in your terminal, then retry.", start: true }
    : { title: "Could not load the board", detail: "The board answered with an error. Retry; if it keeps failing, check the board's log." };
  return <ErrorPage {...text} onRetry={shell.retry} retrying={shell.retrying} />;
}

type HomeProps = { shell: ShellRead; route: Route; narrow: boolean; now: Date; glyph?: GlyphSlot };

/** The Workspace with no task open: skeleton, all clear, an empty board, an error, or (phone) the lane as the page. */
function WorkspaceHome({ shell, route, narrow, now, glyph }: HomeProps): ReactElement {
  const groups = shell.lane.groups;
  const needs = groups === null ? null : groups.find((group) => group.key === "needs_you");
  const home = workspaceHome({ taskId: route.taskId, needs: groups === null ? null : (needs?.count ?? 0), unsure: shell.lane.needs?.capped, firstNeeds: needs?.preview[0]?.id ?? null, narrow });
  const open = home.show === "open" ? home.taskId : null;
  useEffect(() => {
    // A desktop opens the first task that needs the owner beside the lane: a replace, so Back skips the bare `/`.
    if (open !== null) navigate({ view: "workspace", taskId: open }, { replace: true });
  }, [open]);
  if (shell.status === "error") return <BoardError shell={shell} />;
  if (shell.status === "none") return <NoBoards onRefresh={shell.refreshBoards} />;
  if (home.show === "loading" || home.show === "open") return <ContentSkeleton slow />;
  if (shell.allCount === 0 && shell.board !== null) return <EmptyBoard board={shell.board.id} />;
  // An empty board and a caught-up one look alike in an all-zero lane: only then wait for the count.
  const silent = groups !== null && groups.every((group) => group.count === 0);
  if (home.show === "all_clear" && silent && shell.overview.status === "loading") return <ContentSkeleton slow />;
  if (home.show === "requests") return <RequestsPage count={needs?.count ?? 0} capped={shell.lane.needs?.capped ?? false} />;
  if (home.show === "unsure") return <UnsurePage />;
  if (home.show === "all_clear") return <AllClear {...mergesOf(groups)} now={now} />;
  return (
    <div className="ab-phone-lane">
      <LaneGroups groups={groups ?? []} needs={shell.lane.needs} selectedTaskId={null} now={now} glyph={glyph} />
    </div>
  );
}

/** The page's name. A phone opens "Needs you" as a page of its own, which on a desktop is a part of the Dashboard. */
function titleOf(view: keyof typeof TITLES, hash: string, narrow: boolean): string {
  return narrow && view === "dashboard" && isNeeds(hash) ? "Needs you" : TITLES[view];
}

function header(route: Route, shell: ShellRead, now: Date, narrow: boolean, actions: ReactNode): ReactElement {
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
  const feedList = route.view === "activity" || route.view === "all";
  return <ContextHeader title={titleOf(route.view, route.hash, narrow)} detail={route.view === "activity" ? ACTIVITY_DETAIL : count} actions={actions} feedList={feedList} />;
}

/** Where the shell is, for its frame: the route, the screen and the clock. */
type Place = { route: Route; views: Views; narrow: boolean; now: Date };

/**
 * The board the shell shows: the URL's; else, on a task, the task's own board; else the one
 * that `useHomeBoard` chooses.
 * `waiting`: a cold task link with no board, whose task has not answered yet (read nothing for a guessed board).
 * Opening a task while a board is already shown keeps that board until the task answers, so the lane and its
 * reads stay put; a task on another board then moves the shell there.
 */
function useBoardTarget(route: Route, list: BoardList): { board: string | undefined; waiting: boolean } {
  const taskId = route.view === "workspace" ? route.taskId : null;
  const implicit = useTaskDetail(taskId !== null && route.board === null ? taskId : undefined);
  const own = implicit.data?.board;
  const home = useHomeBoard(route, list.boards);
  const unknown = taskId !== null && route.board === null && own === undefined && implicit.status !== "error";
  const shown = useRef<string | undefined>(undefined);
  const waiting = unknown && shown.current === undefined;
  useEffect(() => {
    // Carry a task's own board into the URL, so the lane, its links and every tab stay on it. Only when it is
    // not the default, so a plain task link keeps its URL. A replace: Back skips the bare link.
    if (taskId === null || route.board !== null || own === undefined || list.status === "loading" || own === home) return;
    navigate({ view: "workspace", taskId, board: own, viewQuery: route.viewQuery, hash: route.hash }, { replace: true });
  }, [taskId, route.board, route.viewQuery, route.hash, own, home, list.status]);
  const board = route.board ?? (unknown ? shown.current : (own ?? home));
  useLastBoard(waiting ? undefined : board, list.boards);
  shown.current = board;
  return { board, waiting };
}

export function App({ views }: { views?: Partial<Views> }): ReactElement {
  const route = useRoute();
  const list = useBoardList();
  const target = useBoardTarget(route, list);
  const [reads, setReads] = useState<BoardReads | null>(null);
  const scoped = useShell(target.board ?? "", list, reads);
  const shell = target.board === undefined ? boardlessShell(list, target.waiting) : scoped;
  const place: Place = { route, views: { ...DEFAULTS, ...views }, narrow: useNarrow(), now: useNow() };
  // Merged today is the browser's day: a new day reads the lane again.
  useDayChange(place.now, shell.lane.refresh);
  return (
    <>
      {/* The board-scoped reads mount only once the board is known: nothing is read for a board nobody named. */}
      {target.board === undefined ? null : <ShellReads board={target.board} onRead={setReads} />}
      <Frame shell={shell} place={place} />
    </>
  );
}

/** The lane's glyph slot as the list views take it: All tasks rows and Activity rows. */
type ListGlyphs = { list?: (task: TaskSummary) => ReactNode; activity?: (task: ActivityTask) => ReactNode };

/** An Activity row's task facts as a summary, for the lane's glyph slot (it reads the state and owner flag). */
function summaryOf(task: ActivityTask, board: string): TaskSummary {
  return { ...task, board, builder: null, reviewer: null, latest_event_id: null, latest_event_at: null };
}

/** What the content column shows for the route. */
function contentOf(shell: ShellRead, { route, views, narrow, now }: Place, viewRoute: ViewRoute, taskHref: (taskId: string) => string, glyphs: ListGlyphs): ReactNode {
  const taskId = route.view === "workspace" ? route.taskId : null;
  const board = shell.board;
  const { DashboardTab: Dashboard, AgentsTab: Agents, DocsTab: Docs, TaskView: Task, ActivityView: Activity, AllTasksView: AllTasks } = views;
  // Docs belong to a space, not a board: they never wait for one.
  if (route.view === "docs") return <Docs route={viewRoute} />;
  if (taskId !== null && board !== null) {
    return (
      <TaskData key={taskId} taskId={taskId}>
        {(state) => <TaskPane state={state} taskId={taskId}><Task taskId={taskId} route={viewRoute} /></TaskPane>}
      </TaskData>
    );
  }
  if (route.view === "workspace" && taskId === null) return <WorkspaceHome shell={shell} route={route} narrow={narrow} now={now} glyph={views.glyph} />;
  // The other views read their own data: they wait only for the board to be known.
  if (board === null) {
    if (shell.status === "error") return <BoardError shell={shell} />;
    return shell.status === "none" ? <NoBoards onRefresh={shell.refreshBoards} /> : <ContentSkeleton slow />;
  }
  if (route.view === "activity") return <Activity board={board.id} route={viewRoute} glyph={glyphs.activity} />;
  if (route.view === "all") {
    const more = filterFrom(route.viewQuery) === "needs_you" && shell.lane.needs ? besidesTasks(shell.lane.needs) : 0;
    return (
      <>
        {more > 0 ? (
          <p className="ab-note" data-compact="">
            {more} {more === 1 ? "thing also needs" : "things also need"} you.{" "}
            <Link to={needsLink(NEEDS_ALL)} className="ab-notelink">Open the Dashboard</Link>
          </p>
        ) : null}
        <AllTasks board={board.id} route={viewRoute} glyph={glyphs.list} />
      </>
    );
  }
  if (route.view === "dashboard") {
    const tasksHref = routeUrl({ view: "all", viewQuery: allTasksSearch({ ...DEFAULT_QUERY, group: "needs_you" }), space: route.space, board: route.board });
    const others: OtherBoard[] = shell.boards.filter(({ id }) => id !== board.id)
      .map((other) => ({ ...other, href: routeUrl({ view: "dashboard", space: route.space, board: other.id, hash: NEEDS }) }));
    return (
      <Dashboard title={titleOf(route.view, route.hash, narrow)} board={board.id} name={others.length === 0 ? undefined : board.label} others={others}
        taskHref={taskHref} tasksHref={tasksHref} agentsHref={routeUrl({ view: "agents", space: route.space, board: route.board })} route={viewRoute} />
    );
  }
  const agentHref = (name: string) => routeUrl({
    view: "all", viewQuery: new URLSearchParams({ q: name }).toString(), space: route.space, board: route.board,
  });
  return <Agents board={board.id} taskHref={taskHref} agentHref={agentHref} selectedAgent={route.agent} route={viewRoute} />;
}

/** The board-level notices: a lane that failed or is catching up; a task count or board list that could not load. */
function notices(shell: ShellRead, view: Route["view"]): { lane: ReactNode; count: ReactNode } {
  const { lane } = shell;
  let laneNote: ReactNode = null;
  if (lane.stale && !lane.failed) laneNote = <StaleNotice catchingUp updatedAt={lane.updatedAt} onRetry={lane.refresh} retrying={false} />;
  else if (lane.failed) laneNote = <StaleNotice updatedAt={lane.updatedAt} onRetry={lane.retry} retrying={lane.retrying} />;
  else if (shell.status === "none") laneNote = <p className="ab-note" data-compact="">No boards</p>;
  let count: ReactNode = null;
  // A failed Refresh on No boards keeps the empty answer it had: say the refresh failed, with Retry.
  if (shell.status === "none" && shell.boardsFailed) {
    count = <Notice kind="status" compact text="Could not refresh the board list." onRetry={shell.retry} retrying={shell.retrying} />;
  } else if (shell.overview.status === "error" && view !== "dashboard" && !lane.offline && !(lane.failed && shell.allCount !== null)) {
    // One line is enough while the count is still shown and the lane already says how old everything is.
    // The Dashboard shows this read itself: it says what is old there, and since when.
    count = <Notice kind="status" compact text="Could not load the board's task count." onRetry={shell.overview.retry} retrying={shell.overview.retrying} />;
  }
  return { lane: laneNote, count };
}

/** What a screen reader hears when the number of waiting items changes. */
function needsSpoken(count: number, capped: boolean | undefined): string {
  if (count === 0) return capped ? "The board could not check everything" : "Nothing needs you";
  return `${countLabel(count, capped)} ${count === 1 ? "item needs" : "items need"} you`;
}

function Frame({ shell, place }: { shell: ShellRead; place: Place }): ReactElement {
  const { route, views, narrow, now } = place;
  const board = shell.board;
  const groups = shell.lane.groups;

  const openSearch = useCallback(() => document.querySelector<HTMLButtonElement>(".ab-shell [data-command-trigger]")?.click(), []);
  useRowKeys({ onSearch: openSearch });

  const items: CommandItem[] = [
    ...shell.tasks.map((task) => ({ id: task.id, title: task.title, kind: "task" as const })),
    ...shell.agents.map((name) => ({ id: name, title: name, kind: "agent" as const })),
  ];
  const choose = (item: CommandItem) => {
    if (item.kind === "task") navigate({ view: "workspace", taskId: item.id });
    else navigate({ view: "agents", agent: item.id });
  };
  const taskId = route.view === "workspace" ? route.taskId : null;
  const filter = (group: GroupFilter, q = "") => {
    navigate({ view: "all", viewQuery: allTasksSearch({ ...DEFAULT_QUERY, group, q }), hash: "" });
  };
  // One palette in the lane on desktop and in the header on phone.
  const search = <CommandMenu items={items} board={board?.id} taskId={taskId ?? undefined} onChoose={choose}
    onFilter={filter} label="Search tasks and agents" triggerText="Search" />;
  const onBoard = (id: string) => {
    if (id !== board?.id) navigate({ view: route.view, board: id });
  };
  const taskHref = (taskId: string) => routeUrl({ view: "workspace", taskId, space: route.space, board: route.board });
  // One theme control per layout, so two copies never disagree: the lane's footer on a desktop, More on a phone.
  const theme = <ThemeToggle />;
  // One view route per URL: views may key effects on it.
  const viewRoute = useMemo(() => viewRouteOf(route), [route]);
  // All tasks and Activity keep the same glyph functions for as long as the lane's slot and the board are the same.
  const slot = views.glyph;
  const boardId = board?.id ?? "";
  const glyphs = useMemo<ListGlyphs>(() => (slot === undefined ? {} : {
    list: (task: TaskSummary) => slot(task, false),
    activity: (task: ActivityTask) => slot(summaryOf(task, boardId), false),
  }), [slot, boardId]);
  const content = contentOf(shell, place, viewRoute, taskHref, glyphs);

  // A failed refresh keeps what is shown and says when it was last good. A first failure names itself in the
  // lane on a desktop; a phone hides the lane, so there it goes above the content, unless the content is
  // already the board error with its own Retry.
  const note = notices(shell, route.view);
  const homeError = route.view === "workspace" && taskId === null && shell.status === "error";
  const inLane = !narrow && groups === null;
  // A stopped board concerns the whole page: one line above the content says it, on a desktop too.
  const stopped = shell.lane.offline && !homeError;
  const above = homeError ? null
    : stopped ? <StoppedLine readAt={shell.lane.updatedAt} onRetry={shell.lane.retry} retrying={shell.lane.retrying} />
      : inLane ? null : note.lane;
  const needs = shell.lane.needs;
  const needsCount = groups === null ? null : (groups.find((group) => group.key === "needs_you")?.count ?? 0);
  return (
    <Stopped value={shell.lane.offline ? shell.lane.updatedAt : null}><LaneShell
      lane={
        <Lane
          groups={groups}
          view={route.view}
          folded={route.view === "activity" || route.view === "all"}
          selectedTaskId={taskId}
          activeFilter={route.view === "all" ? filterFrom(route.viewQuery) : null}
          needs={needs}
          now={now}
          allCount={shell.allCount}
          switcher={board === null ? null : <BoardSwitcher boards={shell.boards} current={board} onBoard={onBoard} />}
          search={narrow ? null : search}
          working={shell.lane.offline ? null : shell.working}
          workingMore={shell.workingMore}
          workingRetry={shell.presence.status === "error" && !shell.lane.offline ? shell.presence.retry : undefined}
          theme={narrow ? null : theme}
          notice={inLane ? note.lane : null}
          glyph={views.glyph}
        />
      }
      header={header(route, shell, now, narrow, narrow ? search : null)}
      content={
        <>
          <span className="sr-only" aria-live="polite">{needsCount === null ? "" : needsSpoken(needsCount, needs?.capped)}</span>
          {above || note.count ? (
            <div className="ab-notices">
              {above}
              {note.count}
            </div>
          ) : null}
          {content}
        </>
      }
      tabBar={
        <TabBar
          route={route}
          needsCount={needsCount}
          needsMore={needs?.capped}
          theme={narrow ? theme : null}
          boards={narrow && board !== null ? <BoardChoices boards={shell.boards} current={board.id} onBoard={onBoard} /> : undefined}
          elsewhere={narrow && board !== null && needsElsewhere(shell.boards, board.id)}
        />
      }
    /></Stopped>
  );
}
