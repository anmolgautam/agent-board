import { spawn } from "node:child_process";
import { mkdtemp, mkdir, rm } from "node:fs/promises";
import { join, resolve } from "node:path";
import { createInterface } from "node:readline";
import { expect, type Page } from "@playwright/test";

type Scenario = "workspace" | "busy" | "clear" | "no-boards";

export interface OwnerBoard {
  origin: string;
  task: string | null;
  login: (page: Page) => Promise<void>;
  update: () => Promise<void>;
}

/** Run only the installed wheel, with a new state directory and a free loopback port per fixture. */
export async function withOwnerBoard<T>(scenario: Scenario, action: (board: OwnerBoard) => Promise<T>): Promise<T> {
  const python = process.env.U7_WHEEL_PYTHON;
  if (!python) throw new Error("U7_WHEEL_PYTHON must name the installed wheel interpreter");
  const root = await mkdtemp("/tmp/ab-u7-");
  await mkdir(join(root, "home"));
  const child = spawn(python, [resolve("e2e/u7_board.py"), scenario], {
    cwd: root,
    env: {
      PATH: process.env.PATH,
      HOME: join(root, "home"),
      BOARD_HOME: join(root, "board"),
      BOARD_STATE: join(root, "state"),
      XDG_CONFIG_HOME: join(root, "config"),
      XDG_STATE_HOME: join(root, "xdg-state"),
      XDG_CACHE_HOME: join(root, "cache"),
      XDG_DATA_HOME: join(root, "data"),
    },
    stdio: ["pipe", "pipe", "inherit"],
  });
  const ended = new Promise<void>((done) => child.once("close", () => done()));
  const pipe = createInterface({ input: child.stdout });
  let firstCode: string | undefined;
  try {
    const [origin, code, task] = await new Promise<[string, string, string | null]>((done, fail) => {
      const failed = () => {
        clearTimeout(timer);
        fail(new Error("isolated owner fixture failed to start"));
      };
      const timer = setTimeout(failed, 15_000);
      child.once("error", failed);
      child.once("close", failed);
      pipe.once("line", (line) => {
        clearTimeout(timer);
        try {
          done(JSON.parse(line) as [string, string, string | null]);
        } catch {
          failed();
        }
      });
    });
    firstCode = code;
    return await action({
      origin,
      task,
      async login(page) {
        const exchange = firstCode;
        if (!exchange) throw new Error("owner exchange already used");
        firstCode = undefined;
        try {
          const response = await page.request.get(`${origin}/login?code=${encodeURIComponent(exchange)}`, { maxRedirects: 0 });
          expect(response.status()).toBe(303);
        } catch {
          // Keep the one-use URL out of the test output.
          throw new Error("owner fixture sign-in failed");
        }
      },
      async update() {
        const reply = new Promise<string>((done, fail) => {
          const line = (value: string) => {
            clearTimeout(timer);
            done(value);
          };
          const timer = setTimeout(() => {
            pipe.off("line", line);
            fail(new Error("isolated owner fixture did not acknowledge its update"));
          }, 5000);
          pipe.once("line", line);
        });
        child.stdin.write("update\n");
        expect(await reply).toBe("updated");
      },
    });
  } finally {
    pipe.close();
    child.stdin.end();
    const force = setTimeout(() => child.kill("SIGKILL"), 3000);
    await ended;
    clearTimeout(force);
    await rm(root, { recursive: true, force: true });
  }
}
