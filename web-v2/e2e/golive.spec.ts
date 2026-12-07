import { captureNames } from "./names-links";

import { spawn } from "node:child_process";
import { mkdtemp, mkdir, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { resolve, join } from "node:path";
import { createInterface } from "node:readline";
import { expect, test } from "@playwright/test";

test.skip(
  !process.env.GOLIVE_E2E,
  "Run with GOLIVE_E2E=1 and e2e/golive.config.ts",
);

for (const phone of [false, true])
  for (const theme of ["light", "dark"]) {
    const name = (phone ? "phone" : "desktop") + "-" + theme;
    test(
      name + " owner opens a packaged workspace, task, dashboard and agents",
      async ({ page }, testInfo) => {
        test.setTimeout(75_000);
        const root = await mkdtemp(join(tmpdir(), "golive-"));
        await mkdir(join(root, "home"));
        const child = spawn(
          process.env.GOLIVE_PYTHON || resolve("../.venv/bin/python"),
          [resolve("e2e/golive_board.py")],
          {
            cwd: root,
            env: {
              PATH: process.env.PATH,
              NAMES_LINKS_E2E: process.env.NAMES_LINKS_E2E,

              HOME: join(root, "home"),
              BOARD_HOME: join(root, "board"),
              BOARD_STATE: join(root, "state"),
              XDG_CONFIG_HOME: join(root, "config"),
              XDG_STATE_HOME: join(root, "xdg-state"),
              XDG_CACHE_HOME: join(root, "cache"),
              XDG_DATA_HOME: join(root, "data"),
            },
          },
        );
        const ended = new Promise<void>((done) =>
          child.on("close", () => done()),
        );
        const pipe = createInterface({ input: child.stdout });
        const errors: string[] = [];
        let openedStreams = 0;
        page.on("response", (r) => {
          if (new URL(r.url()).pathname === "/api/v1/events/live" && r.status() === 200) openedStreams++;
          if (
            r.status() >= 400 &&
            new URL(r.url()).pathname.startsWith("/api/")
          )
            errors.push(r.status() + " " + new URL(r.url()).pathname);
        });
        page.on("pageerror", () => errors.push("pageerror"));
        await page.exposeFunction("cspError", (directive: string) =>
          errors.push(directive),
        );
        try {
          const [origin, code] = await new Promise<[string, string]>(
            (done, fail) => {
              const failed = () => {
                clearTimeout(timer);
                fail(Error("fixture_start_failed"));
              };
              const timer = setTimeout(failed, 10_000);
              child.on("error", failed);
              child.on("close", failed);
              pipe.once("line", (line) => {
                clearTimeout(timer);
                done(JSON.parse(line));
              });
            },
          );
          await page.addInitScript((value) => {
            localStorage.setItem("ab-theme", value);
            document.addEventListener("securitypolicyviolation", (e) =>
              (window as any).cspError(e.violatedDirective),
            );
          }, theme);
          await page.setViewportSize(
            phone ? { width: 390, height: 844 } : { width: 1440, height: 900 },
          );
          await page.goto(origin + "/");
          await expect(page).toHaveURL(origin + "/login-required");
          try {
            await page.goto(origin + "/login?code=" + encodeURIComponent(code));
          } catch {
            throw Error("login_failed");
          }
          const checkWidth = async () =>
            expect(
              await page.evaluate(
                () => document.documentElement.scrollWidth - innerWidth,
              ),
            ).toBeLessThanOrEqual(0);
          await expect(page.locator("html")).toHaveClass(
            theme === "dark" ? /dark/ : /^(?!.*dark)/,
          );
          await expect(
            page.getByText("Sample data", { exact: true }),
          ).toHaveCount(0);
          if (process.env.NAMES_LINKS_E2E) {
            await captureNames(
              page,
              name,
              process.env.GOLIVE_SHOTS || testInfo.outputDir,
            );
            expect(errors).toEqual([]);
            return;
          }

          await page.goto(origin + "/gallery");
          const done = page.getByRole("button", { name: /^Done 61(?![0-9+])/ });
          await expect(done).toBeVisible();
          const write = async (command: string) => {
            const result = new Promise<string>((resolve) => pipe.once("line", resolve));
            child.stdin.write(command + "\n");
            expect(await result).toBe("ok");
          };
          await write("create");
          await expect(
            page.getByRole("button", { name: /^Ready 3/ }),
          ).toBeVisible();
          await expect(done).toBeVisible();
          await page
            .getByRole("link", { name: /Publish the workspace/ })
            .first()
            .click();
          await expect(page).toHaveURL(/\/tasks\/T[0-9]+/);
          if (theme === "dark") await page.reload();
          await expect(
            page
              .getByRole("heading", { name: "Publish the workspace" })
              .first(),
          ).toBeVisible();
          await expect(
            page.getByText("The workspace is ready for review.", {
              exact: true,
            }),
          ).toBeVisible();
          await write("post");
          await expect(page.getByText("Live discussion update.", { exact: true })).toBeVisible({ timeout: 12_000 });
          await checkWidth();
          const card = page.getByRole("region", { name: "What happens next" });
          await expect(card).toContainText("60f39e4" + "ab12cd34ef5".repeat(3));
          expect(
            await card
              .locator("p")
              .evaluate((el) => el.scrollWidth - el.clientWidth),
          ).toBeLessThanOrEqual(0);
          const roster = page.locator("li[title='codex-builder']");
          if (!phone) await expect(roster).toBeVisible();
          await expect(page.getByRole("alert")).toHaveCount(0);
          const output = process.env.GOLIVE_SHOTS || testInfo.outputDir;
          await page.screenshot({
            path: join(output, name + ".png"),
            animations: "disabled",
          });
          const views = page.getByRole("navigation", {
            name: phone ? "Views" : "Switch view",
          });
          const column = (name: string) =>
            page
              .getByRole("navigation", { name: "Columns" })
              .getByRole("button", { name, exact: true });
          if (phone) await column("Dashboard").click();
          else await views.getByRole("link", { name: "Dashboard" }).click();
          await expect(
            page.getByRole("heading", { level: 1, name: "Dashboard" }),
          ).toBeVisible();
          await expect(page.getByText("Usage unavailable")).toBeVisible();
          await checkWidth();
          if (phone) await column("Board").click();
          await expect(roster).toBeVisible();
          expect(
            await roster.evaluate((el) => el.scrollWidth - el.clientWidth),
          ).toBeLessThanOrEqual(0);
          await views.getByRole("link", { name: "Agents" }).click();
          await expect(
            page.getByRole("heading", { level: 1, name: "Agents" }),
          ).toBeVisible();
          await expect(
            page.getByRole("main").getByText("codex-builder").first(),
          ).toBeVisible();
          await checkWidth();
          if (!phone && theme === "light") {
            await write("join");
            await expect(page.getByRole("main").getByText("codex-builder-visitor").first()).toBeVisible({ timeout: 25_000 });
          }
          expect(openedStreams).toBeGreaterThan(0);
          expect(errors).toEqual([]);
        } finally {
          pipe.close();
          child.stdin.end();
          const kill = setTimeout(() => child.kill("SIGKILL"), 2000);
          await ended;
          clearTimeout(kill);
          await rm(root, { recursive: true, force: true });
        }
      },
    );
  }
