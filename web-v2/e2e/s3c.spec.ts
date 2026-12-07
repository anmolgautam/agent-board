import { expect, test, type Page } from "@playwright/test";
import { installReads } from "./s3c-reads";

test.beforeEach(async ({ page }) => installReads(page));

const shots = [
  { name: "desktop-light", width: 1440, height: 900, theme: "light" },
  { name: "desktop-dark", width: 1440, height: 900, theme: "dark" },
  { name: "phone-light", width: 390, height: 844, theme: "light" },
  { name: "phone-dark", width: 390, height: 844, theme: "dark" },
] as const;

// Keep the observations in Playwright so a full navigation or reload cannot clear them.
async function watchCsp(page: Page, theme: string): Promise<string[]> {
  const hits: string[] = [];
  await page.exposeFunction("recordCsp", (hit: string) => hits.push(hit));
  await page.addInitScript((value) => {
    localStorage.setItem("ab-theme", value);
    document.addEventListener("securitypolicyviolation", (hit) => {
      const record = window as unknown as { recordCsp: (value: string) => void };
      record.recordCsp(`${hit.violatedDirective} ${hit.blockedURI}`);
    });
  }, theme);
  return hits;
}

for (const shot of shots) {
  test(`app ${shot.name}: routes, keys and screenshots under the strict policy`, async ({ page }, testInfo) => {
    const capture = (name: string) => page.screenshot({ path: testInfo.outputPath(`${shot.name}-${name}.png`) });
    const violations = await watchCsp(page, shot.theme);
    await page.setViewportSize({ width: shot.width, height: shot.height });
    await page.goto("/tasks/T90?board=web");
    await expect(page.getByRole("heading", { name: "Build the workspace shell", level: 2 })).toBeVisible();
    if (shot.width >= 1024) await expect(page.getByRole("link", { name: /T90.*Build the workspace shell/ })).toHaveAttribute("aria-current", "true");
    if (shot.theme === "dark") await expect(page.locator("html")).toHaveClass(/dark/);
    await capture("task");

    if (shot.width >= 1024) {
      const bar = page.getByRole("separator", { name: "Resize task list" });
      await bar.focus();
      await page.keyboard.press("ArrowRight");
      await expect(bar).toHaveAttribute("aria-valuenow", "380");
      const box = await bar.boundingBox();
      if (box === null) throw new Error("no separator box");
      await page.mouse.move(box.x + 2, box.y + 200);
      await page.mouse.down();
      await page.mouse.move(box.x + 39, box.y + 200);
      await page.mouse.up();
      await expect(bar).toHaveAttribute("aria-valuenow", "417");
      const grid = await page.locator(".layout").evaluate((el) => getComputedStyle(el).gridTemplateColumns);
      expect(grid.split(" ")[1]).toBe("417px");

      await page.getByRole("link", { name: /T90.*Build the workspace shell/ }).focus();
      await page.keyboard.press("j");
      await expect(page).toHaveURL("/tasks/T91?board=web");
      await expect(page.getByRole("heading", { name: "Build the task workspace", level: 2 })).toBeVisible();
      await page.getByRole("button", { name: "Collapse sidebar" }).click();
      await expect(page.locator(".layout")).toHaveAttribute("data-rail", "closed");
      await capture("rail-folded");
      await page.keyboard.press("Meta+b");
      await page.goto("/?board=web");
      await expect(page.getByRole("combobox", { name: "Activity scope" })).toHaveValue("all");
      await capture("web-board");
      await page.goBack();
      await expect(page.locator(".layout")).toHaveAttribute("data-rail", "open");
      await page.getByRole("button", { name: "Search or jump to" }).click();
      await page.getByRole("textbox", { name: "Filter tasks" }).fill("builder-sonnet-s3b");
      await expect(page.getByRole("option", { name: /builder-sonnet-s3b/ })).toBeVisible();
      await capture("palette");
      await page.keyboard.press("Enter");
      await expect(page).toHaveURL("/agents/builder-sonnet-s3b?board=web");
      await page.goBack();
      await expect(page).toHaveURL("/tasks/T91?board=web");
      await expect(page.getByRole("heading", { name: "Build the task workspace", level: 2 })).toBeVisible();
    } else {
      const bar = page.getByRole("navigation", { name: "Columns" });
      await bar.getByRole("button", { name: "Tasks", exact: true }).click();
      await expect(page.getByRole("button", { name: /^Building/ })).toBeVisible();
      await expect(page.getByRole("link", { name: /T90.*Build the workspace shell/ })).toHaveAttribute("aria-current", "true");
      await capture("list");
      await bar.getByRole("button", { name: "Board", exact: true }).click();
      await expect(page.getByRole("list", { name: "Spaces" })).toBeVisible();
      await capture("board");
      await page.getByRole("navigation", { name: "Views" }).getByRole("link", { name: "Agents" }).click();
      await expect(page.getByRole("heading", { name: "Agents", level: 1, exact: true })).toBeVisible();
      await page.goBack();
      await expect(page.getByRole("list", { name: "Spaces" })).toBeVisible();
      await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    }
    expect(violations).toEqual([]);
  });
}

test("deep links work after a reload and a missing id does not break the page", async ({ page }) => {
  const violations = await watchCsp(page, "light");
  await page.goto("/dashboard");
  await expect(page.getByRole("heading", { name: "Dashboard", level: 1, exact: true })).toBeVisible();
  await page.reload();
  await expect(page.getByRole("heading", { name: "Dashboard", level: 1, exact: true })).toBeVisible();
  await page.goto("/docs/architecture?v=2");
  await expect(page.getByText("Doc: architecture")).toBeVisible();
  await page.goto("/tasks/T404");
  await expect(page.getByRole("alert").filter({ hasText: "Task T404 was not found" })).toBeVisible();
  const missing = await page.request.get("/unknown");
  expect(missing.status()).toBe(404);
  const api = await page.request.get("/api/v1/tasks");
  expect(api.status()).toBe(404);
  expect(violations).toEqual([]);
});

test("reduced motion: no animation on the presence dot", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto("/");
  const name = await page.locator(".pres.live").first().evaluate((el) => getComputedStyle(el).animationName);
  expect(name).toBe("none");
});

test("changing boards filters the list, and changing space keeps the doc query and anchor", async ({ page }) => {
  const violations = await watchCsp(page, "light");
  await page.setViewportSize({ width: 1440, height: 900 });
  const first = page.getByRole("link", { name: /T71.*Bind the window/ });
  const second = page.getByRole("link", { name: /T90.*Build the workspace shell/ });
  await page.goto("/");
  await expect(first).toBeVisible();
  await expect(second).toHaveCount(0);
  await page.getByRole("button", { name: "Board: Agent Board" }).click();
  await page.getByRole("menuitemradio", { name: /Web v2/ }).click();
  await expect(page).toHaveURL("/?board=web");
  await expect(second).toBeVisible();
  await expect(first).toHaveCount(0);
  await page.reload();
  await expect(second).toBeVisible();
  await expect(first).toHaveCount(0);
  await expect(page.getByRole("combobox", { name: "Activity scope" })).toHaveValue("all");

  // The read API exposes boards but has no named spaces. A saved space URL can return to All spaces.
  await page.goto("/?space=0.9&board=web");
  await expect(page.getByText(/No tasks to show for the space 0\.9/)).toBeVisible();
  await expect(second).toHaveCount(0);
  const spaces = page.getByRole("list", { name: "Spaces" });
  await expect(spaces.getByRole("button")).toHaveCount(1);
  await spaces.getByRole("button", { name: /^All spaces/ }).click();
  await expect(page).toHaveURL("/?board=web");
  await expect(second).toBeVisible();
  await page.goto("/docs/DOC-1?space=web-v2&diff=1..2&v=2#overview");
  await spaces.getByRole("button", { name: /^All spaces/ }).click();
  expect(new URL(page.url()).search).toBe("?diff=1..2&v=2");
  expect(new URL(page.url()).hash).toBe("#overview");
  expect(violations).toEqual([]);
});

test("view-owned query and a long anchor survive the phone Board pane, Back and a space change", async ({ page }) => {
  const violations = await watchCsp(page, "light");
  await page.setViewportSize({ width: 390, height: 844 });
  const anchor = `a-very-long-anchor-over-64-characters-${"x".repeat(52)}`;
  await page.goto(`/docs/DOC-5?space=web-v2&diff=3..4&view=source#${anchor}`);
  await expect(page.getByText("Doc: DOC-5")).toBeAttached();
  await page.getByRole("navigation", { name: "Columns" }).getByRole("button", { name: "Board", exact: true }).click();
  await expect(page).toHaveURL(`/docs/DOC-5?space=web-v2&panel=board&diff=3..4&view=source#${anchor}`);
  await page.getByRole("list", { name: "Spaces" }).getByRole("button", { name: /^All spaces/ }).click();
  await expect(page).toHaveURL(`/docs/DOC-5?diff=3..4&view=source#${anchor}`);
  await page.goBack();
  await expect(page).toHaveURL(`/docs/DOC-5?space=web-v2&panel=board&diff=3..4&view=source#${anchor}`);
  await page.goBack();
  await expect(page).toHaveURL(`/docs/DOC-5?space=web-v2&diff=3..4&view=source#${anchor}`);
  await page.reload();
  await expect(page.locator("[data-stub='the Docs tab']")).toHaveAttribute("data-search", "diff=3..4&view=source");
  await expect(page.locator("[data-stub='the Docs tab']")).toHaveAttribute("data-anchor", anchor);
  expect(violations).toEqual([]);
});
