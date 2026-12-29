// PREVIEW ONLY: the real App on a sample board, for screenshots next to the mock. Not production.
// States by hash: #task #busy #clear #activity #tasks #loading #stale #empty #error #phonelane #noboards. Add #light or #dark.
// The task content is a stand-in. Activity, All tasks and the row glyph are the real views, on their own fixtures.
import { StrictMode, useEffect } from "react";
import { createRoot } from "react-dom/client";
import { App } from "../../app/app";
import { navigate } from "../../app/router";
import { ApiError, createFixtureAdapter, DataProvider, useLane, type LaneView, type PresenceItem, type ReadAdapter } from "../../data";
import "../../styles.css";
import { mockStory, NOW as STORY_NOW } from "../activity/fixtures";
import { busyBoard, taskServer } from "../all-tasks/fixtures";
import { BUSY, CLEAR, LANE, NOW, needsOf } from "./fixtures";
import "./preview.css";

const flags = new Set(window.location.hash.slice(1).split(/[,&]/));
if (flags.has("dark") || flags.has("light")) document.documentElement.classList.toggle("dark", flags.has("dark"));
const state = ["busy", "clear", "activity", "tasks", "loading", "stale", "empty", "error", "phonelane", "noboards"].find((name) => flags.has(name)) ?? "task";
const view = state === "activity" ? "activity" : state === "tasks" ? "all" : "workspace";
const taskId = state === "task" || state === "busy" || state === "stale" ? "T251" : null;
navigate({ view, taskId, hash: window.location.hash.slice(1) }, { replace: true });

/** The fixture times, moved so that the fixture's 13:00 is now: ages and the day line read as in the mock. */
const shift = Date.now() - NOW.getTime();
const moved = (groups: LaneView["groups"]): LaneView["groups"] =>
  groups.map((group) => ({ ...group, preview: group.preview.map((task) => ({ ...task, latest_event_at: task.latest_event_at && new Date(Date.parse(task.latest_event_at) + shift).toISOString() })) }));
const zero = CLEAR.map((group) => ({ ...group, count: 0, preview: [] }));
const groups = moved(state === "busy" ? BUSY : state === "clear" ? CLEAR : state === "empty" ? zero : LANE);
const total = state === "busy" ? 167 : state === "empty" ? 0 : 98;
const agent = (name: string, status: PresenceItem["status"]): PresenceItem => ({
  name, kind: "claude", team: null, roles: [], status, status_since: null, last_seen_at: null, claims: [], claims_more: false,
  reviews_owed: [], reviews_more: false, unread: { count: 0, capped: false }, pickup: { count: 0, capped: false }, needs_you: false, fix: null,
});

const base = createFixtureAdapter();
/** U6's stand-in task list and U5's sample story, both served for whichever board the shell resolved. */
const list = taskServer(busyBoard(total)).server;
const story = mockStory().map((event) => ({ ...event, created_at: new Date(Date.parse(event.created_at) + Date.now() - STORY_NOW).toISOString() }));
/** #stale: set once the lane has loaded, so the next read fails. */
let broken = false;
const adapter: ReadAdapter = {
  ...base,
  boards: async () => ({ items: state === "noboards" ? [] : [{ id: "agent-board", label: "agent-board", lead: "claude-lead", needs_you: { count: 0, capped: false } }, { id: "web", label: "web", lead: "claude-lead", needs_you: { count: 0, capped: false } }], next_cursor: null }),
  overview: async () => {
    const seed = await base.overview("board");
    const counts = Object.fromEntries(Object.keys(seed.counts).map((key) => [key, { count: key === "done" ? total : 0, capped: false }])) as typeof seed.counts;
    return { ...seed, board: "agent-board", counts };
  },
  presence: async () => ({ items: state === "empty" ? [] : [agent("claude-lead", "active"), agent("codex-builder", "active"), agent("grok-designer", "active")], next_cursor: null }),
  // Any task id opens the sample task, so the task slot renders for the mock's T251.
  taskDetail: async (id, signal) => ({ ...(await base.taskDetail("T71", signal)), id, board: "agent-board" }),
  thread: async (_id, query, signal) => base.thread("T71", query, signal),
  tasks: async (query) => list.tasks({ ...query, board: undefined }),
  activity: async (query) => (query?.before === undefined ? { items: story, next_cursor: null } : { items: [], next_cursor: null }),
  lane: async () => {
    if (state === "loading") return new Promise<LaneView>(() => undefined);
    if (state === "error" || broken) throw new ApiError(0, "connection_error", "The server could not be reached.");
    return structuredClone({ groups, needs_you: needsOf(groups) });
  },
};

/** #stale: refresh the lane once after it loads, so the refresh fails and the page shows what it kept. */
function Stale(): null {
  const { refresh, data } = useLane("agent-board");
  useEffect(() => {
    if (state !== "stale" || data === undefined || broken) return;
    broken = true;
    refresh();
  }, [data, refresh]);
  return null;
}

const views = {
  TaskView: ({ taskId }: { taskId: string }) => <p className="pv-slot">TaskView taskId="{taskId}" (task page)</p>,
};

const root = document.getElementById("root");
if (root === null) throw new Error("missing root");
createRoot(root).render(
  <StrictMode>
    <DataProvider adapter={adapter}>
      <App views={views} />
      <Stale />
    </DataProvider>
  </StrictMode>,
);
