import { mkdir } from "node:fs/promises";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { expect, firefox, test, webkit, type Page } from "@playwright/test";
import { withOwnerBoard, type OwnerBoard } from "./u7-owner";

test.skip(!process.env.U7_WHEEL_PYTHON, "The U7 package smoke test supplies the installed wheel interpreter");

test("the installed wheel serves the owner lane under the production CSP", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.name));
  page.on("console", (message) => {
    if (message.type() === "error") errors.push(message.text());
  });
  await page.exposeFunction("reportCspError", (directive: string) => errors.push(directive));
  await page.addInitScript(() => document.addEventListener("securitypolicyviolation", (event) => {
    (window as unknown as { reportCspError: (directive: string) => void }).reportCspError(event.violatedDirective);
  }));
  await withOwnerBoard("workspace", async ({ origin, login, task }) => {
    await page.goto(origin + "/");
    await expect(page).toHaveURL(origin + "/login-required");
    await login(page);
    for (const [path, heading] of [
      ["/", "Fold long briefs on the task page"],
      ["/activity", "Activity"],
      ["/all", "All tasks"],
      [`/tasks/${task}`, "Fold long briefs on the task page"],
    ]) {
      const response = await page.goto(origin + path);
      expect(response?.status(), path).toBe(200);
      const csp = response?.headers()["content-security-policy"] ?? "";
      expect(csp).toContain("default-src 'none'");
      expect(csp).toContain("script-src 'self'");
      expect(csp).toContain("style-src 'self'");
      expect(csp).toContain("style-src-attr 'none'");
      expect(csp).not.toContain("'unsafe-inline'");
      await expect(page.locator(".ab-shell")).toBeVisible();
      await expect(contentLabel(page, heading)).toBeVisible();
    }
    await expect(page.getByRole("heading", { name: "Your decision", exact: true })).toBeVisible();
    const rows = page.locator(".ab-lane [data-nav-row]");
    await rows.first().focus();
    await page.keyboard.press("j");
    await expect(rows.nth(1)).toBeFocused();
    await page.keyboard.press("k");
    await expect(rows.first()).toBeFocused();
    await page.keyboard.press("j");
    const other = await rows.nth(1).getAttribute("href");
    expect(other).toBeTruthy();
    await page.keyboard.press("Enter");
    await expect(page).toHaveURL(origin + other);
    for (const shortcut of ["/", "Control+k"]) {
      await page.keyboard.press(shortcut);
      const search = page.getByRole("dialog", { name: "Search tasks and agents" });
      await expect(search.getByRole("textbox", { name: "Filter tasks" })).toBeFocused();
      await page.keyboard.press("Escape");
      await expect(search).toHaveCount(0);
    }
    expect(errors).toEqual([]);
  });
});

const shots = process.env.U7_SHOTS;
const taskTitle = "Fold long briefs on the task page";
const lane = /\/api\/v1\/lane(?:\?|$)/;
const viewports = [
  { size: "desktop", width: 1440, height: 900 },
  { size: "phone", width: 390, height: 844 },
] as const;
const themes = ["light", "dark"] as const;
type Theme = (typeof themes)[number];
type Viewport = (typeof viewports)[number];

async function appearance(page: Page, viewport: Viewport, theme: Theme): Promise<void> {
  await page.setViewportSize({ width: viewport.width, height: viewport.height });
  await page.emulateMedia({ colorScheme: theme, reducedMotion: "reduce" });
}

async function snapshot(page: Page, name: string, viewport: Viewport, theme: Theme): Promise<void> {
  if (!shots) throw new Error("U7_SHOTS must name the evidence directory");
  await mkdir(shots, { recursive: true });
  await page.screenshot({ path: join(shots, `${name}-${viewport.size}-${theme}.png`), animations: "disabled" });
}

async function capture(page: Page, name: string, viewport: Viewport, theme: Theme): Promise<void> {
  await expect(page.locator("html")).toHaveClass(theme === "dark" ? /\bdark\b/ : /^(?!.*\bdark\b)/);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(viewport.width);
  await snapshot(page, name, viewport, theme);
}

const taskPath = (board: OwnerBoard) => board.origin + "/tasks/" + board.task;
function contentLabel(page: Page, name: string) {
  const role = name === "Activity" || name === "All tasks" ? "region" : "heading";
  return page.locator("main").getByRole(role, { name, exact: true }).first();
}

async function states(page: Page, board: OwnerBoard, viewport: Viewport, theme: Theme): Promise<void> {
  let release!: () => void;
  const delayed = new Promise<void>((done) => { release = done; });
  await page.route(lane, async (route) => {
    await delayed;
    await route.continue().catch(() => undefined);
  });
  try {
    await page.goto(board.origin + "/", { waitUntil: "domcontentloaded" });
    await expect(page.locator("main .ab-skeleton")).toBeVisible();
    await capture(page, "loading", viewport, theme);
  } finally {
    release();
    await page.unroute(lane);
  }
  for (const state of ["stale", "offline"] as const) {
    const stream = page.waitForResponse((response) => new URL(response.url()).pathname === "/api/v1/events/live" && response.status() === 200);
    await page.goto(taskPath(board));
    await expect(contentLabel(page, taskTitle)).toBeVisible();
    await stream;
    await page.route(lane, async (route) => {
      if (state === "offline") await route.abort("internetdisconnected");
      else await route.fulfill({ status: 503, json: { error: "busy" } });
    });
    try {
      await board.update();
      const notice = page.locator(".ab-stale");
      await expect(notice).toContainText(state === "offline" ? "The board does not answer." : "Could not refresh.");
      await expect(notice).toContainText(state === "offline" ? "This page is from" : "Updated");
      await expect(contentLabel(page, taskTitle)).toBeVisible();
      await capture(page, state, viewport, theme);
    } finally {
      await page.unroute(lane);
    }
  }
}

test.describe("U7 acceptance evidence", () => {
  test.skip(!shots, "Set U7_SHOTS to capture the screenshot matrix");

  test("workspace, decision, activity, task catalog and connection states", async ({ page }) => {
    test.setTimeout(150_000);
    await withOwnerBoard("workspace", async (board) => {
      await board.login(page);
      for (const viewport of viewports) for (const theme of themes) {
        await appearance(page, viewport, theme);
        await page.goto(board.origin + "/");
        if (viewport.size === "phone") await expect(page.locator("main .ab-phone-lane .ln-row").first()).toBeVisible();
        else await expect(contentLabel(page, taskTitle)).toBeVisible();
        await capture(page, "workspace", viewport, theme);
        await page.goto(taskPath(board));
        const decision = page.getByRole("region", { name: "Your decision" });
        await expect(decision).toBeVisible();
        await capture(page, "decision", viewport, theme);
        await decision.getByText("Details", { exact: true }).click();
        await expect(decision.getByText("Recommended:", { exact: false })).toBeVisible();
        await expect(decision.getByText(/(?:checks unavailable|checks passed)/i)).toHaveCount(0);
        await capture(page, "no-checks", viewport, theme);
        for (const [url, label, name] of [
          ["/activity", "Activity", "activity"], ["/all", "All tasks", "all-tasks"],
          ["/agents", "Agents", "agents"], ["/dashboard", "Dashboard", "dashboard"],
        ]) {
          await page.goto(board.origin + url);
          await expect(contentLabel(page, label)).toBeVisible();
          if (name === "activity" || name === "all-tasks") {
            await expect(contentLabel(page, label).getByRole("link", { name: /Release check/ }).first()).toBeVisible();
          }
          await capture(page, name, viewport, theme);
        }
        await states(page, board, viewport, theme);
      }
    });
  });

  for (const [scenario, title] of [
    ["busy", taskTitle], ["clear", "You're caught up."], ["no-boards", "No project yet"],
  ] as const) {
    test(`${scenario} workspace`, async ({ page }) => {
      await withOwnerBoard(scenario, async (board) => {
        await board.login(page);
        for (const viewport of viewports) for (const theme of themes) {
          await appearance(page, viewport, theme);
          await page.goto(board.origin + "/");
          if (scenario === "busy" && viewport.size === "phone") await expect(page.locator("main .ab-phone-lane .ln-row").first()).toBeVisible();
          else await expect(contentLabel(page, title)).toBeVisible();
          await capture(page, scenario, viewport, theme);
        }
      });
    });
  }

  for (const engine of [firefox, webkit]) {
    test(`folded brief and question in ${engine.name()}`, async () => {
      const browser = await engine.launch();
      try {
        const page = await browser.newPage();
        await withOwnerBoard("workspace", async (board) => {
          await board.login(page);
          for (const viewport of viewports) for (const theme of themes) {
            await appearance(page, viewport, theme);
            await page.goto(taskPath(board));
            for (const [name, box, href] of [
              ["question", ".task-dec-q", "decision-appendix"], ["brief", ".task-fold", "brief-appendix"],
            ]) {
              const clip = page.locator(box);
              const hidden = clip.locator(`a[href$="${href}"]`);
              await expect.poll(() => hidden.evaluate((element) => element.closest("[inert][aria-hidden='true']") !== null)).toBe(true);
              expect(await hidden.evaluate((element) => {
                (element as HTMLElement).focus();
                return element.ownerDocument.activeElement === element;
              })).toBe(false);
              await clip.scrollIntoViewIfNeeded();
              await capture(page, `${engine.name()}-${name}`, viewport, theme);
            }
            await page.getByRole("button", { name: /Show full brief/ }).click();
            await expect(page.getByRole("link", { name: "Read the brief appendix" })).toBeVisible();
          }
        });
      } finally {
        await browser.close();
      }
    });
  }

  test("mock reference frames", async ({ page }) => {
    const mock = process.env.U7_MOCK;
    test.skip(!mock, "Set U7_MOCK to capture the approved reference HTML");
    const classes: Record<string, string> = { activity: "v-activity", tasks: "v-tasks", busy: "busy", clear: "clear", nochecks: "nochecks" };
    for (const viewport of viewports) for (const theme of themes) {
      await appearance(page, viewport, theme);
      for (const [name, state] of [
        ["workspace", "work"], ["decision", "task"], ["no-checks", "nochecks"],
        ["activity", "activity"], ["all-tasks", "tasks"], ["busy", "busy"], ["clear", "clear"],
      ]) {
        const url = pathToFileURL(mock!);
        // The mock only reads its fragment when it loads a new document.
        url.searchParams.set("capture", `${name}-${viewport.size}-${theme}`);
        url.hash = `${state},${theme}`;
        await page.goto(url.href);
        await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
        const active = classes[state];
        if (active) await expect(page.locator("body")).toHaveClass(new RegExp(`\\b${active}\\b`));
        await snapshot(page, `mock-${name}`, viewport, theme);
      }
    }
  });
});
