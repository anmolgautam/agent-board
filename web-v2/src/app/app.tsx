import { useCallback, useEffect, useMemo, useState, type ComponentType, type ReactElement } from "react";
import { AppShell } from "../components/app-shell";
import type { CommandItem } from "../components/command-menu";
import { AgentsTab } from "../features/agents";
import { DashboardTab } from "../features/dashboard";
import { MobileNav } from "../features/nav/mobile-nav";
import { Rail } from "../features/nav/rail";
import { Topbar } from "../features/nav/topbar";
import { useTaskKeys } from "../features/nav/use-task-keys";
import { TaskView } from "../features/task";
import { phonePane } from "./panes";
import { navigate, routeUrl, useRoute, viewRouteOf } from "./router";
import { useWorkspace } from "./shim/use-workspace";
import { ActivityStub, AllTasksStub, DocsStub } from "./stubs/stubs";
import { Centre } from "./centre";
import { CentreEmpty, FoldedIssues, IssueStrip, Notice, TaskPane } from "./states";
import { TaskData } from "./task-source";
import type { ViewRoute } from "./view-route";

/**
 * What the shell mounts in the right-hand column. Defaults are the real screens; only the Docs tab is still a marked stub. Every view gets
 * `route` (see `./view-route`): the only way a view reads or changes the URL. A view typed
 * without `route` (T91's `TaskView({ taskId })`) still fits its slot and can ignore it.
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
};

const DEFAULTS: Views = { TaskView, DashboardTab, AgentsTab, DocsTab: DocsStub, ActivityView: ActivityStub, AllTasksView: AllTasksStub };
export function App({ views }: { views?: Partial<Views> }): ReactElement {
  const mounted = { ...DEFAULTS, ...views };
  const route = useRoute();
  const viewRoute = useMemo(() => viewRouteOf(route), [route]);
  const { data, loadMore, status, error, issues, retry, retrying } = useWorkspace(route.board, route.space);
  const boardId = data.board.id;
  // The last task seen, remembered per board so a board change never carries a stale selection.
  const [last, setLast] = useState<{ board: string; task: string } | null>(null);
  useEffect(() => {
    if (route.taskId) setLast({ board: boardId, task: route.taskId });
  }, [route.taskId, boardId]);
  const lastTask = last !== null && last.board === boardId ? last.task : null;

  const selectTask = useCallback((id: string) => navigate({ view: "workspace", taskId: id }, { replace: true }), []);
  useTaskKeys(route.view === "workspace" ? route.taskId : null, selectTask);

  const items: CommandItem[] = [
    ...data.tasks.map((task) => ({ id: task.id, title: task.title, kind: "task" as const })),
    ...data.agents.map((agent) => ({ id: agent.name, title: agent.name, kind: "agent" as const })),
  ];
  const choose = (item: CommandItem) => {
    if (item.kind === "task") navigate({ view: "workspace", taskId: item.id });
    else navigate({ view: "agents", agent: item.id });
  };
  const onSpace = (space: string) => navigate({ view: route.view, taskId: route.taskId, agent: route.agent, docId: route.docId, space });
  const onBoard = (board: string) => {
    if (board !== boardId) navigate({ view: route.view, board, space: "all" });
  };
  const taskHref = (taskId: string) => routeUrl({ view: "workspace", taskId, space: route.space, board: route.board });

  const pane = phonePane(route);
  // The list, the rail counts and Dashboard consume the same overview. Keep one
  // notice with the visible consumer when only one column is shown.
  const overviewPane = pane === "board" ? "board" : pane === "workspace" && route.view === "dashboard" ? "workspace" : "tasks";
  const overview = issues.find((issue) => issue.key === "overview");
  const sharedNotice = overview ? [{ ...overview, label: "Board overview" }] : [];
  const ready = status === "ready";
  const waiting = status === "loading" ? <Notice kind="status" text="Loading the board…" /> : <Notice kind="alert" text={`Could not load the board. ${error?.message ?? ""}`} onRetry={retry} retrying={retrying} />;
  const { DashboardTab: Dashboard, AgentsTab: Agents, DocsTab: Docs, TaskView: Task, ActivityView: Activity, AllTasksView: AllTasks } = mounted;
  const right =
    route.view === "activity" ? (
      ready ? <Activity board={boardId} route={viewRoute} /> : waiting
    ) : route.view === "all" ? (
      ready ? <AllTasks board={boardId} route={viewRoute} /> : waiting
    ) : route.view === "dashboard" ? (
      ready ? (
        <>
          {overviewPane === "workspace" && <IssueStrip issues={sharedNotice} />}
          <Dashboard board={boardId} taskHref={taskHref} route={viewRoute} />
        </>
      ) : waiting
    ) : route.view === "agents" ? (
      ready ? <Agents board={boardId} taskHref={taskHref} selectedAgent={route.agent} route={viewRoute} /> : waiting
    ) : route.view === "docs" ? (
      <Docs route={viewRoute} />
    ) : route.taskId ? (
      <TaskData key={route.taskId} taskId={route.taskId}>
        {(state) => <TaskPane state={state} taskId={route.taskId as string}><Task taskId={route.taskId as string} route={viewRoute} /></TaskPane>}
      </TaskData>
    ) : (
      <p className="m-5 text-t2">Select a task from the list. J and K move between tasks.</p>
    );
  const empty = ready && issues.length === 0 && data.groups.length === 0 && data.bursts.length === 0;
  const activity = issues.find((issue) => issue.key === "activity");
  const centreIssues = issues.filter((issue) => issue.scope === "centre" && issue.key !== "activity" && (issue !== overview || overviewPane === "tasks"));
  // Who is here shows its own read's state in place of its count; the other rail reads are named above the rail.
  const presence = issues.find((issue) => issue.key === "presence") ?? null;
  const railIssues = issues.filter((issue) => issue.scope === "rail" && issue.key !== "presence");
  if (overviewPane === "board") railIssues.push(...sharedNotice);
  const centre = !ready ? waiting : empty ? (
    <CentreEmpty board={data.board.label} space={route.space} />
  ) : (
    <>
      <IssueStrip issues={centreIssues} />
      <Centre data={data} space={route.space} selectedId={route.view === "workspace" ? route.taskId : null} onSpace={onSpace} onLoadMore={loadMore} activity={activity} />
    </>
  );

  return (
    <div className="frame">
      <Topbar data={data} route={route} workspaceTask={lastTask} items={items} onChoose={choose} />
      <AppShell
        pane={pane}
        left={({ collapsed, toggle }) => (
          <>
            {collapsed ? <FoldedIssues issues={railIssues} /> : <IssueStrip issues={railIssues} />}
            <Rail data={data} route={route} collapsed={collapsed} onToggle={toggle} onSpace={onSpace} onBoard={onBoard} workspaceTask={lastTask} who={presence} />
          </>
        )}
        centre={centre}
        right={right}
      />
      <MobileNav route={route} lastTask={lastTask} />
    </div>
  );
}
