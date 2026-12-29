// @vitest-environment happy-dom
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { commitLink, createFixtureAdapter, DataProvider, type LaneView, type PublicEvent, type ReadAdapter, type TaskDetail, type TaskSummary } from "../data";
import { needsOf } from "../features/lane/fixtures";
import { App } from "./app";

/* Every place that shows a commit does it with the shared component: on GitHub it is a link, elsewhere a copy button. */

afterEach(cleanup);

const FIRST = "c086eba0c1d2e4f5a6b7c8d9e0f1a2b3c4d5e6f7";
const SECOND = "410715b0c1d2e4f5a6b7c8d9e0f1a2b3c4d5e6f7";
const MERGED = "9f8e7d6c5b4a39281706f5e4d3c2b1a098765432";
const link = (sha: string): string => `https://github.com/example/board/commit/${sha}`;

const trail = {
  truncated: false,
  rounds: [
    { request_event_id: "e-7", requested_commit: FIRST, reviewer: "reviewer-claude-1", outcome: "findings", outcome_event_id: "e-8", findings_excerpt: "P1: A failed binding.", fix_request_event_id: "e-10", fix_commit: SECOND },
    { request_event_id: "e-10", requested_commit: SECOND, reviewer: "reviewer-claude-1", outcome: "accepted", outcome_event_id: "e-12", findings_excerpt: null, fix_request_event_id: null, fix_commit: null },
  ],
  landing: { status: "exact", pass_event_id: "e-12", close_event_id: "e-20", reviewed_commit: SECOND, merged_commit: MERGED },
} as const;

/** The sample board with full commit ids. Its first task is reviewed, or merged with `done`; only the merge is on GitHub. */
function board(done: boolean): ReadAdapter {
  const base = createFixtureAdapter();
  const full = <T,>(value: T): T => JSON.parse(JSON.stringify(value).replaceAll('"410715b"', `"${SECOND}"`).replaceAll('"c086eba"', `"${FIRST}"`)) as T;
  const close = { id: "e-20", created_at: "2026-08-01T00:00:20Z", board: "board", task_id: "T71", author: "observer", cause_id: "e-12", type: "task.done", payload: { merged_commit: MERGED, close_basis: "merge_verified" } } as unknown as PublicEvent;
  const events = (items: PublicEvent[], newestFirst: boolean) => full(done ? (newestFirst ? [close, ...items] : [...items, close]) : items);
  const summary = <T extends TaskSummary>(task: T): T => (task.id !== "T71" ? task : {
    ...task, ...(done ? { state: "done", merged_commit: MERGED } : {}),
    commit: done ? { sha: MERGED, kind: "merged" } : { sha: SECOND, kind: "reviewed" },
  });
  return {
    ...base,
    tasks: async (query) => { const page = await base.tasks(query); return { ...page, items: page.items.map(summary) }; },
    lane: async (query) => {
      const { items } = await base.tasks({ board: query?.board });
      const merged = summary(items.find((task) => task.id === "T71")!);
      const groups: LaneView["groups"] = done ? [{ key: "merged_today", count: 1, preview: [merged] }] : [];
      return { groups, needs_you: needsOf(groups, [], "2026-08-01T00:00:20Z") };
    },
    taskDetail: async (id) => {
      const detail = full(await base.taskDetail(id));
      return (id === "T71" ? { ...summary(detail), review_trail: structuredClone(trail) } : detail) as unknown as TaskDetail;
    },
    thread: async (id, query) => { const page = await base.thread(id, query); return { ...page, items: id === "T71" ? events(page.items, false) : page.items }; },
    activity: async (query) => { const page = await base.activity(query); return { ...page, items: events(page.items, true) }; },
    commitLinks: async (_, commits) => ({ items: commits.map((commit) => commitLink(commit, commit === MERGED ? link(commit) : null)) }),
  };
}

async function open(url: string, done: boolean): Promise<void> {
  localStorage.setItem("ab-lane-merged_today", "open");
  window.history.replaceState(null, "", url);
  render(<DataProvider adapter={board(done)}><App /></DataProvider>);
  // The sidebar can have its links before the page has its content: wait for the page itself, and for every answer.
  await waitFor(() => {
    expect(document.querySelector(".ab-main .commit-id")).not.toBeNull();
    expect(document.querySelectorAll(".commit-id > span.commit-ref").length).toBe(0);
  }, { timeout: 4000 });
}

/** The short ids that a sighted reader sees outside the shared component. */
function loose(): string[] {
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  const out: string[] = [];
  while (walker.nextNode()) {
    const { data, parentElement } = walker.currentNode as Text;
    if (parentElement === null || parentElement.closest(".commit-id, .sr-only, .markdown") !== null) continue;
    if (/c086eba|410715b|9f8e7d6/.test(data)) out.push(`${parentElement.className}: ${data}`);
  }
  return out;
}

const VIEWS = [["the task page", "/tasks/T71"], ["All tasks", "/all"], ["Activity", "/activity"], ["the start page", "/"]] as const;

it.each(VIEWS.flatMap(([name, url]) => [[name, "reviewed", url, false], [name, "merged", url, true]] as const).filter(([, , url, done]) => done || url !== "/"))(
  "shows every commit on %s of a %s task as a link or a copy button, and never one control inside another",
  async (_, __, url, done) => {
    await open(url, done);
    await waitFor(() => expect(loose()).toEqual([]));
    expect(document.querySelectorAll(":is(a, button) :is(a, button)").length).toBe(0);
    const shown = [...document.querySelectorAll<HTMLElement>(".commit-id")];
    for (const id of shown) {
      const target = id.querySelector("a, button");
      const short = id.querySelector("code")?.textContent;
      if (short === "9f8e7d6") expect(target?.getAttribute("href")).toBe(link(MERGED));
      else expect(target?.getAttribute("aria-label")).toBe(`Copy full commit id ${short}`);
    }
    if (done) expect(shown.some((id) => id.querySelector("a") !== null)).toBe(true);
  },
);

it("keeps the row of All tasks as one link to the task, followed by the commit", async () => {
  await open("/all", true);
  const row = await screen.findByRole("link", { name: /T71/ });
  const commit = screen.getAllByRole("link", { name: "Open commit 9f8e7d6 on GitHub" }).at(-1)!;
  expect(row.closest("li")).toBe(commit.closest("li"));
  expect(row.compareDocumentPosition(commit) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(row.getAttribute("href")).toContain("/tasks/T71");
  expect(row.contains(commit)).toBe(false);
});

it("says beside every commit in a task's story that it is not on GitHub: the request, the findings and the fix round", async () => {
  const base = board(false);
  const adapter: ReadAdapter = { ...base, commitLinks: async (_, commits) => ({ items: commits.map((commit) => ({ commit, url: null, state: "not_seen" })) }) };
  window.history.replaceState(null, "", "/tasks/T71");
  render(<DataProvider adapter={adapter}><App /></DataProvider>);
  await waitFor(() => expect(document.querySelectorAll(".task-chapters .commit-copy").length).toBeGreaterThan(3), { timeout: 4000 });
  const ids = [...document.querySelectorAll(".task-head .commit-id, .task-chapters .commit-id, .task-prop .commit-id")];
  expect(ids.filter((id) => id.querySelector(".commit-where") === null)).toEqual([]);
});
