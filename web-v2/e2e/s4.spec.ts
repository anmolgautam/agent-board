import { expect, test, type Page } from "@playwright/test";

// Needs the throwaway board from s4-server.mjs (see s4.config.ts). Skipped under the default config.
test.skip(!process.env.S4_E2E, "run with e2e/s4.config.ts");

const SHOTS = "shots/workspace";
const shots = [
  { name: "desktop-light", width: 1440, height: 900, theme: "light" },
  { name: "desktop-dark", width: 1440, height: 900, theme: "dark" },
  { name: "phone-light", width: 390, height: 844, theme: "light" },
  { name: "phone-dark", width: 390, height: 844, theme: "dark" },
] as const;

async function watchCsp(page: Page, theme: string): Promise<void> {
  await page.addInitScript((value) => {
    localStorage.setItem("ab-theme", value);
    const record = window as unknown as { __csp: string[] };
    record.__csp = [];
    document.addEventListener("securitypolicyviolation", (event) => {
      const hit = event as SecurityPolicyViolationEvent;
      record.__csp.push(`${hit.violatedDirective} ${hit.blockedURI}`);
    });
  }, theme);
}

const violations = (page: Page) => page.evaluate(() => (window as unknown as { __csp: string[] }).__csp);
const overflow = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);

for (const shot of shots) {
  test(`live board ${shot.name}: select a task, Dashboard, Agents, change board, under the strict policy`, async ({ page }) => {
    const desktop = shot.width >= 1024;
    const errors: string[] = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await watchCsp(page, shot.theme);
    await page.setViewportSize({ width: shot.width, height: shot.height });
    await page.goto("/");
    if (shot.theme === "dark") await expect(page.locator("html")).toHaveClass(/dark/);
    // Ready starts folded, and a fresh board only has ready tasks.
    const ready = page.getByRole("button", { name: /^Ready/ });
    await expect(ready).toBeVisible();
    if ((await ready.getAttribute("aria-expanded")) === "false") await ready.click();
    const row = page.getByRole("link", { name: /Write the alpha brief/ });
    await expect(row).toBeVisible();
    await expect(page.getByRole("link", { name: /Second beta task/ })).toHaveCount(0);

    await row.click();
    await expect(page).toHaveURL(/\/tasks\/T\d+(\?|$)/);
    await expect(page.getByRole("heading", { level: 2, name: "Write the alpha brief" })).toBeVisible();
    await expect(page.getByText("Start with the failing test.", { exact: true })).toBeVisible();
    expect(await overflow(page)).toBeLessThanOrEqual(0);
    await page.screenshot({ path: `${SHOTS}/${shot.name}-task.png` });

    const views = desktop ? page.getByRole("navigation", { name: "Switch view" }) : page.getByRole("navigation", { name: "Views" });
    const column = (name: string) => page.getByRole("navigation", { name: "Columns" }).getByRole("button", { name, exact: true });
    if (desktop) await views.getByRole("link", { name: "Dashboard" }).click();
    else await column("Dashboard").click();
    await expect(page.getByRole("heading", { level: 1, name: "Dashboard" })).toBeVisible();
    expect(await overflow(page)).toBeLessThanOrEqual(0);
    await page.screenshot({ path: `${SHOTS}/${shot.name}-dashboard.png` });

    if (!desktop) await column("Board").click();
    await views.getByRole("link", { name: "Agents" }).click();
    await expect(page.getByRole("heading", { level: 1, name: "Agents" })).toBeVisible();
    await expect(page.getByRole("main").getByText("alpha-builder").first()).toBeVisible();
    expect(await overflow(page)).toBeLessThanOrEqual(0);
    await page.screenshot({ path: `${SHOTS}/${shot.name}-agents.png` });

    // The server has no spaces: the one change of scope is the board.
    await page.goto("/?board=%23beta");
    const readyBeta = page.getByRole("button", { name: /^Ready/ });
    await expect(readyBeta).toBeVisible();
    if ((await readyBeta.getAttribute("aria-expanded")) === "false") await readyBeta.click();
    await expect(page.getByRole("link", { name: /Second beta task/ })).toBeVisible();
    await expect(page.getByRole("link", { name: /Write the alpha brief/ })).toHaveCount(0);
    await page.goto("/?space=nope");
    await expect(page.getByText(/No tasks to show for the space nope/)).toBeVisible();
    expect(await overflow(page)).toBeLessThanOrEqual(0);

    expect(await violations(page)).toEqual([]);
    expect(errors).toEqual([]);
  });
}
