import { createRequire } from "node:module";
import type { Page } from "@playwright/test";
import type { ReadAdapter, TaskState } from "../src/data/types";

// Use Playwright's CommonJS loader for the fixture module and its JSON import.
const require = createRequire(import.meta.url);
const { createFixtureAdapter }: typeof import("../src/data/fixtures") = require("../src/data/fixtures.ts");
const { ApiError }: typeof import("../src/data/adapters") = require("../src/data/adapters.ts");

function read(adapter: ReadAdapter, url: URL): Promise<unknown> {
  const params = url.searchParams;
  const board = params.get("board") ?? undefined;
  const before = params.get("before") ?? undefined;
  const limit = params.has("limit") ? Number(params.get("limit")) : undefined;
  const query = { board, before, limit };
  switch (url.pathname) {
    case "/api/v1/boards":
      return adapter.boards({ before, limit });
    case "/api/v1/overview":
      return params.get("live_bootstrap") === "true" ? adapter.bootstrap() : adapter.overview(board);
    case "/api/v1/tasks": {
      const state = (params.get("state") ?? undefined) as TaskState | undefined;
      return adapter.tasks({ ...query, state });
    }
    case "/api/v1/activity":
      return adapter.activity(query);
    case "/api/v1/presence":
      return adapter.presence(query);
    case "/api/v1/pending":
      return adapter.pending(query);
    case "/api/v1/session":
      return adapter.session();
  }
  const task = /^\/api\/v1\/tasks\/(T[0-9]+)(\/events)?$/.exec(url.pathname);
  if (task) return task[2] ? adapter.thread(task[1], { before, limit }) : adapter.taskDetail(task[1]);
  throw new Error(`Unexpected S3c read at ${url.pathname}`);
}

/** Serve the typed T88 fixtures to one browser page through the normal read endpoints. */
export async function installReads(page: Page): Promise<void> {
  const adapter = createFixtureAdapter();
  await page.route("/api/v1/**", async (route) => {
    const url = new URL(route.request().url());
    if (route.request().method() !== "GET") throw new Error(`Unexpected write to ${url.pathname}`);
    // This checkout has no stream endpoint. Let the static server answer 404.
    if (url.pathname === "/api/v1/events/live") return route.continue();
    try {
      await route.fulfill({ json: await read(adapter, url) });
    } catch (error) {
      if (!(error instanceof ApiError)) throw error;
      await route.fulfill({ status: error.status, json: { error: { code: error.code, message: error.message } } });
    }
  });
}
