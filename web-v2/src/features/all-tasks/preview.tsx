// Preview only (never imported by the app): the mounted All tasks view over a stand-in task-list read, for
// screenshots until the shell mounts it at `/all`. URL options: theme=light|dark and
// state=live|loading|error|empty|more-error|refresh-error (the head fails after its first answer), plus the view's own group, q and sort.
import { StrictMode, useCallback, useEffect, useMemo, useState, type ReactElement } from "react";
import { createRoot } from "react-dom/client";
import "../../styles.css";
import "./preview.css";
import type { ViewRoute, ViewTarget } from "../../app/view-route";
import { ApiError, DataProvider, type TaskSummary } from "../../data";
import { busyBoard, taskServer } from "./fixtures";
import { AllTasksView } from "./view";

const params = new URLSearchParams(location.search);
const theme = params.get("theme") ?? "dark";
document.documentElement.classList.toggle("dark", theme === "dark");
const state = params.get("state") ?? "live";
const OWN = ["theme", "state"];

/** The stand-in five-dot glyph (U4's StoryGlyph goes in this slot when the shell mounts the view). */
function Glyph({ task }: { task: TaskSummary }): ReactElement {
  if (task.state === "done") return <span className="pv-mini full"><i /><i /><i /><i /><i /></span>;
  if (task.state === "cancelled") return <span className="pv-mini muted"><i /><i /><i /><i /><i /></span>;
  const at = { ready: 0, building: 2, fixing: 2, stale: 2, blocked_owner: 1, in_review: 3, passed_review: 3 }[task.state];
  const owner = task.owner_next === true;
  return (
    <span className="pv-mini">
      {[0, 1, 2, 3, 4].map((i) => (
        <i key={i} className={i < at ? "d" : i === at ? (owner ? "o" : "c") : undefined} />
      ))}
    </span>
  );
}
const glyph = (task: TaskSummary) => <Glyph task={task} />;

/** The stand-in read, delayed like a network, and set up for the chosen state. */
function makeAdapter() {
  const { server, adapter } = taskServer(state === "empty" ? [] : busyBoard(167));
  if (state === "loading") server.hold();
  // Every read of the failing page fails, so a remount (StrictMode) or a retry shows the same state.
  let heads = 0;
  const failing = (before: string | undefined) =>
    (state === "error" && before === undefined) ||
    (state === "more-error" && before !== undefined) ||
    (state === "refresh-error" && before === undefined && ++heads > 2);
  const tasks = adapter.tasks;
  adapter.tasks = async (query, signal) => {
    await new Promise((resolve) => setTimeout(resolve, 350));
    if (failing(query?.before)) throw new ApiError(400, "invalid_input", "The read failed.");
    return tasks(query, signal);
  };
  return adapter;
}

/** A view route over the preview page's own URL, keeping the preview's options. */
function usePreviewRoute(): ViewRoute {
  const [search, setSearch] = useState(location.search);
  useEffect(() => {
    const back = () => setSearch(location.search);
    window.addEventListener("popstate", back);
    return () => window.removeEventListener("popstate", back);
  }, []);
  const navigate = useCallback((to: ViewTarget, options: { replace?: boolean } = {}) => {
    const own = new URLSearchParams(to.search?.toString() ?? "");
    for (const key of OWN) if (params.has(key)) own.set(key, params.get(key) ?? "");
    const url = `${location.pathname}?${own.toString()}`;
    if (options.replace) history.replaceState(null, "", url);
    else history.pushState(null, "", url);
    setSearch(location.search);
  }, []);
  return useMemo(() => {
    const view = new URLSearchParams(search);
    for (const key of OWN) view.delete(key);
    return { params: {}, search: view, hash: "", navigate };
  }, [search, navigate]);
}

function Preview(): ReactElement {
  const adapter = useMemo(makeAdapter, []);
  const route = usePreviewRoute();
  return (
    <DataProvider adapter={adapter}>
      <div className="pv-app">
        <aside className="pv-lane" aria-label="Lane stand-in"><div className="pv-lane-head">Lane (U3)</div></aside>
        <main className="pv-main">
          <header className="pv-head"><b>All tasks</b></header>
          <AllTasksView board="agent-board" route={route} glyph={glyph} />
        </main>
      </div>
    </DataProvider>
  );
}

const root = document.getElementById("root");
if (root === null) throw new Error("missing root");
createRoot(root).render(
  <StrictMode>
    <Preview />
  </StrictMode>,
);
